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
import copy
import traceback
from collections import deque
from colorama import Fore

from playerokapi.account import Account
from playerokapi.enums import *
from playerokapi.enums import TransactionProviderDirections
from playerokapi.types import *
from playerokapi.exceptions import *
from playerokapi.listener.events import *
from playerokapi.listener.listener import EventListener
from playerokapi.types import Chat, Item

from __init__ import ACCENT_COLOR, VERSION
from core.utils import (
    set_title, 
    shutdown, 
    run_async_in_thread,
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
    add_playerok_event_handler, 
    get_bot_event_handlers,
    get_playerok_event_handlers,
    call_bot_event, 
    call_playerok_event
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
    create_pl_account,
    notify_pl_session_ended,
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
from .stored import StoredAttr, StoredCopies


logger = getLogger("universal.playerok")
STARTED_AT = time.time()
_profile_lock = Lock()


def get_playerok_bot() -> PlayerokBot | None:
    if hasattr(PlayerokBot, "instance"):
        return getattr(PlayerokBot, "instance")


CHAT_CACHE_TTL = 300
CHAT_CACHE_LIMIT = 500
RESTORE_SKIP_TTL = 6 * 3600 # товар, который восстановить нельзя, перепроверяем не чаще — или сразу при смене настроек
SENT_LOOKBACK = 300 # с запасом на часы ПК, которые расходятся с часами Playerok
ENGINE_WAIT = 90 # столько sync_client ждёт запуска движка 2.0


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _maybe_delivered(e: Exception) -> bool:
    if isinstance(e, RequestPlayerokError): # Playerok ответил ошибкой — сообщение не создано
        return False
    if isinstance(e, RequestSendingError):
        return e.maybe_sent
    if isinstance(e, RequestFailedError):
        return e.status_code != 429 # 429 — Playerok отказал, не выполнив
    return True


def _norm_text(text: str | None) -> str:
    return "\n".join(line.rstrip() for line in (text or "").replace("\r\n", "\n").strip().split("\n"))


def _iso_timestamp(value) -> float | None:
    try: return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError): return None


class PlayerokBot:
    client = None
    """ Асинхронный клиент PlayerokAPI 2.0 (`playerokapi.Client`). \n\n_Есть при движке v2, когда бот запущен_ """
    runtime = None
    """ Движок событий 2.0 (`plbot.runtime.PlayerokRuntime`) или `None`, если работает старый листенер. """
    engine_ready = Event()
    """ Выставляется, когда понятно, на каком движке работает бот: 2.0 запустился или ушли на старый листенер. """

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

        self.account = self.playerok_account = create_pl_account().get()

        self.__saved_chats: dict[str, tuple[Chat, float]] = {}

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
            raise RuntimeError("Клиент PlayerokAPI 2.0 не запущен (движок legacy или бот ещё стартует)")
        return self.runtime.call(coro)

    def _cached_chat(self, key: str, fetch: callable) -> Chat:
        # чат меняется (последнее сообщение, сделки) — держим недолго и не больше CHAT_CACHE_LIMIT штук
        now = time.monotonic()
        cached = self.__saved_chats.get(key)
        if cached and now - cached[1] < CHAT_CACHE_TTL:
            return cached[0]
        chat = fetch()
        if chat is None:
            return chat
        chats = {k: v for k, v in self.__saved_chats.items() if now - v[1] < CHAT_CACHE_TTL}
        while len(chats) >= CHAT_CACHE_LIMIT:
            chats.pop(next(iter(chats)))
        chats[key] = (chat, now)
        self.__saved_chats = chats
        return chat

    def get_chat_by_id(self, chat_id: str) -> Chat:
        return self._cached_chat(chat_id, lambda: self.account.get_chat(chat_id))

    def get_chat_by_username(self, username: str) -> Chat:
        def fetch():
            if username.lower() == "поддержка":
                return self.account.get_chat(self.account.support_chat_id)
            if username.lower() == "уведомления":
                return self.account.get_chat(self.account.system_chat_id)
            return self.account.get_chat_by_username(username)
        return self._cached_chat(username, fetch)
    
    
    def refresh_account(self):
        try: 
            with _profile_lock:
                self.account = self.playerok_account = self.account.get()
        except UnauthorizedError:
            # Playerok не принял куки и продлить сессию не вышло — без новых кук бот работать не сможет
            notify_pl_session_ended()
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при обновлении аккаунта: {Fore.WHITE}{e}")
        if self.runtime is not None and self.client is not None:
            try: asyncio.run_coroutine_threadsafe(self.client.refresh(), self.runtime.loop).result(60)
            except Exception as e: logger.debug(f"Не удалось обновить профиль клиента 2.0: {e}")

    def check_banned(self):
        try:
            user = self.account.get_user(self.account.id)
            if user.is_blocked:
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
            kwargs["account"] = msg_account(self.account.profile)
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
                time.sleep(1)
            try:
                mess = self.account.send_message(
                    chat_id=chat_id, 
                    text=text, 
                    images=images, 
                    mark_chat_as_read=mark_chat_as_read
                )
                
                self._remember_sent(chat_id, mess)
                return mess
            except (UnauthorizedError, BotCheckDetectedException) as e:
                err = e # Playerok не пускает — повтор ничего не изменит
                break
            except Exception as e:
                err = e
                if not _maybe_delivered(e):
                    continue
                # ответ не пришёл, но сообщение могло дойти — сначала смотрим чат, чтобы не отправить его дважды
                time.sleep(2) # Playerok показывает новое сообщение в чате не мгновенно
                sent = self._find_sent_message(chat_id, text, images, started)
                if sent is not None:
                    logger.debug(f"Сообщение в чат {chat_id} дошло, хотя Playerok не ответил: {safe_error(e)}")
                    self._remember_sent(chat_id, sent)
                    return sent
        
        if sensitive:
            logger.error(f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения в чат {chat_id}: {Fore.WHITE}{err if isinstance(err, str) else err.__class__.__name__}") # текст не пишем — в нём данные покупателя
            return
        msg = ""
        if text: 
            msg += text.replace('\n', ' ').strip()
        if images:
            msg += f", Изображения ({len(images)})"
        
        logger.error(
            f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения «{msg}» "
            f"{Fore.LIGHTRED_EX}в чат {chat_id}{Fore.LIGHTRED_EX}: {Fore.WHITE}{err}"
        )

    def _remember_sent(self, chat_id: str, message):
        if message is None or not getattr(message, "id", None):
            return
        self._sent_ids.setdefault(chat_id, deque(maxlen=30)).append(message.id)

    def _find_sent_message(self, chat_id: str, text: str | None, images: list, started: float) -> ChatMessage | None:
        try:
            messages = self.account.get_chat_messages(chat_id, 10).messages
        except Exception as e:
            logger.debug(f"Не удалось проверить, дошло ли сообщение в чат {chat_id}: {safe_error(e)}")
            return None
        known = set(self._sent_ids.get(chat_id, ()))
        want = _norm_text(text)
        for msg in messages or []:
            if not msg.user or msg.user.id != self.account.id or msg.id in known:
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
                                 mark_chat_as_read: bool = None, exclude_watermark: bool = False, sensitive: bool = False):
        """
        Асинхронная отправка сообщения в чат Playerok с настройками бота (водяной знак, «прочитать чат»).
        Для хендлеров PlayerokAPI 2.0 и async-кода: не блокирует поток событий, сообщение не задваивается повторами.

        :return: Отправленное сообщение (`playerokapi.models.ChatMessage`) или `None`, если отправить не удалось.
        """

        if not any((text, images)):
            return None
        if self.client is None:
            return await asyncio.to_thread(self.send_message, chat_id, text, images or [], mark_chat_as_read, exclude_watermark, sensitive=sensitive)

        config = sett.get("config")["playerok"]
        watermark = config["watermark"]
        if text and watermark["enabled"] and watermark["value"] and not exclude_watermark:
            text += f"\n{watermark['value']}"
        if mark_chat_as_read is None:
            mark_chat_as_read = bool(config["read_chat"])
        try:
            mess = await self.call(self.client.send_message(chat_id, text, images, mark_chat_as_read))
            self._remember_sent(chat_id, mess)
            return mess
        except Exception as e:
            if sensitive:
                logger.error(f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения в чат {chat_id}: {Fore.WHITE}{e.__class__.__name__}") # текст не пишем — в нём данные покупателя
                return None
            preview = (text or "").replace("\n", " ").strip() + (f", Изображения ({len(images)})" if images else "")
            logger.error(
                f"{Fore.LIGHTRED_EX}Ошибка при отправке сообщения «{preview}» "
                f"{Fore.LIGHTRED_EX}в чат {chat_id}{Fore.LIGHTRED_EX}: {Fore.WHITE}{e}"
            )
            return None

    def _serealize_item(self, item: ItemProfile) -> dict:
        return {
            "id": item.id,
            "slug": item.slug,
            "priority": item.priority.name if item.priority else None,
            "status": item.status.name if item.status else None,
            "name": item.name,
            "price": item.price,
            "raw_price": item.raw_price,
            "seller_type": item.seller_type.name if item.seller_type else None,
            "attachment": {
                "id": item.attachment.id,
                "url": item.attachment.url,
                "filename": item.attachment.filename,
                "mime": item.attachment.mime,
            },
            "user": {
                "id": item.user.id,
                "username": item.user.username,
                "role": item.user.role.name if item.user.role else None,
                "avatar_url": item.user.avatar_url,
                "is_online": item.user.is_online,
                "is_blocked": item.user.is_blocked,
                "rating": item.user.rating,
                "reviews_count": item.user.reviews_count,
                "support_chat_id": item.user.support_chat_id,
                "system_chat_id": item.user.system_chat_id,
                "created_at": item.user.created_at
            },
            "approval_date": item.approval_date,
            "priority_position": item.priority_position,
            "views_counter": item.views_counter,
            "fee_multiplier": item.fee_multiplier,
            "created_at": item.created_at
        }
    
    def _deserealize_item(self, item_data: dict) -> ItemProfile:
        item_data = copy.deepcopy(item_data)
        user_data = item_data.pop("user")
        user_data["role"] = UserTypes.__members__.get(user_data["role"]) if user_data["role"] else None
        item_data["user"] = UserProfile(**user_data)
        
        attachment_data = item_data.pop("attachment")
        attachment = FileObject(**attachment_data)
        item_data["attachment"] = attachment

        item_data["priority"] = PriorityTypes.__members__.get(item_data["priority"]) if item_data["priority"] else None
        item_data["status"] = ItemStatuses.__members__.get(item_data["status"]) if item_data["status"] else None
        item_data["seller_type"] = UserTypes.__members__.get(item_data["seller_type"]) if item_data["seller_type"] else None

        item = ItemProfile(**item_data)
        return item

    def get_my_items(
        self, 
        statuses: list[ItemStatuses] = [ItemStatuses.APPROVED],
        game_id: str | None = None, 
        category_id: str | None = None,
        obtaining_type_id: str | None = None,
        count: int = -1
    ) -> list[ItemProfile]:
        """
        Получает все товары аккаунта и сохраняет их.
        Берёт из сохранённых товары, которые не удалось получить
        """
        
        my_items: list[ItemProfile] = []
        svd_items: list[dict] = []
        next_cursor = None
        
        try:
            while True:
                itm_list = self.account.get_my_items(
                    after_cursor=next_cursor, 
                    game_id=game_id, 
                    category_id=category_id,
                    obtaining_type_id=obtaining_type_id,
                    statuses=statuses,
                    count=count if count != -1 else 24
                )
                
                for itm in itm_list.items:
                    svd_items.append(self._serealize_item(itm))
                    my_items.append(itm)
                    
                    if len(my_items) >= count and count != -1:
                        return my_items
                
                if not itm_list.page_info.has_next_page:
                    break
                
                next_cursor = itm_list.page_info.end_cursor
                time.sleep(0.5)

            self._save_items(svd_items, statuses)
        except (RequestPlayerokError, RequestFailedError):
            got = {itm.id for itm in my_items}
            for itm_dict in data.get("saved_items") or []:
                itm = self._deserealize_item(itm_dict)
                
                if (statuses is None or itm.status in statuses) and itm.id not in got:
                    got.add(itm.id)
                    my_items.append(itm)
                    if len(my_items) >= count and count != -1:
                        return my_items
                    
            if not my_items: 
                raise
            
        return my_items

    def _save_items(self, items: list[dict], statuses: list[ItemStatuses] | None):
        # храним последний ответ по каждому статусу, а не только по последнему запросу
        names = {status.name for status in statuses} if statuses else None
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

        def matched(item: ItemProfile | MyItem) -> bool:
            included = item_matches_any_binding(item, bindings["included"])
            excluded = item_matches_any_binding(item, bindings["excluded"])
            return (bump_all and not excluded) or (not bump_all and included)
        return matched

    def is_bump_item_matched(self, item: ItemProfile | MyItem) -> bool:
        return self._bump_matcher()(item)

    def bump_item(self, item: ItemProfile | MyItem, reason: str | None = None):
        try:
            name_frmtd = item.name[:32] + ("..." if len(item.name) > 32 else "")

            if self.is_bump_item_matched(item):
                if not isinstance(item, MyItem):
                    try: item = self.account.get_item(item.id)
                    except: return
                    
                time.sleep(1)
                statuses = self.account.get_item_priority_statuses(item.id, item.raw_price)
                
                prem_status = next((st for st in statuses if st.type == PriorityTypes.PREMIUM or st.price > 0), None)
                if not prem_status:
                    raise Exception("PREMIUM статус не найден")
                
                time.sleep(1)
                self.account.increase_item_priority_status(item.id, prem_status.id)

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

            items = self.get_my_items(statuses=[ItemStatuses.APPROVED])
            up_items = list({it.id: it for it in items if it.priority != PriorityTypes.DEFAULT}.values())
            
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

            items = self.get_my_items(statuses=[ItemStatuses.APPROVED])
            matched = self._bump_matcher()
            up_items = [
                it for it in items
                if it.priority != PriorityTypes.DEFAULT and matched(it)
            ]
            bumped = data.get("bumped_items") or {}

            total = len(up_items)
            cnt = 0
            checked_ids = []

            for item in up_items:
                checked_ids.append(item.id)

                try:
                    time.sleep(1)
                    my_item = self.account.get_item(item.id)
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
            if f.type is GameCategoryDataFieldTypes.ITEM_DATA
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
        # без ответа Playerok остаёмся только при RequestSendingError: тогда неизвестно, применились ли данные
        unclear = isinstance(error, RequestSendingError)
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
            "Playerok не ответил вовремя, и неизвестно, применились ли данные к товару. Проверьте товар: если данные "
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
            self.account.update_item(item.id, data_fields=reserved[2])
        except Exception as e:
            self.release_item_data(reserved, item, e)
            raise
        return True, reserved[3]

    def publish_restored_item(self, item_id: str, raw_price: int, is_premium: bool, name_frmtd: str):
        time.sleep(1)
        statuses = self.account.get_item_priority_statuses(item_id, raw_price)
        if not statuses:
            raise Exception("Статусы приоритета не найдены")

        prem_status = next(
            (st for st in statuses if st.type is PriorityTypes.PREMIUM or st.price > 0),
            None
        )
        free_status = next(
            (st for st in statuses if st.type is PriorityTypes.DEFAULT or st.price == 0),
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
            new_item = self.account.publish_item(item_id, pr_status.id)
        except RequestPlayerokError as e:
            # если приоритет товара определился неверно, playerok не даст выставить его бесплатно
            if (
                pr_status.type is PriorityTypes.PREMIUM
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
            new_item = self.account.publish_item(item_id, pr_status.id)

        return new_item, pr_status

    def create_item_copy(self, item: MyItem) -> Item:
        if not item.category or not item.obtaining_type:
            raise Exception("у товара нет категории или способа получения")

        attachments = []
        for att in (item.attachments or []):
            if not att.url:
                continue
            attachments.append(self.account.download_file(att.url))
            time.sleep(0.5)

        data_fields = [
            f for f in (item.data_fields or [])
            if f.type is GameCategoryDataFieldTypes.ITEM_DATA
        ]

        time.sleep(1)
        return self.account.create_item(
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
                self.account.remove_item(item_id)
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
            name_frmtd = item.name[:32] + ("..." if len(item.name) > 32 else "")
            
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
                is_premium = item.priority is PriorityTypes.PREMIUM
                if is_premium and not restore_config["premium"]:
                    return
                if not is_premium and not restore_config["free"]:
                    return

                if not isinstance(item, MyItem):
                    try: item = self.account.get_item(item.id)
                    except: return
                    # приоритет мог обновиться, перепроверяем — иначе премиум спишется вопреки настройке
                    is_premium = item.priority is PriorityTypes.PREMIUM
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
                            self.account.update_item(item.id, data_fields=reserved[2])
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

                status_frmtd = "премиум" if pr_status.type is PriorityTypes.PREMIUM else "бесплатный"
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
            items = self.get_my_items(statuses=[ItemStatuses.EXPIRED])
            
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
                previous = self.account.profile
                self.account = self.account.get()
                profile = self.account.profile
                # При ответе без User старый Account.get() оставляет прошлый профиль
                if not profile or profile is previous or not profile.id or profile.id != self.account.id:
                    raise ValueError("Не удалось обновить баланс аккаунта")
            balance = profile.balance.withdrawable if profile.balance else None
            if type(balance) not in (int, float) or not math.isfinite(balance):
                raise ValueError("Не удалось узнать доступный баланс")
            if balance <= 500:
                return False, 0, Exception("Для вывода нужно больше 500 ₽")
            
            if withdrawal["credentials_type"] == "card":
                provider = TransactionProviderIds.BANK_CARD_RU
                account = withdrawal["card_id"]
                sbp_bank_member_id = None
            elif withdrawal["credentials_type"] == "sbp":
                provider = TransactionProviderIds.SBP
                account = withdrawal["sbp_phone_number"]
                sbp_bank_member_id = withdrawal["sbp_bank_id"]
            elif withdrawal["credentials_type"] == "usdt":
                provider = TransactionProviderIds.USDT
                account = withdrawal["usdt_address"]
                sbp_bank_member_id = None
            else:
                raise Exception("Не указаны реквизиты для вывода")
            
            providers = self.account.get_transaction_providers(TransactionProviderDirections.OUT)
            method = next((p for p in providers if p and p.id == provider), None)
            limits = method.limits.outgoing if method and method.limits else None
            minimum = limits.min if limits else None
            if type(minimum) not in (int, float) or not math.isfinite(minimum) or minimum < 0:
                raise ValueError("Не удалось узнать минимальную сумму вывода")
            if balance < minimum:
                return False, 0, Exception(f"Минимальная сумма вывода этим способом — {minimum} ₽")

            failure = f"Ошибка при создании транзакции на вывод {balance}₽"
            trans = self.account.request_withdrawal(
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

        plbot = get_playerok_bot()
        chat_user = next((u.username for u in chat.users if u.id != plbot.account.id), None)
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

    def log_new_deal(self, deal: ItemDeal):
        from core.console import log_panel
        log_panel(logger, f"🛒 Новая сделка {deal.id}", [
            ("Покупатель", deal.user.username),
            ("Товар", deal.item.name),
            ("Сумма", f"{deal.item.price} ₽")
        ])

    def log_new_review(self, deal: ItemDeal):
        from core.console import log_panel
        rating = deal.review.rating or 5
        log_panel(logger, f"⭐ Новый отзыв по сделке {deal.id}", [
            ("Оценка", f"{'⭐' * rating} ({rating})"),
            ("Текст", deal.review.text or "-"),
            ("Оставил", deal.review.creator.username),
            ("Дата", datetime.fromisoformat(deal.review.created_at).strftime("%d.%m.%Y %H:%M:%S"))
        ])

    def log_deal_status_changed(self, deal: ItemDeal, status_frmtd: str = "Неизвестный"):
        from core.console import log_panel
        log_panel(logger, f"🔄 Статус сделки {deal.id} изменился", [
            ("Статус", status_frmtd),
            ("Покупатель", deal.user.username),
            ("Товар", deal.item.name),
            ("Сумма", f"{deal.item.price} ₽")
        ], color="grey62")

    def log_new_problem(self, deal: ItemDeal):
        from core.console import log_panel
        log_panel(logger, f"⚠️ Новая жалоба в сделке {deal.id}", [
            ("Оставил", deal.user.username),
            ("Товар", deal.item.name),
            ("Сумма", f"{deal.item.price} ₽")
        ], level=logging.WARNING, color="red")


    def _event_datetime(self, latest_event_time, event_interval):
        return get_event_next_time(latest_event_time, event_interval) # зовут старые плагины

    def _update_title(self):
        balance = self.account.profile.balance.value if self.account.profile.balance is not None else "?"
        set_title(f"Playerok Universal v{VERSION} | {self.account.username}: {balance}₽")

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
        run_loop("playerok-banned", self.check_banned, 900, stop)
        run_loop("playerok-restore-expired", self._restore_expired_tick, 45, stop)
        run_loop("playerok-bump", self._bump_tick, 3, stop)
        run_loop("playerok-withdrawal", self._withdrawal_tick, 3, stop)
        self._report_pending_deliveries()

    def chat_username(self, chat) -> str | None:
        try:
            user = next((u for u in chat.users if u.id != self.account.id), None)
            return user.username if user else None
        except Exception:
            return None

    def deal_username(self, event) -> str | None:
        try: username = event.deal.user.username
        except Exception: username = None
        return username or self.chat_username(getattr(event, "chat", None))

    def is_blacklisted_event(self, event) -> bool:
        try:
            if event.type in (EventTypes.NEW_DEAL, EventTypes.ITEM_PAID, EventTypes.NEW_REVIEW):
                return is_blacklisted(self.deal_username(event))
            if event.type is EventTypes.NEW_MESSAGE:
                if event.chat.id in (self.account.system_chat_id, self.account.support_chat_id):
                    return False
                return is_blacklisted(self.chat_username(event.chat))
        except Exception as e:
            logger.debug(f"Не удалось проверить событие {getattr(event, 'type', '?')} по чёрному списку: {e}")
        return False

    def handle_blacklisted_deal(self, event: NewDealEvent, entry: dict):
        refunded = False
        config = sett.get("config")["playerok"]
        if config["blacklist"]["auto_refund"]:
            try:
                self.account.update_deal(event.deal.id, ItemDealStatuses.ROLLED_BACK)
                refunded = True
            except Exception as e:
                logger.error(f"{Fore.LIGHTRED_EX}Не удалось вернуть сделку {event.deal.id} покупателя из чёрного списка: {Fore.WHITE}{e}")
            if refunded:
                self.send_message(event.chat.id, self.msg("blacklist_deal_refunded", _deal_event=event))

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
        
        if event.message.user.id == self.account.id:
            return

        is_support_chat = event.chat.id in (self.account.system_chat_id, self.account.support_chat_id)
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
                self.send_message(event.chat.id, self.msg(
                    "cmd_seller", 
                    user=msg_user_from_chat(event.chat),
                    chat=msg_chat(event.chat)
                ))
            
            elif command in custom_commands:
                msg = self._format_msg_text(
                    "\n".join(custom_commands[command]),
                    account=msg_account(self.account.profile),
                    user=msg_user_from_chat(event.chat),
                    chat=msg_chat(event.chat)
                )
                self.send_message(event.chat.id, msg)

    async def _on_new_review(self, event: NewReviewEvent):
        if event.deal.user.id == self.account.id:
            return
        
        self.log_new_review(event.deal)
        
        if self._notify_enabled("new_review"):
            text_frmtd = f"<blockquote>{esc(event.deal.review.text)}</blockquote>" if event.deal.review.text else "<i>Без текста</i>"
            self.log_to_tg(
                log_text(
                    f'🌟 Новый отзыв в <a href="https://playerok.com/deal/{event.deal.id}">сделке</a>', 
                    (f"<b>👤 Оставил:</b> {esc(event.deal.review.creator.username)}"
                    f"\n<b>✨ Оценка:</b> {'⭐' * (event.deal.review.rating or 0)}"
                    f"\n<b>🏷️ Текст:</b> {text_frmtd}")
                ),
                log_new_mess_kb(event.chat.id)
            )

        if is_blacklisted(self.deal_username(event)):
            return
        self.send_message(event.chat.id, self.msg("new_review", _deal_event=event, review_rating=event.deal.review.rating))

    async def _on_new_problem(self, event: ItemPaidEvent):
        if event.deal.user.id == self.account.id:
            return

        self.log_new_problem(event.deal)
        if not is_blacklisted(self.deal_username(event)):
            self.send_message(event.chat.id, self.msg("deal_has_problem", _deal_event=event))

        if self._notify_enabled("new_problem"):
            self.log_to_tg(
                log_text(
                    f'🤬 Новая проблема в <a href="https://playerok.com/deal/{event.deal.id}">сделке</a>', 
                    (f"<b>👤 Покупатель:</b> {esc(event.deal.user.username)}"
                    f"\n<b>🛍️ Товар:</b> {esc(event.deal.item.name)}")
                ),
                log_new_problem_kb(event.chat.id, event.deal.id)
            )

    async def _on_deal_confirmed(self, event: DealConfirmedEvent):
        if event.deal.user.id == self.account.id or is_blacklisted(self.deal_username(event)):
            return
        
        self.send_message(event.chat.id, self.msg("deal_confirmed", _deal_event=event))

    async def _on_deal_rolled_back(self, event: DealRolledBackEvent):
        if event.deal.user.id == self.account.id or is_blacklisted(self.deal_username(event)):
            return
        
        self.send_message(event.chat.id, self.msg("deal_refunded", _deal_event=event))

    def _deliver_piece(self, event: NewDealEvent, auto_delivery: dict) -> bool:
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
            mess = self.send_message(event.chat.id, good)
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
        if event.deal.user.id == self.account.id:
            return
            
        if not getattr(event, "_item_loaded", False):
            try: event.deal.item = self.account.get_item(event.deal.item.id)
            except: pass

        try:
            with data.edit("cached_orders") as orders:
                orders[event.deal.id] = {
                    "id": event.deal.id,
                    "price": event.deal.item.price,
                    "status": event.deal.status.name,
                    "date": datetime.now(pytz.timezone("Europe/Moscow")).isoformat(),
                    "item_id": event.deal.item.id,
                    "item_name": event.deal.item.name
                }
        except StorageWriteError:
            pass
        
        self.log_new_deal(event.deal)

        blacklist_entry = get_blacklist_entry(self.deal_username(event))
        if blacklist_entry:
            return self.handle_blacklisted_deal(event, blacklist_entry)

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

        self.send_message(event.chat.id, self.msg("new_deal", _deal_event=event))
        
        is_support_chat = event.chat.id in (self.account.system_chat_id, self.account.support_chat_id)
        if not is_support_chat and self._initialize_user(event.deal.user.id):
            self.send_message(event.chat.id, self.msg("first_message", _deal_event=event))
                
        if getattr(event, "_delivery_reserved", False):
            return # товар подходит сразу нескольким исполнителям — ядро уже сообщило продавцу

        # привязки по фразам сверяются с названием — без него выдача молча пропустится
        if not event.deal.item.name:
            try: event.deal.item = self.account.get_item(event.deal.item.id)
            except: pass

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
                    delivered = self._deliver_piece(event, auto_delivery) and delivered
            else:
                msg = auto_delivery.get("message", "")
                if msg:
                    mess = self.send_message(event.chat.id, "\n".join(msg))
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
            if not event.deal.item.name:
                try: event.deal.item = self.account.get_item(event.deal.item.id)
                except: return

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
                self.account.update_deal(event.deal.id, ItemDealStatuses.SENT)
                logger.info(
                    f"{Fore.YELLOW}Сделка подтверждена автоматически "
                    f"{Fore.WHITE}(https://playerok.com/deal/{event.deal.id})"
                )

    async def _on_item_paid(self, event: ItemPaidEvent):
        if event.deal.user.id == self.account.id:
            return
        
        if sett.get("config")["playerok"]["auto_restore_items"]["sold"] and event.deal.item and event.deal.item.id:
            self._after_sale.put((event.deal.item.id, event.deal.item.slug))

    def _after_sale_worker(self):
        while True:
            self._restore_after_sale(*self._after_sale.get())

    def _sold_item(self, item_id: str, slug: str | None):
        try:
            return self.account.get_item(item_id)
        except RequestPlayerokError as e:
            if not slug or e.error_code != "NOT_FOUND":
                raise
            # в сделке копия товара со своим id, само объявление находится по slug
            return self.account.get_item(slug=slug)

    def _restore_after_sale(self, item_id: str, slug: str | None = None):
        # товар ищем по id: по имени среди последних проданных путались одинаковые названия, а без приоритета не находилось ничего
        error = None
        for attempt in range(3):
            try:
                item = self._sold_item(item_id, slug)
                if getattr(item, "keep_in_sale", None):
                    logger.debug(f"Товар {item.id} остаётся в продаже по настройке Playerok — восстанавливать не нужно")
                    return
                if item.status == ItemStatuses.SOLD:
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
        if event.deal.user.id == self.account.id or is_blacklisted(self.deal_username(event)):
            return
        
        self.send_message(event.chat.id, self.msg("deal_sent", _deal_event=event))

    async def _on_deal_status_changed(self, event: DealStatusChangedEvent):
        if event.deal.user.id == self.account.id:
            return
        
        if event.deal.status:
            try:
                with data.edit("cached_orders") as orders:
                    if event.deal.id in orders:
                        orders[event.deal.id]["status"] = event.deal.status.name
            except StorageWriteError:
                pass
        
        status_frmtd = "Неизвестный"
        if event.deal.status is ItemDealStatuses.PAID: 
            status_frmtd = "Оплачено"
        elif event.deal.status is ItemDealStatuses.PENDING: 
            status_frmtd = "В ожидании"
        elif event.deal.status is ItemDealStatuses.SENT: 
            status_frmtd = "Товар отправлен"
        elif event.deal.status is ItemDealStatuses.CONFIRMED: 
            status_frmtd = "Выполнено"
        elif event.deal.status is ItemDealStatuses.ROLLED_BACK: 
            status_frmtd = "Возврат"

        self.log_deal_status_changed(event.deal, status_frmtd)
        if self._notify_enabled("deal_status_changed"):
            self.log_to_tg(
                log_text(f'🔃 Статус <a href="https://playerok.com/deal/{event.deal.id}/">сделки</a> изменился на «{status_frmtd}»'),
                log_deal_kb(event.deal.id, event.chat.id if event.chat else None)
            )


    async def run_bot(self):
        from core.console import log_panel

        account_pid = acquire_account_lock(self.account.id)
        if account_pid is not None:
            log_panel(
                logger, "■ Бот на этом аккаунте Playerok уже запущен",
                body=f"Аккаунт {Fore.LIGHTWHITE_EX}{self.account.username}{Fore.RESET} уже обслуживает другой бот"
                     f"{f' (процесс {account_pid})' if account_pid else ''} — один аккаунт, один бот.\n"
                     f"Закройте это окно: если оставить два бота на одном аккаунте, заказы и сообщения будут обрабатываться дважды.\n"
                     f"{Fore.LIGHTBLACK_EX}Если бот на самом деле не запущен — завершите зависший процесс python и попробуйте снова.",
                level=logging.ERROR, color="red"
            )

            from core.bootreport import notify_crash
            notify_crash("", reason=(
                f"На аккаунте Playerok <b>{escape(self.account.username)}</b> уже работает другой бот"
                f"{f' (процесс {account_pid})' if account_pid else ''} — один аккаунт, один бот. "
                f"Закройте лишнюю копию и перезапустите этого бота"
            ), throttle_key="account_locked") # systemd перезапускает бота — не шлём одно и то же каждые несколько секунд
            if not sys.stdin.isatty():
                time.sleep(60)
            sys.exit(1)

        profile = self.account.profile
        rows = [("Никнейм", self.account.username), ("ID", self.account.id)]
        if profile.balance:
            rows.append((
                "Баланс",
                f"{profile.balance.value} ₽ {Fore.LIGHTBLACK_EX}· доступно {Fore.RESET}{profile.balance.available} ₽"
                f"{Fore.LIGHTBLACK_EX} · в ожидании {Fore.RESET}{profile.balance.pending_income} ₽"
                f"{Fore.LIGHTBLACK_EX} · заморожено {Fore.RESET}{profile.balance.frozen} ₽"
            ))
        rows.append(("Активные продажи", profile.stats.deals.outgoing.total - profile.stats.deals.outgoing.finished))
        rows.append(("Активные покупки", profile.stats.deals.incoming.total - profile.stats.deals.incoming.finished))

        proxy = sett.get("config")["playerok"]["api"]["proxy"]
        if proxy: # формат прокси не всегда стандартный — показываем как можем, но запуск из-за этого не роняем
            parsed = parse_proxy(proxy)
            user = parsed.user if parsed else ""
            rows.append(("Прокси", mask_proxy(proxy) + (f" {Fore.LIGHTBLACK_EX}· юзер {Fore.RESET}{user[:3]}*****" if user else "")))

        log_panel(logger, "👤 Аккаунт Playerok", rows, message=f"{Fore.YELLOW}Playerok бот запущен и активен")

        # run_bot могут вызвать повторно (запуск из режима настройки) — свои хендлеры регистрируем один раз
        if PlayerokBot._on_playerok_bot_init not in get_bot_event_handlers().get("ON_PLAYEROK_BOT_INIT", []):
            add_bot_event_handler("ON_PLAYEROK_BOT_INIT", PlayerokBot._on_playerok_bot_init, 0)
        if PlayerokBot._on_new_message not in get_playerok_event_handlers()[EventTypes.NEW_MESSAGE]:
            add_playerok_event_handler(EventTypes.NEW_MESSAGE, PlayerokBot._on_new_message, 0)
        if PlayerokBot._on_new_review not in get_playerok_event_handlers()[EventTypes.NEW_REVIEW]:
            add_playerok_event_handler(EventTypes.NEW_REVIEW, PlayerokBot._on_new_review, 0)
        if PlayerokBot._on_new_deal not in get_playerok_event_handlers()[EventTypes.NEW_DEAL]:
            add_playerok_event_handler(EventTypes.NEW_DEAL, PlayerokBot._on_new_deal, 0)
        if PlayerokBot._on_item_paid not in get_playerok_event_handlers()[EventTypes.ITEM_PAID]:
            add_playerok_event_handler(EventTypes.ITEM_PAID, PlayerokBot._on_item_paid, 0)
        if PlayerokBot._on_item_sent not in get_playerok_event_handlers()[EventTypes.ITEM_SENT]:
            add_playerok_event_handler(EventTypes.ITEM_SENT, PlayerokBot._on_item_sent, 0)
        if PlayerokBot._on_new_problem not in get_playerok_event_handlers()[EventTypes.DEAL_HAS_PROBLEM]:
            add_playerok_event_handler(EventTypes.DEAL_HAS_PROBLEM, PlayerokBot._on_new_problem, 0)
        if PlayerokBot._on_deal_confirmed not in get_playerok_event_handlers()[EventTypes.DEAL_CONFIRMED]:
            add_playerok_event_handler(EventTypes.DEAL_CONFIRMED, PlayerokBot._on_deal_confirmed, 0)
        if PlayerokBot._on_deal_rolled_back not in get_playerok_event_handlers()[EventTypes.DEAL_ROLLED_BACK]:
            add_playerok_event_handler(EventTypes.DEAL_ROLLED_BACK, PlayerokBot._on_deal_rolled_back, 0)
        if PlayerokBot._on_deal_status_changed not in get_playerok_event_handlers()[EventTypes.DEAL_STATUS_CHANGED]:
            add_playerok_event_handler(EventTypes.DEAL_STATUS_CHANGED, PlayerokBot._on_deal_status_changed, 0)

        try:
            await asyncio.to_thread(self.fulfillment.start)
        except Exception as e:
            logger.error(f"{Fore.LIGHTRED_EX}Не удалось подготовить проверку сделок плагинов: {Fore.WHITE}{e}")
        PlayerokBot.engine_ready.clear()
        try:
            if not await self._start_v2_engine():
                async def listener_loop():
                    listener = EventListener(self.account)
                    for event in listener.listen():
                        await call_playerok_event(event.type, [self, event], skip_modules=self.is_blacklisted_event(event))

                run_async_in_thread(listener_loop)
        finally:
            PlayerokBot.engine_ready.set()
        await call_bot_event("ON_PLAYEROK_BOT_INIT", [self])

    async def _start_v2_engine(self) -> bool:
        engine = str(sett.get("config")["playerok"]["api"].get("engine") or "v2").lower()
        if engine != "v2" or self.runtime is not None:
            return self.runtime is not None
        try:
            from plbot.runtime import PlayerokRuntime
            runtime = PlayerokRuntime(self)
            started = await asyncio.to_thread(runtime.start)
            error = runtime.error
        except Exception as e:
            started, error = False, e
        if not started:
            text = f"Движок событий PlayerokAPI 2.0 не запустился, бот работает на старом (плагины на PlayerokAPI 2.0 событий не получат): {error}"
            logger.error(f"{Fore.LIGHTRED_EX}{text}")
            logger.debug("".join(traceback.format_exception(error)) if isinstance(error, BaseException) else "")
            from core import bootreport
            bootreport.add_note(text)
            return False
        PlayerokBot.runtime = runtime
        PlayerokBot.client = runtime.client
        return True