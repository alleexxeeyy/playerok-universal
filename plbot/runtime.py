from __future__ import annotations

import asyncio
import sys
import threading
import time
import traceback
from logging import getLogger
from typing import TYPE_CHECKING, Any

from colorama import Fore

from core import gate
from core import handlers as core_handlers

if TYPE_CHECKING:
    from plbot.playerokbot import PlayerokBot


logger = getLogger("universal.playerok")

LEGACY_TIMEOUT = 180 # столько мост ждёт хендлеры 1.x, дальше событие уходит плагинам 2.0, а в лог — где они висят
READY_TIMEOUT = 90
HEARTBEAT_INTERVAL = 300
RESTART_DELAYS = (5, 15, 30, 60, 120, 300)

_runtime: PlayerokRuntime | None = None


def get_runtime() -> PlayerokRuntime | None:
    return _runtime


class PlayerokRuntime:
    """
    Движок событий Playerok на PlayerokAPI 2.0: клиент и диспетчер живут в потоке «playerok»,
    хендлеры 1.x (бота и старых плагинов) — в своём потоке «legacy», как раньше жили в потоке листенера.
    """

    def __init__(self, plbot: PlayerokBot):
        self.plbot = plbot
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.legacy_loop: asyncio.AbstractEventLoop | None = None
        self.legacy_thread: threading.Thread | None = None
        self.client = None
        self.dispatcher = None
        self.ready = threading.Event()
        self.error: BaseException | None = None
        self.last_event_at: float | None = None
        self.legacy_busy_since: float | None = None
        self._legacy_lock: asyncio.Lock | None = None
        self._stopping = False

    def start(self, timeout: float = READY_TIMEOUT) -> bool:
        """
        Запускает потоки и ждёт, пока клиент и диспетчер будут готовы. False — движок не поднялся (ошибка в `error`).
        """
        global _runtime
        self.legacy_loop = asyncio.new_event_loop()
        self.legacy_thread = threading.Thread(target=self._run_legacy_loop, name="playerok-legacy", daemon=True)
        self.legacy_thread.start()

        self.thread = threading.Thread(target=self._run_main_loop, name="playerok", daemon=True)
        self.thread.start()
        if not self.ready.wait(timeout):
            self.error = self.error or TimeoutError(f"движок не поднялся за {timeout} сек.")
        if self.error is not None:
            self.stop()
            return False
        _runtime = self
        return True

    def stop(self):
        self._stopping = True
        loop, dispatcher = self.loop, self.dispatcher
        if loop is not None and dispatcher is not None and not loop.is_closed():
            loop.call_soon_threadsafe(dispatcher.stop)
        if self.legacy_loop is not None and not self.legacy_loop.is_closed():
            self.legacy_loop.call_soon_threadsafe(self.legacy_loop.stop)

    def _run_legacy_loop(self):
        asyncio.set_event_loop(self.legacy_loop)
        try:
            self.legacy_loop.run_forever()
        except Exception:
            logger.error(f"{Fore.LIGHTRED_EX}Поток хендлеров Playerok упал: {Fore.WHITE}{traceback.format_exc()}")

    def _run_main_loop(self):
        try:
            asyncio.run(self._main())
        except Exception:
            logger.error(f"{Fore.LIGHTRED_EX}Поток событий Playerok упал: {Fore.WHITE}{traceback.format_exc()}")
        finally:
            core_handlers.detach_playerok_dispatcher()

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        try:
            await self._setup()
        except BaseException as e:
            self.error = e
            self.ready.set()
            return
        self.ready.set()
        heartbeat = asyncio.ensure_future(self._heartbeat())
        try:
            await self._supervise()
        finally:
            heartbeat.cancel()
            await self.client.close()

    async def _setup(self):
        from playerokapi import Client, Dispatcher, Router
        from playerokapi.dispatcher import EventType

        from utils import notify_pl_session_ended, save_pl_cookies

        api = self.plbot.config["playerok"]["api"]

        def on_cookies_update(cookies: dict[str, str]):
            # одна точка продления сессии: новые токены — в конфиг и сразу старому Account
            save_pl_cookies(cookies)
            gate.push_cookies_to_account(self.plbot.account, cookies)

        client = Client(
            cookies=api["cookies"],
            user_agent=api["user_agent"] or None,
            proxy=api["proxy"] or None,
            timeout=api["requests_timeout"] or 30,
            request_gate=gate.get_request_gate(),
            on_cookies_update=on_cookies_update,
            on_session_ended=notify_pl_session_ended
        )
        try:
            await client.refresh()
        except BaseException:
            await client.close()
            raise

        dispatcher = Dispatcher(client)
        dispatcher["plbot"] = self.plbot
        bridge = Router(name="legacy-bridge")
        for event_type in EventType:
            bridge.on(event_type)(self._bridge)
        dispatcher.include_router(bridge)

        self.client, self.dispatcher = client, dispatcher
        core_handlers.attach_playerok_dispatcher(dispatcher, self.loop)

    async def _bridge(self, event):
        from playerokapi._compat import to_legacy

        self.last_event_at = time.time()
        legacy = to_legacy(event)
        blacklisted = self.plbot.is_blacklisted_event(legacy)
        event.__dict__["_blacklisted"] = blacklisted

        future = asyncio.run_coroutine_threadsafe(self._run_legacy(legacy, blacklisted), self.legacy_loop)
        try:
            # shield: зависший хендлер 1.x не отменяем, следующие события 1.x встанут за ним по порядку
            await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(future)), LEGACY_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning(
                f"{Fore.LIGHTYELLOW_EX}Хендлеры Playerok обрабатывают {legacy.type.name} дольше {LEGACY_TIMEOUT} сек. "
                f"{Fore.WHITE}Событие отдано плагинам 2.0, следующие события старым хендлерам придут, когда эти закончат"
            )
            logger.debug(f"Где висят хендлеры:\n{self._legacy_stack()}")
        except Exception:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обработке события {legacy.type.name}: {Fore.WHITE}{traceback.format_exc()}")

    async def _run_legacy(self, legacy, blacklisted: bool):
        if self._legacy_lock is None:
            self._legacy_lock = asyncio.Lock()
        async with self._legacy_lock:
            self.legacy_busy_since = time.monotonic()
            try:
                await core_handlers.call_playerok_event(legacy.type, [self.plbot, legacy], skip_modules=blacklisted)
            finally:
                self.legacy_busy_since = None

    def _legacy_stack(self) -> str:
        thread = self.legacy_thread
        frame = sys._current_frames().get(thread.ident) if thread else None
        return "".join(traceback.format_stack(frame)) if frame else "стек недоступен"

    async def _supervise(self):
        attempt = 0
        while not self._stopping:
            started = time.monotonic()
            try:
                await self.dispatcher.run()
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                if time.monotonic() - started > 600:
                    attempt = 0
                delay = RESTART_DELAYS[min(attempt, len(RESTART_DELAYS) - 1)]
                attempt += 1
                logger.error(
                    f"{Fore.LIGHTRED_EX}Приём событий Playerok остановился, перезапускаю через {delay} сек.: "
                    f"{Fore.WHITE}{traceback.format_exc()}"
                )
                if attempt == 3:
                    from core.bootreport import notify_crash
                    notify_crash(traceback.format_exc(), reason="Приём событий Playerok несколько раз подряд остановился — бот перезапускает его сам", throttle_key="playerok_events")
                await asyncio.sleep(delay)

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            try:
                source = getattr(self.dispatcher, "_source", None)
                queue = source._queue.qsize() if source is not None else None
                busy = time.monotonic() - self.legacy_busy_since if self.legacy_busy_since else 0
                last = f"{time.time() - self.last_event_at:.0f} сек. назад" if self.last_event_at else "ещё не было"
                logger.debug(
                    f"Пульс Playerok: последнее событие {last}, в очереди {queue}, "
                    f"хендлеры 1.x заняты {busy:.0f} сек., пауз по 429 от старого API {gate.pauses_count()}, "
                    f"запросов сейчас {gate.get_request_gate().active}"
                )
                if busy > LEGACY_TIMEOUT:
                    logger.warning(f"{Fore.LIGHTYELLOW_EX}Хендлеры Playerok заняты одним событием уже {busy:.0f} сек.")
            except Exception:
                logger.debug(f"Ошибка пульса Playerok: {traceback.format_exc()}")

    def call(self, coro) -> Any:
        """
        Выполняет корутину клиента в loop движка и возвращает awaitable для текущего loop.
        """
        loop = self.loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            raise RuntimeError("plbot.call(...) — для async-кода (await plbot.call(...)); из обычного потока используйте plbot.sync_client")
        if running is loop:
            return coro
        return asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))
