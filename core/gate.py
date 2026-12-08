import threading
from logging import getLogger

from playerokapi._http import RequestGate, jwt_claims


logger = getLogger("universal.gate")

AUTH_COOKIES = ("token", "access", "refresh")

_gate: RequestGate | None = None
_gate_lock = threading.Lock()
_pauses = 0


def get_request_gate() -> RequestGate:
    global _gate
    if _gate is not None:
        return _gate
    with _gate_lock: # первый вызов может прийти из нескольких потоков разом — шлюз должен быть один
        if _gate is not None:
            return _gate
        from settings import Settings as sett
        api = (sett.get("config") or {}).get("playerok", {}).get("api", {})
        try: min_interval = max(int(api.get("min_request_interval_ms") or 0), 0) / 1000 # пауза между запросами, мс
        except (TypeError, ValueError): min_interval = 0.0
        _gate = RequestGate(max_concurrent_requests=1, min_interval=min_interval)
    return _gate


def pause_requests(seconds: float):
    # Playerok ответил 429/502/503 старому Account — пусть подождёт и новый клиент
    global _pauses
    _pauses += 1
    get_request_gate().pause(seconds)


def pauses_count() -> int:
    return _pauses


class GateLock:
    def __init__(self, gate: RequestGate):
        self.gate = gate

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        self.gate.acquire()
        return True

    def release(self):
        self.gate.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def install_account_gate(account):
    # лок запросов Account — синглтон-атрибут: повторный Account(...) его не пересоздаёт
    if not isinstance(getattr(account, "_Account__request_lock", None), GateLock):
        account._Account__request_lock = GateLock(get_request_gate())


def push_cookies_to_account(account, cookies: dict[str, str]) -> bool:
    lock = getattr(account, "_auth_lock", None)
    if account is None or lock is None:
        return False
    with lock:
        merged = dict(account.cookies)
        changed = False
        for name in AUTH_COOKIES:
            value = cookies.get(name)
            if not value or value == merged.get(name):
                continue
            if jwt_claims(value).get("iat", 0) >= jwt_claims(merged.get(name)).get("iat", 0):
                merged[name] = value
                changed = True
        if not changed:
            return False
        account.cookies = merged
        account._auth_key = (merged.get("token"), merged.get("refresh"))
        account._access_expires_at = jwt_claims(merged.get("access")).get("exp")
        account._refresh_blocked_until = 0.0
        account._auth_generation += 1 # запросы, ушедшие со старыми куками, не будут продлевать сессию второй раз
        account._cookies_version += 1
        account._notified_version = account._cookies_version
    return True
