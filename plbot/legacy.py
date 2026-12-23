from __future__ import annotations

import copy
import time
from logging import getLogger

from colorama import Fore

from playerokapi.enums import ItemStatuses, PriorityTypes, UserTypes
from playerokapi.exceptions import RequestFailedError, RequestPlayerokError
from playerokapi.types import Chat, FileObject, ItemProfile, UserProfile

from data import Data as data
from utils import create_pl_account


logger = getLogger("universal.playerok")

CHAT_CACHE_TTL = 300
CHAT_CACHE_LIMIT = 500


# методы бота для плагинов на PlayerokAPI 1.x: объекты 1.x через старый Account, само ядро ими не пользуется
class LegacyApi:
    account = None
    """ Аккаунт PlayerokAPI 1.x (`playerokapi.account.Account`) для старых плагинов. """
    playerok_account = None

    def connect_legacy_account(self):
        try:
            self.account = self.playerok_account = create_pl_account().get()
            if getattr(self, "_legacy_failed", False):
                logger.info(f"{Fore.LIGHTGREEN_EX}Старый API Playerok (для плагинов 1.x) подключился")
            self._legacy_failed = False
        except Exception as e:
            # повтор каждые 30 сек — в консоль только первая ошибка
            log = logger.debug if getattr(self, "_legacy_failed", False) else logger.error
            log(f"{Fore.LIGHTRED_EX}Старый API Playerok (для плагинов 1.x) не подключился, повторю позже: {Fore.WHITE}{e}")
            self._legacy_failed = True

    def ensure_legacy_account(self):
        if self.account is None:
            self.connect_legacy_account()

    def refresh_legacy_account(self):
        if self.account is None:
            return self.connect_legacy_account()
        try:
            self.account = self.playerok_account = self.account.get()
        except Exception as e:
            logger.debug(f"Не удалось обновить старый аккаунт Playerok: {e}")

    def _cached_chat(self, key: str, fetch: callable) -> Chat:
        # чат меняется (последнее сообщение, сделки) — держим недолго и не больше CHAT_CACHE_LIMIT штук
        now = time.monotonic()
        saved = getattr(self, "_legacy_chats", {})
        cached = saved.get(key)
        if cached and now - cached[1] < CHAT_CACHE_TTL:
            return cached[0]
        chat = fetch()
        if chat is None:
            return chat
        chats = {k: v for k, v in saved.items() if now - v[1] < CHAT_CACHE_TTL}
        while len(chats) >= CHAT_CACHE_LIMIT:
            chats.pop(next(iter(chats)))
        chats[key] = (chat, now)
        self._legacy_chats = chats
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

    def _legacy_item(self, item_data: dict) -> ItemProfile:
        item_data = copy.deepcopy(item_data)
        user_data = item_data.pop("user")
        user_data["role"] = UserTypes.__members__.get(user_data["role"]) if user_data["role"] else None
        item_data["user"] = UserProfile(**user_data)
        item_data["attachment"] = FileObject(**item_data.pop("attachment"))
        item_data["priority"] = PriorityTypes.__members__.get(item_data["priority"]) if item_data["priority"] else None
        item_data["status"] = ItemStatuses.__members__.get(item_data["status"]) if item_data["status"] else None
        item_data["seller_type"] = UserTypes.__members__.get(item_data["seller_type"]) if item_data["seller_type"] else None
        return ItemProfile(**item_data)

    def get_my_items(
        self,
        statuses: list[ItemStatuses] = [ItemStatuses.APPROVED],
        game_id: str | None = None,
        category_id: str | None = None,
        obtaining_type_id: str | None = None,
        count: int = -1
    ) -> list[ItemProfile]:
        """
        Получает все товары аккаунта (объекты PlayerokAPI 1.x) и сохраняет их.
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
                itm = self._legacy_item(itm_dict)

                if (statuses is None or itm.status in statuses) and itm.id not in got:
                    got.add(itm.id)
                    my_items.append(itm)
                    if len(my_items) >= count and count != -1:
                        return my_items

            if not my_items:
                raise

        return my_items
