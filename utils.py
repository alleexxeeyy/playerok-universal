import os
import glob
import asyncio
import time
import pytz
import re
import sys
import base64
import string
import queue
import logging
import requests
from html import escape
from threading import Thread, Lock
from urllib.parse import urlparse, unquote, quote
from logging import getLogger
from colorama import Fore
from datetime import date, datetime, timedelta, timezone
from collections import Counter

from playerokapi.account import Account
from playerokapi.errors import BotCheckError, HTTPError, UnauthorizedError

from settings import Settings as sett
from core.storage import store, StorageWriteError
from core.proxy import is_proxy_valid, normalize_proxy, mask_proxy, mask_host, parse_proxy, requests_proxies
from core.text import mask_secrets
from data import Data as data


logger = getLogger("universal")


def strip_html(text):
    return re.sub(r'<[^>]+>', '', text or '')


def escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def parse_date(date_str: str) -> datetime | None:
    formats = ["%d.%m.%Y", "%d.%m.%y"] # strptime и так принимает 1.2.2025 — %-d он не понимает
    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue
    return None


def get_event_next_time(last_time, interval):
    from core.schedule import to_timestamp
    last_time = to_timestamp(last_time)
    return datetime.fromtimestamp(last_time + interval) if last_time is not None else datetime.now()


def parse_day_time(text: str) -> str | None:
    text = (text or "").strip()

    match = re.fullmatch(r"(\d{1,2})\s*[:.,\-]\s*(\d{1,2})", text)
    if match:
        hours, minutes = int(match.group(1)), int(match.group(2))
    elif text.isdigit() and len(text) in (3, 4):
        hours, minutes = int(text[:-2]), int(text[-2:])
    elif text.isdigit() and len(text) <= 2:
        hours, minutes = int(text), 0
    else:
        return None

    if hours > 23 or minutes > 59:
        return None
    return f"{hours:02d}:{minutes:02d}"


def is_night_time(time_from: str, time_to: str, now: datetime | None = None) -> bool:
    start = parse_day_time(time_from)
    end = parse_day_time(time_to)
    if not start or not end or start == end:
        return False

    current = (now or datetime.now()).strftime("%H:%M")
    if start < end:
        return start <= current < end
    return current >= start or current < end


def get_next_day_time(time_str: str, now: datetime | None = None) -> datetime | None:
    parsed = parse_day_time(time_str)
    if not parsed:
        return None

    now = now or datetime.now()
    hours, minutes = (int(part) for part in parsed.split(":"))
    next_time = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    if next_time <= now:
        next_time += timedelta(days=1)
    return next_time


def is_bump_night_now(config: dict, now: datetime | None = None) -> bool:
    night = config["playerok"]["auto_bump_items"]["night"]
    return bool(night["enabled"]) and is_night_time(night["time_from"], night["time_to"], now)


def get_current_bump_interval(config: dict, now: datetime | None = None) -> int:
    if is_bump_night_now(config, now):
        return config["playerok"]["auto_bump_items"]["night"]["interval"] or 0
    return config["playerok"]["auto_bump_items"]["interval"] or 0


def get_current_bump_position(config: dict, now: datetime | None = None) -> int:
    if is_bump_night_now(config, now):
        return config["playerok"]["auto_bump_items"]["night"]["position"] or 0
    return config["playerok"]["auto_bump_items"]["position"] or 0


def get_bump_next_switch(config: dict, now: datetime) -> datetime | None:
    night = config["playerok"]["auto_bump_items"]["night"]
    if not night["enabled"]:
        return None

    if is_bump_night_now(config, now):
        return get_next_day_time(night["time_to"], now)
    return get_next_day_time(night["time_from"], now)


def get_bump_next_time(config: dict, last_time: float | str | None, now: datetime | None = None) -> datetime | None:
    from core.schedule import to_timestamp
    now = now or datetime.now()
    last_time = to_timestamp(last_time)
    last_time = datetime.fromtimestamp(last_time) if last_time is not None else datetime.min

    cursor = now
    for _ in range(1000):
        interval = get_current_bump_interval(config, cursor)
        due = max(last_time + timedelta(seconds=interval), cursor) if interval else None
        switch = get_bump_next_switch(config, cursor)

        if due and (not switch or due < switch):
            return due
        if not switch:
            return None
        cursor = switch
    return None


def get_tg_log_chats():
    config = sett.get("config")
    chat_id = config["playerok"]["notifications"]["chat_id"]

    if not chat_id:
        return config["telegram"]["bot"]["signed_users"]
    else:
        return [chat_id]


def github_str_to_dt(date_str: str) -> datetime:
    return datetime.fromisoformat(
        date_str.replace("Z", "+00:00")
    ).replace(tzinfo=timezone.utc).astimezone(
        pytz.timezone("Europe/Moscow")
    )


def is_cookies_valid(cookie_str: str) -> bool:
    if not cookie_str or "=" not in cookie_str:
        return False

    parts = cookie_str.split(";")

    for part in parts:
        part = part.strip()
        if not part: # Header String часто копируют с ";" в конце
            continue
        if "=" not in part:
            return False

        key, value = part.split("=", 1)

        if not key.strip():
            return False

    return True


def is_token_valid(token: str) -> bool:
    if not re.match(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$", token):
        return False
    try:
        header, payload, signature = token.split('.')
        for part in (header, payload, signature):
            padding = '=' * (-len(part) % 4)
            base64.urlsafe_b64decode(part + padding)
        return True
    except Exception:
        return False


def is_user_agent_valid(ua: str) -> bool:
    if not ua or not (10 <= len(ua) <= 512) or "plk_" in ua: # ключ прислали не туда — на экран ему нельзя
        return False
    allowed_chars = string.ascii_letters + string.digits + string.punctuation + ' '
    return all(c in allowed_chars for c in ua)


def is_proxy_working(proxy: str, test_url="https://playerok.com", timeout=30) -> bool:
    try:
        response = requests.get(test_url, proxies=requests_proxies(proxy), timeout=timeout)
        return response.status_code < 404
    except Exception:
        return False


def is_tg_token_valid(token: str) -> bool:
    pattern = r'^\d{7,12}:[A-Za-z0-9_-]{35}$'
    return bool(re.match(pattern, token))


def is_url_valid(url):
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except Exception:
        return False


def is_password_valid(password: str) -> bool:
    if len(password) < 6 or len(password) > 64:
        return False
    common_passwords = {
        "123456", "1234567", "12345678", "123456789", "password", "qwerty",
        "admin", "123123", "111111", "abc123", "letmein", "welcome",
        "monkey", "login", "root", "pass", "test", "000000", "user",
        "qwerty123", "iloveyou"
    }
    if password.lower() in common_passwords:
        return False
    return True


ITEM_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
ITEM_SLUG_RE = re.compile(r"^[^\s/\\]{1,200}$")
ITEM_REFS_LIMIT = 50
ITEM_REFS_DELAY = 0.34
BINDING_SETTINGS = (
    "auto_deliveries",
    "data_replacement",
    "auto_bump_items",
    "auto_restore_items",
    "auto_complete_deals"
)
MODULES_DIRS = ("modules", "modules_off", "modules_clients")


def parse_item_ref(text: str) -> tuple[str, str]:
    ref = (text or "").strip()
    if not ref:
        raise Exception("пустая строка")

    if "/" in ref or "playerok.com" in ref.lower():
        parsed = urlparse(ref if "://" in ref else f"https://{ref}")
        host = (parsed.netloc or "").split("@")[-1].split(":")[0].lower()
        if host.startswith("www."):
            host = host[4:]
        if host != "playerok.com":
            raise Exception("ссылка не с playerok.com")

        parts = [part for part in (parsed.path or "").split("/") if part]
        if len(parts) < 2 or parts[-2] not in ("products", "product"):
            raise Exception("в ссылке нет пути /products/")
        ref = unquote(parts[-1])

    if ITEM_UUID_RE.match(ref):
        return "id", ref.lower()
    if ITEM_SLUG_RE.match(ref):
        return "slug", ref
    raise Exception("не похоже ни на ссылку, ни на slug, ни на ID")


def resolve_item_ref(account, text: str) -> dict:
    # account — клиент 2.0 (ThreadsafeClient) или Account 1.x: нужны get_item и id
    kind, value = parse_item_ref(text)

    try:
        item = account.get_item(**{kind: value})
    except Exception as e:
        raise Exception(f"не удалось получить товар ({e})")
    if not item:
        raise Exception("товар не найден")

    owner_id = getattr(getattr(item, "user", None), "id", None)
    if not owner_id or not account.id:
        raise Exception("не удалось определить владельца товара")
    if owner_id != account.id:
        raise Exception("это не ваш товар")

    return {
        "id": item.id,
        "slug": item.slug,
        "name": item.name or item.slug or item.id
    }


def resolve_item_refs(
    account,
    lines: list[str],
    limit: int = ITEM_REFS_LIMIT,
    delay: float = ITEM_REFS_DELAY
) -> tuple[list[dict], list[str]]:
    refs = [line.strip() for line in (lines or []) if line.strip()]
    if not refs:
        raise Exception("❌ Не удалось извлечь ни одной ссылки на товар")
    if len(refs) > limit:
        raise Exception(f"❌ За один раз можно добавить не больше <b>{limit}</b> товаров")

    resolved, errors = [], []
    for i, ref in enumerate(refs):
        if i:
            time.sleep(delay)
        try:
            item = resolve_item_ref(account, ref)
        except Exception as e:
            errors.append(f"{escape_html(ref[:64])} — {escape_html(str(e))}")
            continue

        if any(r["id"] == item["id"] for r in resolved):
            errors.append(f"{escape_html(ref[:64])} — указан дважды")
            continue
        resolved.append(item)

    return resolved, errors


def normalize_binding(entry) -> dict:
    if isinstance(entry, dict):
        return entry
    if isinstance(entry, list):
        return {"keyphrases": [str(phrase) for phrase in entry]}
    return {}


def binding_items(entry) -> list[dict]:
    items = normalize_binding(entry).get("items")
    if not isinstance(items, list):
        return []
    return [bound for bound in items if isinstance(bound, dict)]


def binding_phrases(entry) -> list[str]:
    phrases = normalize_binding(entry).get("keyphrases")
    if not isinstance(phrases, list):
        return []
    return [str(phrase) for phrase in phrases if phrase]


def item_matches_binding(item, entry) -> bool:
    item_id = getattr(item, "id", None)
    item_slug = getattr(item, "slug", None)
    for bound in binding_items(entry):
        if item_id and bound.get("id") == item_id:
            return True
        if item_slug and bound.get("slug") == item_slug:
            return True

    name = (getattr(item, "name", None) or "").lower()
    if name:
        for phrase in binding_phrases(entry):
            if phrase.lower() in name:
                return True
    return False


def item_matches_any_binding(item, entries: list) -> bool:
    return any(item_matches_binding(item, entry) for entry in (entries or []))


def collect_binding_ids(entries: list) -> set:
    return {
        bound.get("id")
        for entry in (entries or [])
        for bound in binding_items(entry)
        if bound.get("id")
    }


def split_new_items(items: list[dict], entries: list) -> tuple[list[dict], list[str]]:
    existing = collect_binding_ids(entries)
    fresh, dupes = [], []

    for item in items:
        if item.get("id") in existing:
            name = item.get("name") or item.get("slug") or item.get("id")
            dupes.append(f"{escape_html(str(name))} — уже добавлен")
            continue
        fresh.append(item)
        existing.add(item.get("id"))

    return fresh, dupes


def item_url(bound: dict) -> str | None:
    slug = (bound or {}).get("slug")
    if not slug:
        return None
    # slug бывает кириллическим — в кнопку-ссылку такой URL нужно отдавать закодированным
    return f"https://playerok.com/products/{quote(str(slug), safe='')}"


def binding_links(entry, empty: str = "❌ Не указано") -> str:
    parts = []
    for bound in binding_items(entry):
        name = str(bound.get("name") or bound.get("slug") or bound.get("id") or "").strip()
        if not name:
            continue
        url = item_url(bound)
        parts.append(f'<a href="{url}">{escape_html(name)}</a>' if url else escape_html(name))
    if parts:
        return ", ".join(parts)

    phrases = binding_phrases(entry)
    if phrases:
        return "🔑 " + escape_html(", ".join(phrases))
    return empty


def binding_single_url(entry) -> str | None:
    items = binding_items(entry)
    if len(items) != 1:
        return None
    return item_url(items[0])


def binding_key(entry) -> tuple:
    entry = normalize_binding(entry)
    ids = tuple(sorted(
        str(bound.get("id") or bound.get("slug") or "")
        for bound in binding_items(entry)
    ))
    phrases = tuple(sorted(phrase.lower() for phrase in binding_phrases(entry)))
    return ids, phrases


def binding_title(entry, empty: str = "❌ Не указано") -> str:
    names = [
        (bound.get("name") or bound.get("slug") or bound.get("id") or "").strip()
        for bound in binding_items(entry)
    ]
    names = [name for name in names if name]
    if names:
        return ", ".join(names)

    phrases = binding_phrases(entry)
    if phrases:
        return "🔑 " + ", ".join(phrases)
    return empty


def _binding_keys(entry) -> set:
    keys = set()
    for bound in binding_items(entry):
        if bound.get("id"): keys.add(("id", bound["id"]))
        if bound.get("slug"): keys.add(("slug", bound["slug"]))
    return keys


def bindings_overlap(a, b) -> bool:
    if _binding_keys(a) & _binding_keys(b):
        return True
    names_a = [str(bound["name"]).lower() for bound in binding_items(a) if bound.get("name")]
    names_b = [str(bound["name"]).lower() for bound in binding_items(b) if bound.get("name")]
    phrases_a = [phrase.lower() for phrase in binding_phrases(a)]
    phrases_b = [phrase.lower() for phrase in binding_phrases(b)]
    if any(phrase in name for phrase in phrases_b for name in names_a):
        return True
    if any(phrase in name for phrase in phrases_a for name in names_b):
        return True
    # фраза внутри другой фразы — любой товар со второй попадёт под обе
    return any(pa in pb or pb in pa for pa in phrases_a for pb in phrases_b)


def piece_delivery_conflicts(entry, entries: list, skip: int | None = None) -> list[int]:
    # у товара одна поштучная выдача, иначе покупатель получит по товару из каждой
    return [
        index for index, other in enumerate(entries or [])
        if index != skip
        and isinstance(other, dict)
        and other.get("piece", False)
        and bindings_overlap(entry, other)
    ]


def piece_conflict_text(entries: list, conflicts: list[int]) -> str:
    title = binding_title(entries[conflicts[0]])
    if len(title) > 60:
        title = title[:57] + "..."
    more = f" и ещё в {len(conflicts) - 1}" if len(conflicts) > 1 else ""
    return (
        f"Товар уже выдаётся поштучно в авто-выдаче «{title}»{more}. "
        f"У одного товара может быть только одна поштучная авто-выдача"
    )


def _rebind_in_obj(obj, old_id: str, new: dict) -> int:
    changed = 0
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "items" and isinstance(value, list):
                # список items бывает и списком привязок (аккаунты autosteamoffline),
                # поэтому не-товары обходим дальше вглубь
                for bound in value:
                    if isinstance(bound, dict) and bound.get("id") == old_id:
                        bound.update(new)
                        changed += 1
                        continue
                    changed += _rebind_in_obj(bound, old_id, new)
                continue
            changed += _rebind_in_obj(value, old_id, new)
    elif isinstance(obj, list):
        for value in obj:
            changed += _rebind_in_obj(value, old_id, new)
    return changed


def rebind_item(old_id: str, new: dict) -> int:
    new_id = (new or {}).get("id")
    if not old_id or not new_id or old_id == new_id:
        return 0

    payload = {"id": new_id}
    if new.get("slug"):
        payload["slug"] = new["slug"]
    if new.get("name"):
        payload["name"] = new["name"]
    changed = 0

    for name in BINDING_SETTINGS:
        try:
            with sett.edit(name) as settings:
                changed += _rebind_in_obj(settings, old_id, payload)
        except Exception as e:
            logger.error(
                f"{Fore.LIGHTRED_EX}Не удалось перепривязать товар в настройке "
                f"{Fore.WHITE}{name}{Fore.LIGHTRED_EX}: {Fore.WHITE}{e}"
            )

    root = os.path.dirname(os.path.abspath(__file__))
    for modules_dir in MODULES_DIRS:
        pattern = os.path.join(root, modules_dir, "*", "module_settings", "*.json")
        for path in glob.glob(pattern):
            try:
                with store.edit(path) as settings:
                    changed += _rebind_in_obj(settings, old_id, payload)
            except FileNotFoundError:
                continue
            except Exception as e:
                logger.error(
                    f"{Fore.LIGHTRED_EX}Не удалось перепривязать товар в {Fore.WHITE}{path}"
                    f"{Fore.LIGHTRED_EX}: {Fore.WHITE}{e}"
                )

    return changed



TG_RETRY_DELAYS = (10, 30, 60, 120, 300)
NOT_CONFIGURED_EXIT_DELAY = 60
_console_queue: queue.Queue | None = None

COOKIES_LAST_DAY = date(2027, 1, 31) # с 1 февраля Playerok пускает ботов только по API-ключу
KEY_REMINDER_DAILY_FROM = date(2027, 1, 24)
_API_KEY_RE = re.compile(r"plk_[A-Za-z0-9_-]{16,250}")


def parse_api_key(text: str) -> str | None:
    # ключ часто присылают с подписью или вместе с Bearer — берём сам ключ, если он в тексте один
    parts = re.split(r"[\s\"'`<>«»:;,!?=()\[\]{}]+", text or "")
    keys = {part.strip(".") for part in parts if _API_KEY_RE.fullmatch(part.strip("."))}
    return keys.pop() if len(keys) == 1 else None


def mask_api_key(key: str) -> str:
    return f"{key[:12]}***" if key else "" # эти же первые символы видны в списке ключей на сайте


def pl_login(api: dict, api_key: str = None) -> dict:
    api_key = api_key or api["api_key"]
    if api_key:
        return {"api_key": api_key}
    return {"cookies": api["cookies"], "user_agent": api["user_agent"] or None}


def moscow_today() -> date:
    return datetime.now(pytz.timezone("Europe/Moscow")).date()


def cookies_closed() -> bool:
    return moscow_today() > COOKIES_LAST_DAY


def works_by_api_key() -> bool:
    # запущенный бот держится за вход, с которым стартовал, а в конфиге уже может лежать новый
    from plbot.playerokbot import get_playerok_bot
    client = getattr(get_playerok_bot(), "client", None)
    return bool(client.api_key if client else sett.get("config")["playerok"]["api"]["api_key"])


def check_cookies(str_cookies: str) -> bool:
    if not is_cookies_valid(str_cookies):
        return False
    cookies = {
        c.split("=", 1)[0].strip(): c.split("=", 1)[1].strip() for c
        in str_cookies.split(";") if c.strip() and "=" in c
    }
    # при входе по новой схеме Playerok хватит и refresh: access бот получит сам
    return any(is_token_valid(cookies[name]) for name in ("token", "refresh") if cookies.get(name))


_pl_cookies_base: str | None = None # строка кук, с которой работает Account: заменять в конфиге можно только её


def save_pl_cookies(cookies: dict[str, str]):
    # Playerok продлил сессию и выдал новые токены — сохраняем, иначе после перезапуска бот начнёт со старых
    global _pl_cookies_base
    try:
        str_cookies = "; ".join(f"{k}={v}" for k, v in cookies.items())
        with sett.edit("config") as config:
            api = config["playerok"]["api"]
            if api["cookies"] != str_cookies and _pl_cookies_base is not None and api["cookies"] != _pl_cookies_base:
                return # пока бот работал, куки поменяли в Telegram — свои, от прошлой сессии, поверх не пишем
            api["cookies"] = str_cookies
            # базу двигаем внутри edit: иначе после сбоя записи или в соседнем потоке продление сочтут чужими куками
            _pl_cookies_base = str_cookies
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Не удалось сохранить обновлённые Cookie-данные Playerok: {Fore.WHITE}{e}")


_session_ended_lock = Lock()
_session_ended_for: str | None = None


def notify_pl_session_ended():
    # при запуске про куки и так скажет режим настройки — здесь только когда бот уже работает
    global _session_ended_for
    try:
        from core import startup
        from core.console import log_panel
        from plbot.playerokbot import get_playerok_bot

        client = getattr(get_playerok_bot(), "client", None)
        if startup.is_setup_mode() or not client:
            return

        by_key = bool(client.api_key)
        login = client.api_key or sett.get("config")["playerok"]["api"]["cookies"]
        with _session_ended_lock:
            if _session_ended_for == login:
                return
            _session_ended_for = login

        if by_key:
            log_panel(
                logger, "▲ API-ключ Playerok больше не работает",
                body="Playerok не принимает API-ключ бота — скорее всего, его срок закончился или его отозвали.\n"
                     f"{Fore.LIGHTWHITE_EX}Пришлите новый в Telegram боте — после этого бот перезапустится сам.",
                level=logging.WARNING, color="red"
            )
        else:
            log_panel(
                logger, "▲ Сессия Playerok закончилась",
                body=f"{cookies_refused_text()}.\n"
                     f"{Fore.LIGHTWHITE_EX}Пришлите API-ключ в Telegram боте — после этого бот перезапустится сам.",
                level=logging.WARNING, color="red"
            )
        # рассылка — в своём потоке: недоступный Telegram не должен держать поток, который работает с Playerok
        Thread(target=_send_session_ended, args=(login, by_key), daemon=True).start()
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Не удалось сообщить о закончившейся сессии Playerok: {Fore.WHITE}{e}")


def cookies_refused_text() -> str:
    if cookies_closed():
        return "Playerok больше не пускает ботов по Cookie-данным — нужен API-ключ"
    return "Playerok больше не принимает Cookie-данные бота — скорее всего, из аккаунта вышли на сайте"


def _send_session_ended(login: str, by_key: bool):
    global _session_ended_for
    from core import notify
    from tgbot import templates as templ

    sent = [notify.send_message(user_id, templ.session_ended_text(by_key), templ.session_ended_kb()) for user_id in notify.signed_users()]
    if not any(sent):
        with _session_ended_lock: # никому не дошло — повторим при следующей проверке аккаунта
            if _session_ended_for == login:
                _session_ended_for = None


def remind_api_key():
    from core import notify
    from core.console import log_panel
    from core.schedule import API_KEY_REMINDER, schedule
    from tgbot import templates as templ

    today = moscow_today()
    if sett.get("config")["playerok"]["api"]["api_key"] or today > COOKIES_LAST_DAY:
        return
    if not schedule.is_due(API_KEY_REMINDER, 86400 if today >= KEY_REMINDER_DAILY_FROM else 86400 * 7):
        return

    users = notify.signed_users()
    if users and not any([notify.send_message(user_id, templ.api_key_reminder_text(), templ.api_key_reminder_kb()) for user_id in users]):
        return # Telegram недоступен — попробуем через час
    schedule.mark_run(API_KEY_REMINDER)
    log_panel(
        logger, "🔑 Переведите бота на API-ключ Playerok",
        body=f"Вход по Cookie-данным работает до {COOKIES_LAST_DAY.strftime('%d.%m.%Y')} включительно, потом Playerok пустит бота только по API-ключу.\n"
             f"{Fore.LIGHTWHITE_EX}Выпустите ключ на playerok.com/api-keys и пришлите его в Telegram боте: Авторизация → API-ключ.",
        level=logging.WARNING
    )


def create_pl_account() -> Account:
    global _pl_cookies_base
    api = sett.get("config")["playerok"]["api"]
    _pl_cookies_base = api["cookies"]
    account = Account(
        **pl_login(api),
        requests_timeout=api["requests_timeout"],
        proxy=normalize_proxy(api["proxy"]) or None,
        on_cookies_update=_on_legacy_cookies_update,
        on_session_ended=notify_pl_session_ended
    )
    try:
        from core.gate import install_account_gate
        install_account_gate(account) # запросы старого Account и клиента 2.0 — по одному на аккаунт
    except Exception as e:
        logger.error(f"{Fore.LIGHTRED_EX}Не удалось подключить общий лимит запросов Playerok: {Fore.WHITE}{e}")
    return account


def _on_legacy_cookies_update(cookies: dict[str, str]):
    save_pl_cookies(cookies)
    # продлил старый Account — свежие токены и клиенту 2.0, чтобы он не продлевал сессию второй раз
    from plbot.playerokbot import PlayerokBot
    if PlayerokBot.client is not None:
        try: PlayerokBot.client.update_cookies(cookies)
        except Exception as e: logger.debug(f"Не удалось передать куки клиенту 2.0: {e}")


def probe_telegram(token: str, proxy: str = "", timeout: int = 15) -> tuple[str, str | None]:
    from core.notify import API_URL, proxies

    try:
        response = requests.get(
            f"{API_URL}/bot{token}/getMe",
            proxies=proxies(proxy),
            timeout=(5, timeout)
        )
        result = response.json()
    except Exception:
        return "network", None

    if result.get("ok") and result.get("result", {}).get("is_bot"):
        return "ok", result["result"].get("username")
    if result.get("error_code") == 401:
        return "unauthorized", None
    return "network", None


def connect_telegram(token: str) -> tuple[str, str | None, str | None]:
    configured = sett.get("config")["telegram"]["api"]["proxy"]
    candidates = [configured, ""] if configured else [""]

    unauthorized = False
    for proxy in candidates:
        status, username = probe_telegram(token, proxy)
        if status == "ok":
            return status, username, proxy
        # 401 мог отдать и кривой прокси — токен считаем мёртвым, только если ни одно подключение не прошло
        unauthorized = unauthorized or status == "unauthorized"
    return ("unauthorized" if unauthorized else "network"), None, None


def _exit_not_configured(reason: str):
    from core.console import print_panel
    print_panel(
        f"{Fore.LIGHTRED_EX}■ {reason}",
        f"Если бот стоит на сервере — подключитесь к нему и выполните: {Fore.CYAN}pluniversal setup{Fore.RESET}\n"
        f"Если на компьютере — запустите бота заново в окне консоли.",
        color="red", width=72
    )
    time.sleep(NOT_CONFIGURED_EXIT_DELAY) # иначе systemd перезапускает бота каждые 5 секунд
    sys.exit(1)


def _console_reader() -> queue.Queue:
    # ввод в отдельном потоке — автоповтор подключения не ждёт, пока юзер что-то напечатает
    global _console_queue
    if _console_queue is None:
        _console_queue = queue.Queue()

        def read():
            from core.console import hide_prompt
            while True:
                try:
                    line = input()
                except Exception as e: # EOF и пр. — пробрасываем в того, кто ждёт ввода, иначе он повиснет
                    _console_queue.put(e)
                    return
                hide_prompt(erase=False) # Enter уже перевёл строку — иначе следующий лог сотрёт введённое
                _console_queue.put(line)

        Thread(target=read, daemon=True).start()
    return _console_queue


def _read_console(timeout: float = None) -> str | None:
    from core.console import show_prompt, hide_prompt

    if _console_queue is None and timeout is None:
        show_prompt()
        try:
            return input().strip()
        finally:
            hide_prompt(erase=False)
    try:
        line = _console_reader().get_nowait() # ввели, пока бот подключался: строка уже на экране, приглашение не нужно
    except queue.Empty:
        show_prompt()
        try:
            line = _console_reader().get(timeout=timeout)
        except queue.Empty:
            return None # приглашение остаётся внизу: ввести можно и во время следующей попытки
    if isinstance(line, BaseException):
        raise line
    return line.strip()


def _ask_token() -> str:
    from core.console import print_panel, print_line

    while True:
        print_panel(
            f"{Fore.CYAN}🔑 Введите токен Telegram бота",
            f"Бота нужно создать у @BotFather (https://t.me/BotFather).\n"
            f"Всё остальное — аккаунт Playerok, прокси, доступы — настраивается дальше в самом Telegram боте.\n\n"
            f"{Fore.LIGHTBLACK_EX}Пример: {Fore.RESET}7257913369:AAG2KjLL3-zvvfSQFSVhaTb4w7tR2iXsJXM",
            color="yellow", width=72
        )
        token = _read_console()

        if is_tg_token_valid(token):
            with sett.edit("config") as config:
                config["telegram"]["api"]["token"] = token
            print_line(f"{Fore.YELLOW}Токен Telegram бота сохранён в конфиг")
            return token
        print_line(f"{Fore.LIGHTRED_EX}Похоже, вы ввели некорректный токен — проверьте формат и попробуйте ещё раз", logging.ERROR)


def _apply_console_connection(text: str):
    if not text:
        return

    from core.console import print_line

    proxy = normalize_proxy(text)
    if is_proxy_valid(proxy):
        with sett.edit("config") as config:
            config["telegram"]["api"]["proxy"] = proxy
        print_line(f"{Fore.YELLOW}Прокси для Telegram сохранён в конфиг, проверяю подключение...")
        return

    print_line(f"{Fore.LIGHTRED_EX}Это не похоже на прокси (user:pass@ip:port) — проверяю подключение как есть...", logging.WARNING)


def _drop_custom_api_url():
    # URL Telegram API (Cloudflare Worker) больше не поддерживается — убираем его из старых конфигов
    url = None
    try:
        with sett.edit("config") as config:
            url = config["telegram"]["api"].pop("custom_api_url", None)
    except StorageWriteError:
        pass # store держит значение в памяти и сам повторит запись
    if url:
        _warn_custom_api_url_dropped()


def _warn_custom_api_url_dropped():
    from core import bootreport
    from core.console import print_line

    note = (
        "URL Telegram API (Cloudflare Worker) больше не поддерживается и убран из настроек. "
        "Если Telegram заблокирован, укажите прокси для Telegram"
    )
    bootreport.add_note(note)
    if logging.getLogger().handlers:
        logger.warning(f"{Fore.LIGHTYELLOW_EX}{note}")
    else: # `setup` из install.sh зовёт без логгера — иначе warning ещё раз вылезет сырым в stderr
        print_line(f"{Fore.LIGHTYELLOW_EX}{note}", logging.WARNING)


def configure_telegram() -> str:
    from core import notify, bootreport
    from core.console import print_line, print_panel, show_prompt, hide_prompt

    _drop_custom_api_url()
    tty = sys.stdin.isatty()
    attempt = 0

    while True:
        config = sett.get("config")
        token = config["telegram"]["api"]["token"]
        if not token:
            if not tty:
                _exit_not_configured("Бот не настроен: не указан токен Telegram бота.")
            token = _ask_token()

        status, username, proxy = connect_telegram(token)

        if status == "ok":
            hide_prompt() # подключились — приглашение ввести прокси больше не нужно
            notify.set_connection(proxy)
            if proxy != sett.get("config")["telegram"]["api"]["proxy"]:
                note = (
                    "Не отвечает прокси для Telegram — бот подключился к Telegram без него. "
                    "Замените его в настройках, иначе бот может потерять связь с Telegram"
                )
                logger.warning(f"{Fore.LIGHTYELLOW_EX}{note}")
                bootreport.add_note(note)
            logger.info(f"{Fore.LIGHTYELLOW_EX}Telegram бот @{username} успешно подключён.")
            if not logging.getLogger().handlers: # `setup` из install.sh зовёт без логгера — иначе юзер не увидит итог
                print_line(f"{Fore.LIGHTYELLOW_EX}Telegram бот @{username} успешно подключён")
            return username

        if status == "unauthorized":
            print_line(
                f"{Fore.LIGHTRED_EX}Telegram не принял токен бота — скорее всего, его отозвали или пересоздали в @BotFather",
                logging.ERROR
            )
            if not tty:
                _exit_not_configured("Укажите новый токен Telegram бота.")
            _ask_token() # старый токен не стираем, пока не введён новый
            attempt = 0
            continue

        delay = TG_RETRY_DELAYS[min(attempt, len(TG_RETRY_DELAYS) - 1)]
        attempt += 1
        print_line(
            f"{Fore.LIGHTRED_EX}Не удалось подключиться к Telegram{Fore.RESET} (попытка {attempt}) — повторю через {delay} сек. "
            f"{Fore.LIGHTBLACK_EX}Если вы в России — Telegram нужно подключать через прокси",
            logging.WARNING
        )
        if tty:
            print_panel(
                "✎ Можно не ждать",
                "Введите прокси для Telegram (user:pass@ip:port) и нажмите Enter",
                color="yellow"
            )
            text = _read_console(timeout=delay)
            if text is not None:
                _apply_console_connection(text)
                show_prompt() # пока проверяем введённое, можно ввести другое — и лог не встанет поверх набора
        else:
            time.sleep(delay)


def print_owner_link(bot_username: str):
    from core.access import get_signed_users, get_owner_link, is_legacy_password_login

    if get_signed_users():
        return

    from core.console import print_panel, flush_console

    link = get_owner_link(bot_username)
    body = (
        f"Перейдите по ссылке ниже и нажмите «Запустить» — бот запомнит вас как владельца.\n"
        f"{Fore.LIGHTBLACK_EX}Ссылка одноразовая. Дальше вся настройка — прямо в Telegram боте."
    )
    if is_legacy_password_login():
        body += f"\n{Fore.LIGHTBLACK_EX}Или войдите в бота со своим старым паролем — сработает один раз."
    # печатаем мимо логгера: latest.log пересылают разработчику, а по ссылке можно стать владельцем
    print_panel(f"{Fore.CYAN}🔗 Откройте Telegram бота", body, color="bright_cyan", width=80)
    flush_console() # консоль пишет свой поток — иначе ссылка встала бы над рамкой
    print(f"\n  {Fore.LIGHTWHITE_EX}{link}{Fore.RESET}\n") # вне рамки: перенос внутри неё ломает копирование ссылки


def configure_config():
    bot_username = configure_telegram()
    print_owner_link(bot_username)
    return bot_username


DIAGNOSE_TIMEOUT = 60


class FutureTimeout(Exception):
    pass


_hung_thread: Thread | None = None


def _run_with_timeout(func, timeout: float):
    # daemon-поток, а не ThreadPoolExecutor: зависший запрос не должен держать выход из бота по Ctrl+C
    global _hung_thread
    deadline = time.monotonic() + timeout
    hung = _hung_thread # прошлый вызов ещё висит и держит шлюз запросов — новый ждал бы его же, поэтому не плодим потоки
    if hung is not None:
        hung.join(timeout)
        if hung.is_alive():
            raise FutureTimeout()
    result = {}

    def target():
        try:
            result["value"] = func()
        except BaseException as e:
            result["error"] = e

    thread = Thread(target=target, daemon=True)
    thread.start()
    thread.join(max(deadline - time.monotonic(), 1))
    if thread.is_alive():
        _hung_thread = thread
        raise FutureTimeout()
    if "error" in result:
        raise result["error"]
    return result.get("value")


def is_proxy_alive(proxy: str, url: str = "https://playerok.com", timeout: int = 15) -> bool:
    try:
        requests.get(url, proxies=requests_proxies(proxy), timeout=(10, timeout))
        return True # любой ответ сайта — значит прокси жив, даже если сам Playerok отдал 5xx
    except Exception:
        return False


def diagnose_playerok(api_key: str = None) -> dict | None:
    api = sett.get("config")["playerok"]["api"]
    by_key = bool(api_key or api["api_key"])

    if not by_key and not api["cookies"]:
        return {"code": "no_login", "text": "Не указан API-ключ Playerok", "transient": False}

    if api["proxy"] and not is_proxy_alive(api["proxy"]):
        return {"code": "proxy", "text": "Прокси для Playerok не отвечает", "transient": True}

    # запросы к Playerok сами повторяются на 429/5xx с паузами до 2 минут — ограничиваем общее время проверки
    try:
        profile = _run_with_timeout((lambda: _probe_playerok(api_key)) if api_key else _probe_playerok, DIAGNOSE_TIMEOUT)
    except FutureTimeout:
        return {"code": "server", "text": f"Playerok не ответил за {DIAGNOSE_TIMEOUT} сек", "transient": True}
    except UnauthorizedError:
        if by_key:
            return {
                "code": "api_key",
                "text": "Playerok не принял API-ключ — скорее всего, его срок закончился или его отозвали. Выпустите новый на playerok.com/api-keys",
                "transient": False
            }
        if cookies_closed():
            return {"code": "cookies", "text": cookies_refused_text(), "transient": False}
        return {
            "code": "cookies",
            "text": "Playerok не принял Cookie-данные — скорее всего, они устарели. Скопируйте свежие из браузера, где вы вошли в аккаунт",
            "transient": False
        }
    except BotCheckError:
        if by_key:
            return {
                "code": "bot_check",
                "text": "Playerok включил проверку на бота — попробуйте ещё раз позже или подключите прокси",
                "transient": True
            }
        return {
            "code": "bot_check",
            "text": "Playerok включил проверку на бота — нужны свежие Cookie-данные из браузера, где вы вошли в аккаунт",
            "transient": False
        }
    except HTTPError as e:
        if e.status_code == 403:
            return {"code": "server", "text": "Playerok отказал в доступе (ошибка 403) — проверьте, не заблокирован ли аккаунт", "transient": True}
        return {"code": "server", "text": f"Playerok временно не отвечает (ошибка {e.status_code})", "transient": True}
    except Exception as e:
        reason = str(e).strip()
        proxy = parse_proxy(api["proxy"])
        if proxy: # в тексте ошибки бывает адрес прокси, иногда вместе с логином и паролем
            if proxy.user:
                reason = reason.replace(f"{proxy.user}:{proxy.password}", "***")
            reason = reason.replace(proxy.host, mask_host(proxy.host))
        elif api["proxy"].strip(): # формат не разобрали (socks и т.п.) — строку прокси целиком не показываем
            reason = reason.replace(api["proxy"].strip(), "***")
        reason = mask_secrets(reason)
        reason = escape(reason[:200]) or type(e).__name__
        return {"code": "network", "text": f"Не удалось подключиться к Playerok: {reason}", "transient": True}

    if profile.is_blocked:
        return {"code": "banned", "text": "Аккаунт Playerok заблокирован — на нём бот работать не может", "transient": False}
    return None


def _probe_playerok(api_key: str = None):
    from playerokapi import Client
    from core import gate

    api = sett.get("config")["playerok"]["api"]

    async def probe():
        # Playerok может продлить сессию прямо на проверке — новые токены сохраняем, иначе старые уже не примут
        async with Client(
            **pl_login(api, api_key),
            proxy=normalize_proxy(api["proxy"]) or None,
            timeout=api["requests_timeout"] or 30,
            request_gate=gate.get_request_gate(),
            on_cookies_update=save_pl_cookies
        ) as client:
            return client.me

    return asyncio.run(probe())


def _order_date(order) -> datetime | None:
    try: moment = datetime.fromisoformat(str(order["date"]))
    except (KeyError, TypeError, ValueError): return None
    return moment if moment.tzinfo else pytz.timezone("Europe/Moscow").localize(moment)


def get_stats():
    cached_orders = data.get("cached_orders") or {}

    now = datetime.now(pytz.timezone("Europe/Moscow"))
    day_ago = now - timedelta(days=1)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)

    orders = []
    for o in cached_orders.values():
        date = _order_date(o) if isinstance(o, dict) else None
        if date is None or not isinstance(o.get("status"), str):
            continue # битая запись (ручная правка, импорт) не роняет всю статистику
        if not isinstance(o.get("price"), (int, float)):
            o = {**o, "price": 0}
        orders.append((date, o))

    day_orders = [o for date, o in orders if date >= day_ago]
    week_orders = [o for date, o in orders if date >= week_ago]
    month_orders = [o for date, o in orders if date >= month_ago]
    all_orders = [o for _, o in orders]

    day_active = [o for o in day_orders if not o["status"].startswith("CONFIRMED") and not o["status"].startswith("ROLLED_BACK")]
    week_active = [o for o in week_orders if not o["status"].startswith("CONFIRMED") and not o["status"].startswith("ROLLED_BACK")]
    month_active = [o for o in month_orders if not o["status"].startswith("CONFIRMED") and not o["status"].startswith("ROLLED_BACK")]
    all_active = [o for o in all_orders if not o["status"].startswith("CONFIRMED") and not o["status"].startswith("ROLLED_BACK")]

    day_completed = [o for o in day_orders if o["status"].startswith("CONFIRMED")]
    week_completed = [o for o in week_orders if o["status"].startswith("CONFIRMED")]
    month_completed = [o for o in month_orders if o["status"].startswith("CONFIRMED")]
    all_completed = [o for o in all_orders if o["status"].startswith("CONFIRMED")]

    day_refunded = [o for o in day_orders if o["status"].startswith("ROLLED_BACK")]
    week_refunded = [o for o in week_orders if o["status"].startswith("ROLLED_BACK")]
    month_refunded = [o for o in month_orders if o["status"].startswith("ROLLED_BACK")]
    all_refunded = [o for o in all_orders if o["status"].startswith("ROLLED_BACK")]

    day_profit = round(sum(o["price"] for o in day_orders if o["status"].startswith("CONFIRMED")), 2)
    week_profit = round(sum(o["price"] for o in week_orders if o["status"].startswith("CONFIRMED")), 2)
    month_profit = round(sum(o["price"] for o in month_orders if o["status"].startswith("CONFIRMED")), 2)
    all_profit = round(sum(o["price"] for o in all_orders if o["status"].startswith("CONFIRMED")), 2)

    day_best = Counter(o.get("item_name") or "-" for o in day_orders).most_common(1)[0][0] if day_orders else "-"
    week_best = Counter(o.get("item_name") or "-" for o in week_orders).most_common(1)[0][0] if week_orders else "-"
    month_best = Counter(o.get("item_name") or "-" for o in month_orders).most_common(1)[0][0] if month_orders else "-"
    all_best = Counter(o.get("item_name") or "-" for o in all_orders).most_common(1)[0][0] if all_orders else "-"

    return {
        "day": {
            "orders": len(day_orders),
            "active": len(day_active),
            "completed": len(day_completed),
            "refunded": len(day_refunded),
            "profit": day_profit,
            "best": day_best
        },
        "week": {
            "orders": len(week_orders),
            "active": len(week_active),
            "completed": len(week_completed),
            "refunded": len(week_refunded),
            "profit": week_profit,
            "best": week_best
        },
        "month": {
            "orders": len(month_orders),
            "active": len(month_active),
            "completed": len(month_completed),
            "refunded": len(month_refunded),
            "profit": month_profit,
            "best": month_best
        },
        "all": {
            "orders": len(all_orders),
            "active": len(all_active),
            "completed": len(all_completed),
            "refunded": len(all_refunded),
            "profit": all_profit,
            "best": all_best
        }
    }