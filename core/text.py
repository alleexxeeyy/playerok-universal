import re
import json
import zlib
import logging
from html import escape, unescape
from types import ModuleType


_PROXY_URL_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,15}://)[^\s/@:]{1,64}:[^\s/@]{1,128}@")
_PROXY_BARE_RE = re.compile(r"(?<![\w/:@.-])[^\s/@:]{1,64}:[^\s@:]{1,128}@(?=[\w.-]{1,253}:\d{2,5}\b)")
_BOT_TOKEN_RE = re.compile(r"(?<!\d)\d{6,12}:[A-Za-z0-9_-]{30,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_API_KEY_RE = re.compile(r"\bplk_[A-Za-z0-9_-]{8,}")
_COOKIE_RE = re.compile(r"(?i)\b(token|refresh|access|refresh_token|access_token|__ddg[0-9a-z_]{0,16}|cf_clearance)=([^;\s\"',&<>]{6,})")

_FIELD_RE = re.compile(r"\{\{|\}\}|\{([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*)\}")
_TG_TAG_RE = re.compile(r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|blockquote|span|tg-spoiler|tg-emoji)\b[^<>]*>", re.I)
_TG_LINK_RE = re.compile(r"""<a\s[^<>]*?href=(["'])(.*?)\1[^<>]*>(.*?)</a>""", re.I | re.S)
_formatter = logging.Formatter()


def esc(value) -> str:
    return escape("" if value is None else str(value))


def mask_secrets(text: str) -> str:
    # прокси с логином, токен бота, ключ и access/refresh Playerok — в логах и в Telegram не показываем
    if not text:
        return text
    if "@" in text:
        text = _PROXY_URL_RE.sub(r"\1***@", text)
        text = _PROXY_BARE_RE.sub("***@", text)
    if ":" in text:
        text = _BOT_TOKEN_RE.sub("***", text)
    if "eyJ" in text:
        text = _JWT_RE.sub("***", text)
    if "plk_" in text:
        text = _API_KEY_RE.sub("plk_***", text)
    if "=" in text:
        text = _COOKIE_RE.sub(r"\1=***", text)
    return text


def mask_values(text: str, secrets) -> str:
    # точечно: только свои секреты бота (токен, куки, пароль прокси) — товар и сообщения покупателей не трогаем
    if not text:
        return text
    for secret in sorted({s for s in secrets if s and len(s) >= 6}, key=len, reverse=True):
        for variant in (secret, escape(secret)):
            if variant in text:
                text = text.replace(variant, "***")
    return text


def display_proxy(proxy: str) -> str:
    # для экрана настроек: адрес виден, логин наполовину, пароль никогда
    if not proxy:
        return ""
    scheme, sep, rest = proxy.partition("://")
    if not sep:
        scheme, rest = "", proxy
    else:
        scheme += "://"
    if "@" not in rest:
        return proxy
    creds, address = rest.rsplit("@", 1)
    login = creds.split(":", 1)[0]
    return f"{scheme}{login[:2]}***:***@{address}"


def item_hash(value) -> str:
    return format(zlib.crc32(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()) & 0xFFFFFF, "06x")


def safe_error(e, limit: int = 1000) -> str:
    text = mask_secrets(str(e) or type(e).__name__)
    return text if len(text) <= limit else text[:limit] + "…"


def _plain_link(match: re.Match) -> str:
    url, label = match.group(2), _TG_TAG_RE.sub("", match.group(3))
    if not url or unescape(label).strip() == unescape(url).strip():
        return label or url
    return f"{label} ({url})"


def plain_text(text: str) -> str:
    # запасной вид сообщения, если Telegram не принял разметку: теги убираем, ссылки пишем рядом с текстом, текст покупателя («<3») оставляем
    text = _TG_LINK_RE.sub(_plain_link, text or "")
    return unescape(_TG_TAG_RE.sub("", text))


def _resolve(path: str, values: dict):
    obj = values
    for part in path.split("."):
        if isinstance(obj, dict):
            if part not in obj:
                return None, False
            obj = obj[part]
        else:
            try:
                obj = getattr(obj, part)
            except Exception:
                return None, False
        if callable(obj) or isinstance(obj, ModuleType):
            return None, False
    return obj, True


def render_template(text: str, **values) -> str:
    # только {имя} и {объект.поле}: без _служебных полей, методов и форматирования — шаблон не достанет куки и код бота
    def sub(match: re.Match) -> str:
        token = match.group(0)
        if token == "{{":
            return "{"
        if token == "}}":
            return "}"
        value, found = _resolve(match.group(1), values)
        return str(value) if found else token

    return _FIELD_RE.sub(sub, text or "")


class SecretsFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        masked = mask_secrets(message)
        if masked != message:
            record.msg, record.args = masked, None
        if record.exc_info or record.exc_text: # трейсбек дописывается после фильтра — маскируем его заранее
            try: record.exc_text = mask_secrets(record.exc_text or _formatter.formatException(record.exc_info))
            except Exception: pass
        return True
