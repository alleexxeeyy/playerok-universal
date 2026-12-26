from __future__ import annotations
import sys
import json
import asyncio
import math
import time
from datetime import datetime
import pytz
from queue import Queue
from threading import Thread, RLock, Lock, Event
import logging
import textwrap
from html import escape
import shutil
import traceback
from collections import deque
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import timezone
from colorama import Fore
from pydantic import ValidationError

from playerokapi import Router
from playerokapi.dispatcher import (
    NewMessageEvent,
    NewDealEvent,
    NewReviewEvent,
    ItemPaidEvent,
    ItemSentEvent,
    DealConfirmedEvent,
    DealRolledBackEvent,
    DealHasProblemEvent,
    DealStatusChangedEvent
)
from playerokapi.errors import BotCheckError, GraphQLError, HTTPError, NetworkError, UnauthorizedError
from playerokapi.models import (
    Chat,
    ChatMessage,
    Deal,
    Item,
    ItemProfile,
    MyItem,
    DealStatus,
    ItemStatus,
    PriorityType,
    TransactionProviderDirection,
    TransactionProviderId
)

from __init__ import ACCENT_COLOR, VERSION
from core.utils import (
    set_title, 
    shutdown, 
    run_loop,
    acquire_account_lock
)
from core.storage import StorageWriteError
from core.schedule import (
    schedule,
    to_timestamp,
    migrate_config_times,
    BUMP,
    BUMP_CHECK,
    WITHDRAWAL
)
from core.handlers import (
    add_bot_event_handler, 
    get_bot_event_handlers,
    call_bot_event
)
from core.blacklist import is_blacklisted, get_blacklist_entry
from core.text import esc, safe_error, render_template
from core.proxy import parse_proxy, mask_proxy
from settings import DATA, Settings as sett
from logging import getLogger
from data import Data as data, SYSTEM_DATA
from utils import (
    get_current_bump_interval,
    get_current_bump_position,
    item_matches_binding,
    item_matches_any_binding,
    binding_key,
    rebind_item,
    notify_pl_session_ended,
    remind_api_key,
    get_event_next_time
)
from tgbot.telegrambot import (
    get_telegram_bot, 
    get_telegram_bot_loop
)
from tgbot.templates import (
    log_text, 
    log_new_mess_kb, 
    log_new_deal_kb,
    log_new_problem_kb,
    log_item_kb,
    log_deal_kb,
    log_transaction_kb,
    log_blacklisted_deal_kb,
    destroy_kb
)

from .msg_types import (
    msg_account,
    msg_user_from_chat,
    msg_item,
    msg_deal,
    msg_chat
)
from .legacy import LegacyApi
from .stored import StoredAttr, StoredCopies


logger = getLogger("universal.playerok")
STARTED_AT = time.time()
_profile_lock = Lock()


def get_playerok_bot() -> PlayerokBot | None:
    if hasattr(PlayerokBot, "instance"):
        return getattr(PlayerokBot, "instance")


RESTORE_SKIP_TTL = 6 * 3600 # товар, который восстановить нельзя, перепроверяем не чаще — или сразу при смене настроек
SENT_LOOKBACK = 300 # с запасом на часы ПК, которые расходятся с часами Playerok
ENGINE_WAIT = 90 # столько sync_client ждёт запуска движка 2.0
SEND_TIMEOUT = 300


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _maybe_delivered(e: Exception) -> bool:
    if isinstance(e, GraphQLError): # Playerok ответил ошибкой — сообщение не создано
        return False
    if isinstance(e, HTTPError):
        return e.status_code != 429 # 429 — Playerok отказал, не выполнив
    if isinstance(e, RuntimeError): # до запроса не дошло: нет подключения к Playerok
        return False
    return True


def _maybe_applied(e: Exception | None) -> bool:
    # ответа нет или он не разобрался — изменение товара могло примениться на стороне Playerok
    if isinstance(e, HTTPError):
        return e.status_code != 429
    return isinstance(e, (NetworkError, TimeoutError, ValidationError))


def _norm_text(text: str | None) -> str:
    return "\n".join(line.rstrip() for line in (text or "").replace("\r\n", "\n").strip().split("\n"))


def _iso_timestamp(value) -> float | None:
    if isinstance(value, datetime):
        return value.timestamp()
    try: return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError): return None


def _iso(value) -> str | None:
    # в saved_items даты лежат строкой, как их отдаёт Playerok
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return value


def _name(value) -> str | None:
    return getattr(value, "name", value) if value is not None else None


class PlayerokBot(LegacyApi):
    client = None
    """ Асинхронный клиент PlayerokAPI 2.0 (`playerokapi.Client`), `None`, пока бот не подключился. """
    runtime = None
    """ Движок событий 2.0 (`plbot.runtime.PlayerokRuntime`), `None`, пока бот не подключился. """
    engine_ready = Event()
    """ Выставляется, когда бот подключился к Playerok и начал получать события. """

    # для старых плагинов: копии файлов бота, сам бот читает настройки через sett.get / data.get
    config = StoredAttr()
    messages = StoredAttr()
    custom_commands = StoredAttr()
    auto_deliveries = StoredAttr()
    auto_restore_items = StoredAttr()
    auto_complete_deals = StoredAttr()
    auto_bump_items = StoredAttr()
    data_replacement = StoredAttr()
    initialized_users = StoredAttr()
    saved_items = StoredAttr()
    cached_orders = StoredAttr()
    bumped_items = StoredAttr()

    def __new__(cls, *args, **kwargs) -> PlayerokBot:
        if not hasattr(cls, "instance"):
            cls.instance = super(PlayerokBot, cls).__new__(cls)
        return getattr(cls, "instance")

    def __init__(self):
        if not hasattr(self, "_stored"):
            from core.fulfillment import Fulfillment
            self.fulfillment = Fulfillment(self)
            self._stored = StoredCopies()
            self.stop_event = Event()
            self._loops_started = False
            self.item_positions: dict[str, dict] = {}
            self.recreated_items: set[str] = set()
            self.bump_lock = RLock()
            # ручной запуск из Telegram и фоновый цикл не должны поднимать и выводить одновременно
            self._bump_run_lock = Lock()
            self._withdrawal_run_lock = Lock()
            self._sent_ids: dict[str, deque] = {} # id своих сообщений по чатам — чтобы не принять старое за только что отправленное
            # восстановление после продажи ждёт Playerok секундами — в своей очереди, а не в хендлере, иначе выдача плагинов стоит
            self._after_sale: Queue = Queue()
            Thread(target=self._after_sale_worker, name="after-sale", daemon=True).start()
            self._users: set = set()
            self._users_text = None
            self._restore_skips: dict[str, tuple] = {} # id товара -> (настройки, время) отказа в восстановлении

    @property
    def account_id(self) -> str | None:
        """ ID аккаунта Playerok (`None`, пока бот не подключился). """
        return self.client.id if self.client is not None else None

    @property
    def me(self):
        """ Профиль аккаунта Playerok (`playerokapi.models.AccountProfile`), `None`, пока бот не подключился. """
        return self.client.me if self.client is not None else None

    def _service_chats(self) -> tuple:
        me = self.me
        return (me.system_chat_id, me.support_chat_id) if me else ()

    def _sync(self):
        client = self.sync_client
        if client is None:
            raise RuntimeError("Нет подключения к Playerok")
        return client

    @property
    def sync_client(self):
        """
        Клиент 2.0 для синхронного кода в обычных потоках: те же методы, что у `plbot.client`, но без await.
        Из потока событий Playerok и из async-кода используйте `plbot.client` / `plbot.call(...)`.

        :rtype: `playerokapi.ThreadsafeClient` or `None`
        """
        if self.client is None and not _in_event_loop():
            # циклы плагинов стартуют раньше движка — пусть подождут его, а не примут запуск за отказ
            self.engine_ready.wait(ENGINE_WAIT)
        if self.client is None or self.runtime is None:
            return None
        from playerokapi import ThreadsafeClient
        return ThreadsafeClient(self.client, self.runtime.loop, timeout=120)

    def call(self, coro):
        """
        Выполняет вызов клиента 2.0 из любого event loop (например, ТГ-бота): `await plbot.call(plbot.client.get_deal(deal_id))`.
        """
        if self.runtime is None:
            coro.close()
            raise RuntimeError("Нет подключения к Playerok: бот ещё запускается")
        return self.runtime.call(coro)

    def refresh_account(self):
        try: 
            with _profile_lock:
                self._sync().refresh()
        except UnauthorizedError:
            # Playerok не принял ключ или куки (и продлить сессию не вышло) — без новых бот работать не сможет
            notify_pl_session_ended()
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обновлении аккаунта: {Fore.WHITE}{e}")
        self.refresh_legacy_account()

    def check_banned(self):
        try:
            user = self._sync().get_user(self.account_id)
            if user and user.is_blocked:
                from core.console import log_panel
                log_panel(
                    logger, "■ Аккаунт Playerok заблокирован",
                    body="К сожалению, на заблокированном аккаунте бот работать не может.\n"
                         "Напишите в тех. поддержку Playerok, чтобы узнать причину бана и как можно быстрее решить проблему.",
                    level=logging.CRITICAL, color="red"
                )
                shutdown()
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при проверке на блокировку: {Fore.WHITE}{e}")

    def _format_msg_text(self, text: str, **kwargs):
        return render_template(text, **kwargs)

    def msg(self, message_name: str, messages_config_name: str = "messages", 
            messages_data: dict = DATA, **kwargs) -> str | None:
        try:
            messages = sett.get(messages_config_name, messages_data) or {}
            mess = messages.get(message_name, {})
            if not mess.get("enabled"):
                return None
            lines = mess.get("text")
            if not isinstance(lines, list):
                raise TypeError
            event = kwargs.pop("_deal_event", None)
            if event is not None:
                deal = msg_deal(event.deal)
                chat = msg_chat(event.chat)
                user = deal.user
                if user == "-" or not user or user.username == "-":
                    user = msg_user_from_chat(event.chat) or user
                deal.user = chat.user = user
                kwargs.update(user=user, chat=chat, deal=deal, item=deal.item)
            kwargs["account"] = msg_account(self.me)
            text = self._format_msg_text("\n".join(lines), **kwargs)
            if text.strip():
                return text
            reason = "пустой текст"
        except Exception as e:
            reason = type(e).__name__

        logger.error(f"{Fore.LIGHTRED_EX}Не удалось подготовить сообщение {message_name}: {Fore.WHITE}{reason}")
        try:
            self.log_to_tg(log_text(
                f"⚠️ Сообщение {esc(message_name)} не отправлено ({reason}). Проверьте текст в настройках сообщений."
            ))
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось уведомить в Telegram: {Fore.WHITE}{type(e).__name__}")
        return None

    def _do_call_event(self, last_time, interval):
        last_time = to_timestamp(last_time)
        return last_time is None or time.time() >= last_time + interval


    def send_message(self, chat_id: str, text: str | None = None, images: list[str | bytes] = [],
                     mark_chat_as_read: bool = None, exclude_watermark: bool = False, max_attempts: int = 3,
                     sensitive: bool = False) -> ChatMessage | None:
        """
        Кастомный метод отправки сообщения в чат Playerok.
        Пытается отправить за N попыток, если не удалось - выдаёт ошибку в консоль.
        """
        
        if not any((text, images)):
            return
        runtime = self.runtime if self.sync_client is not None else None
        if runtime is None or not runtime.loop.is_running():
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения в чат {chat_id}: {Fore.WHITE}нет подключения к Playerok")
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is runtime.loop:
            # из хендлера 2.0 синхронно ждать нельзя — встанет весь поток событий
            logger.error(f"{Fore.LIGHTRED_EX}Сообщение в чат {chat_id} не отправлено: из async-кода используйте send_message_async")
            return
        future = asyncio.run_coroutine_threadsafe(self.send_message_async(
            chat_id, text, images or None, mark_chat_as_read, exclude_watermark, sensitive, max_attempts
        ), runtime.loop)
        try:
            return future.result(SEND_TIMEOUT)
        except FutureTimeout:
            # не отменяем: оборванная посреди запроса отправка — это дубль у покупателя, пусть дойдёт и проверит чат сама
            logger.error(f"{Fore.LIGHTRED_EX}Сообщение в чат {chat_id} не отправилось за {SEND_TIMEOUT} сек.: {Fore.WHITE}Playerok отвечает слишком долго")
            return None
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения в чат {chat_id}: {Fore.WHITE}{e.__class__.__name__}")
            return None

    def _remember_sent(self, chat_id: str, message):
        if message is None or not getattr(message, "id", None):
            return
        self._sent_ids.setdefault(chat_id, deque(maxlen=30)).append(message.id)

    async def _find_sent_message(self, chat_id: str, text: str | None, images: list, started: float) -> ChatMessage | None:
        try:
            messages = (await self.call(self.client.get_chat_messages(chat_id, 10))).items
        except Exception as e:
            logger.debug(f"Не удалось проверить, дошло ли сообщение в чат {chat_id}: {safe_error(e)}")
            return None
        known = set(self._sent_ids.get(chat_id, ()))
        want = _norm_text(text)
        for msg in messages or []:
            if not msg.user or msg.user.id != self.account_id or msg.id in known:
                continue
            created = _iso_timestamp(msg.created_at)
            if created is None or created < started - SENT_LOOKBACK: # время не разобрали — не рискуем потерять сообщение
                continue
            if want and _norm_text(msg.text) == want:
                return msg
            if not want and images and msg.images:
                return msg
        return None

    async def send_message_async(self, chat_id: str, text: str | None = None, images: list[str | bytes] | None = None,
                                 mark_chat_as_read: bool = None, exclude_watermark: bool = False, sensitive: bool = False,
                                 max_attempts: int = 3):
        """
        Асинхронная отправка сообщения в чат Playerok с настройками бота (водяной знак, «прочитать чат»).
        Для хендлеров PlayerokAPI 2.0 и async-кода: не блокирует поток событий, сообщение не задваивается повторами.

        :return: Отправленное сообщение (`playerokapi.models.ChatMessage`) или `None`, если отправить не удалось.
        """

        if not any((text, images)):
            return None
        if self.client is None:
            return await asyncio.to_thread(self.send_message, chat_id, text, images or [], mark_chat_as_read, exclude_watermark, max_attempts, sensitive)

        config = sett.get("config")["playerok"]
        watermark = config["watermark"]
        if text and watermark["enabled"] and watermark["value"] and not exclude_watermark:
            text += f"\n{watermark['value']}"
        if mark_chat_as_read is None:
            mark_chat_as_read = bool(config["read_chat"])

        err = "Не удалось отправить сообщение"
        started = time.time()
        for attempt in range(max_attempts):
            if attempt:
                await asyncio.sleep(1)
            try:
                mess = await self.call(self.client.send_message(chat_id, text, images, mark_chat_as_read))
                self._remember_sent(chat_id, mess)
                return mess
            except (UnauthorizedError, BotCheckError) as e:
                err = e # Playerok не пускает — повтор ничего не изменит
                break
            except Exception as e:
                err = e
                if not _maybe_delivered(e):
                    continue
                # ответ не пришёл, но сообщение могло дойти — сначала смотрим чат, чтобы не отправить его дважды
                await asyncio.sleep(2) # Playerok показывает новое сообщение в чате не мгновенно
                sent = await self._find_sent_message(chat_id, text, images, started)
                if sent is not None:
                    logger.debug(f"Сообщение в чат {chat_id} дошло, хотя Playerok не ответил: {safe_error(e)}")
                    self._remember_sent(chat_id, sent)
                    return sent

        if sensitive:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения в чат {chat_id}: {Fore.WHITE}{err if isinstance(err, str) else err.__class__.__name__}") # текст не пишем — в нём данные покупателя
            return None
        preview = (text or "").replace("\n", " ").strip() + (f", Изображения ({len(images)})" if images else "")
        logger.error(
            f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения «{preview}» "
            f"{Fore.LIGHTRED_EX}в чат {chat_id}{Fore.LIGHTRED_EX}: {Fore.WHITE}{err}"
        )
        return None

    def _serealize_item(self, item) -> dict:
        # формат saved_items один для объектов 1.x и 2.0: енумы — именами, даты — строкой
        att, user = item.attachment, item.user
        return {
            "id": item.id,
            "slug": item.slug,
            "priority": _name(item.priority),
            "status": _name(item.status),
            "name": item.name,
            "price": item.price,
            "raw_price": item.raw_price,
            "seller_type": _name(item.seller_type),
            "attachment": {
                "id": att.id if att else None,
                "url": att.url if att else None,
                "filename": att.filename if att else None,
                "mime": att.mime if att else None,
            },
            "user": {
                "id": user.id if user else None,
                "username": user.username if user else None,
                "role": _name(user.role) if user else None,
                "avatar_url": user.avatar_url if user else None,
                "is_online": user.is_online if user else None,
                "is_blocked": user.is_blocked if user else None,
                "rating": user.rating if user else None,
                "reviews_count": user.reviews_count if user else None,
                "support_chat_id": user.support_chat_id if user else None,
                "system_chat_id": user.system_chat_id if user else None,
                "created_at": _iso(user.created_at) if user else None
            },
            "approval_date": _iso(item.approval_date),
            "priority_position": item.priority_position,
            "views_counter": item.views_counter,
            "fee_multiplier": item.fee_multiplier,
            "created_at": _iso(item.created_at)
        }

    def my_items(
        self, 
        statuses: list[ItemStatus] | None = (ItemStatus.APPROVED,),
        game_id: str | None = None, 
        category_id: str | None = None,
        obtaining_type_id: str | None = None,
        count: int = -1
    ) -> list[ItemProfile]:
        """
        Получает все товары аккаунта (модели PlayerokAPI 2.0) и сохраняет их.
        Берёт из сохранённых товары, которые не удалось получить
        """
        
        my_items: list[ItemProfile] = []
        svd_items: list[dict] = []
        next_cursor = None
        client = self._sync()
        
        try:
            while True:
                page = client.get_my_items(
                    game_id=game_id, 
                    category_id=category_id,
                    obtaining_type_id=obtaining_type_id,
                    statuses=statuses,
                    count=count if count != -1 else 24,
                    after_cursor=next_cursor
                )
                
                for itm in page.items:
                    svd_items.append(self._serealize_item(itm))
                    my_items.append(itm)
                    
                    if len(my_items) >= count and count != -1:
                        return my_items
                
                if not page.page_info or not page.page_info.has_next_page:
                    break
                
                next_cursor = page.page_info.end_cursor
                time.sleep(0.5)

            self._save_items(svd_items, statuses)
        except (GraphQLError, HTTPError):
            got = {itm.id for itm in my_items}
            names = {_name(status) for status in statuses} if statuses is not None else None
            for itm_dict in data.get("saved_items") or []:
                try: itm = ItemProfile.model_validate(itm_dict)
                except Exception: continue
                
                if (names is None or _name(itm.status) in names) and itm.id not in got:
                    got.add(itm.id)
                    my_items.append(itm)
                    if len(my_items) >= count and count != -1:
                        return my_items
                    
            if not my_items: 
                raise
            
        return my_items

    def _save_items(self, items: list[dict], statuses: list | None):
        # храним последний ответ по каждому статусу, а не только по последнему запросу
        names = {_name(status) for status in statuses} if statuses else None
        ids = {item["id"] for item in items}
        try:
            with data.edit("saved_items") as saved:
                saved[:] = [
                    item for item in saved
                    if names is not None and item.get("status") not in names and item.get("id") not in ids
                ] + items
        except StorageWriteError:
            pass

    def _notify_enabled(self, event: str) -> bool:
        notifications = sett.get("config")["playerok"]["notifications"]
        return bool(notifications["enabled"] and notifications["events"].get(event))

    def log_to_tg(self, text, kb=None):
        def done(future):
            if not future.cancelled() and future.exception():
                logger.error(f"{Fore.LIGHTRED_EX}Не удалось отправить уведомление в Telegram: {Fore.WHITE}{safe_error(future.exception())}")

        try:
            asyncio.run_coroutine_threadsafe(
                get_telegram_bot().log_event(text=text, kb=kb), 
                get_telegram_bot_loop()
            ).add_done_callback(done)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось отправить уведомление в Telegram: {Fore.WHITE}{safe_error(e)}")


    def _bump_matcher(self):
        bindings = sett.get("auto_bump_items")
        bump_all = sett.get("config")["playerok"]["auto_bump_items"]["all"]

        def matched(item) -> bool:
            included = item_matches_any_binding(item, bindings["included"])
            excluded = item_matches_any_binding(item, bindings["excluded"])
            return (bump_all and not excluded) or (not bump_all and included)
        return matched

    def is_bump_item_matched(self, item) -> bool:
        return self._bump_matcher()(item)

    def bump_item(self, item: ItemProfile | MyItem, reason: str | None = None):
        try:
            name = item.name or "Без названия"
            name_frmtd = name[:32] + ("..." if len(name) > 32 else "")

            if self.is_bump_item_matched(item):
                client = self._sync()
                if not isinstance(item, MyItem):
                    try: item = client.get_item(item.id)
                    except Exception: return
                    if item is None:
                        return
                    
                time.sleep(1)
                statuses = client.get_item_priority_statuses(item.id, item.raw_price)
                
                prem_status = next((st for st in statuses if st.type == PriorityType.PREMIUM or (st.price or 0) > 0), None)
                if not prem_status:
                    raise Exception("PREMIUM статус не найден")
                
                time.sleep(1)
                client.increase_item_priority_status(item.id, prem_status.id)

                try:
                    with data.edit("bumped_items") as bumped:
                        bumped[item.id] = time.time()
                except StorageWriteError:
                    pass

                # статус уже оплачен — ошибка логирования не должна выглядеть как неудачное поднятие
                try:
                    logger.info(
                        f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» {Fore.WHITE}— {Fore.YELLOW}поднят"
                        f"{f' ({reason})' if reason else ''}. "
                        f"{Fore.WHITE}Позиция: {Fore.LIGHTWHITE_EX}{item.sequence} {Fore.WHITE}→ {Fore.YELLOW}1"
                    )

                    if self._notify_enabled("item_bumped"):
                        self.log_to_tg(
                            log_text(
                                f'⬆️ Товар <a href="https://playerok.com/products/{item.slug}">«{esc(item.name)}»</a> поднят'
                                f'{f" ({esc(reason)})" if reason else ""}. Позиция: {item.sequence} → 1'
                            ),
                            log_item_kb(item.id)
                        )
                except:
                    pass

                return True
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при поднятии товара «{name_frmtd}»: {Fore.WHITE}{e}")
            if self._notify_enabled("item_bumped"):
                self.log_to_tg(
                    log_text(
                        f'❌ Ошибка при поднятии товара <a href="https://playerok.com/products/{item.slug}">«{esc(item.name)}»</a>',
                        f"<blockquote>{esc(safe_error(e))}</blockquote>"
                    ),
                    log_item_kb(item.id)
                )
            return False

    def bump_items(self): 
        if not self._bump_run_lock.acquire(blocking=False):
            return False, 0, 0, Exception("Поднятие товаров уже идёт, дождитесь окончания")
        try:
            schedule.mark_run(BUMP)

            items = self.my_items(statuses=[ItemStatus.APPROVED])
            up_items = list({it.id: it for it in items if it.priority != PriorityType.DEFAULT}.values())
            
            total = len(up_items)
            cnt = 0
            
            for item in up_items:
                if self.bump_item(item):
                    cnt += 1

            self._clean_bumped_items()
            return True, total, cnt, None
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при поднятии товаров: {Fore.WHITE}{e}")
            return False, 0, 0, e
        finally:
            self._bump_run_lock.release()

    def _clean_bumped_items(self):
        border = time.time() - 7 * 86400
        try:
            with data.edit("bumped_items") as bumped:
                for item_id, bumped_at in list(bumped.items()):
                    bumped_at = to_timestamp(bumped_at)
                    if bumped_at is None or bumped_at < border:
                        del bumped[item_id]
        except StorageWriteError:
            pass

    def _set_last_check_time(self):
        schedule.mark_run(BUMP_CHECK)

    def check_items_positions(self):
        if not self._bump_run_lock.acquire(blocking=False):
            return False, 0, 0, Exception("Поднятие товаров уже идёт, дождитесь окончания")
        try:
            self._set_last_check_time()

            config = sett.get("config")
            position = get_current_bump_position(config)
            cooldown = config["playerok"]["auto_bump_items"]["cooldown"] or 0

            items = self.my_items(statuses=[ItemStatus.APPROVED])
            matched = self._bump_matcher()
            up_items = [
                it for it in items
                if it.priority != PriorityType.DEFAULT and matched(it)
            ]
            bumped = data.get("bumped_items") or {}

            total = len(up_items)
            cnt = 0
            checked_ids = []

            for item in up_items:
                checked_ids.append(item.id)

                try:
                    time.sleep(1)
                    my_item = self._sync().get_item(item.id)
                    if not isinstance(my_item, MyItem):
                        raise ValueError("Playerok не вернул товар")
                except Exception as e:
                    logger.error(f"{Fore.LIGHTRED_EX}Ошибка при получении позиции товара «{item.name[:32]}»: {Fore.WHITE}{e}")
                    continue

                if my_item.sequence is None:
                    with self.bump_lock:
                        self.item_positions.pop(my_item.id, None)
                    continue

                out_of_range = my_item.sequence > position

                with self.bump_lock:
                    cached = self.item_positions.get(my_item.id) or {}
                    streak = (cached.get("streak", 0) + 1) if out_of_range else 0
                    self.item_positions[my_item.id] = {
                        "name": my_item.name,
                        "slug": my_item.slug,
                        "position": my_item.sequence,
                        "streak": streak,
                        "checked_at": datetime.now().isoformat()
                    }
                last_bumped = bumped.get(my_item.id)

                if streak < 2:
                    continue
                if not self._do_call_event(last_bumped, cooldown):
                    continue

                if self.bump_item(my_item, reason=f"выпал на {my_item.sequence} место"):
                    cnt += 1
                    with self.bump_lock:
                        pos = self.item_positions.get(my_item.id)
                        if pos:
                            pos["streak"] = 0
                            pos["position"] = 1

            with self.bump_lock:
                for item_id in list(self.item_positions):
                    if item_id not in checked_ids:
                        del self.item_positions[item_id]

            self._clean_bumped_items()
            return True, total, cnt, None
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при проверке позиций товаров: {Fore.WHITE}{e}")
            return False, 0, 0, e
        finally:
            self._bump_run_lock.release()

    def reserve_item_data(self, item: Item | MyItem):
        # строку снимаем до запроса к Playerok: иначе два товара сразу получат одни и те же данные
        fields = [
            f for f in (getattr(item, "data_fields", None) or [])
            if _name(f.type) == "ITEM_DATA"
        ]
        value = None
        try:
            with sett.edit("data_replacement") as data_replacement:
                repl = next((
                    r for r in data_replacement
                    if r.get("enabled") and item_matches_binding(item, r)
                ), None)
                if not repl:
                    return None

                values = repl.get("data") or []
                if not values:
                    raise Exception("данные для замены закончились")
                if not fields:
                    raise Exception("у товара нет полей с данными для замены")

                new_values = values[0].split(repl.get("separator") or ":")
                if len(new_values) < len(fields):
                    raise Exception(
                        f"в строке данных «{values[0]}» {len(new_values)} значений, "
                        f"а у товара {len(fields)} полей с данными"
                    )
                value = values.pop(0)
                left = len(values)
        except StorageWriteError as e:
            # в памяти строка уже снята и запишется позже — к товару её не применяем, чтобы не продать дважды
            if value is not None:
                self._report_item_data_problem(
                    item, value,
                    "Строка снята из замены данных, но файл не записался на диск, поэтому к товару она не применена. "
                    "Если после перезапуска бота её нет в списке, верните её вручную"
                )
            raise Exception(f"не удалось сохранить замену данных: {e}")

        if len(new_values) > len(fields):
            logger.info(
                f"{Fore.YELLOW}Замена данных товара «{item.name}»: в строке {len(new_values)} значений, "
                f"а полей {len(fields)} — лишние отброшены"
            )
        for field, new_value in zip(fields, new_values):
            field.value = new_value.strip()
        return repl, value, fields, left

    def _report_item_data_problem(self, item: Item | MyItem, value: str, text: str):
        logger.warning(f"{Fore.LIGHTYELLOW_EX}Замена данных товара «{item.name}», строка «{value}»: {text}")
        self.log_to_tg(
            log_text(
                f'⚠️ Проблема с заменой данных товара <a href="https://playerok.com/products/{item.slug}">«{escape(item.name or "")}»</a>',
                f"<b>Строка:</b> <code>{escape(value)}</code>\n\n{escape(text)}"
            ),
            log_item_kb(item.id)
        )

    def release_item_data(self, reserved: tuple, item: Item | MyItem, error: Exception | None = None):
        binding, value = reserved[0], reserved[1]
        unclear = _maybe_applied(error)
        if not unclear:
            key = binding_key(binding)
            try:
                with sett.edit("data_replacement") as data_replacement:
                    same = [r for r in data_replacement if binding_key(r) == key]
                    repl = next((r for r in same if r.get("enabled")), same[0] if same else None)
                    if repl is not None:
                        repl.setdefault("data", []).insert(0, value)
                        return
            except StorageWriteError:
                return # в памяти строка уже вернулась, на диск её допишет хранилище

        self._report_item_data_problem(
            item, value,
            "Playerok не ответил или ответил ошибкой сервера, и неизвестно, применились ли данные к товару. Проверьте товар: если данные "
            "в нём старые, верните строку в замену данных. Сама она не вернулась, чтобы не попасть второму покупателю"
            if unclear else
            "Данные к товару не применились, но записи замены данных для этого товара больше нет, строку вернуть "
            "некуда. Добавьте её вручную, если она ещё нужна"
        )

    def replace_item_data(self, item: Item | MyItem):
        reserved = self.reserve_item_data(item)
        if not reserved:
            return None

        try:
            self._sync().update_item(item.id, data_fields=reserved[2])
        except Exception as e:
            self.release_item_data(reserved, item, e)
            raise
        return True, reserved[3]

    def publish_restored_item(self, item_id: str, raw_price: int, is_premium: bool, name_frmtd: str):
        client = self._sync()
        time.sleep(1)
        statuses = client.get_item_priority_statuses(item_id, raw_price)
        if not statuses:
            raise Exception("Статусы приоритета не найдены")

        prem_status = next(
            (st for st in statuses if st.type == PriorityType.PREMIUM or (st.price or 0) > 0),
            None
        )
        free_status = next(
            (st for st in statuses if st.type == PriorityType.DEFAULT or st.price == 0),
            None
        )

        # премиум товары playerok не даёт восстановить с бесплатным статусом
        restore_config = sett.get("config")["playerok"]["auto_restore_items"]
        publish_status = restore_config["publish_status"]
        if is_premium or publish_status == "premium":
            pr_status = prem_status
            if not pr_status:
                raise Exception("PREMIUM статус приоритета не найден")
        else:
            pr_status = free_status or statuses[0]

        time.sleep(1)
        try:
            new_item = client.publish_item(item_id, pr_status.id)
        except GraphQLError as e:
            # если приоритет товара определился неверно, playerok не даст выставить его бесплатно
            if (
                pr_status.type == PriorityType.PREMIUM
                or not prem_status
                or not restore_config["premium"]
            ):
                raise e

            logger.warning(
                f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» {Fore.WHITE}— "
                f"{Fore.LIGHTYELLOW_EX}не удалось восстановить с бесплатным статусом, "
                f"пробую премиум: {Fore.WHITE}{e}"
            )
            time.sleep(1)
            pr_status = prem_status
            new_item = client.publish_item(item_id, pr_status.id)

        return new_item, pr_status

    def create_item_copy(self, item: MyItem) -> Item:
        if not item.category or not item.obtaining_type:
            raise Exception("у товара нет категории или способа получения")

        client = self._sync()
        attachments = []
        for att in (item.attachments or []):
            if not att.url:
                continue
            attachments.append(client.download_file(att.url))
            time.sleep(0.5)

        data_fields = [
            f for f in (item.data_fields or [])
            if _name(f.type) == "ITEM_DATA"
        ]

        time.sleep(1)
        return client.create_item(
            game_category_id=item.category.id,
            obtaining_type_id=item.obtaining_type.id,
            name=item.name,
            price=item.raw_price,
            description=item.description or "",
            options=item.attributes or {},
            data_fields=data_fields,
            attachments=attachments
        )

    def remove_item_quietly(self, item_id: str, name_frmtd: str, what: str) -> bool:
        err = None
        for _ in range(3):
            try:
                time.sleep(1)
                self._sync().remove_item(item_id)
                return True
            except Exception as e:
                err = e

        logger.warning(
            f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» {Fore.WHITE}— "
            f"{Fore.LIGHTYELLOW_EX}не удалось удалить {what}: {Fore.WHITE}{err}"
        )
        return False

    def _skip_restore(self, item_id: str, sig: str) -> bool:
        skipped = self._restore_skips.get(item_id)
        return bool(skipped) and skipped[0] == sig and time.time() - skipped[1] < RESTORE_SKIP_TTL

    def restore_item(self, item: Item | MyItem | ItemProfile):
        try:
            name = item.name or "Без названия"
            name_frmtd = name[:32] + ("..." if len(name) > 32 else "")
            
            restore_config = sett.get("config")["playerok"]["auto_restore_items"]
            bindings = sett.get("auto_restore_items")
            # отказ запоминаем до смены настроек: иначе каждые 45 сек лишний запрос и то же предупреждение по каждому товару
            sig = json.dumps([restore_config, bindings], sort_keys=True, ensure_ascii=False)
            if self._skip_restore(item.id, sig):
                return
            included = item_matches_any_binding(item, bindings["included"])
            excluded = item_matches_any_binding(item, bindings["excluded"])

            if (
                restore_config["all"]
                and not excluded
            ) or (
                not restore_config["all"]
                and included
            ):
                is_premium = item.priority == PriorityType.PREMIUM
                if is_premium and not restore_config["premium"]:
                    return
                if not is_premium and not restore_config["free"]:
                    return

                if not isinstance(item, MyItem):
                    try: item = self._sync().get_item(item.id)
                    except Exception: return
                    if item is None:
                        return
                    # приоритет мог обновиться, перепроверяем — иначе премиум спишется вопреки настройке
                    is_premium = item.priority == PriorityType.PREMIUM
                    if (is_premium and not restore_config["premium"]) or (not is_premium and not restore_config["free"]):
                        self._restore_skips[item.id] = (sig, time.time())
                        return

                # playerok больше не даёт выставить повторно товары некоторых категорий (аккаунты)
                recreate = item.may_be_published is False
                if recreate:
                    if not restore_config["recreate"]:
                        logger.warning(
                            f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» {Fore.WHITE}— "
                            f"{Fore.LIGHTYELLOW_EX}Playerok не даёт выставить этот товар повторно. "
                            f"{Fore.WHITE}Включите «Пересоздание» в меню авто-восстановления, "
                            f"чтобы бот пересоздавал такие товары"
                        )
                        self._restore_skips[item.id] = (sig, time.time())
                        return
                    # товар уже пересоздавали — иначе наплодим дублей
                    if item.id in self.recreated_items:
                        return
                    # копия вышла бы без описания, картинок или данных, а оригинал бот потом удаляет
                    lost = getattr(item, "unparsed_fields", ())
                    if lost:
                        logger.warning(
                            f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» {Fore.WHITE}— "
                            f"{Fore.LIGHTYELLOW_EX}не пересоздаю: Playerok прислал товар в неожиданном виде "
                            f"{Fore.WHITE}(поля: {', '.join(lost)}). Выставьте его вручную"
                        )
                        self._restore_skips[item.id] = (sig, time.time())
                        return

                    reserved = self.reserve_item_data(item)
                    try:
                        draft = self.create_item_copy(item)
                    except Exception as e:
                        if reserved:
                            self.release_item_data(reserved, item, e)
                        raise
                    try:
                        new_item, pr_status = self.publish_restored_item(
                            draft.id, item.raw_price, is_premium, name_frmtd
                        )
                    except Exception as e:
                        # иначе на каждой неудачной попытке будет копиться новый черновик
                        removed = self.remove_item_quietly(draft.id, name_frmtd, "черновик после неудачной публикации")
                        if reserved:
                            self.release_item_data(reserved, item, None if removed else e)
                        raise

                    self.recreated_items.add(item.id)
                    replaced = (True, reserved[3]) if reserved else None

                    rebound = rebind_item(item.id, {
                        "id": new_item.id,
                        "slug": new_item.slug or item.slug,
                        "name": new_item.name or item.name
                    })
                    if rebound:
                        logger.info(
                            f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» {Fore.WHITE}— "
                            f"{Fore.YELLOW}привязки перенесены на пересозданный товар "
                            f"{Fore.WHITE}(записей: {Fore.LIGHTWHITE_EX}{rebound}{Fore.WHITE})"
                        )

                    old_removed = self.remove_item_quietly(item.id, name_frmtd, "старый товар после пересоздания")
                    if old_removed:
                        with self.bump_lock:
                            self.item_positions.pop(item.id, None)
                        try:
                            with data.edit("bumped_items") as bumped:
                                bumped.pop(item.id, None)
                        except StorageWriteError:
                            pass
                else:
                    old_removed = True
                    reserved = self.reserve_item_data(item)
                    if reserved:
                        try:
                            self._sync().update_item(item.id, data_fields=reserved[2])
                        except Exception as e:
                            self.release_item_data(reserved, item, e)
                            raise
                    try:
                        new_item, pr_status = self.publish_restored_item(
                            item.id, item.raw_price, is_premium, name_frmtd
                        )
                    except Exception as e:
                        # товар не выставлен — строку возвращаем, иначе каждая неудачная попытка съест по строке
                        if reserved:
                            self.release_item_data(reserved, item, e)
                        raise
                    replaced = (True, reserved[3]) if reserved else None

                status_frmtd = "премиум" if pr_status.type == PriorityType.PREMIUM else "бесплатный"
                action_frmtd = "пересоздан" if recreate else "восстановлен"

                logger.info(
                    f"{Fore.LIGHTWHITE_EX}«{name_frmtd}» "
                    f"{Fore.WHITE}— {Fore.YELLOW}товар {action_frmtd} "
                    f"{Fore.WHITE}(статус: {Fore.LIGHTWHITE_EX}{status_frmtd}{Fore.WHITE})"
                    + (
                        f"{Fore.WHITE}, данные заменены "
                        f"{Fore.WHITE}(осталось: {Fore.LIGHTWHITE_EX}{replaced[1]}{Fore.WHITE})"
                        if replaced else ""
                    )
                    + (
                        f"{Fore.WHITE}, но {Fore.LIGHTYELLOW_EX}старый товар остался — удалите его вручную"
                        if not old_removed else ""
                    )
                )
                if self._notify_enabled("item_restored"):
                    self.log_to_tg(
                        log_text(
                            f'{"🆕" if recreate else "♻️"} Товар <a href="https://playerok.com/products/{new_item.slug}">«{esc(item.name)}»</a> {action_frmtd} (статус: {status_frmtd})',
                            "\n".join(filter(None, [
                                f"🔄 Данные товара заменены\n💽 Осталось данных: {replaced[1]}" if replaced else "",
                                "⚠️ Старый товар не удалился — удалите его вручную" if not old_removed else ""
                            ]))
                        ),
                        log_item_kb(new_item.id)
                    )
                return True
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при восстановлении товара «{name_frmtd}»: {Fore.WHITE}{e}")
            if self._notify_enabled("item_restored"):
                self.log_to_tg(
                    log_text(
                        f'❌ Ошибка при восстановлении товара <a href="https://playerok.com/products/{item.slug}">«{esc(item.name)}»</a>',
                        f"<blockquote>{esc(safe_error(e))}</blockquote>"
                    ),
                    log_item_kb(item.id)
                )
            return False
            
    def restore_expired_items(self):
        try:
            restored_items = []
            items = self.my_items(statuses=[ItemStatus.EXPIRED])
            
            for item in items:
                if item.id in restored_items:
                    continue
                restored_items.append(item.id)
                
                time.sleep(0.5)
                self.restore_item(item)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при восстановлении истёкших товаров: {Fore.WHITE}{e}")

    def request_withdrawal(self) -> bool:
        if not self._withdrawal_run_lock.acquire(blocking=False):
            return False, 0, Exception("Вывод уже создаётся, дождитесь окончания")
        failure = "Не удалось подготовить вывод средств"
        try:
            schedule.mark_run(WITHDRAWAL)
            withdrawal = sett.get("config")["playerok"]["auto_withdrawal"]
            
            with _profile_lock:
                account_id = self.account_id
                profile = self._sync().refresh()
                if not profile or not profile.id or profile.id != account_id:
                    raise ValueError("Не удалось обновить баланс аккаунта")
            balance = profile.balance.withdrawable if profile.balance else None
            if type(balance) not in (int, float) or not math.isfinite(balance):
                raise ValueError("Не удалось узнать доступный баланс")
            if balance <= 500:
                return False, 0, Exception("Для вывода нужно больше 500 ₽")
            
            if withdrawal["credentials_type"] == "card":
                provider = TransactionProviderId.BANK_CARD_RU
                account = withdrawal["card_id"]
                sbp_bank_member_id = None
            elif withdrawal["credentials_type"] == "sbp":
                provider = TransactionProviderId.SBP
                account = withdrawal["sbp_phone_number"]
                sbp_bank_member_id = withdrawal["sbp_bank_id"]
            elif withdrawal["credentials_type"] == "usdt":
                provider = TransactionProviderId.USDT
                account = withdrawal["usdt_address"]
                sbp_bank_member_id = None
            else:
                raise Exception("Не указаны реквизиты для вывода")
            
            providers = self._sync().get_transaction_providers(TransactionProviderDirection.OUT)
            method = next((p for p in providers if p and p.id == provider), None)
            limits = method.limits.outgoing if method and method.limits else None
            minimum = limits.min if limits else None
            if type(minimum) not in (int, float) or not math.isfinite(minimum) or minimum < 0:
                raise ValueError("Не удалось узнать минимальную сумму вывода")
            if balance < minimum:
                return False, 0, Exception(f"Минимальная сумма вывода этим способом — {minimum} ₽")

            failure = f"Ошибка при создании транзакции на вывод {balance}₽"
            trans = self._sync().request_withdrawal(
                provider=provider,
                account=account,
                value=balance,
                sbp_bank_member_id=sbp_bank_member_id
            )
            
            logger.info(
                f"{Fore.LIGHTWHITE_EX}{balance or '?'}₽ {Fore.WHITE}"
                f"— {Fore.YELLOW}транзакция на вывод создана"
            )

            if self._notify_enabled("withdrawal_requested"):
                self.log_to_tg(
                    log_text(f'💳 Транзакция на вывод {balance}₽ успешно создана'),
                    log_transaction_kb(trans.id)
                )

            return True, balance, None
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}{failure}: {Fore.WHITE}{e}")
            if self._notify_enabled("withdrawal_requested"):
                self.log_to_tg(
                    log_text(
                        f'❌ {failure}',
                        f"<blockquote>{esc(safe_error(e))}</blockquote>"
                    ),
                    destroy_kb()
                )
            return False, 0, e
        finally:
            self._withdrawal_run_lock.release()


    def log_new_message(self, message: ChatMessage, chat: Chat):
        from core.console import log_panel

        chat_user = next((u.username for u in chat.users if u.id != self.account_id), None)
        if not chat_user:
            chat_user = message.user.username

        text = message.text or ""
        if message.images:
            text = f"{Fore.LIGHTMAGENTA_EX}*Изображения ({len(message.images)})*{Fore.RESET}" + ((" " + text) if text else "")

        log_panel(
            logger, f"💬 Чат с {Fore.LIGHTCYAN_EX}{chat_user}",
            body=f"{Fore.LIGHTWHITE_EX}{message.user.username}:{Fore.RESET} {text}",
            color="bright_blue"
        )

    def _item_rows(self, deal: Deal) -> list[tuple]:
        item = deal.item
        return [("Товар", item.name if item else "-"), ("Сумма", f"{item.price if item else '?'} ₽")]

    def log_new_deal(self, deal: Deal):
        from core.console import log_panel
        log_panel(logger, f"🛒 Новая сделка {deal.id}", [
            ("Покупатель", deal.user.username),
            *self._item_rows(deal)
        ])

    def log_new_review(self, deal: Deal):
        from core.console import log_panel
        rating = deal.review.rating or 5
        created = deal.review.created_at
        log_panel(logger, f"⭐ Новый отзыв по сделке {deal.id}", [
            ("Оценка", f"{'⭐' * rating} ({rating})"),
            ("Текст", deal.review.text or "-"),
            ("Оставил", deal.review.creator.username if deal.review.creator else "-"),
            ("Дата", created.astimezone(pytz.timezone("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S") if created else "-")
        ])

    def log_deal_status_changed(self, deal: Deal, status_frmtd: str = "Неизвестный"):
        from core.console import log_panel
        log_panel(logger, f"🔄 Статус сделки {deal.id} изменился", [
            ("Статус", status_frmtd),
            ("Покупатель", deal.user.username),
            *self._item_rows(deal)
        ], color="grey62")

    def log_new_problem(self, deal: Deal):
        from core.console import log_panel
        log_panel(logger, f"⚠️ Новая жалоба в сделке {deal.id}", [
            ("Оставил", deal.user.username),
            *self._item_rows(deal)
        ], level=logging.WARNING, color="red")


    def _event_datetime(self, latest_event_time, event_interval):
        return get_event_next_time(latest_event_time, event_interval) # зовут старые плагины

    def _update_title(self):
        me = self.me
        if me is None:
            return
        balance = me.balance.value if me.balance is not None else "?"
        set_title(f"Playerok Universal v{VERSION} | {me.username}: {balance}₽")

    def _bump_tick(self):
        config = sett.get("config")
        bump_config = config["playerok"]["auto_bump_items"]
        if not bump_config["enabled"]:
            return
        if bump_config["mode"] == "position":
            if get_current_bump_position(config) > 0 and schedule.is_due(BUMP_CHECK, bump_config["check_interval"] or 120):
                self.check_items_positions()
        else:
            interval = get_current_bump_interval(config)
            if interval > 0 and schedule.is_due(BUMP, interval):
                self.bump_items()

    def _withdrawal_tick(self):
        withdrawal = sett.get("config")["playerok"]["auto_withdrawal"]
        if withdrawal["enabled"] and withdrawal["interval"] > 0 and schedule.is_due(WITHDRAWAL, withdrawal["interval"]):
            self.request_withdrawal()

    def _restore_expired_tick(self):
        if sett.get("config")["playerok"]["auto_restore_items"]["expired"]:
            self.restore_expired_items()

    async def _on_playerok_bot_init(self):
        if self._loops_started:
            return
        self._loops_started = True

        # время переносим до старта циклов, иначе поднятие и вывод сработают как в первый раз
        try:
            migrate_config_times(sett.get("config"))
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось перенести время поднятия и вывода: {Fore.WHITE}{e}")

        stop = self.stop_event
        run_loop("playerok-deals", lambda: asyncio.run(self.fulfillment.scan()), 30, stop, first_delay=5)
        run_loop("playerok-title", self._update_title, 3, stop)
        run_loop("playerok-copies", self._stored.tick, 3, stop)
        run_loop("playerok-refresh", self.refresh_account, 1800, stop, first_delay=1800)
        run_loop("playerok-legacy-account", self.ensure_legacy_account, 30, stop, first_delay=15)
        run_loop("playerok-banned", self.check_banned, 900, stop)
        run_loop("playerok-restore-expired", self._restore_expired_tick, 45, stop)
        run_loop("playerok-bump", self._bump_tick, 3, stop)
        run_loop("playerok-withdrawal", self._withdrawal_tick, 3, stop)
        run_loop("playerok-key-reminder", remind_api_key, 3600, stop, first_delay=60)
        self._report_pending_deliveries()

    def chat_username(self, chat) -> str | None:
        try:
            user = next((u for u in chat.users if u.id != self.account_id), None)
            return user.username if user else None
        except Exception:
            return None

    def deal_username(self, event) -> str | None:
        try: username = event.deal.user.username
        except Exception: username = None
        return username or self.chat_username(getattr(event, "chat", None))

    def is_blacklisted_event(self, event) -> bool:
        # события и 2.0, и 1.x: тип сверяем по имени
        try:
            kind = _name(event.type)
            if kind in ("NEW_DEAL", "ITEM_PAID", "NEW_REVIEW"):
                return is_blacklisted(self.deal_username(event))
            if kind == "NEW_MESSAGE":
                if event.chat.id in self._service_chats():
                    return False
                return is_blacklisted(self.chat_username(event.chat))
        except Exception as e:
            logger.debug(f"Не удалось проверить событие {getattr(event, 'type', '?')} по чёрному списку: {e}")
        return False

    def is_blacklisted_deal(self, deal, chat=None) -> bool:
        try:
            username = deal.user.username if deal.user else None
            return is_blacklisted(username or self.chat_username(chat or deal.chat))
        except Exception as e:
            logger.debug(f"Не удалось проверить сделку по чёрному списку: {e}")
            return False

    async def _handle_blacklisted_deal(self, event: NewDealEvent, entry: dict):
        refunded = False
        config = sett.get("config")["playerok"]
        if config["blacklist"]["auto_refund"]:
            try:
                await self.call(self.client.update_deal(event.deal.id, DealStatus.ROLLED_BACK))
                refunded = True
            except Exception as e:
                logger.error(f"{Fore.LIGHTRED_EX}Не удалось вернуть сделку {event.deal.id} покупателя из чёрного списка: {Fore.WHITE}{e}")
            if refunded:
                await self.send_message_async(event.chat.id, self.msg("blacklist_deal_refunded", _deal_event=event))

        logger.warning(
            f"{Fore.LIGHTRED_EX}Сделка {event.deal.id} от покупателя {Fore.LIGHTWHITE_EX}{event.deal.user.username} "
            f"{Fore.LIGHTRED_EX}из чёрного списка {Fore.WHITE}— {'возвращена' if refunded else 'модули её не обрабатывают'}"
        )
        if config["notifications"]["enabled"]:
            reason = escape(entry.get("reason") or "") or "не указана"
            self.log_to_tg(
                log_text(
                    f'🚫 <a href="https://playerok.com/deal/{event.deal.id}">Сделка</a> от покупателя из ЧС', 
                    (f"<b>👤 Покупатель:</b> {escape(event.deal.user.username or '')}"
                    f"\n<b>📝 Причина ЧС:</b> {reason}"
                    f"\n<b>🛍️ Товар:</b> {escape(event.deal.item.name or '-')}"
                    f"\n<b>💰 Сумма:</b> {event.deal.item.price or '?'}₽"
                    f"\n\n{'📦 Сделка автоматически возвращена' if refunded else '⚠️ Модули эту сделку не обрабатывают, решите вручную'}")
                ),
                log_blacklisted_deal_kb(event.chat.id, event.deal.id, refunded)
            )

    def _known_users(self) -> set:
        # множество пересобираем, только когда файл поменялся, — не разбираем весь список на каждое сообщение
        text = data.text("initialized_users")
        if text is not self._users_text:
            try: users = json.loads(text)
            except (TypeError, ValueError): users = []
            self._users = set(u for u in users if isinstance(u, (str, int))) if isinstance(users, list) else set()
            self._users_text = text
        return self._users

    def _initialize_user(self, user_id) -> bool:
        if user_id in self._known_users():
            return False
        try:
            with data.edit("initialized_users") as users:
                if user_id in users:
                    return False
                users.append(user_id)
        except StorageWriteError:
            pass
        self._users.add(user_id) # и при сбое записи: иначе приветствие уходило бы на каждое сообщение
        return True

    async def _on_new_message(self, event: NewMessageEvent):
        if not event.message.user:
            return
        
        self.log_new_message(event.message, event.chat)
        
        if event.message.user.id == self.account_id:
            return

        is_support_chat = event.chat.id in self._service_chats()
        blacklisted = not is_support_chat and is_blacklisted(self.chat_username(event.chat))
        notifications = sett.get("config")["playerok"]["notifications"]
        if (
            notifications["enabled"]
            and (notifications["events"]["new_user_message"] 
            or notifications["events"]["new_system_message"])
        ):
            if (
                notifications["events"]["new_user_message"] 
                and not is_support_chat
            ) or (
                notifications["events"]["new_system_message"] 
                and is_support_chat
            ): 
                text = esc(event.message.text or "")
                
                if event.message.images:
                    imgs = []
                    for i, file in enumerate(event.message.images, start=1):
                        imgs.append(f'<a href="{esc(file.url)}">*Изображение {i}*</a>')
                    text = ", ".join(imgs) + ((" " + text) if text else "")

                text = text or f"<i>Без сообщения</i>"
                
                self.log_to_tg(
                    log_text(
                        f'{"🚫 " if blacklisted else ""}💬 Новое сообщение в <a href="https://playerok.com/chats/{event.chat.id}">чате</a>{" (покупатель в ЧС)" if blacklisted else ""}', 
                        f"<b>{esc(event.message.user.username)}:</b> <blockquote>{text.strip()}</blockquote>"
                    ),
                    log_new_mess_kb(event.chat.id)
                )

        if (
            not is_support_chat
            and not blacklisted
            and event.message.text is not None
        ):
            self._initialize_user(event.message.user.id) # приветствие — только после покупки, а команды работают с первого сообщения
            command = event.message.text.strip().lower()
            custom_commands = {str(key).strip().lower(): value for key, value in (sett.get("custom_commands") or {}).items()}
            if command in ("!продавец", "!seller"):
                asyncio.run_coroutine_threadsafe(
                    get_telegram_bot().call_seller(event.message.user.username, event.chat.id), 
                    get_telegram_bot_loop()
                )
                await self.send_message_async(event.chat.id, self.msg(
                    "cmd_seller", 
                    user=msg_user_from_chat(event.chat),
                    chat=msg_chat(event.chat)
                ))
            
            elif command in custom_commands:
                msg = self._format_msg_text(
                    "\n".join(custom_commands[command]),
                    account=msg_account(self.me),
                    user=msg_user_from_chat(event.chat),
                    chat=msg_chat(event.chat)
                )
                await self.send_message_async(event.chat.id, msg)

    async def _on_new_review(self, event: NewReviewEvent):
        if not event.deal.user or event.deal.user.id == self.account_id or not event.deal.review:
            return
        
        self.log_new_review(event.deal)
        
        if self._notify_enabled("new_review"):
            text_frmtd = f"<blockquote>{esc(event.deal.review.text)}</blockquote>" if event.deal.review.text else "<i>Без текста</i>"
            self.log_to_tg(
                log_text(
                    f'🌟 Новый отзыв в <a href="https://playerok.com/deal/{event.deal.id}">сделке</a>', 
                    (f"<b>👤 Оставил:</b> {esc(event.deal.review.creator.username if event.deal.review.creator else '-')}"
                    f"\n<b>✨ Оценка:</b> {'⭐' * (event.deal.review.rating or 0)}"
                    f"\n<b>🏷️ Текст:</b> {text_frmtd}")
                ),
                log_new_mess_kb(event.chat.id)
            )

        if is_blacklisted(self.deal_username(event)):
            return
        await self.send_message_async(event.chat.id, self.msg("new_review", _deal_event=event, review_rating=event.deal.review.rating))

    async def _on_new_problem(self, event: DealHasProblemEvent):
        if not event.deal.user or event.deal.user.id == self.account_id:
            return

        self.log_new_problem(event.deal)
        if not is_blacklisted(self.deal_username(event)):
            await self.send_message_async(event.chat.id, self.msg("deal_has_problem", _deal_event=event))

        if self._notify_enabled("new_problem"):
            self.log_to_tg(
                log_text(
                    f'🤬 Новая проблема в <a href="https://playerok.com/deal/{event.deal.id}">сделке</a>', 
                    (f"<b>👤 Покупатель:</b> {esc(event.deal.user.username)}"
                    f"\n<b>🛍️ Товар:</b> {esc(event.deal.item.name if event.deal.item else '-')}")
                ),
                log_new_problem_kb(event.chat.id, event.deal.id)
            )

    async def _on_deal_confirmed(self, event: DealConfirmedEvent):
        if not event.deal.user or event.deal.user.id == self.account_id or is_blacklisted(self.deal_username(event)):
            return
        
        await self.send_message_async(event.chat.id, self.msg("deal_confirmed", _deal_event=event))

    async def _on_deal_rolled_back(self, event: DealRolledBackEvent):
        if not event.deal.user or event.deal.user.id == self.account_id or is_blacklisted(self.deal_username(event)):
            return
        
        await self.send_message_async(event.chat.id, self.msg("deal_refunded", _deal_event=event))

    async def _deliver_piece(self, event: NewDealEvent, auto_delivery: dict) -> bool:
        username = event.deal.user.username or "?"
        key = binding_key(auto_delivery)
        pending_id = f"{event.deal.id}:{time.time_ns()}"
        good = None
        # товар снимаем с остатка и записываем до отправки: две сделки подряд не получат один и тот же товар
        try:
            with sett.edit("auto_deliveries") as deliveries:
                same = [d for d in deliveries if isinstance(d, dict) and d.get("piece") and binding_key(d) == key]
                entry = next((d for d in same if any(str(g).strip() for g in d.get("goods") or [])), same[0] if same else None)
                goods = (entry or {}).get("goods") or []
                while goods and not str(goods[0]).strip(): # пустые строки остатка покупателю не шлём
                    goods.pop(0)
                if goods:
                    good = str(goods.pop(0))
                    left = len(goods)
        except StorageWriteError as e:
            logger.error(f"{Fore.LIGHTRED_EX}Товар по сделке {event.deal.id} не выдан: {Fore.WHITE}{e}")
            self._report_delivery_problem(
                event.deal.id, username, good,
                "товар снят с остатка, но остаток не записался на диск, поэтому товар не отправлен. "
                "Выдайте его вручную и проверьте остаток после перезапуска бота"
            )
            return False
        if good is None:
            self._report_delivery_problem(event.deal.id, username, None, "товары в поштучной авто-выдаче закончились, покупатель ничего не получил")
            return False

        try:
            with data.edit("delivery_pending", SYSTEM_DATA) as pending:
                pending[pending_id] = {"deal_id": event.deal.id, "username": username, "good": good, "at": time.time()}
        except StorageWriteError as e:
            logger.error(f"{Fore.LIGHTRED_EX}Товар по сделке {event.deal.id} не выдан: {Fore.WHITE}{e}")
            self._report_delivery_problem(event.deal.id, username, good, "товар снят с остатка, но не отправлен — выдайте его вручную")
            return False

        try:
            mess = await self.send_message_async(event.chat.id, good)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при выдаче товара по сделке {event.deal.id}: {Fore.WHITE}{e}")
            mess = None
        try:
            with data.edit("delivery_pending", SYSTEM_DATA) as pending:
                pending.pop(pending_id, None)
        except StorageWriteError:
            pass

        if mess:
            logger.info(
                f"{Fore.YELLOW}Покупателю {Fore.LIGHTYELLOW_EX}{username} "
                f"{Fore.YELLOW}выдан товар {Fore.LIGHTYELLOW_EX}«{good}»{Fore.YELLOW}. "
                f"Остаток: {Fore.LIGHTYELLOW_EX}{left}"
            )
            return True
        # сообщение могло уйти, даже если Playerok не ответил — в остаток не возвращаем, чтобы не выдать товар дважды
        self._report_delivery_problem(
            event.deal.id, username, good,
            "не удалось подтвердить отправку. Проверьте чат: если товара там нет, выдайте его вручную. "
            "В остаток он не возвращён, чтобы не выдать его второму покупателю"
        )
        return False

    def _report_delivery_problem(self, deal_id: str, username: str, good: str | None, text: str):
        logger.warning(
            f"{Fore.LIGHTYELLOW_EX}Авто-выдача по сделке {deal_id} ({username}): {text}"
            + (f"{Fore.WHITE}. Товар: {good}" if good is not None else "")
        )
        self.log_to_tg(
            log_text(
                f'⚠️ Проблема с авто-выдачей в <a href="https://playerok.com/deal/{deal_id}">сделке</a>',
                f"<b>👤 Покупатель:</b> {escape(username)}"
                + (f"\n<b>📦 Товар:</b> <code>{escape(str(good))}</code>" if good is not None else "")
                + f"\n\n{escape(text)}"
            ),
            log_deal_kb(deal_id, None)
        )

    def _report_pending_deliveries(self):
        # бот выключился между резервом товара и отправкой — сообщаем, что проверить.
        # записи этого запуска не трогаем: их выдача ещё идёт
        pending = data.get("delivery_pending", SYSTEM_DATA) or {}
        reported = []
        for pending_id, entry in pending.items():
            try:
                if not isinstance(entry, dict):
                    entry = {"good": entry}
                at = entry.get("at")
                if isinstance(at, (int, float)) and at >= STARTED_AT:
                    continue
                self._report_delivery_problem(
                    entry.get("deal_id", "?"), entry.get("username", "?"), entry.get("good"),
                    "бот выключился во время выдачи. Проверьте чат: если товара там нет, выдайте его вручную"
                )
            except Exception as e:
                logger.error(f"{Fore.LIGHTRED_EX}Не удалось сообщить о незавершённой выдаче: {Fore.WHITE}{e}")
                continue
            reported.append(pending_id)
        if not reported:
            return
        try:
            with data.edit("delivery_pending", SYSTEM_DATA) as left:
                for pending_id in reported:
                    left.pop(pending_id, None)
        except StorageWriteError:
            pass

    async def _on_new_deal(self, event: NewDealEvent):
        # плагины с привязкой товаров получают сделку через fulfillment: выбор до бота, выдача — в _issue_deal
        if not getattr(event, "_blacklisted", False):
            await self.fulfillment.route(event)
        try:
            await self._new_deal(event)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обработке новой сделки {event.deal.id}: {Fore.WHITE}{e}")
            logger.debug(traceback.format_exc())

    async def _issue_deal(self, event: NewDealEvent):
        if getattr(event, "_blacklisted", False):
            return
        from core.fulfillment import is_v2

        selected = getattr(event, "_fulfillment", None)
        if not selected:
            return
        if is_v2(selected[1]) or self.runtime is None:
            return await self._issue(event)
        # плагин на 1.x выдаёт товар там же, где работают его хендлеры: в потоке playerok-legacy, по очереди с ними
        await self.runtime.run_legacy(self._issue(event), "NEW_DEAL")

    async def _issue(self, event: NewDealEvent):
        try:
            await self.fulfillment.issue(event)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при выдаче товара по сделке {event.deal.id}: {Fore.WHITE}{e}")
            logger.debug(traceback.format_exc())

    async def _load_deal_item(self, event: NewDealEvent) -> bool:
        item_id = event.deal.item.id if event.deal.item else None
        try:
            if item_id: item = await self.call(self.client.get_item(item_id))
            else: item = (await self.call(self.client.get_deal(event.deal.id))).item
        except Exception: return False
        if not item or item_id and item.id != item_id:
            return False
        event.deal.item = item
        event._item_loaded = True
        return True

    async def _new_deal(self, event: NewDealEvent):
        if not event.deal.user or event.deal.user.id == self.account_id:
            return
            
        if not getattr(event, "_item_loaded", False):
            await self._load_deal_item(event)

        if not event.deal.item:
            event.deal.item = Item() # выдачу без товара не подобрать, но покупателю отвечаем

        try:
            with data.edit("cached_orders") as orders:
                orders[event.deal.id] = {
                    "id": event.deal.id,
                    "price": event.deal.item.price,
                    "status": (event.deal.status or DealStatus.PAID).name,
                    "date": datetime.now(pytz.timezone("Europe/Moscow")).isoformat(),
                    "item_id": event.deal.item.id,
                    "item_name": event.deal.item.name
                }
        except StorageWriteError:
            pass
        
        self.log_new_deal(event.deal)

        blacklist_entry = get_blacklist_entry(self.deal_username(event))
        if blacklist_entry:
            return await self._handle_blacklisted_deal(event, blacklist_entry)

        if self._notify_enabled("new_deal"):
            self.log_to_tg(
                log_text(
                    f'📋 Новая <a href="https://playerok.com/deal/{event.deal.id}">сделка</a>', 
                    (f"<b>👤 Покупатель:</b> {esc(event.deal.user.username)}"
                    f"\n<b>🛍️ Товар:</b> {esc(event.deal.item.name or '-')}"
                    f"\n<b>💰 Сумма:</b> {event.deal.item.price or '?'}₽")
                ),
                log_new_deal_kb(event.chat.id, event.deal.id)
            )

        await self.send_message_async(event.chat.id, self.msg("new_deal", _deal_event=event))
        
        is_support_chat = event.chat.id in self._service_chats()
        if not is_support_chat and self._initialize_user(event.deal.user.id):
            await self.send_message_async(event.chat.id, self.msg("first_message", _deal_event=event))
                
        if getattr(event, "_delivery_reserved", False):
            return # товар подходит сразу нескольким исполнителям — ядро уже сообщило продавцу

        # привязки по фразам сверяются с названием — без него выдача молча пропустится
        if not event.deal.item.name:
            await self._load_deal_item(event)
        if not event.deal.item.id and sett.get("auto_deliveries"):
            self._report_delivery_problem(
                event.deal.id, event.deal.user.username or "?", None,
                "Playerok не отдал товар сделки, авто-выдача бота пропущена. Проверьте чат: если товар покупателю не ушёл, выдайте его вручную"
            )

        auto_deliveries = [
            d for d in sett.get("auto_deliveries") or []
            if isinstance(d, dict) and item_matches_binding(event.deal.item, d)
        ]
        pieces = [d for d in auto_deliveries if d.get("piece", False)]
        # в ТГ две поштучные на товар не дать, но в старых настройках бывают — выдаём одну, из той, где товар остался
        piece = next((d for d in pieces if any(str(g).strip() for g in d.get("goods") or [])), pieces[0] if pieces else None)

        delivered = True
        for auto_delivery in auto_deliveries:
            if auto_delivery.get("piece", False):
                if auto_delivery is piece:
                    delivered = await self._deliver_piece(event, auto_delivery) and delivered
            else:
                msg = auto_delivery.get("message", "")
                if msg:
                    mess = await self.send_message_async(event.chat.id, "\n".join(msg))
                    if mess:
                        logger.info(
                            f"{Fore.YELLOW}Покупателю {Fore.LIGHTYELLOW_EX}{event.deal.user.username or '?'} "
                            f"{Fore.YELLOW}отправлено сообщение авто-выдачи {Fore.LIGHTYELLOW_EX}«{' '.join(msg)}»"
                        )

        if len(pieces) > 1:
            self._report_delivery_problem(
                event.deal.id, event.deal.user.username or "?", None,
                f"товар подходит под несколько поштучных авто-выдач ({len(pieces)} шт.), выдан один товар из одной "
                f"из них. Оставьте у товара одну поштучную авто-выдачу"
            )
        
        complete_config = sett.get("config")["playerok"]["auto_complete_deals"]
        if complete_config["enabled"] and not delivered:
            logger.warning(
                f"{Fore.LIGHTYELLOW_EX}Сделка не подтверждена автоматически: авто-выдача не прошла "
                f"{Fore.WHITE}(https://playerok.com/deal/{event.deal.id})"
            )
        elif complete_config["enabled"] and not getattr(event, "_confirm_later", False):
            if not event.deal.item.name and not await self._load_deal_item(event):
                return

            bindings = sett.get("auto_complete_deals")
            included = item_matches_any_binding(event.deal.item, bindings["included"])
            excluded = item_matches_any_binding(event.deal.item, bindings["excluded"])

            if (
                complete_config["all"]
                and not excluded
            ) or (
                not complete_config["all"]
                and included
            ):
                await self.call(self.client.update_deal(event.deal.id, DealStatus.SENT))
                logger.info(
                    f"{Fore.YELLOW}Сделка подтверждена автоматически "
                    f"{Fore.WHITE}(https://playerok.com/deal/{event.deal.id})"
                )

    async def _on_item_paid(self, event: ItemPaidEvent):
        if not event.deal.user or event.deal.user.id == self.account_id:
            return
        
        if sett.get("config")["playerok"]["auto_restore_items"]["sold"] and event.deal.item and event.deal.item.id:
            self._after_sale.put((event.deal.item.id, event.deal.item.slug))

    def _after_sale_worker(self):
        while True:
            self._restore_after_sale(*self._after_sale.get())

    def _sold_item(self, item_id: str, slug: str | None):
        client = self._sync()
        try:
            return client.get_item(item_id)
        except GraphQLError as e:
            if not slug or e.code != "NOT_FOUND":
                raise
            # в сделке копия товара со своим id, само объявление находится по slug
            return client.get_item(slug=slug)

    def _restore_after_sale(self, item_id: str, slug: str | None = None):
        # товар ищем по id: по имени среди последних проданных путались одинаковые названия, а без приоритета не находилось ничего
        error = None
        for attempt in range(3):
            try:
                item = self._sold_item(item_id, slug)
                if item is None:
                    raise ValueError("Playerok не вернул товар")
                if getattr(item, "keep_in_sale", None):
                    logger.debug(f"Товар {item.id} остаётся в продаже по настройке Playerok — восстанавливать не нужно")
                    return
                if item.status == ItemStatus.SOLD:
                    return self.restore_item(item)
                error = None
            except Exception as e:
                error = e
            time.sleep(4) # Playerok помечает товар проданным не сразу
        if error is not None:
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось восстановить товар {item_id} после продажи: {Fore.WHITE}{safe_error(error)}")
        else:
            logger.debug(f"Товар {item_id} так и не стал проданным — восстанавливать нечего")

    async def _on_item_sent(self, event: ItemSentEvent):
        if not event.deal.user or event.deal.user.id == self.account_id or is_blacklisted(self.deal_username(event)):
            return
        
        await self.send_message_async(event.chat.id, self.msg("deal_sent", _deal_event=event))

    async def _on_deal_status_changed(self, event: DealStatusChangedEvent):
        if not event.deal.user or event.deal.user.id == self.account_id:
            return
        
        if event.deal.status:
            try:
                with data.edit("cached_orders") as orders:
                    if event.deal.id in orders:
                        orders[event.deal.id]["status"] = event.deal.status.name
            except StorageWriteError:
                pass
        
        status_frmtd = "Неизвестный"
        if event.deal.status == DealStatus.PAID: 
            status_frmtd = "Оплачено"
        elif event.deal.status == DealStatus.PENDING: 
            status_frmtd = "В ожидании"
        elif event.deal.status == DealStatus.SENT: 
            status_frmtd = "Товар отправлен"
        elif event.deal.status == DealStatus.CONFIRMED: 
            status_frmtd = "Выполнено"
        elif event.deal.status == DealStatus.ROLLED_BACK: 
            status_frmtd = "Возврат"

        self.log_deal_status_changed(event.deal, status_frmtd)
        if self._notify_enabled("deal_status_changed"):
            self.log_to_tg(
                log_text(f'🔃 Статус <a href="https://playerok.com/deal/{event.deal.id}/">сделки</a> изменился на «{status_frmtd}»'),
                log_deal_kb(event.deal.id, event.chat.id if event.chat else None)
            )


    def build_router(self) -> Router:
        # свои хендлеры бота — первым роутером диспетчера, до плагинов
        router = Router(name="core")
        router.new_message()(self._on_new_message)
        router.new_review()(self._on_new_review)
        router.new_deal()(self._on_new_deal)
        router.item_paid()(self._on_item_paid)
        router.item_sent()(self._on_item_sent)
        router.deal_has_problem()(self._on_new_problem)
        router.deal_confirmed()(self._on_deal_confirmed)
        router.deal_rolled_back()(self._on_deal_rolled_back)
        router.deal_status_changed()(self._on_deal_status_changed)
        return router

    def build_issue_router(self) -> Router:
        # выдача плагинов с привязкой товаров — после хендлеров 1.x, как и до 2.0
        router = Router(name="fulfillment")
        router.new_deal()(self._issue_deal)
        return router

    async def run_bot(self):
        from core.console import log_panel

        PlayerokBot.engine_ready.clear()
        runtime = await self._start_engine()

        account_pid = acquire_account_lock(self.account_id)
        if account_pid is not None:
            log_panel(
                logger, "■ Бот на этом аккаунте Playerok уже запущен",
                body=f"Аккаунт {Fore.LIGHTWHITE_EX}{self.me.username}{Fore.RESET} уже обслуживает другой бот"
                     f"{f' (процесс {account_pid})' if account_pid else ''} — один аккаунт, один бот.\n"
                     f"Закройте это окно: если оставить два бота на одном аккаунте, заказы и сообщения будут обрабатываться дважды.\n"
                     f"{Fore.LIGHTBLACK_EX}Если бот на самом деле не запущен — завершите зависший процесс python и попробуйте снова.",
                level=logging.ERROR, color="red"
            )

            from core.bootreport import notify_crash
            notify_crash("", reason=(
                f"На аккаунте Playerok <b>{escape(self.me.username or '')}</b> уже работает другой бот"
                f"{f' (процесс {account_pid})' if account_pid else ''} — один аккаунт, один бот. "
                f"Закройте лишнюю копию и перезапустите этого бота"
            ), throttle_key="account_locked") # systemd перезапускает бота — не шлём одно и то же каждые несколько секунд
            if not sys.stdin.isatty():
                time.sleep(60)
            sys.exit(1)

        await asyncio.to_thread(self.connect_legacy_account) # для плагинов на PlayerokAPI 1.x

        profile = self.me
        rows = [("Никнейм", profile.username), ("ID", profile.id)]
        if profile.balance:
            rows.append((
                "Баланс",
                f"{profile.balance.value} ₽ {Fore.LIGHTBLACK_EX}· доступно {Fore.RESET}{profile.balance.available} ₽"
                f"{Fore.LIGHTBLACK_EX} · в ожидании {Fore.RESET}{profile.balance.pending_income} ₽"
                f"{Fore.LIGHTBLACK_EX} · заморожено {Fore.RESET}{profile.balance.frozen} ₽"
            ))
        deals_stats = profile.stats.deals if profile.stats else None
        if deals_stats and deals_stats.outgoing and deals_stats.incoming:
            rows.append(("Активные продажи", (deals_stats.outgoing.total or 0) - (deals_stats.outgoing.finished or 0)))
            rows.append(("Активные покупки", (deals_stats.incoming.total or 0) - (deals_stats.incoming.finished or 0)))

        proxy = sett.get("config")["playerok"]["api"]["proxy"]
        if proxy: # формат прокси не всегда стандартный — показываем как можем, но запуск из-за этого не роняем
            parsed = parse_proxy(proxy)
            user = parsed.user if parsed else ""
            rows.append(("Прокси", mask_proxy(proxy) + (f" {Fore.LIGHTBLACK_EX}· юзер {Fore.RESET}{user[:3]}*****" if user else "")))

        log_panel(logger, "👤 Аккаунт Playerok", rows, message=f"{Fore.YELLOW}Playerok бот запущен и активен")

        # run_bot могут вызвать повторно (запуск из режима настройки) — свой хендлер регистрируем один раз
        if PlayerokBot._on_playerok_bot_init not in get_bot_event_handlers().get("ON_PLAYEROK_BOT_INIT", []):
            add_bot_event_handler("ON_PLAYEROK_BOT_INIT", PlayerokBot._on_playerok_bot_init, 0)

        try:
            await asyncio.to_thread(self.fulfillment.start)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось подготовить проверку сделок плагинов: {Fore.WHITE}{e}")
        runtime.listen()
        PlayerokBot.engine_ready.set()
        await call_bot_event("ON_PLAYEROK_BOT_INIT", [self])

    async def _start_engine(self):
        # движок 2.0 — единственный: не поднялся — повторяем с паузами, бот без Playerok работать не может
        from plbot.runtime import PlayerokRuntime, RESTART_DELAYS

        if self.runtime is not None:
            return self.runtime
        attempt = 0
        while True:
            try:
                runtime = PlayerokRuntime(self)
                started = await asyncio.to_thread(runtime.start)
                error = runtime.error
            except Exception as e:
                started, error = False, e
            if started:
                PlayerokBot.runtime = runtime
                PlayerokBot.client = runtime.client
                return runtime
            delay = RESTART_DELAYS[min(attempt, len(RESTART_DELAYS) - 1)]
            attempt += 1
            reason = safe_error(error) if isinstance(error, BaseException) else str(error)
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось подключиться к Playerok, повторю через {delay} сек.: {Fore.WHITE}{reason}")
            trace = "".join(traceback.format_exception(error)) if isinstance(error, BaseException) else ""
            logger.debug(trace)
            if attempt == 1:
                from core.bootreport import notify_crash
                notify_crash(trace, reason=(
                    f"Бот не смог подключиться к Playerok и пробует снова сам: {escape(reason)}"
                ), throttle_key="playerok_engine")
            await asyncio.sleep(delay)
