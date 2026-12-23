import os
import time
import secrets
import threading

from settings import Settings as sett
from data import Data as data, SYSTEM_DATA, OWNER_LINK


REQUEST_COOLDOWN = 24 * 60 * 60
CONFIRM_WORD = "подтверждаю"
OWNER_PREFIX = "owner_"
PUBLIC_COMMANDS = ("start", "restart")
OWNER_COMMANDS = ("restart",)
PUBLIC_CALLBACKS = ("destroy", "null_answer")
GROUP_TYPES = ("group", "supergroup")
TELEGRAM_SERVICE_ID = 777000 # пересылки из привязанного канала: их автор не участник группы


def get_signed_users() -> list[int]:
    return list(sett.get("config")["telegram"]["bot"]["signed_users"])


def is_signed(user_id: int) -> bool:
    return user_id in get_signed_users()


def get_signed_chats() -> list[dict]:
    return list(sett.get("config")["telegram"]["bot"].get("signed_chats") or [])


def is_signed_chat(chat_id) -> bool:
    try:
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        return False
    return any(chat["id"] == chat_id for chat in get_signed_chats())


def event_chat(event, accessible_only: bool = False):
    from aiogram.types import CallbackQuery, Message

    if isinstance(event, CallbackQuery):
        if event.message is None or (accessible_only and not isinstance(event.message, Message)):
            return None
        return event.message.chat
    return getattr(event, "chat", None)


def is_private(event) -> bool:
    chat = event_chat(event) # у недоступного старого сообщения чат всё равно приходит от Telegram — личку по нему узнаём
    return chat is not None and chat.type == "private"


def is_trusted_chat(chat) -> bool:
    # публичную группу найдёт кто угодно — доверие работает только пока она закрытая
    return chat is not None and chat.type in GROUP_TYPES and not chat.username and is_signed_chat(chat.id)


def is_owner(event) -> bool:
    user = getattr(event, "from_user", None)
    return user is not None and is_signed(user.id)


def has_access(event) -> bool:
    user = getattr(event, "from_user", None)
    if user is None:
        return False
    if is_signed(user.id):
        return True
    if user.id == TELEGRAM_SERVICE_ID or getattr(event, "is_automatic_forward", None):
        return False
    return is_trusted_chat(event_chat(event, accessible_only=True)) # участник доверенной группы — только внутри неё


def command_name(text: str | None) -> str | None:
    if not text or not text.startswith("/"):
        return None
    return text.split()[0][1:].split("@")[0]


def is_public(event, raw_state: str | None = None) -> bool:
    # без доступа можно закрыть сообщение в личке, ввести пароль и вызвать /start, /restart или команду плагина — они проверяют доступ сами
    from aiogram.types import CallbackQuery
    from tgbot import states
    from core.modules import get_modules

    if isinstance(event, CallbackQuery):
        return event.data in PUBLIC_CALLBACKS and event.message is not None and event.message.chat.type == "private"
    if raw_state is not None:
        return raw_state == states.SystemStates.waiting_for_password.state
    command = command_name(event.text)
    return command in PUBLIC_COMMANDS or command in {module.meta.name for module in get_modules()}


_owner_only = None


def _owner_only_rules() -> tuple[set, tuple, set]:
    # разделы с секретами и деньгами: только владелец и только в личке — в группе их увидели бы все участники
    global _owner_only
    if _owner_only is None:
        from tgbot import states, callback_datas as calls

        exact = {
            calls.MenuNavigation(to=to).pack() for to in ("auth", "conn", "withdrawal", "logs", "configs", "updates")
        } | {
            "enter_api_key", "remind_api_key", "clean_api_key", "session_api_key",
            "enter_cookies", "enter_user_agent", "session_cookies", "session_cookies_cancel",
            "enter_pl_proxy", "enter_tg_proxy", "enter_requests_timeout",
            "clean_pl_proxy", "clean_tg_proxy",
            "confirm_withdrawal", "request_withdrawal", "switch_auto_withdrawal_enabled",
            "enter_auto_withdrawal_interval", "enter_usdt_address",
            "enter_notifications_chat_id", "clean_notifications_chat_id",
            "enter_logs_max_file_size", "select_logs_file_lines",
            "export_main_config", "export_all_configs", "export_full_configs", "make_config_backup",
            "send_config_file", "import_config_keep_secrets", "import_config_take_secrets", "import_config_cancel",
            "send_module_file", "module_check_restart", "reload_module", "switch_module_enabled",
            "add_signed_user_id", "pick_signed_user", "enable_access_requests", "disable_access_requests",
            "restart_bot", "install_update", "switch_updates_auto_update", "switch_updates_notify"
        }
        prefixes = tuple(f"{cls.__prefix__}:" for cls in (
            calls.SignedUsersPagination, calls.DeleteSignedUser, calls.AccessRequest,
            calls.SignedChatsPagination, calls.DeleteSignedChat, calls.SignedChatPage, calls.ToggleGroupRight,
            calls.BankCardsPagination, calls.SbpBanksPagination, calls.SelectBankCard, calls.SelectSbpBank,
            calls.ModulesPagination, calls.ModulePage, calls.ModuleCheckAction,
            calls.BootModuleDisable, calls.BootErrorFile, calls.SendLogsFile
        )) + tuple(
            f"{cls.__prefix__}:{to}:" for cls in (calls.PageEnter, calls.PageBack)
            for to in ("signed_users", "signed_chats", "modules", "bank_cards", "sbp_banks")
        ) + ("modimp_", "setup_", "deal_review:")
        st = {
            states.SystemStates.waiting_for_access_confirm, states.SystemStates.waiting_for_signed_user_id,
            states.SystemStates.waiting_for_shared_user,
            states.SettingsStates.waiting_for_api_key, states.SettingsStates.waiting_for_session_api_key,
            states.SettingsStates.waiting_for_cookies, states.SettingsStates.waiting_for_session_cookies,
            states.SettingsStates.waiting_for_user_agent, states.SettingsStates.waiting_for_requests_timeout,
            states.SettingsStates.waiting_for_pl_proxy, states.SettingsStates.waiting_for_tg_proxy,
            states.SettingsStates.waiting_for_auto_withdrawal_interval,
            states.SettingsStates.waiting_for_sbp_bank_phone_number, states.SettingsStates.waiting_for_usdt_address,
            states.SettingsStates.waiting_for_notifications_chat_id,
            states.SettingsStates.waiting_for_logs_max_file_size,
            states.SettingsStates.waiting_for_module_file, states.SettingsStates.waiting_for_config_file
        }
        _owner_only = (exact, prefixes, {s.state for s in st} | set(states.SetupStates.__all_states_names__))
    return _owner_only


def is_owner_only(event, raw_state: str | None = None) -> bool:
    from aiogram.types import CallbackQuery

    _, _, owner_states = _owner_only_rules()
    if isinstance(event, CallbackQuery):
        return is_owner_only_data(event.data)
    return raw_state in owner_states or command_name(getattr(event, "text", None)) in OWNER_COMMANDS


# права участников доверенной группы: по категориям, у каждой группы свои; ключа нет — выключено
GROUP_RIGHTS = {
    "deals": "Сделки: возвраты, подтверждения, авто-подтверждение, ЧС",
    "paid": "Платное: поднятие, приоритет, публикация, восстановление",
    "items": "Удаление товаров",
    "deliveries": "Авто-выдача и замена данных",
    "profile": "Профиль, баланс и транзакции",
}

_rights = None


def _rights_rules() -> dict[str, tuple[set, tuple, set]]:
    global _rights
    if _rights is None:
        from tgbot import states, callback_datas as calls

        def prefixes(*classes):
            return tuple(f"{cls.__prefix__}:" for cls in classes)

        def pages(*names):
            return tuple(f"{cls.__prefix__}:{name}:" for cls in (calls.PageEnter, calls.PageBack) for name in names)

        _rights = {
            # авто-подтверждение и ЧС с авто-возвратом закрывают сделки без кнопки — это тоже «сделки»
            "deals": (
                {
                    "switch_auto_complete_deals_enabled", "switch_auto_complete_deals_all",
                    "enter_new_included_complete_deal_items", "enter_new_excluded_complete_deal_items",
                    "switch_blacklist_auto_refund", "add_chat_to_blacklist", "remove_chat_from_blacklist", "add_new_blacklist_user",
                    "remove_blacklist_user", "confirm_removing_blacklist_user", "enter_new_blacklist_user"
                },
                prefixes(
                    calls.RememberDealId, calls.FastChangeDealStatus, calls.ChangeDealStatus, calls.ApplyDealStatus,
                    calls.DeleteIncludedCompleteDeal, calls.DeleteExcludedCompleteDeal
                ),
                set(states.CompleteDealsStates.__all_states_names__) | set(states.BlacklistStates.__all_states_names__)
            ),
            # авто-поднятие и восстановление с премиумом списывают деньги сами — те же права, что у кнопки
            "paid": (
                {
                    "confirm_raise_item", "sel_item_pr_status", "bump_items", "confirm_bump_items",
                    "switch_auto_bump_items_enabled", "switch_auto_bump_items_mode", "switch_auto_bump_items_all",
                    "switch_auto_bump_items_night_enabled", "enter_auto_bump_items_interval", "enter_auto_bump_items_position",
                    "enter_auto_bump_items_cooldown", "enter_auto_bump_items_night_interval", "enter_auto_bump_items_night_position",
                    "enter_auto_bump_items_night_time_from", "enter_auto_bump_items_night_time_to",
                    "enter_new_included_bump_items", "enter_new_excluded_bump_items",
                    "switch_auto_restore_items_sold", "switch_auto_restore_items_expired", "switch_auto_restore_items_all",
                    "switch_auto_restore_items_free", "switch_auto_restore_items_premium", "switch_auto_restore_items_publish_status",
                    "switch_auto_restore_items_recreate", "enter_new_included_restore_items", "enter_new_excluded_restore_items"
                },
                prefixes(
                    calls.PublishItem, calls.IncreaseItemPriority, calls.ConfirmPublishItem,
                    calls.DeleteIncludedBumpItem, calls.DeleteExcludedBumpItem,
                    calls.DeleteIncludedRestoreItem, calls.DeleteExcludedRestoreItem
                ),
                set(states.BumpItemsStates.__all_states_names__) | set(states.RestoreItemsStates.__all_states_names__)
            ),
            "items": ({"confirm_delete_item"}, prefixes(calls.DeleteItem), set()),
            "deliveries": (
                {
                    "add_new_auto_delivery", "confirm_deleting_auto_delivery", "delete_auto_delivery", "switch_auto_delivery_piece",
                    "enter_new_auto_delivery_items", "enter_auto_delivery_items", "enter_auto_delivery_message", "enter_auto_delivery_goods_add",
                    "add_new_data_replacement", "confirm_deleting_data_replacement", "delete_data_replacement", "switch_data_replacement_enabled",
                    "enter_new_data_replacement_items", "enter_data_replacement_items", "enter_data_replacement_separator",
                    "enter_data_replacement_values_add"
                },
                prefixes(
                    calls.AutoDeliveriesPagination, calls.AutoDeliveryPage, calls.DelivGoodsPagination, calls.DeleteDelivGood,
                    calls.SetNewDelivPiece, calls.DataReplacementsPagination, calls.DataReplacementPage,
                    calls.DataReplacementValuesPagination, calls.DeleteDataReplacementValue
                ) + pages("auto_deliveries", "deliv_goods", "data_replacements", "data_replacement_values"),
                set(states.AutoDeliveriesStates.__all_states_names__) | set(states.DataReplacementStates.__all_states_names__)
            ),
            "profile": (
                {
                    calls.MenuNavigation(to="profile").pack(), "transactions_filter", "enter_transactions_filter_min_value",
                    "enter_transactions_filter_max_value", "enter_transactions_filter_from_date", "enter_transactions_filter_to_date"
                },
                prefixes(calls.TransactionsPagination, calls.TransactionPage, calls.ChangeTransactionsFilter) + pages("transactions"),
                {s.state for s in (
                    states.ActionsStates.waiting_for_trans_min_value, states.ActionsStates.waiting_for_trans_max_value,
                    states.ActionsStates.waiting_for_trans_from_date, states.ActionsStates.waiting_for_trans_to_date
                )}
            ),
        }
    return _rights


def right_of(data: str | None = None, raw_state: str | None = None) -> str | None:
    for right, (exact, prefixes, rule_states) in _rights_rules().items():
        if data and (data in exact or data.startswith(prefixes)):
            return right
        if raw_state and raw_state in rule_states:
            return right
    return None


def group_rights(chat_id) -> dict:
    try:
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        return {}
    chat = next((chat for chat in get_signed_chats() if chat["id"] == chat_id), None)
    return dict((chat or {}).get("rights") or {})


def set_group_right(chat_id: int, right: str, enabled: bool) -> bool:
    if right not in GROUP_RIGHTS:
        return False
    with sett.edit("config") as config:
        chat = next((chat for chat in config["telegram"]["bot"].get("signed_chats") or [] if chat["id"] == chat_id), None)
        if chat is None:
            return False
        chat.setdefault("rights", {})[right] = bool(enabled)
    return True


def is_right_denied(event, raw_state: str | None = None) -> bool:
    # владелец в группе может всё, что разрешено в группе вообще; участнику — только включённые категории
    from aiogram.types import CallbackQuery

    if is_private(event) or is_owner(event):
        return False
    if isinstance(event, CallbackQuery):
        right = right_of(event.data) # стейт общий на группу — кнопку судим только по ней самой
    elif command_name(getattr(event, "text", None)) is not None:
        return False # /start и прочие команды выводят из любого ввода
    else:
        right = right_of(raw_state=raw_state)
    chat = event_chat(event)
    return right is not None and not group_rights(chat.id if chat else None).get(right)


def is_owner_only_data(data: str | None) -> bool:
    exact, prefixes, _ = _owner_only_rules()
    return bool(data) and (data in exact or data.startswith(prefixes))


def hidden_in_group(chat_id, data: str | None) -> bool:
    # в группе меню общее: кнопки, которые участнику всё равно ответят «🔒», не показываем
    if not data:
        return False
    if is_owner_only_data(data):
        return True
    right = right_of(data)
    return right is not None and not group_rights(chat_id).get(right)


def can_pass(event, raw_state: str | None = None) -> bool:
    if is_owner_only(event, raw_state):
        return is_owner(event) and is_private(event)
    if is_right_denied(event, raw_state):
        return False
    return has_access(event) or is_public(event, raw_state)


# кнопки, которые сами несут, что открыть (раздел, страница, id из уведомления), — не зависят от стейта и работают с любого меню.
# Список явный: кнопка, берущая из стейта индекс или объект (товары авто-выдачи, шаблоны по сделке), сюда не попадает
MENU_ENTRIES = (
    "MenuNavigation", "MenuSection", "PlaceholdersNavigation", "StatsNavigation", "SettingsNavigation",
    "BotSettingsNavigation", "ItemsSettingsNavigation",
    "RememberChatId", "RememberDealId", "AccessRequest", "BootErrorFile", "BootModuleDisable", "ModuleCheckAction", "PageEnter",
    "FastSendFastReply", "SendFastReply", "FastChangeDealStatus",
    "ModulesPagination", "SignedUsersPagination", "SignedChatsPagination",
    "IncludedRestoreItemsPagination", "ExcludedRestoreItemsPagination", "IncludedCompleteDealsPagination",
    "ExcludedCompleteDealsPagination", "IncludedBumpItemsPagination", "ExcludedBumpItemsPagination",
    "BumpItemsPositionsPagination", "CustomCommandsPagination", "BlacklistPagination", "AutoDeliveriesPagination",
    "MessagesPagination", "DataReplacementsPagination", "FastRepliesPagination", "FastSelFastReplyPagination",
    "SelFastReplyPagination", "ChatsPagination", "DealsPagination", "ItemsPagination", "TransactionsPagination",
    "ReviewsPagination", "ReleasesPagination",
    "SignedChatPage", "ToggleGroupRight",
    "ModulePage", "MessagePage", "CustomCommandPage", "BlacklistUserPage", "AutoDeliveryPage", "DataReplacementPage",
    "ChatPage", "DealPage", "ItemPage", "TransactionPage", "ReviewPage", "ReleasePage",
)
MENU_ENTRY_CALLBACKS = PUBLIC_CALLBACKS + (
    "install_update", "restart_bot", "module_check_restart", "setup_open", "session_cookies", "session_cookies_cancel",
    "session_api_key", "remind_api_key"
)

_menu_entry = None


def is_menu_entry(data: str | None) -> bool:
    global _menu_entry
    if _menu_entry is None:
        from tgbot import callback_datas as calls
        _menu_entry = tuple(f"{getattr(calls, name).__prefix__}:" for name in MENU_ENTRIES)
    return bool(data) and (data in MENU_ENTRY_CALLBACKS or data.startswith(_menu_entry))


def private_module_commands() -> set[str]:
    from core.modules import get_modules
    return {module.meta.name for module in get_modules() if not module.meta.group_access}


def add_signed_chat(chat_id: int, title: str, added_by: int) -> bool:
    with sett.edit("config") as config:
        chats = config["telegram"]["bot"].setdefault("signed_chats", [])
        if any(chat["id"] == chat_id for chat in chats):
            return False
        chats.append({"id": chat_id, "title": title, "added_by": added_by})
    return True


def revoke_chat(chat_id: int) -> bool:
    with sett.edit("config") as config:
        chats = config["telegram"]["bot"].get("signed_chats") or []
        left = [chat for chat in chats if chat["id"] != chat_id]
        notifications = config["playerok"]["notifications"]
        if str(notifications["chat_id"]) == str(chat_id):
            notifications["chat_id"] = "" # уведомления вернутся владельцам в личку
        config["telegram"]["bot"]["signed_chats"] = left
    return len(left) != len(chats)


def is_recently_migrated(chat_id: int, window: int = 120) -> bool:
    return any(chat["id"] == chat_id and time.time() - chat.get("migrated_at", 0) < window for chat in get_signed_chats())


def chats_added_by(user_id: int) -> list[int]:
    return [chat["id"] for chat in get_signed_chats() if chat.get("added_by") == user_id]


def migrate_chat(old_id: int, new_id: int) -> bool:
    # группа стала супергруппой — у неё новый id, доверие и чат уведомлений переезжают за ней
    changed = False
    with sett.edit("config") as config:
        chats = config["telegram"]["bot"].get("signed_chats") or []
        if any(chat["id"] == old_id for chat in chats):
            if any(chat["id"] == new_id for chat in chats):
                chats = [chat for chat in chats if chat["id"] != old_id]
            else:
                for chat in chats:
                    if chat["id"] == old_id:
                        chat["id"] = new_id
                        chat["migrated_at"] = time.time() # вступление в новый чат может прийти от не-владельца — это не повод выходить
            config["telegram"]["bot"]["signed_chats"] = chats
            changed = True
        notifications = config["playerok"]["notifications"]
        if str(notifications["chat_id"]) == str(old_id):
            notifications["chat_id"] = str(new_id) # в конфиге строка: restore_config откатит int на дефолт
            changed = True
    return changed


def add_signed_user(user_id: int) -> bool:
    with sett.edit("config") as config:
        users = config["telegram"]["bot"]["signed_users"]
        if user_id in users:
            return False
        users.append(user_id)
    forget_request(user_id)
    data.set("owner_link", {}, SYSTEM_DATA) # владелец появился — ссылка больше не нужна, даже если вошли старым паролем
    return True


def get_owner_code() -> str:
    # код лежит в файле, а не в памяти: ссылку печатает `pluniversal setup`, а принимает уже запущенный сервис
    os.makedirs(os.path.dirname(OWNER_LINK.path), exist_ok=True)
    with data.edit("owner_link", SYSTEM_DATA) as link:
        if not link.get("code"):
            link["code"] = secrets.token_urlsafe(16)
        return link["code"]


def get_owner_link(bot_username: str) -> str:
    return f"https://t.me/{bot_username}?start={OWNER_PREFIX}{get_owner_code()}"


_claim_lock = threading.Lock()


def claim_owner(user_id: int, code: str) -> bool:
    # код одноразовый: двое с одной ссылкой одновременно владельцами не станут
    with _claim_lock:
        if get_signed_users():
            return False
        link = data.get("owner_link", SYSTEM_DATA) or {}
        if not link.get("code") or not secrets.compare_digest(str(link["code"]).encode(), (code or "").encode()):
            return False
        add_signed_user(user_id) # код гасит он, уже после записи владельца: не записался — ссылка работает дальше
        return True


def is_legacy_password_login() -> bool:
    # бот настроили паролем на старой версии, но в ТГ так никто и не вошёл — пароль срабатывает один раз как ключ владельца
    config = sett.get("config")
    return not config["telegram"]["bot"]["signed_users"] and bool(config["telegram"]["bot"]["password"])


def requests_enabled() -> bool:
    return bool(sett.get("config")["telegram"]["bot"].get("access_requests", True))


def set_requests_enabled(enabled: bool):
    with sett.edit("config") as config:
        config["telegram"]["bot"]["access_requests"] = bool(enabled)


def _get_requests() -> dict:
    now = time.time()
    requests = data.get("access_requests", SYSTEM_DATA) or {}
    return {k: v for k, v in requests.items() if now - v.get("time", 0) < REQUEST_COOLDOWN}


def get_request(user_id: int) -> dict | None:
    return _get_requests().get(str(user_id))


def can_request_access(user_id: int) -> bool:
    return get_request(user_id) is None


def _drop_expired(requests: dict):
    now = time.time()
    for key in [k for k, v in requests.items() if now - v.get("time", 0) >= REQUEST_COOLDOWN]:
        del requests[key]


def remember_request(user_id: int, username: str | None, name: str | None) -> bool:
    # проверка кулдауна и запись — одним edit: два /start подряд не разошлют владельцам два запроса
    with data.edit("access_requests", SYSTEM_DATA) as requests:
        _drop_expired(requests)
        if str(user_id) in requests:
            return False
        requests[str(user_id)] = {"time": time.time(), "username": username, "name": name}
        return True


def forget_request(user_id: int):
    with data.edit("access_requests", SYSTEM_DATA) as requests:
        _drop_expired(requests)
        requests.pop(str(user_id), None)
