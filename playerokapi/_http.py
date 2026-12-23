from __future__ import annotations

import asyncio
import atexit
import base64
import inspect
import json
import math
import os
import random
import shutil
import tempfile
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from logging import getLogger
from typing import Any, Awaitable, Callable, Iterator, Literal

from curl_cffi import AsyncSession, CurlECode, CurlError, CurlMime, Response
from curl_cffi.requests.exceptions import SessionClosed

from .errors import BotCheckError, NetworkError, UnauthorizedError


logger = getLogger("playerokapi")

BASE_URL = "https://playerok.com"
GRAPHQL_URL = f"{BASE_URL}/graphql"
WS_URL = "wss://ws.playerok.com/graphql"
# вход по API-ключу
KEY_GRAPHQL_URL = "https://public-api.playerok.com/v2/graphql"
KEY_WS_URL = "wss://public-api.playerok.com/v2/graphql"

DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"

BOT_CHECK_SIGNS = (
    "<title>Just a moment...</title>",
    "window._cf_chl_opt",
    "Enable JavaScript and cookies to continue",
    "Checking your browser before accessing",
    "cf-browser-verification",
    "Cloudflare Ray ID",
)
RATE_LIMIT_STATUSES = {
    429: "Too Many Requests",
    502: "Bad Gateway",
    503: "Service Unavailable",
}
# при этих ошибках запрос точно не дошёл до сервера, поэтому его можно повторить даже для мутаций
NOT_SENT_CODES = {
    int(CurlECode.COULDNT_RESOLVE_PROXY),
    int(CurlECode.COULDNT_RESOLVE_HOST),
    int(CurlECode.COULDNT_CONNECT),
    int(CurlECode.SSL_CONNECT_ERROR),
    int(CurlECode.PROXY),
}
MAX_RETRY_AFTER = 300.0

REFRESH_URL = "https://sapi.playerok.com/auth/v1/auth/refresh"
AUTH_COOKIES = ("token", "access", "refresh")
REFRESH_AHEAD = 60 # продлеваем сессию заранее, как браузер — за минуту до истечения access
REFRESH_COOLDOWN = 30
REFRESH_MIN_INTERVAL = 15 # только что продлили, а Playerok всё равно не пускает — дело не в токене
SESSION_ENDED_BLOCK = 600

_sleep = asyncio.sleep
_now = time.monotonic
_wall = time.time
_cert_path: str | None = None

FilePart = tuple[str, str, str, bytes]


def parse_cookies(
    cookies: str | dict[str, str] | None,
    token: str | None = None,
    ddg5: str | None = None
) -> dict[str, str]:
    if isinstance(cookies, str):
        parsed = {
            name.strip(): value.strip()
            for name, value in (c.split("=", 1) for c in cookies.split(";") if "=" in c)
        }
        if parsed:
            return parsed
    elif cookies:
        return dict(cookies)
    return {"token": token or "", "__ddg5_": ddg5 or ""}


def clean_api_key(api_key: str | None) -> str | None:
    if not api_key:
        return None
    key = api_key.strip()
    if key[:7].lower() in ("bearer", "bearer "): # из инструкции Playerok ключ часто копируют вместе с Bearer
        key = key[7:].strip()
    if not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("В API-ключе Playerok не должно быть пробелов, переносов строк и русских букв")
    return key or None


def jwt_claims(token: str | None) -> dict:
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:
        return {}


def _is_expired_cookie(value: str, attrs: list[str]) -> bool:
    if not value:
        return True
    for attr in attrs:
        key, _, val = attr.partition("=")
        key = key.strip().lower()
        try:
            if key == "max-age" and int(val.strip()) <= 0:
                return True
            if key == "expires":
                expires = parsedate_to_datetime(val.strip())
                if expires.tzinfo is None: # дату с "-0000" разбирает без таймзоны
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires <= datetime.now(timezone.utc):
                    return True
        except Exception:
            pass
    return False


def _set_cookie_headers(resp: Response) -> list[str]:
    headers = resp.headers
    if hasattr(headers, "multi_items"):
        return [v for k, v in headers.multi_items() if k.lower() == "set-cookie"]
    value = headers.get("set-cookie")
    return list(value) if isinstance(value, (list, tuple)) else [value] if value else []


def auth_set_cookies(resp: Response) -> dict[str, str | None]:
    # None — Playerok удалил куку
    cookies = {}
    try: headers = _set_cookie_headers(resp)
    except Exception: return cookies

    for header in headers:
        pair, *attrs = header.split(";")
        name, _, value = pair.partition("=")
        name, value = name.strip(), value.strip()
        if name in AUTH_COOKIES:
            cookies[name] = None if _is_expired_cookie(value, attrs) else value
    return cookies


def server_clock_offset(resp: Response) -> float | None:
    # на сколько часы Playerok впереди часов ПК: на ПК они могут отставать или спешить на часы
    try: return parsedate_to_datetime(resp.headers.get("Date")).timestamp() - time.time()
    except Exception: return None


def is_unauthenticated(resp: Response) -> bool:
    try: data = resp.json()
    except Exception: return False
    if not isinstance(data, dict):
        return False
    errors = data.get("errors") or []
    if any(isinstance(e, dict) and (e.get("extensions") or {}).get("code") == "UNAUTHENTICATED" for e in errors):
        return True
    # так Playerok отвечает на viewer, если токен не принят
    result = data.get("data")
    return not errors and isinstance(result, dict) and "viewer" in result and result["viewer"] is None


def make_proxy_url(proxy: str | None) -> str | None:
    if not proxy:
        return None
    proxy = proxy.strip()
    if proxy.startswith(("socks5://", "socks5h://", "socks4://")):
        return proxy
    return "http://" + proxy.removeprefix("https://").removeprefix("http://")


def _prepare_cert() -> str:
    global _cert_path
    if _cert_path is None:
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cacert.pem")
        cert_dir = tempfile.mkdtemp(prefix="playerokapi_")
        _cert_path = shutil.copy(src, os.path.join(cert_dir, "cacert.pem"))
        atexit.register(shutil.rmtree, cert_dir, True)
    return _cert_path


def _is_json(resp: Response) -> bool:
    return "json" in (resp.headers.get("content-type") or "")


def _rate_limit_reason(resp: Response, idempotent: bool, inspect_body: bool = True) -> str | None:
    reason = None
    if resp.status_code in RATE_LIMIT_STATUSES:
        reason = RATE_LIMIT_STATUSES[resp.status_code]
    elif inspect_body and not _is_json(resp):
        head = (resp.text or "")[:1200].lower()
        reason = next((s for s in RATE_LIMIT_STATUSES.values() if s.lower() in head), None)
    if reason == RATE_LIMIT_STATUSES[502] and not idempotent:
        return None # мутация могла выполниться до того, как шлюз отвалился
    return reason


def _rate_limit_delay(resp: Response, attempt: int) -> float:
    delay = min(120.0, 5.0 * 2 ** attempt)
    try:
        retry_after = float(resp.headers.get("Retry-After"))
        if math.isfinite(retry_after) and retry_after >= 0:
            delay = min(retry_after, MAX_RETRY_AFTER)
    except (TypeError, ValueError):
        pass
    return delay + random.uniform(0.2, 0.8)


def _is_not_sent(error: Exception) -> bool:
    if isinstance(error, SessionClosed):
        return True
    try: return int(getattr(error, "code", 0) or 0) in NOT_SENT_CODES
    except (TypeError, ValueError): return False


def _build_mime(form: dict[str, str] | None, files: list[FilePart] | None) -> CurlMime:
    mime = CurlMime()
    try:
        for name, value in (form or {}).items():
            mime.addpart(name=name, data=value.encode())
        for name, filename, content_type, data in files or []:
            mime.addpart(name=name, filename=filename, content_type=content_type, data=data)
    except BaseException:
        mime.close()
        raise
    return mime


def _drop_jar_auth_cookies(session: AsyncSession):
    # curl_cffi шлёт куки из своего хранилища отдельным заголовком — токены оттуда шли бы дублями наших
    try:
        jar = session.cookies.jar
        for c in list(jar):
            if c.name in AUTH_COOKIES:
                jar.clear(c.domain, c.path, c.name)
    except Exception:
        pass


class _Waiter:
    __slots__ = ("event", "loop", "future", "granted", "cancelled")

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None):
        self.loop = loop
        self.event = None if loop is not None else threading.Event()
        self.future: asyncio.Future | None = None
        self.granted = False
        self.cancelled = False


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class RequestGate:
    """
    Общий лимит запросов к Playerok для всех клиентов одного аккаунта — асинхронных (`Client`) и синхронного кода в других потоках.
    Запросы получают место строго по очереди; пока Playerok отвечает 429/502/503 одному из клиентов, ждут все.

    .. code-block:: python

        gate = RequestGate()
        client = Client(cookies="...", request_gate=gate)

        with gate.hold():  # синхронный код в своём потоке
            ...

    Синхронный `hold()` в одном потоке можно вкладывать (место берётся один раз).
    Нельзя вызывать `hold()` из event loop, в котором ждёт ответа запрос этого же шлюза — будет `RuntimeError` вместо зависания.

    :param max_concurrent_requests: Сколько запросов можно отправлять одновременно (на всех).
    :type max_concurrent_requests: `int`

    :param min_interval: Минимальная пауза между выдачами мест под запрос (в секундах).
    :type min_interval: `float`
    """

    def __init__(self, max_concurrent_requests: int = 1, min_interval: float = 0):
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests должен быть не меньше 1")
        if min_interval < 0:
            raise ValueError("min_interval не может быть отрицательным")
        self.max_concurrent_requests = max_concurrent_requests
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._waiters: deque[_Waiter] = deque()
        self._active = 0
        self._pause_until = 0.0
        self._next_start = 0.0
        self._sync_holders: dict[int, int] = {}
        self._loop_holders: dict[int, int] = {}

    @property
    def active(self) -> int:
        """ Сколько мест занято сейчас. """
        return self._active

    def _delay(self, now: float) -> float:
        return max(self._pause_until - now, self._next_start - now, 0.0)

    def _take(self, now: float):
        self._active += 1
        self._next_start = now + self.min_interval

    def _free_now(self, now: float) -> bool:
        return not self._waiters and self._active < self.max_concurrent_requests and self._delay(now) == 0

    def _dispatch(self):
        wake: list[_Waiter] = []
        with self._lock:
            now = _now()
            while self._waiters and self._active < self.max_concurrent_requests and self._delay(now) == 0:
                waiter = self._waiters.popleft()
                if waiter.cancelled:
                    continue
                self._take(now)
                waiter.granted = True
                wake.append(waiter)
            if self._waiters and self._active < self.max_concurrent_requests:
                # место есть, но мешает пауза/интервал — первый в очереди сам дождётся и раздаст
                wake.append(self._waiters[0])
        for waiter in wake:
            self._wake(waiter)

    def _wake(self, waiter: _Waiter):
        if waiter.event is not None:
            waiter.event.set()
            return
        try:
            waiter.loop.call_soon_threadsafe(self._resolve, waiter)
        except RuntimeError:
            # loop ожидающего уже закрыт — место ему не понадобится
            with self._lock:
                granted, waiter.cancelled = waiter.granted, True
            if granted:
                self._release_slot()

    @staticmethod
    def _resolve(waiter: _Waiter):
        if waiter.future is not None and not waiter.future.done():
            waiter.future.set_result(None)

    def _release_slot(self):
        with self._lock:
            if self._active > 0:
                self._active -= 1
        self._dispatch()

    def pause(self, seconds: float):
        """
        Ставит все запросы на паузу (например, когда Playerok ответил 429).

        :param seconds: Длительность паузы в секундах.
        :type seconds: `float`
        """
        with self._lock:
            self._pause_until = max(self._pause_until, _now() + max(seconds, 0.0))

    def remaining_pause(self) -> float:
        """ Сколько секунд осталось до конца паузы. """
        return max(self._pause_until - _now(), 0.0)

    def acquire(self):
        """
        Занимает место для запроса (синхронно, блокирует поток). Освобождать — `release()`; удобнее `with gate.hold()`.
        """
        tid = threading.get_ident()
        with self._lock:
            if tid in self._sync_holders:
                self._sync_holders[tid] += 1
                return
            loop = _running_loop()
            if loop is not None and self._loop_holders.get(id(loop)):
                raise RuntimeError(
                    "RequestGate.hold() вызван из event loop, в котором ждёт ответа запрос этого же шлюза — это зависание. "
                    "Здесь используйте асинхронный клиент через await"
                )
            if self._free_now(_now()):
                self._take(_now())
                self._sync_holders[tid] = 1
                return
            waiter = _Waiter()
            self._waiters.append(waiter)
        try:
            while True:
                with self._lock:
                    if waiter.granted:
                        break
                    delay = self._delay(_now())
                    waiter.event.clear()
                waiter.event.wait(delay if delay > 0 else None)
                self._dispatch()
        except BaseException:
            with self._lock:
                granted, waiter.cancelled = waiter.granted, True
            if granted:
                self._release_slot()
            raise
        with self._lock:
            self._sync_holders[tid] = 1

    def release(self):
        """
        Освобождает место, занятое `acquire()` в этом потоке.
        """
        tid = threading.get_ident()
        with self._lock:
            depth = self._sync_holders.get(tid)
            if depth is None:
                return
            if depth > 1:
                self._sync_holders[tid] = depth - 1
                return
            del self._sync_holders[tid]
        self._release_slot()

    @contextmanager
    def hold(self) -> Iterator[None]:
        """
        Контекст-менеджер для синхронного кода: занимает место на время блока.
        """
        self.acquire()
        try:
            yield
        finally:
            self.release()

    async def acquire_async(self):
        """
        Занимает место для запроса, не блокируя event loop. Освобождать — `release_async()`.
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._free_now(_now()):
                self._take(_now())
                self._loop_holders[id(loop)] = self._loop_holders.get(id(loop), 0) + 1
                return
            waiter = _Waiter(loop)
            self._waiters.append(waiter)
        try:
            while True:
                with self._lock:
                    if waiter.granted:
                        break
                    delay = self._delay(_now())
                    waiter.future = loop.create_future()
                if delay > 0:
                    await _sleep(delay)
                else:
                    await waiter.future
                self._dispatch()
        except BaseException:
            with self._lock:
                granted, waiter.cancelled = waiter.granted, True
            if granted:
                self._release_slot()
            raise
        with self._lock:
            self._loop_holders[id(loop)] = self._loop_holders.get(id(loop), 0) + 1

    def release_async(self):
        """
        Освобождает место, занятое `acquire_async()` в текущем event loop.
        """
        loop = _running_loop()
        key = id(loop) if loop is not None else None
        with self._lock:
            if key in self._loop_holders:
                self._loop_holders[key] -= 1
                if self._loop_holders[key] <= 0:
                    del self._loop_holders[key]
        self._release_slot()


class Transport:
    def __init__(
        self,
        cookies: dict[str, str],
        user_agent: str | None = None,
        proxy: str | None = None,
        timeout: float = 15,
        max_concurrent_requests: int = 1,
        retries: int = 3,
        rate_limit_retries: int = 6,
        impersonate: str = "chrome",
        request_gate: RequestGate | None = None,
        on_cookies_update: Callable[[dict[str, str]], Any] | None = None,
        on_session_ended: Callable[[], Any] | None = None,
        api_key: str | None = None
    ):
        if min(max_concurrent_requests, retries, rate_limit_retries) < 1:
            raise ValueError("max_concurrent_requests, retries и rate_limit_retries должны быть не меньше 1")

        self.api_key = clean_api_key(api_key)
        self.cookies = cookies
        self.user_agent = user_agent or DEFAULT_USER_AGENT
        self.proxy = proxy
        self.timeout = timeout
        self.max_concurrent_requests = max_concurrent_requests
        self.retries = retries
        self.rate_limit_retries = rate_limit_retries
        self.impersonate = impersonate
        self.request_gate = request_gate

        self.proxy_url = make_proxy_url(proxy)
        self.cert_path = _prepare_cert()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._session: AsyncSession | None = None
        self._inflight: dict[int, int] = {}
        self._pause_until = 0.0
        self.clock_offset = 0.0

        self.on_cookies_update = on_cookies_update
        self.on_session_ended = on_session_ended
        self.auth_generation = 0
        self._auth_lock: asyncio.Lock | None = None
        self._callback_lock: asyncio.Lock | None = None
        self._cookies_version = 0
        self._notified_version = 0
        self._cookies_lock = threading.Lock()
        self._refreshed_at = 0.0
        self._refresh_retry_at = 0.0
        self._refresh_blocked_until = 0.0
        self._key_rejected = False
        self._key_notified_until = 0.0
        self._access_expires_at = jwt_claims(cookies.get("access")).get("exp")

    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    @property
    def graphql_url(self) -> str:
        return KEY_GRAPHQL_URL if self.api_key else GRAPHQL_URL

    @property
    def ws_url(self) -> str:
        return KEY_WS_URL if self.api_key else WS_URL

    def ws_init_payload(self) -> dict[str, Any]:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        return {"x-gql-op": "ws-subscription", "x-gql-path": "/chats/[id]", "x-timezone-offset": -180}

    def graphql_headers(self, operation: str) -> dict[str, str]:
        if self.api_key:
            return {
                "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
                "apollo-require-preflight": "true",
                "authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
                "user-agent": self.user_agent,
                "x-apollo-operation-name": operation,
            }
        return {
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "access-control-allow-headers": "sentry-trace, baggage",
            "apollo-require-preflight": "true",
            "apollographql-client-name": "web",
            "content-type": "application/json",
            "cookie": self.cookie_header,
            "priority": "u=1, i",
            "origin": BASE_URL,
            "referer": f"{BASE_URL}/",
            "sec-ch-ua": '"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
            "sec-ch-ua-arch": '"x86"',
            "sec-ch-ua-bitness": '"64"',
            "sec-ch-ua-full-version": '"146.0.7680.180"',
            "sec-ch-ua-full-version-list": '"Chromium";v="146.0.7680.180", "Not-A.Brand";v="24.0.0.0", "Google Chrome";v="146.0.7680.180"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-model": '""',
            "sec-ch-ua-platform": '"Windows"',
            "sec-ch-ua-platform-version": '"19.0.0"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "user-agent": self.user_agent,
            "x-gql-op": operation,
            "x-gql-path": "/",
            "x-timezone-offset": "-240",
            "x-apollo-operation-name": operation,
        }

    def _new_session(self) -> AsyncSession:
        return AsyncSession(
            impersonate=self.impersonate,
            timeout=self.timeout,
            proxy=self.proxy_url,
            verify=self.cert_path
        )

    def _bind_loop(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
            self._semaphore = asyncio.Semaphore(self.max_concurrent_requests)
            self._auth_lock = asyncio.Lock()
            self._callback_lock = asyncio.Lock()
        elif self._loop is not loop:
            raise RuntimeError(
                "Клиент Playerok уже работает в другом event loop. "
                "Для вызовов из других потоков используйте playerokapi.threadsafe"
            )
        return self._semaphore

    def _acquire_session(self) -> AsyncSession:
        if self._session is None:
            self._session = self._new_session()
        session = self._session
        self._inflight[id(session)] = self._inflight.get(id(session), 0) + 1
        return session

    async def _release_session(self, session: AsyncSession):
        key = id(session)
        self._inflight[key] -= 1
        if self._inflight[key] > 0:
            return
        del self._inflight[key]
        if session is not self._session:
            await self._close_session(session)

    def _retire_session(self, session: AsyncSession):
        # закроется в _release_session, когда на ней не останется запросов
        if self._session is session:
            self._session = None

    async def _close_session(self, session: AsyncSession):
        try: await session.close()
        except Exception: logger.debug(f"Ошибка при закрытии сессии: {traceback.format_exc()}")

    async def _wait_pause(self):
        delay = self._pause_until - _now()
        if delay > 0:
            await _sleep(delay)

    def _set_pause(self, delay: float):
        if self.request_gate is not None:
            self.request_gate.pause(delay)
        else:
            self._pause_until = max(self._pause_until, _now() + delay)

    async def _send_limited(
        self,
        semaphore: asyncio.Semaphore,
        attempt: int,
        url: str,
        idempotent: bool,
        inspect_body: bool,
        args: tuple
    ) -> tuple[Response, str | None]:
        gate = self.request_gate
        if gate is not None:
            await gate.acquire_async()
            try:
                resp = await self._send(*args)
                return resp, self._check_rate_limit(resp, attempt, url, idempotent, inspect_body)
            finally:
                gate.release_async()
        await self._wait_pause()
        async with semaphore:
            await self._wait_pause()
            resp = await self._send(*args)
            return resp, self._check_rate_limit(resp, attempt, url, idempotent, inspect_body)

    def _check_rate_limit(self, resp: Response, attempt: int, url: str, idempotent: bool, inspect_body: bool) -> str | None:
        # пауза ставится, пока место ещё занято — иначе между ответом 429 и паузой успеет уйти чужой запрос
        reason = _rate_limit_reason(resp, idempotent, inspect_body)
        if reason:
            delay = _rate_limit_delay(resp, attempt)
            self._set_pause(delay)
            if attempt < self.rate_limit_retries - 1:
                logger.debug(f"{url} — {reason}. Пробую отправить запрос снова через {delay:.1f} сек.")
            else:
                logger.debug(f"{url} — {reason}. Попытки закончились, следующие запросы подождут {delay:.1f} сек.")
        return reason

    async def _send(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None,
        params: dict | None,
        json: dict | None,
        form: dict[str, str] | None,
        files: list[FilePart] | None,
        idempotent: bool
    ) -> Response:
        error = ""
        for _ in range(self.retries):
            session = self._acquire_session()
            mime = _build_mime(form, files) if form or files else None
            try:
                resp = await session.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json,
                    multipart=mime,
                    timeout=self.timeout
                )
                _drop_jar_auth_cookies(session)
                offset = server_clock_offset(resp)
                if offset is not None:
                    self.clock_offset = offset
                return resp
            except (CurlError, OSError) as e:
                error = str(e).strip() or traceback.format_exc()
                self._retire_session(session)
                if not idempotent and not _is_not_sent(e):
                    raise NetworkError(url, error) from e
                logger.debug(f"Ошибка при отправке запроса: {error}")
                logger.debug("Пересоздаю сессию и отправляю запрос повторно...")
            finally:
                if mime is not None:
                    mime.close()
                await self._release_session(session)
        raise NetworkError(url, error)

    async def request(
        self,
        method: Literal["GET", "POST"],
        url: str,
        headers: dict[str, str] | None = None,
        params: dict | None = None,
        json: dict | None = None,
        form: dict[str, str] | None = None,
        files: list[FilePart] | None = None,
        idempotent: bool = True,
        inspect_body: bool = True,
        notify_cookies: bool = True
    ) -> Response:
        semaphore = self._bind_loop()
        args = (method, url, headers, params, json, form, files, idempotent)
        for attempt in range(self.rate_limit_retries):
            # пауза общая: пока Playerok ограничивает, не шлём ничего, но и место не держим
            resp, reason = await self._send_limited(semaphore, attempt, url, idempotent, inspect_body, args)
            if not reason:
                break

        if inspect_body and not _is_json(resp) and any(sign in (resp.text or "") for sign in BOT_CHECK_SIGNS):
            raise BotCheckError(url)
        if self._absorb_cookies(resp) and notify_cookies:
            await self._notify_cookies_update()
        return resp

    def _refresh_token(self) -> str | None:
        if self.cookies.get("refresh"):
            return self.cookies["refresh"]
        # в новой схеме Playerok token совпадает с refresh — выручает, если скопировали только его
        claims = jwt_claims(self.cookies.get("token"))
        if claims.get("sid") and claims.get("type") != "access":
            return self.cookies["token"]
        return None

    def _absorb_cookies(self, resp: Response) -> bool:
        if self.api_key:
            return False
        new = auth_set_cookies(resp)
        if not new:
            return False
        return self._merge_auth_cookies(new)

    def _merge_auth_cookies(self, new: dict[str, str | None]) -> bool:
        # куки меняют и запросы этого loop, и merge_cookies из чужих потоков
        with self._cookies_lock:
            cookies = dict(self.cookies)
            for name, value in new.items():
                if value is None:
                    cookies.pop(name, None)
                # ответ, ушедший до продления сессии, не должен откатить токен на старый
                elif jwt_claims(value).get("iat", 0) >= jwt_claims(cookies.get(name)).get("iat", 0):
                    cookies[name] = value
            if cookies == self.cookies:
                return False

            # новый словарь целиком: из других потоков (ThreadsafeClient) куки могут читать прямо сейчас
            self.cookies = cookies
            if "access" in new:
                self._access_expires_at = jwt_claims(cookies.get("access")).get("exp")
            if new.get("refresh") or new.get("token"):
                self._refresh_blocked_until = 0.0
            self._cookies_version += 1
            return True

    def merge_cookies(self, cookies: dict[str, str]) -> bool:
        new = {name: value for name, value in cookies.items() if name in AUTH_COOKIES and value}
        if not new or not self._merge_auth_cookies(new):
            return False
        with self._cookies_lock:
            # эти куки пришли снаружи — отдавать их обратно в on_cookies_update незачем
            self._notified_version = max(self._notified_version, self._cookies_version)
        return True

    async def _notify_cookies_update(self):
        if not self.on_cookies_update:
            return
        # по очереди и не старее уже отданных: колбэк может писать файлы и ждать сам
        async with self._callback_lock:
            version, cookies = self._cookies_version, self.cookies
            if version <= self._notified_version:
                return
            self._notified_version = version
            try:
                result = self.on_cookies_update(dict(cookies))
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.debug(f"Ошибка в on_cookies_update: {traceback.format_exc()}")

    async def _post_refresh(self, refresh: str) -> Response:
        headers = {
            "accept": "*/*",
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "cookie": "; ".join(f"{k}={v}" for k, v in {**self.cookies, "refresh": refresh}.items()),
            "origin": BASE_URL,
            "referer": f"{BASE_URL}/",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "user-agent": self.user_agent,
        }
        # колбэк — после того, как отпустим _auth_lock: иначе колбэк с запросом к Playerok повиснет
        return await self.request("POST", REFRESH_URL, headers=headers, inspect_body=False, notify_cookies=False)

    async def refresh_session(self, generation: int | None = None) -> str:
        if self.api_key:
            return "not-applicable"
        self._bind_loop()
        async with self._auth_lock:
            if generation is not None and generation != self.auth_generation:
                return "refreshed"

            refresh = self._refresh_token()
            if not refresh or _wall() < self._refresh_blocked_until:
                return "not-applicable"
            if _wall() < self._refresh_retry_at or _wall() - self._refreshed_at < REFRESH_MIN_INTERVAL:
                return "failed"

            try:
                resp = await self._post_refresh(refresh)
                if resp.status_code == 401 and resp.headers.get("X-Auth-Refresh") != "skip":
                    await _sleep(1) # прежде чем решить, что из аккаунта вышли, переспрашиваем — вдруг сбой
                    resp = await self._post_refresh(refresh)
            except (NetworkError, BotCheckError) as e:
                logger.debug(f"Не удалось продлить сессию: {e}")
                self._refresh_retry_at = _wall() + REFRESH_COOLDOWN
                return "failed"

            if resp.status_code == 204:
                if "refresh" not in self.cookies:
                    self.cookies = {**self.cookies, "refresh": refresh}
                    self._cookies_version += 1
                self._refresh_blocked_until = 0.0
                self._refreshed_at = _wall()
                self.auth_generation += 1
                try:
                    # срок по часам Playerok переводим в свои: локальное время может спешить или отставать
                    ttl = float(resp.headers.get("X-Auth-Access-Expires-At")) - parsedate_to_datetime(resp.headers.get("Date")).timestamp()
                    self._access_expires_at = _wall() + ttl
                except Exception:
                    self._access_expires_at = jwt_claims(self.cookies.get("access")).get("exp") or _wall() + 600
                logger.debug("Сессия Playerok продлена")
                status = "refreshed"
            elif resp.status_code != 401:
                logger.debug(f"Не удалось продлить сессию: код ответа {resp.status_code}")
                self._refresh_retry_at = _wall() + REFRESH_COOLDOWN
                return "failed"
            elif resp.headers.get("X-Auth-Refresh") == "skip":
                status = "no-refresh-session"
                self._refresh_blocked_until = float("inf")
            else:
                status = "session-ended"
                self._refresh_blocked_until = _wall() + SESSION_ENDED_BLOCK

        if status == "refreshed":
            await self._notify_cookies_update()
            return status

        logger.debug(f"Playerok не продлил сессию: {status}")
        if status == "session-ended":
            await self._notify_session_ended()
        return status

    async def _notify_session_ended(self):
        if not self.on_session_ended:
            return
        try:
            result = self.on_session_ended()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.debug(f"Ошибка в on_session_ended: {traceback.format_exc()}")

    async def send_with_key(self, send: Callable[[], Awaitable[Response]]) -> Response:
        resp = await send()
        if resp.status_code == 401 and not self._key_rejected:
            # с 401 запрос не выполнялся, повторить можно любой: прежде чем решить, что ключ отозван, переспрашиваем
            await _sleep(1)
            resp = await send()
        self._key_rejected = resp.status_code == 401
        if not self._key_rejected:
            return resp

        if _wall() >= self._key_notified_until:
            self._key_notified_until = _wall() + SESSION_ENDED_BLOCK
            logger.debug("Playerok не принял API-ключ")
            await self._notify_session_ended()
        raise UnauthorizedError()

    async def ensure_fresh_access(self) -> bool:
        if self.api_key:
            return False
        if not self.cookies.get("refresh") or _wall() < self._refresh_blocked_until:
            return False
        expires_at = self._access_expires_at
        if expires_at is not None and expires_at - _wall() > REFRESH_AHEAD:
            return False
        return await self.refresh_session(self.auth_generation) == "refreshed"

    async def close(self):
        session, self._session = self._session, None
        self._loop = None
        self._semaphore = None
        self._auth_lock = None
        self._callback_lock = None
        self._pause_until = 0.0
        if session is not None and id(session) not in self._inflight:
            await self._close_session(session)
