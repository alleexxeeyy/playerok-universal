import re
from dataclasses import dataclass
from urllib.parse import quote


_HOST_RE = re.compile(r"^(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)$")


@dataclass
class Proxy:
    host: str
    port: int
    user: str = ""
    password: str = ""

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    def __str__(self) -> str:
        return f"{self.user}:{self.password}@{self.address}" if self.user else self.address


def _split_address(address: str) -> tuple[str, int] | None:
    host, sep, port = address.rpartition(":")
    if not sep or not port.isdigit() or not host or not _HOST_RE.match(host):
        return None
    parts = host.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts) and any(int(p) > 255 for p in parts):
        return None
    port = int(port)
    return (host, port) if 1 <= port <= 65535 else None


def parse_proxy(text: str) -> Proxy | None:
    # user:pass@host:port, host:port, host:port:user:pass; http:// впереди можно — бот ходит только через HTTP-прокси
    text = (text or "").strip()
    for prefix in ("http://", "https://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
    text = text.rstrip("/")
    if not text or any(c.isspace() for c in text) or "://" in text:
        return None

    if "@" in text:
        creds, address = text.rsplit("@", 1)
        user, sep, password = creds.partition(":")
        if not user or not sep or not password:
            return None
        parsed = _split_address(address)
        return Proxy(parsed[0], parsed[1], user, password) if parsed else None

    parsed = _split_address(text)
    if parsed:
        return Proxy(*parsed)
    parts = text.split(":")
    if len(parts) == 4: # ip:port:user:pass — так прокси часто выдают магазины
        parsed = _split_address(f"{parts[0]}:{parts[1]}")
        if parsed and parts[2] and parts[3]:
            return Proxy(parsed[0], parsed[1], parts[2], parts[3])
    return None


def normalize_proxy(text: str) -> str:
    proxy = parse_proxy(text)
    return str(proxy) if proxy else (text or "").strip()


def is_proxy_valid(text: str) -> bool:
    return parse_proxy(text) is not None


def proxy_url(text: str) -> str | None:
    # непонятный формат отдаём как есть: молча пойти в обход прокси было бы хуже ошибки подключения
    proxy = parse_proxy(text)
    if proxy:
        creds = f"{quote(proxy.user, safe='')}:{quote(proxy.password, safe='')}@" if proxy.user else "" # «/», «#», «%» в пароле ломают URL
        return f"http://{creds}{proxy.address}"
    text = (text or "").strip()
    if text.lower().startswith(("socks5://", "socks5h://", "socks4://")):
        return text
    return "http://" + text.removeprefix("https://").removeprefix("http://") if text else None


def requests_proxies(text: str) -> dict | None:
    url = proxy_url(text)
    return {"http": url, "https": url} if url else None


def mask_host(host: str) -> str:
    parts = host.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        return ".".join(parts[:2] + ["*", "*"])
    if host.startswith("["):
        return "[***]"
    return host[:3] + "***"


def mask_proxy(text: str) -> str:
    # для консоли: адрес наполовину, логин и пароль не показываем
    proxy = parse_proxy(text)
    if not proxy:
        return "***" if text else ""
    return f"{mask_host(proxy.host)}:{proxy.port}"
