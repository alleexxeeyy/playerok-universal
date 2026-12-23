from __future__ import annotations

import asyncio
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from logging import getLogger
from typing import TYPE_CHECKING, Any

from colorama import Fore

from core import gate
from core.proxy import normalize_proxy
from core import handlers as core_handlers
from settings import Settings as sett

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
        self._legacy_pending = 0
        self._legacy_stuck = False
        self._pending_lock = threading.Lock()
        self._stop_event: asyncio.Event | None = None
        self._go: asyncio.Event | None = None
        # куки сохраняем и отдаём старому Account вне loop: Account держит свой _auth_lock, пока ждёт место в шлюзе
        self._cookies_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="playerok-cookies")
        self._stopping = False

    def start(self, timeout: float = READY_TIMEOUT) -> bool:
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

    def listen(self):
        # клиент уже подключён, события начинаем принимать, когда бот готов (проверен аккаунт, подготовлена выдача)
        loop, go = self.loop, self._go
        if loop is not None and go is not None and not loop.is_closed():
            try: loop.call_soon_threadsafe(go.set)
            except RuntimeError: pass

    def stop(self):
        self._stopping = True
        loop, dispatcher, stop_event, go = self.loop, self.dispatcher, self._stop_event, self._go
        if loop is not None and not loop.is_closed():
            try:
                if dispatcher is not None:
                    loop.call_soon_threadsafe(dispatcher.stop)
                if stop_event is not None:
                    loop.call_soon_threadsafe(stop_event.set)
                if go is not None:
                    loop.call_soon_threadsafe(go.set)
            except RuntimeError:
                pass
        if self.legacy_loop is not None and not self.legacy_loop.is_closed():
            try: self.legacy_loop.call_soon_threadsafe(self.legacy_loop.stop)
            except RuntimeError: pass
        self._cookies_worker.shutdown(wait=False)

    def _run_legacy_loop(self):
        asyncio.set_event_loop(self.legacy_loop)
        try:
            self.legacy_loop.run_forever()
        except Exception:
            logger.error(f"{Fore.LIGHTRED_EX}Поток хендлеров Playerok упал: {Fore.WHITE}{traceback.format_exc()}")
        finally:
            self.legacy_loop.close()

    def _run_main_loop(self):
        try:
            asyncio.run(self._main())
        except Exception:
            logger.error(f"{Fore.LIGHTRED_EX}Поток событий Playerok упал: {Fore.WHITE}{traceback.format_exc()}")
        finally:
            # отцепляем только свой диспетчер: поздно завершившийся старый движок не должен сбросить новый
            core_handlers.detach_playerok_dispatcher(self.dispatcher)

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._go = asyncio.Event()
        try:
            await self._setup()
            if self._stopping:
                raise RuntimeError("движок остановили, пока он запускался")
            core_handlers.attach_playerok_dispatcher(self.dispatcher, self.loop)
        except BaseException as e:
            self.error = self.error or e
            if self.client is not None:
                await self.client.close()
            self.dispatcher = None
            self.ready.set()
            return
        self.ready.set()
        await self._go.wait()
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

        api = sett.get("config")["playerok"]["api"]

        def sync_cookies(cookies: dict[str, str]):
            # одна точка продления сессии: новые токены — в конфиг и сразу старому Account
            try:
                save_pl_cookies(cookies)
                gate.push_cookies_to_account(self.plbot.account, cookies)
            except Exception:
                logger.debug(f"Ошибка при передаче кук: {traceback.format_exc()}")

        def on_cookies_update(cookies: dict[str, str]):
            try: self._cookies_worker.submit(sync_cookies, dict(cookies))
            except RuntimeError: pass # движок останавливают

        client = Client(
            cookies=api["cookies"],
            user_agent=api["user_agent"] or None,
            proxy=normalize_proxy(api["proxy"]) or None,
            timeout=api["requests_timeout"] or 30,
            request_gate=gate.get_request_gate(),
            on_cookies_update=on_cookies_update,
            on_session_ended=notify_pl_session_ended
        )
        self.client = client
        await client.refresh()

        dispatcher = Dispatcher(client)
        dispatcher["plbot"] = self.plbot
        bridge = Router(name="legacy-bridge")
        for event_type in EventType:
            dispatcher.on(event_type)(self._mark)
            bridge.on(event_type)(self._bridge)
        # порядок: пометка события, хендлеры бота, плагины 1.x, выдача плагинов по привязке, потом роутеры модулей 2.0
        dispatcher.include_router(self.plbot.build_router())
        dispatcher.include_router(bridge)
        dispatcher.include_router(self.plbot.build_issue_router())
        self.dispatcher = dispatcher

    async def _mark(self, event):
        self.last_event_at = time.time()
        event.__dict__["_blacklisted"] = self.plbot.is_blacklisted_event(event)

    async def _bridge(self, event):
        # у покупателя из ЧС хендлеры плагинов не вызываются, а своих хендлеров 1.x у бота больше нет
        if event.__dict__.get("_blacklisted") or not core_handlers.has_legacy_handlers():
            return
        from core.legacy import legacy_event

        legacy = legacy_event(event)
        await self.run_legacy(core_handlers.call_playerok_event(legacy.type, [self.plbot, legacy]), legacy.type.name)

    async def run_legacy(self, coro, name: str):
        # код плагинов 1.x — в потоке playerok-legacy: их синхронные plbot.send_message / plbot.account.* не стопорят события
        if self._stopping:
            return coro.close()
        with self._pending_lock:
            self._legacy_pending += 1
            stuck = self._legacy_stuck
        future = asyncio.run_coroutine_threadsafe(self._run_legacy(coro), self.legacy_loop)
        if stuck:
            # старые хендлеры ещё висят на прошлом событии — это встанет за ним по порядку, плагинам 2.0 ждать незачем
            return
        try:
            # shield: зависший хендлер 1.x не отменяем, следующие события 1.x встанут за ним по порядку
            await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(future)), LEGACY_TIMEOUT)
        except asyncio.TimeoutError:
            with self._pending_lock:
                self._legacy_stuck = self._legacy_pending > 0
            logger.warning(
                f"{Fore.LIGHTYELLOW_EX}Хендлеры Playerok обрабатывают {name} дольше {LEGACY_TIMEOUT} сек. "
                f"{Fore.WHITE}События идут плагинам 2.0 без ожидания, старым хендлерам придут по порядку, когда эти закончат"
            )
            logger.debug(f"Где висят хендлеры:\n{self._legacy_stack()}")
        except Exception:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обработке события {name}: {Fore.WHITE}{traceback.format_exc()}")

    async def _run_legacy(self, coro):
        if self._legacy_lock is None:
            self._legacy_lock = asyncio.Lock()
        try:
            async with self._legacy_lock:
                self.legacy_busy_since = time.monotonic()
                try:
                    await coro
                finally:
                    self.legacy_busy_since = None
        finally:
            with self._pending_lock:
                self._legacy_pending -= 1
                if self._legacy_pending <= 0:
                    self._legacy_stuck = False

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
                try:
                    await asyncio.wait_for(self._stop_event.wait(), delay)
                except asyncio.TimeoutError:
                    pass

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            since = self.legacy_busy_since
            busy = time.monotonic() - since if since else 0
            if busy > LEGACY_TIMEOUT:
                logger.warning(f"{Fore.LIGHTYELLOW_EX}Хендлеры Playerok заняты одним событием уже {busy:.0f} сек.")
            try:
                source = getattr(self.dispatcher, "_source", None)
                queue = source._queue.qsize() if source is not None else None
                last = f"{time.time() - self.last_event_at:.0f} сек. назад" if self.last_event_at else "ещё не было"
                # только в latest.log: в консоли не нужен, а по нему разбираем «не пришла сделка»
                logger.debug(
                    f"Пульс Playerok: последнее событие {last}, в очереди {queue}, "
                    f"хендлеры 1.x заняты {busy:.0f} сек., пауз по 429 от старого API {gate.pauses_count()}, "
                    f"запросов сейчас {gate.get_request_gate().active}"
                )
            except Exception:
                logger.debug(f"Ошибка пульса Playerok: {traceback.format_exc()}")

    def call(self, coro) -> Any:
        loop = self.loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            raise RuntimeError("plbot.call(...) — для async-кода (await plbot.call(...)); из обычного потока используйте plbot.sync_client")
        if running is loop:
            return coro
        return asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))
