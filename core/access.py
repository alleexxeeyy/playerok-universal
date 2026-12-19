import os
import time
import secrets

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
            "enter_cookies", "enter_user_agent", "session_cookies", "session_cookies_cancel",
            "enter_pl_proxy", "enter_tg_proxy", "enter_tg_custom_api_url", "enter_requests_timeout",
            "clean_pl_proxy", "clean_tg_proxy", "clean_tg_custom_api_url",
            "confirm_withdrawal", "request_withdrawal", "switch_auto_withdrawal_enabled",
            "enter_auto_withdrawal_interval", "enter_usdt_address",
            "enter_notifications_chat_id", "clean_notifications_chat_id",
            "enter_logs_max_file_size", "select_logs_file_lines",
            "export_main_config", "export_all_configs", "export_full_configs", "make_config_backup",
            "send_config_file", "import_config_keep_secrets", "import_config_take_secrets", "import_config_cancel",
            "send_module_file", "module_check_restart", "reload_module", "switch_module_enabled",
            "add_signed_user_id", "pick_signed_user",
            "restart_bot", "install_update", "switch_updates_auto_update", "switch_updates_notify"
        }
        prefixes = tuple(f"{cls.__prefix__}:" for cls in (
            calls.SignedUsersPagination, calls.DeleteSignedUser, calls.AccessRequest,
            calls.SignedChatsPagination, calls.DeleteSignedChat,
            calls.BankCardsPagination, calls.SbpBanksPagination, calls.SelectBankCard, calls.SelectSbpBank,
            calls.ModulesPagination, calls.ModulePage, calls.ModuleCheckAction,
            calls.BootModuleDisable, calls.BootErrorFile, calls.SendLogsFile
        )) + tuple(
            f"{cls.__prefix__}:{to}:" for cls in (calls.PageEnter, calls.PageBack)
            for to in ("signed_users", "signed_chats", "modules", "bank_cards", "sbp_banks")
        ) + ("modimp_", "setup_")
        st = {
            states.SystemStates.waiting_for_access_confirm, states.SystemStates.waiting_for_signed_user_id,
            states.SystemStates.waiting_for_shared_user,
            states.SettingsStates.waiting_for_cookies, states.SettingsStates.waiting_for_session_cookies,
            states.SettingsStates.waiting_for_user_agent, states.SettingsStates.waiting_for_requests_timeout,
            states.SettingsStates.waiting_for_pl_proxy, states.SettingsStates.waiting_for_tg_proxy,
            states.SettingsStates.waiting_for_tg_custom_api_url,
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

    exact, prefixes, owner_states = _owner_only_rules()
    if isinstance(event, CallbackQuery):
        data = event.data or ""
        return data in exact or data.startswith(prefixes)
    return raw_state in owner_states or command_name(getattr(event, "text", None)) in OWNER_COMMANDS


def can_pass(event, raw_state: str | None = None) -> bool:
    if is_owner_only(event, raw_state):
        return is_owner(event) and is_private(event)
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
    "ModulePage", "MessagePage", "CustomCommandPage", "BlacklistUserPage", "AutoDeliveryPage", "DataReplacementPage",
    "ChatPage", "DealPage", "ItemPage", "TransactionPage", "ReviewPage", "ReleasePage",
)
MENU_ENTRY_CALLBACKS = PUBLIC_CALLBACKS + (
    "install_update", "restart_bot", "module_check_restart", "setup_open", "session_cookies", "session_cookies_cancel"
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


def claim_owner(user_id: int, code: str) -> bool:
    if get_signed_users():
        return False
    # код одноразовый: двое с одной ссылкой одновременно владельцами не станут
    with data.edit("owner_link", SYSTEM_DATA) as link:
        if not link.get("code") or not secrets.compare_digest(link["code"].encode(), (code or "").encode()):
            return False
        link.clear()
    add_signed_user(user_id)
    return True


def is_legacy_password_login() -> bool:
    # бот настроили паролем на старой версии, но в ТГ так никто и не вошёл — пароль срабатывает один раз как ключ владельца
    config = sett.get("config")
    return not config["telegram"]["bot"]["signed_users"] and bool(config["telegram"]["bot"]["password"])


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


def remember_request(user_id: int, username: str | None, name: str | None):
    with data.edit("access_requests", SYSTEM_DATA) as requests:
        _drop_expired(requests)
        requests[str(user_id)] = {"time": time.time(), "username": username, "name": name}


def forget_request(user_id: int):
    with data.edit("access_requests", SYSTEM_DATA) as requests:
        _drop_expired(requests)
        requests.pop(str(user_id), None)
