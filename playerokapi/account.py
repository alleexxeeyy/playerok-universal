from __future__ import annotations
from typing import *
from logging import getLogger
from typing import Literal
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import RLock

import json
import os
import time
import base64
import tempfile
import shutil
import uuid
import mimetypes
import traceback

import tls_requests
import curl_cffi

from . import types
from .exceptions import *
from .parser import *
from .enums import *
from .misc import (
    PERSISTED_QUERIES, 
    QUERIES
)
from ._http import KEY_GRAPHQL_URL, _is_not_sent, clean_api_key, server_clock_offset


logger = getLogger("playerokapi")

AUTH_COOKIES = ("token", "access", "refresh")
REFRESH_URL = "https://sapi.playerok.com/auth/v1/auth/refresh"
REFRESH_AHEAD = 60 # продлеваем сессию заранее, как браузер — за минуту до истечения access
REFRESH_COOLDOWN = 30
REFRESH_MIN_INTERVAL = 15 # только что продлили, а Playerok всё равно не пускает — дело не в токене
SESSION_ENDED_BLOCK = 600


def get_account() -> Account | None:
    if hasattr(Account, "instance"):
        return getattr(Account, "instance")


def _jwt_claims(token: str | None) -> dict:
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


def _auth_set_cookies(resp) -> dict[str, str | None]:
    # None — Playerok удалил куку
    cookies = {}
    try: headers = [v for k, v in resp.headers.multi_items() if k.lower() == "set-cookie"]
    except Exception: return cookies

    for header in headers:
        pair, *attrs = header.split(";")
        name, _, value = pair.partition("=")
        name, value = name.strip(), value.strip()
        if name in AUTH_COOKIES:
            cookies[name] = None if _is_expired_cookie(value, attrs) else value
    return cookies


class Account:
    """
    Класс, описывающий данные и методы Playerok аккаунта.

    :param token: Токен аккаунта.
    :type token: `str` or `None`

    :param ddg5: Cookie для обхода защиты DDoS-Guard (полное название: `__ddg5_`).
                \n **Примечание:** эта Cookie "умирает" каждый раз, когда:
                \n - меняется IP
                \n - меняется User-Agent / TLS fingerprint
                \n - сервер обновил ключи/алгоритм
                \n Чтобы API работал, эта Cookie должна быть взята из Cookie-данных аккаунта, токен которого вы указали, и запросы должны идти с того же IP-адреса, под которым Вы авторизовывались на Playerok.
                \n Если она недействительна, при запросах будет вызываться исключение `BotCheckDetectedException`.
    :type ddg5: `str`

    :param cookies: Куки-данные авторизованного аккаунта. Можно указывать вместо параметров `token`, `ddg5`.
    :type cookies: `str` or `dict[str, str]` or `None`

    :param user_agent: Юзер-агент браузера.
    :type user_agent: `str` or `None`

    :param proxy: IPV4 прокси в формате: `user:pass@ip:port` или `ip:port`, _опционально_.
    :type proxy: `str` or `None`

    :param requests_timeout: Таймаут ожидания ответов на запросы.
    :type requests_timeout: `int`

    :param on_cookies_update: Функция, которую API вызывает со всеми куки-данными, когда Playerok их обновил (например, продлил сессию), _опционально_.
                \n Новые куки стоит сохранять: после перезапуска со старыми придётся лишний раз продлевать сессию.
    :type on_cookies_update: `Callable[[dict[str, str]], None]` or `None`

    :param on_session_ended: Функция, которую API вызывает, когда Playerok отказал в продлении сессии (например, из аккаунта вышли в браузере), _опционально_.
    :type on_session_ended: `Callable[[], None]` or `None`

    :param api_key: API-ключ Playerok (`plk_...`, выпускается на playerok.com/api-keys). С ним куки и юзер-агент не нужны, _опционально_.
                \n Если переданы и ключ, и куки, работает ключ. `on_session_ended` вызывается, когда ключ истёк или его отозвали.
    :type api_key: `str` or `None`
    """
    def __new__(cls, *args, **kwargs) -> Account:
        if not hasattr(cls, "instance"):
            cls.instance = super(Account, cls).__new__(cls)
        return getattr(cls, "instance")

    def __init__(
        self, 
        token: str = None, 
        ddg5: str = "", 
        cookies: str | dict[str, str] = None,
        user_agent: str = "", 
        proxy: str = None, 
        requests_timeout: int = 15,
        on_cookies_update: Callable[[dict[str, str]], None] | None = None,
        on_session_ended: Callable[[], None] | None = None,
        api_key: str | None = None,
        **kwargs
    ):
        api_key = clean_api_key(api_key)
        if not any((token, cookies, api_key)):
            raise TypeError("Должен быть указан один из обязательных аргументов: api_key, token или cookies")

        if getattr(self, "api_key", None) != api_key or not hasattr(self, "_key_notified_until"):
            self._key_rejected = False
            self._key_notified_until = 0.0
        self.api_key = api_key
        """API-ключ Playerok."""

        self.token = token
        """Токен сессии аккаунта."""

        self.ddg5 = ddg5
        """Cookie для обхода защиты DDoS-Guard."""

        self.cookies = dict(cookies) if isinstance(cookies, dict) else cookies
        """Куки-данные авторизованного аккаунта."""
        
        if isinstance(cookies, str):
            self.cookies = {
                c.split("=", 1)[0].strip(): c.split("=", 1)[1].strip() for c
                in cookies.split(";") if c.strip() and "=" in c
            }

        if not self.cookies:
            self.cookies = {
                "token": self.token,
                "__ddg5_": self.ddg5
            } if self.token else {}

        self.user_agent = user_agent or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
        """Юзер-агент браузера."""

        self.requests_timeout = requests_timeout
        """Таймаут ожидания ответов на запросы."""
        
        self.proxy = proxy
        """Прокси."""

        self.__proxy_string = f"http://{self.proxy.replace('https://', '').replace('http://', '')}" if self.proxy else None
        """Строка прокси."""

        self.base_url = "https://playerok.com"
        """Базовый URL для всех запросов."""

        self.id: str | None = None
        """ID аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.username: str | None = None
        """Никнейм аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.email: str | None = None
        """Email почта аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.role: str | None = None
        """Роль аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.support_chat_id: str | None = None
        """ID чата поддержки. \n\n_Заполняется при первом использовании get()_"""
        self.system_chat_id: str | None = None
        """ID системного чата. \n\n_Заполняется при первом использовании get()_"""
        self.unread_chats_counter: int | None = None
        """Количество непрочитанных чатов. \n\n_Заполняется при первом использовании get()_"""
        self.is_blocked: bool | None = None
        """Заблокирован ли аккаунт. \n\n_Заполняется при первом использовании get()_"""
        self.is_blocked_for: str | None = None
        """Причина блокировки аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.created_at: str | None = None
        """Дата создания аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.last_item_created_at: str | None = None
        """Дата создания последнего предмета. \n\n_Заполняется при первом использовании get()_"""
        self.has_frozen_balance: bool | None = None
        """Заморожен ли баланс аккаунта. \n\n_Заполняется при первом использовании get()_"""
        self.has_confirmed_phone_number: bool | None = None
        """Подтверждён ли номер телефона. \n\n_Заполняется при первом использовании get()_"""
        self.can_publish_items: bool | None = None
        """Может ли продавать предметы. \n\n_Заполняется при первом использовании get()_"""
        self.profile: AccountProfile | None = None
        """Профиль аккаунта (не путать с профилем пользователя). \n\n_Заполняется при первом использовании get()_"""

        self._is_initiated = False
        """Инициализирован ли аккаунт. """

        # аккаунт — синглтон: повторный Account(...) без колбэков их не сбрасывает
        if on_cookies_update is not None or not hasattr(self, "on_cookies_update"):
            self.on_cookies_update = on_cookies_update
            """Колбэк, получающий куки-данные после того, как Playerok их обновил."""
        if on_session_ended is not None or not hasattr(self, "on_session_ended"):
            self.on_session_ended = on_session_ended
            """Колбэк, который вызывается, когда Playerok отказал в продлении сессии."""

        if not hasattr(self, "_auth_lock"):
            self._auth_lock = RLock()
            self._callback_lock = RLock()
            self._auth_generation = 0
            self._cookies_version = 0
            self._notified_version = 0
            self._refreshed_at = 0.0
        auth_key = (self.cookies.get("token"), self.cookies.get("refresh"))
        if getattr(self, "_auth_key", None) != auth_key:
            # куки другие — то, что знали о прошлой сессии (отказ в продлении, паузы), к ним не относится
            self._auth_key = auth_key
            self._refresh_blocked_until = 0.0
            self._refresh_retry_at = 0.0
        self._access_expires_at = _jwt_claims(self.cookies.get("access")).get("exp")

        self._cert_path = os.path.join(os.path.dirname(__file__), "cacert.pem")
        self._tmp_cert_path = os.path.join(tempfile.gettempdir(), "cacert.pem")
        shutil.copyfile(self._cert_path, self._tmp_cert_path)

        self.clock_offset = getattr(self, "clock_offset", 0.0)
        """На сколько секунд часы Playerok впереди часов ПК."""

        self.__tls_requests = None
        self.__curl_session = None
        if not hasattr(self, "_Account__request_lock"): # поток, который сейчас шлёт запрос, держит именно этот лок
            self.__request_lock = RLock()

        self._refresh_clients()

    def _refresh_clients(self):
        if self.__tls_requests:
            self.__tls_requests.close()
        if self.__curl_session:
            self.__curl_session.close()

        self.__tls_requests = tls_requests.Client(
            proxy=self.__proxy_string
        )
        self.__curl_session = curl_cffi.Session(
            impersonate="chrome",
            timeout=self.requests_timeout,
            proxy=self.__proxy_string,
            verify=self._tmp_cert_path
        )

    def _cookie_header(self) -> str:
        return "; ".join([f"{k}={v}" for k, v in self.cookies.items()])

    def _refresh_token(self) -> str | None:
        if self.cookies.get("refresh"):
            return self.cookies["refresh"]
        # в новой схеме Playerok token совпадает с refresh — выручает, если скопировали только его
        claims = _jwt_claims(self.cookies.get("token"))
        if claims.get("sid") and claims.get("type") != "access":
            return self.cookies["token"]
        return None

    def _absorb_cookies(self, resp) -> bool:
        # колбэк здесь не зовём: вызывающий сделает это сам через _notify_cookies_update, когда отпустит _auth_lock
        if self.api_key:
            return False
        new = _auth_set_cookies(resp)
        if not new:
            return False

        with self._auth_lock:
            cookies = dict(self.cookies)
            for name, value in new.items():
                if value is None:
                    cookies.pop(name, None)
                # ответ, ушедший до продления сессии, не должен откатить токен на старый
                elif _jwt_claims(value).get("iat", 0) >= _jwt_claims(cookies.get(name)).get("iat", 0):
                    cookies[name] = value
            if cookies == self.cookies:
                return False

            # новый словарь целиком: другие потоки в это время могут собирать из старого заголовок cookie
            self.cookies = cookies
            self._auth_key = (cookies.get("token"), cookies.get("refresh"))
            if "access" in new:
                self._access_expires_at = _jwt_claims(cookies.get("access")).get("exp")
            if new.get("refresh") or new.get("token"):
                self._refresh_blocked_until = 0.0
            self._cookies_version += 1
        return True

    def _notify_cookies_update(self):
        if not self.on_cookies_update:
            return
        # колбэк зовём вне _auth_lock (он может писать файлы и ждать свои локи) и не отдаём ему куки старее уже отданных
        with self._callback_lock:
            version, cookies = self._cookies_version, self.cookies
            if version <= self._notified_version:
                return
            self._notified_version = version
            try: self.on_cookies_update(dict(cookies))
            except Exception: logger.debug(f"Ошибка в on_cookies_update: {traceback.format_exc()}")

    def _drop_jar_auth_cookies(self):
        # curl_cffi шлёт куки из своего хранилища отдельным заголовком — токены оттуда шли бы дублями наших
        try:
            jar = self.__curl_session.cookies.jar
            for c in list(jar):
                if c.name in AUTH_COOKIES:
                    jar.clear(c.domain, c.path, c.name)
        except Exception:
            pass

    @staticmethod
    def _is_unauthenticated(data: dict) -> bool:
        if not isinstance(data, dict):
            return False
        errors = data.get("errors") or []
        if any(isinstance(e, dict) and (e.get("extensions") or {}).get("code") == "UNAUTHENTICATED" for e in errors):
            return True
        # так Playerok отвечает на viewer, если токен не принят
        result = data.get("data")
        return not errors and isinstance(result, dict) and "viewer" in result and result["viewer"] is None

    def _post_refresh(self, refresh: str):
        headers = {
            "accept": "*/*",
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "cookie": "; ".join([f"{k}={v}" for k, v in {**self.cookies, "refresh": refresh}.items()]),
            "origin": "https://playerok.com",
            "referer": "https://playerok.com/",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-site",
            "user-agent": self.user_agent
        }
        with self.__request_lock:
            r = self.__curl_session.post(REFRESH_URL, headers=headers, timeout=self.requests_timeout)
            self._drop_jar_auth_cookies()
        return r

    def refresh_session(self, generation: int | None = None) -> str:
        """
        Продлевает сессию аккаунта: получает от Playerok новые access/refresh токены и обновляет куки-данные.\n
        Вызывается сама, когда это нужно. Работает только для входов по новой схеме Playerok (в куках есть `refresh`).

        :param generation: Поколение сессии, которое видел вызывающий. Если сессию с тех пор уже продлили, повторно не продлевается, _опционально_.
        :type generation: `int` or `None`

        :return: Результат: `refreshed` — продлена, `session-ended` — Playerok отказал (из аккаунта вышли),
            `no-refresh-session` — сессию нельзя продлевать (старый вход), `not-applicable` — продлевать нечем, `failed` — не удалось, попробуем позже.
        :rtype: `str`
        """

        if self.api_key:
            return "not-applicable"

        with self._auth_lock:
            if generation is not None and generation != self._auth_generation:
                return "refreshed"

            refresh = self._refresh_token()
            if not refresh or time.time() < self._refresh_blocked_until:
                return "not-applicable"
            if time.time() < self._refresh_retry_at or time.time() - self._refreshed_at < REFRESH_MIN_INTERVAL:
                return "failed"

            try:
                r = self._post_refresh(refresh)
                if r.status_code == 401 and r.headers.get("X-Auth-Refresh") != "skip":
                    time.sleep(1) # прежде чем решить, что из аккаунта вышли, переспрашиваем — вдруг сбой
                    r = self._post_refresh(refresh)
            except Exception as e:
                logger.debug(f"Не удалось продлить сессию: {str(e).strip() or traceback.format_exc()}")
                self._refresh_retry_at = time.time() + REFRESH_COOLDOWN
                return "failed"

            if r.status_code == 204:
                if "refresh" not in self.cookies:
                    self.cookies = {**self.cookies, "refresh": refresh}
                self._absorb_cookies(r)
                self._refresh_blocked_until = 0.0
                self._refreshed_at = time.time()
                self._auth_generation += 1
                try:
                    # срок по часам Playerok переводим в свои: локальное время может спешить или отставать
                    ttl = float(r.headers.get("X-Auth-Access-Expires-At")) - parsedate_to_datetime(r.headers.get("Date")).timestamp()
                    self._access_expires_at = time.time() + ttl
                except Exception:
                    self._access_expires_at = _jwt_claims(self.cookies.get("access")).get("exp") or time.time() + 600
                logger.debug("Сессия Playerok продлена")
                status = "refreshed"

            elif r.status_code != 401:
                logger.debug(f"Не удалось продлить сессию: код ответа {r.status_code}")
                self._refresh_retry_at = time.time() + REFRESH_COOLDOWN
                return "failed"
            elif r.headers.get("X-Auth-Refresh") == "skip":
                status = "no-refresh-session"
                self._refresh_blocked_until = float("inf")
            else:
                status = "session-ended"
                self._refresh_blocked_until = time.time() + SESSION_ENDED_BLOCK

        if status == "refreshed":
            self._notify_cookies_update()
            return status

        logger.debug(f"Playerok не продлил сессию: {status}")
        if status == "session-ended":
            self._notify_session_ended()
        return status

    def _notify_session_ended(self):
        if not self.on_session_ended:
            return
        try: self.on_session_ended()
        except Exception: logger.debug(f"Ошибка в on_session_ended: {traceback.format_exc()}")

    @staticmethod
    def _to_full_query(payload: dict) -> dict:
        # с API-ключом Playerok ждёт текст запроса, а методы ниже шлют его хеш
        if not isinstance(payload, dict) or "query" in payload or payload.get("operationName") not in QUERIES:
            return payload
        variables = payload.get("variables")
        return {
            "operationName": payload["operationName"],
            "query": QUERIES[payload["operationName"]],
            "variables": json.loads(variables) if isinstance(variables, str) else variables or {}
        }

    def ensure_fresh_access(self) -> bool:
        """
        Заранее продлевает сессию, если access-токен истёк или вот-вот истечёт.\n
        Вызывается сама перед каждым запросом.

        :return: Продлена ли сессия сейчас.
        :rtype: `bool`
        """

        if self.api_key or not self.cookies.get("refresh") or time.time() < self._refresh_blocked_until:
            return False
        expires_at = self._access_expires_at
        if expires_at is not None and expires_at - time.time() > REFRESH_AHEAD:
            return False
        return self.refresh_session(self._auth_generation) == "refreshed"

    def request(
        self, 
        method: Literal["get", "post"], 
        url: str, 
        headers: dict[str, str], 
        payload: dict[str, str] | None = None, 
        files: dict | None = None,
        pass_304: bool = True
    ) -> requests.Response:
        """
        Отправляет запрос на сервер playerok.com.

        :param method: Метод запроса: post, get.
        :type method: `str`

        :param url: URL запроса.
        :type url: `str`

        :param headers: Заголовки запроса.
        :type headers: `dict[str, str]`
        
        :param payload: Payload запроса.
        :type payload: `dict[str, str]` or `None`
        
        :param files: Файлы запроса.
        :type files: `dict` or `None`

        :return: Ответа запроса requests.
        :rtype: `requests.Response`
        """
        try: 
            x_gql_op = payload.get("operationName", "viewer")
        except: 
            x_gql_op = "viewer"

        self.ensure_fresh_access()
        auth_generation = self._auth_generation
        
        _headers = {
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
            "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "access-control-allow-headers": "sentry-trace, baggage",
            "apollo-require-preflight": "true",
            "apollographql-client-name": "web",
            "content-type": "application/json",
            "cookie": self._cookie_header(),
            "priority": "u=1, i",
            "origin": "https://playerok.com",
            "referer": "https://playerok.com/",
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
            "x-gql-op": x_gql_op,
            "x-gql-path": "/",
            "x-timezone-offset": "-240",
            "x-apollo-operation-name": x_gql_op
        }
        # ключ уходит только на API Playerok, на остальные адреса запросы идут как раньше
        with_key = bool(self.api_key) and url.rstrip("/") == f"{self.base_url}/graphql"
        if with_key:
            url = KEY_GRAPHQL_URL
            _headers = {
                "accept-language": _headers["accept-language"],
                "apollo-require-preflight": "true",
                "authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
                "user-agent": self.user_agent,
                "x-apollo-operation-name": x_gql_op
            }
            if files:
                del _headers["content-type"]
        headers = {k: v for k, v in _headers.items() if k not in headers.keys()}
        if not headers.get("cookie"):
            headers.pop("cookie", None)

        # viewer — чтение, а пометить чат прочитанным дважды безвредно: их повторяем и после таймаута
        idempotent = method == "get" or (isinstance(payload, dict) and payload.get("operationName") in ("viewer", "markChatAsRead"))
        if with_key and method == "get":
            full = self._to_full_query(payload)
            if full is not payload:
                method, payload = "post", full

        def make_req():
            err = ""

            for _ in range(3):
                try:
                    if method == "get":
                        r = self.__curl_session.get(
                            url=url, 
                            params=payload, 
                            headers=headers, 
                            timeout=self.requests_timeout
                        )
                    elif method == "post":
                        if files:
                            r = self.__tls_requests.post(
                                url=url, 
                                json=payload if not files else None, 
                                data=payload if files else None, 
                                headers=headers, 
                                files=files, 
                                timeout=self.requests_timeout
                            )
                        else:
                            r = self.__curl_session.post(
                                url=url, 
                                json=payload,
                                headers=headers, 
                                timeout=self.requests_timeout
                            )
                    return r
                except Exception as e:
                    err = str(e).strip() or traceback.format_exc()
                    logger.debug(f"Ошибка при отправке запроса: {err}")
                    self._refresh_clients()
                    if not idempotent and not _is_not_sent(e):
                        # мутация могла дойти до Playerok — повтор выполнил бы её второй раз (сообщение, подтверждение сделки)
                        raise RequestSendingError(url, err, maybe_sent=True)
                    logger.debug("Обновляю клиентов и отправляю запрос повторно...")
                
            raise RequestSendingError(url, err)

        sigs = [
            "<title>Just a moment...</title>",
            "window._cf_chl_opt",
            "Enable JavaScript and cookies to continue",
            "Checking your browser before accessing",
            "cf-browser-verification",
            "Cloudflare Ray ID"
        ]
        
        def send():
            with self.__request_lock:
                r = make_req()
                self._drop_jar_auth_cookies()
                offset = server_clock_offset(r)
                if offset is not None:
                    self.clock_offset = offset
            if any(sig in r.text for sig in sigs):
                raise BotCheckDetectedException()
            if self._absorb_cookies(r):
                self._notify_cookies_update()

            data = {}
            try: data = r.json()
            except: pass
            return r, data

        resp, json = send()

        if with_key:
            # файл, переданный потоком, уже прочитан — второй раз ушёл бы пустым
            can_repeat = not files or all(isinstance(f, tuple) and isinstance(f[1], bytes) for f in files.values())
            if resp.status_code == 401 and can_repeat and not self._key_rejected:
                # с 401 запрос не выполнялся, повторить можно любой: прежде чем решить, что ключ отозван, переспрашиваем
                time.sleep(1)
                resp, json = send()
            self._key_rejected = resp.status_code == 401
            if self._key_rejected:
                with self._auth_lock:
                    notify = time.time() >= self._key_notified_until
                    if notify:
                        self._key_notified_until = time.time() + SESSION_ENDED_BLOCK
                if notify:
                    logger.debug("Playerok не принял API-ключ")
                    self._notify_session_ended()
                raise UnauthorizedError()

        # access истёк или Playerok отозвал токен — продлеваем сессию и повторяем запрос
        # (файлы повторно не шлём: их потоки уже прочитаны — но сессию продлеваем для следующих запросов)
        if self._is_unauthenticated(json) and self.refresh_session(auth_generation) == "refreshed" and not files:
            headers["cookie"] = self._cookie_header()
            resp, json = send()

        if "errors" in json:
            raise RequestPlayerokError(resp)

        if resp.status_code != 200 and not (resp.status_code == 304 and pass_304):
           raise RequestFailedError(resp)
        
        return resp
    
    def get(self) -> Account:
        """
        Получает/обновляет данные об аккаунте.

        :return: Объект аккаунта с обновлёнными данными.
        :rtype: `playerokapi.account.Account`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "viewer",
            "query": QUERIES.get("viewer"),
            "variables": {}
        }
        
        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        data: dict = r["data"]["viewer"]
        if data is None:
            raise UnauthorizedError()
        
        self.id = data.get("id")
        self.username = data.get("username")
        self.email = data.get("email")
        self.role = data.get("role")
        self.has_frozen_balance = data.get("hasFrozenBalance")
        self.support_chat_id = data.get("supportChatId")
        self.system_chat_id = data.get("systemChatId")
        self.unread_chats_counter = data.get("unreadChatsCounter")
        self.is_blocked = data.get("isBlocked")
        self.is_blocked_for = data.get("isBlockedFor")
        self.created_at = data.get("createdAt")
        self.last_item_created_at = data.get("lastItemCreatedAt")
        self.has_confirmed_phone_number = data.get("hasConfirmedPhoneNumber")
        self.can_publish_items = data.get("canPublishItems")
        self.unread_chats_counter = data.get("unreadChatsCounter")
        self._is_initiated = True

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "user",
            "variables": json.dumps({
                "username": self.username, 
                "hasSupportAccess": False
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("user")
                }
            })
        }
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        data: dict = r["data"]["user"]
        
        if data.get("__typename") == "User": 
            self.profile = account_profile(data)
        
        return self
    
    def get_user(
        self, 
        id: str | None = None, 
        username: str | None = None
    ) -> types.UserProfile:
        """
        Получает профиль пользователя.\n
        Можно получить по любому из двух параметров:

        :param id: ID пользователя, _опционально_.
        :type id: `str` or `None`

        :param username: Никнейм пользователя, _опционально_.
        :type username: `str` or `None`

        :return: Объект профиля пользователя.
        :rtype: `playerokapi.types.UserProfile`
        """

        if not any((id, username)):
            raise TypeError("Не был передан ни один из обязательных аргументов: id, username")
        
        headers = {"accept": "*/*"}
        payload = {
            "operationName": "user",
            "variables": json.dumps({
                "id": id, 
                "username": username, 
                "hasSupportAccess": False
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("user")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        data: dict = r["data"]["user"]
        type_name = data.get("__typename")
        
        if type_name == "UserFragment": 
            profile = data
        elif type_name == "User": 
            profile = data.get("profile")
        else: 
            profile = None
        
        return user_profile(profile)

    def get_deals(
        self, 
        statuses: list[ItemDealStatuses] | None = None, 
        direction: ItemDealDirections | None = None, 
        count: int = 24, 
        after_cursor: str = None
    ) -> types.ItemDealList:
        """
        Получает сделки аккаунта.

        :param statuses: Статусы, сделки которых нужно получать, _опционально_.
        :type statuses: `list[playerokapi.enums.ItemDealsStatuses]` or `None`

        :param direction: Направление сделок, _опционально_.
        :type direction: `playerokapi.enums.ItemDealsDirections` or `None`

        :param count: Кол-во сделок, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str`
        
        :return: Страница сделок.
        :rtype: `playerokapi.types.ItemDealList`
        """

        if not self._is_initiated:
            raise NotInitiatedError()

        str_statuses = [status.name for status in statuses] if statuses else None
        str_direction = direction.name if direction else None
        
        headers = {"accept": "*/*"}
        payload = {
            "operationName": "deals",
            "variables": json.dumps({
                "pagination": {
                    "first": count, 
                    "after": after_cursor
                }, 
                "filter": {
                    "userId": self.id, 
                    "direction": str_direction, 
                    "status": str_statuses
                }, 
                "showForbiddenImage": True
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("deals")
                }
            })
        }
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return item_deal_list(r["data"]["deals"])

    def get_deal(
        self, 
        deal_id: str
    ) -> types.ItemDeal:
        """
        Получает сделку.

        :param deal_id: ID сделки.
        :type deal_id: `str`
        
        :return: Объект сделки.
        :rtype: `playerokapi.types.ItemDeal`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "deal",
            "variables": json.dumps({
                "id": deal_id,
                "hasSupportAccess": False,
                "showForbiddenImage": True
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("deal")
                }
            })
        } 
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return item_deal(r["data"]["deal"])
    
    def update_deal(
        self, 
        deal_id: str, 
        new_status: ItemDealStatuses
    ) -> types.ItemDeal:
        """
        Обновляет статус сделки
        (используется, чтобы подтвердить, оформить возврат и т.д).

        :param deal_id: ID сделки.
        :type deal_id: `str`

        :param new_status: Новый статус сделки.
        :type new_status: `playerokapi.enums.ItemDealStatuses`
        
        :return: Объект обновлённой сделки.
        :rtype: `playerokapi.types.ItemDeal`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "updateDeal",
            "variables": {
                "input": {
                    "id": deal_id,
                    "status": new_status.name
                }
            },
            "query": QUERIES.get("updateDeal")
        }
        
        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return item_deal(r["data"]["updateDeal"])

    def get_games(
        self, 
        name: str | None = None, 
        type: GameTypes | None = None, 
        count: int = 24, 
        after_cursor: str = None
    ) -> types.GameList:
        """
        Получает все игры или/и приложения.

        :param name: Название игры (необязательно полное), _опционально_.
        :type name: `name` or `None`

        :param type: Тип игр, которые нужно получать. По умолчанию не указано, значит будут все сразу, _опционально_.
        :type type: `playerokapi.enums.GameTypes` or `None`

        :param count: Кол-во игр, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str`
        
        :return: Страница игр.
        :rtype: `playerokapi.types.GameList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "games",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "name": name,
                    "type": type.name if type else None
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("games")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game_list(r["data"]["games"])
    
    def get_game(
        self, 
        id: str | None = None, 
        slug: str | None = None
    ) -> types.Game:
        """
        Получает игру/приложение.\n
        Можно получить по любому из двух параметров:

        :param id: ID игры/приложения, _опционально_.
        :type id: `str` or `None`

        :param slug: Имя страницы игры/приложения, _опционально_.
        :type slug: `str` or `None`
        
        :return: Объект игры.
        :rtype: `playerokapi.types.Game`
        """

        if not any((id, slug)):
            raise TypeError("Не был передан ни один из обязательных аргументов: id, slug")
        
        headers = {"accept": "*/*"}
        payload = {
            "operationName": "GamePage",
            "variables": json.dumps({
                "id": id,
                "slug": slug
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("GamePage")
                }
            })
        }
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game(r["data"]["game"])

    def get_game_category(
        self, 
        id: str | None = None, 
        game_id: str | None = None,
        slug: str | None = None
    ) -> types.GameCategory:
        """
        Получает категорию игры/приложения.\n
        Можно получить параметру `id` или по связке параметров `game_id` и `slug`

        :param id: ID категории, _опционально_.
        :type id: `str` or `None`

        :param game_id: ID игры категории (лучше указывать в связке со slug, чтобы находить точную категорию), _опционально_.
        :type game_id: `str` or `None`

        :param slug: Имя страницы категории, _опционально_.
        :type slug: `str` or `None`
        
        :return: Объект категории игры.
        :rtype: `playerokapi.types.GameCategory`
        """

        if not id and not all((game_id, slug)):
            if not id and (game_id or slug):
                raise TypeError("Связка аргументов game_id, slug была передана не полностью")
            raise TypeError("Не был передан ни один из обязательных аргументов: id, game_id, slug")

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "GamePageCategory",
            "variables": json.dumps({
                "id": id,
                "gameId": game_id,
                "slug": slug
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("GamePageCategory")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game_category(r["data"]["gameCategory"])
    
    def get_game_category_agreements(
        self, 
        game_category_id: str, 
        user_id: str | None = None,
        count: int = 24, 
        after_cursor: str | None = None
    ) -> types.GameCategoryAgreementList:
        """
        Получает соглашения пользователя на продажу предметов в категории (если пользователь уже принял эти соглашения - список будет пуст).

        :param game_category_id: ID категории игры.
        :type game_category_id: `str`

        :param user_id: ID пользователя, чьи соглашения нужно получить. Если не указан, будет получать по ID вашего аккаунта, _опционально_.
        :type user_id: `str` or `None`

        :param count: Кол-во соглашений, которые нужно получить (не более 24 за один запрос).
        :type count: `int`
        
        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница соглашений.
        :rtype: `playerokapi.types.GameCategoryAgreementList`
        """

        if not user_id and not self._is_initiated:
            raise NotInitiatedError()

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "gameCategoryAgreements",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "gameCategoryId": game_category_id,
                    "userId": user_id if user_id else self.id
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("gameCategoryAgreements")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game_category_agreement_list(r["data"]["gameCategoryAgreements"])
    
    def get_game_category_obtaining_types(
        self, 
        game_category_id: str, 
        count: int = 24,
        after_cursor: str | None = None
    ) -> types.GameCategoryObtainingTypeList:
        """
        Получает типы (способы) получения предмета в категории.
        
        :param game_category_id: ID категории игры.
        :type game_category_id: `str`

        :param count: Кол-во соглашений, которые нужно получить (не более 24 за один запрос).
        :type count: `int`
        
        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница соглашений.
        :rtype: `playerokapi.types.GameCategoryAgreementList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "gameCategoryObtainingTypes",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "gameCategoryId": game_category_id
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("gameCategoryObtainingTypes")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game_category_obtaining_type_list(r["data"]["gameCategoryObtainingTypes"])
    
    def get_game_category_instructions(
        self, 
        game_category_id: str, 
        obtaining_type_id: str, 
        count: int = 24,
        type: GameCategoryInstructionTypes | None = None, 
        after_cursor: str | None = None
    ) -> types.GameCategoryInstructionList:
        """
        Получает инструкции по продаже/покупке в категории.
        
        :param game_category_id: ID категории игры.
        :type game_category_id: `str`
        
        :param obtaining_type_id: ID типа (способа) получения предмета.
        :type obtaining_type_id: `str`

        :param count: Кол-во инструкций, которые нужно получить (не более 24 за один запрос).
        :type count: `int`
        
        :param type: Тип инструкции: для продавца или для покупателя, _опционально_.
        :type type: `enums.GameCategoryInstructionTypes` or `None`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница инструкий.
        :rtype: `playerokapi.types.GameCategoryInstructionList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "gameCategoryInstructions",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "gameCategoryId": game_category_id,
                    "obtainingTypeId": obtaining_type_id,
                    "type": type.name if type else None
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("gameCategoryInstructions")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game_category_instruction_list(r["data"]["gameCategoryInstructions"])

    def get_game_category_data_fields(
        self, 
        game_category_id: str, 
        obtaining_type_id: str, 
        count: int = 24,
        type: GameCategoryDataFieldTypes | None = None, 
        after_cursor: str | None = None
    ) -> types.GameCategoryDataFieldList:
        """
        Получает поля с данными категории (которые отправляются после покупки).
        
        :param game_category_id: ID категории игры.
        :type game_category_id: `str`
        
        :param obtaining_type_id: ID типа (способа) получения предмета.
        :type obtaining_type_id: `str`

        :param count: Кол-во инструкций, которые нужно получить (не более 24 за один запрос).
        :type count: `int`
        
        :param type: Тип полей с данными, _опционально_.
        :type type: `enums.GameCategoryDataFieldTypes` or `None`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница полей с данными.
        :rtype: `playerokapi.types.GameCategoryDataFieldList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "gameCategoryDataFields",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "gameCategoryId": game_category_id,
                    "obtainingTypeId": obtaining_type_id,
                    "type": type.name if type else None
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("gameCategoryDataFields")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return game_category_data_field_list(r["data"]["gameCategoryDataFields"])
    
    def get_chats(
        self, 
        count: int = 24, 
        type: ChatTypes | None = None,
        status: ChatStatuses | None = None, 
        after_cursor: str | None = None
    ) -> types.ChatList:
        """
        Получает все чаты аккаунта.

        :param count: Кол-во чатов, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param type: Тип чатов, которые нужно получать. По умолчанию не указано, значит будут все сразу, _опционально_.
        :type type: `playerokapi.enums.ChatTypes` or `None`

        :param status: Статус чатов, которые нужно получать. По умолчанию не указано, значит будут любые, _опционально_.
        :type status: `playerokapi.enums.ChatStatuses` or `None`
        
        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница чатов.
        :rtype: `playerokapi.types.ChatList`
        """

        if not self._is_initiated:
            raise NotInitiatedError()
        
        headers = {"accept": "*/*"}
        payload = {
            "operationName": "userChats",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "userId": self.id,
                    "type": type.name if type else None,
                    "status": status.name if status else None
                },
                "hasSupportAccess": False
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("userChats")
                }
            })
        }
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return chat_list(r["data"]["chats"])
    
    def get_chat(
        self, 
        chat_id: str
    ) -> types.Chat:
        """
        Получает чат.

        :param chat_id: ID чата.
        :type chat_id: `str`
        
        :return: Объект чата.
        :rtype: `playerokapi.types.Chat`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "chat",
            "variables": json.dumps({
                "id": chat_id,
                "hasSupportAccess": False
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("chat")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return chat(r["data"]["chat"])
    
    def get_chat_by_username(
        self, 
        username: str
    ) -> types.Chat | None:
        """
        Получает чат по никнейму собеседника.

        :param username: Никнейм собеседника.
        :type username: `str`

        :return: Объект чата.
        :rtype: `playerokapi.types.Chat` or `None`
        """
        next_cursor = None
        while True:
            chats = self.get_chats(count=24, after_cursor=next_cursor)
            for chat in chats.chats:
                if any(user for user in chat.users if user.username.lower() == username.lower()):
                    return chat
            if not chats.page_info.has_next_page:
                break
            next_cursor = chats.page_info.end_cursor
    
    def get_chat_messages(
        self, 
        chat_id: str, 
        count: int = 24,
        after_cursor: str | None = None
    ) -> types.ChatMessageList:
        """
        Получает сообщения чата.

        :param chat_id: ID чата.
        :type chat_id: `str`

        :param count: Кол-во сообщений, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница сообщений.
        :rtype: `playerokapi.types.ChatMessageList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "chatMessages",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": {
                    "chatId": chat_id
                },
                "hasSupportAccess": False,
                "showForbiddenImage": True
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("chatMessages")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return chat_message_list(r["data"]["chatMessages"])

    def mark_chat_as_read(
        self, 
        chat_id: str
    ) -> types.Chat:
        """
        Помечает чат как прочитанный (все сообщения).

        :param chat_id: ID чата.
        :type chat_id: `str`

        :return: Объект чата с обновлёнными данными.
        :rtype: `playerokapi.types.Chat`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "markChatAsRead",
            "query": QUERIES.get("markChatAsRead"),
            "variables": {
                "input": {
                    "chatId": chat_id
                }
            }
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return chat(r["data"]["markChatAsRead"])

    def _resolve_image_file(self, image: str | bytes) -> tuple[str, object, str]:
        if isinstance(image, (bytes, bytearray)):
            sig = bytes(image[:12])
            if sig[:8] == b'\x89PNG\r\n\x1a\n':
                ext, content_type = "png", "image/png"
            elif sig[:3] == b'\xff\xd8\xff':
                ext, content_type = "jpg", "image/jpeg"
            elif sig[:6] in (b'GIF87a', b'GIF89a'):
                ext, content_type = "gif", "image/gif"
            elif sig[:4] == b'RIFF' and sig[8:12] == b'WEBP':
                ext, content_type = "webp", "image/webp"
            else:
                ext, content_type = "bin", "application/octet-stream"
            return f"image.{ext}", bytes(image), content_type
        else:
            filename = os.path.basename(image)
            content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            with open(image, "rb") as f:
                return filename, f.read(), content_type

    def download_file(self, url: str) -> bytes:
        """
        Скачивает файл по прямой ссылке.

        :param url: Ссылка на файл.
        :type url: `str`

        :return: Байты файла.
        :rtype: `bytes`
        """

        err = ""
        for _ in range(3):
            try:
                with self.__request_lock:
                    r = self.__curl_session.get(
                        url=url,
                        headers={"user-agent": self.user_agent},
                        timeout=self.requests_timeout
                    )
            except Exception as e:
                err = str(e).strip() or traceback.format_exc()
                self._refresh_clients()
                continue

            if r.status_code == 200:
                return r.content
            err = f"код ответа {r.status_code}"

        raise RequestSendingError(url, err)

    def upload_chat_image_into_temporary_store(
        self,
        image: str | bytes,
        chat_id: str
    ) -> types.Chat:
        """
        Выкладывает изображение чата во временное хранилище
        (перед отправкой сообщения с изображением).

        :param image: Путь к изображению или байты изображения.
        :type image: `str` or `bytes`

        :param chat_id: ID чата.
        :type chat_id: `str`

        :return: Объект временного вложения.
        :rtype: `playerokapi.types.TemporaryAttachmentUploadOutput`
        """

        headers = {"accept": "*/*"}
        operations = {
            "operationName": "uploadChatImageIntoTemporaryStore",
            "query": QUERIES.get("uploadChatImageIntoTemporaryStore"),
            "variables": {
                "file": None,
                "input": {
                    "chatId": chat_id,
                    "clientAttachmentId": str(uuid.uuid4())
                }
            }
        }

        filename, file_obj, content_type = self._resolve_image_file(image)
        files = {"1": (filename, file_obj, content_type)}
        map = {"1": ["variables.file"]}
        payload = {
            "operations": json.dumps(operations),
            "map": json.dumps(map)
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload, files).json()
        return temporary_attachment_upload_output(r["data"]["uploadChatImageIntoTemporaryStore"])

    def send_message(
        self,
        chat_id: str,
        text: str | None = None,
        images: list[str | bytes] = [],
        mark_chat_as_read: bool = False
    ) -> types.ChatMessage:
        """
        Отправляет сообщение в чат.
        Можно отправить текстовое сообщение `text` или изображения `images`.

        :param chat_id: ID чата, в который нужно отправить сообщение.
        :type chat_id: `str`

        :param text: Текст сообщения, _опционально_.
        :type text: `str` or `None`

        :param images: Список изображений — пути к файлам или байты, _опционально_.
        :type images: `list[str | bytes]`

        :param mark_chat_as_read: Пометить чат как прочитанный перед отправкой, _опционально_.
        :type mark_chat_as_read: `bool`

        :return: Объект отправленного сообщения.
        :rtype: `playerokapi.types.ChatMessage`
        """

        if not any((text, images)):
            raise TypeError("Не был передан ни один из обязательных аргументов: text, images")

        if mark_chat_as_read:
            self.mark_chat_as_read(chat_id=chat_id)

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "createChatMessage",
            "query": QUERIES.get("createChatMessage"),
            "variables": {
                "input": {
                    "chatId": chat_id,
                    "imagesIds": [],
                    "text": text or ""
                }
            }
        }

        for image in images:
            uploaded = self.upload_chat_image_into_temporary_store(image, chat_id)
            if uploaded:
                payload["variables"]["input"]["imagesIds"].append(uploaded.id)

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return chat_message(r["data"]["createChatMessage"])
 
    def create_item(
        self, 
        game_category_id: str, 
        obtaining_type_id: str, 
        name: str, 
        price: int, 
        description: str, 
        options: list[GameCategoryOption] | dict,
        data_fields: list[GameCategoryDataField],
        attachments: list[str | bytes]  # ← было: list[str]
    ) -> types.Item:
        """
        Создаёт предмет (после создания помещается в черновик, а не сразу выставляется на продажу).

        :param game_category_id: ID категории игры, в которой необходимо создать предмет.
        :type game_category_id: `str`

        :param obtaining_type_id: ID типа получения предмета.
        :type obtaining_type_id: `str`

        :param name: Название предмета.
        :type name: `str`

        :param price: Цена предмета.
        :type price: `int` or `str`

        :param description: Описание предмета.
        :type description: `str`

        :param options: Массив **выбранных** опций (аттрибутов) предмета,
            либо готовый словарь аттрибутов вида `{поле: значение}`.
        :type options: `list[playerokapi.types.GameCategoryOption]` or `dict`

        :param data_fields: Массив полей с данными предмета. \n
            !!! Должны быть заполнены данные с типом поля `ITEM_DATA`, то есть те данные, которые указываются при заполнении информации о товаре.
            Поля с типом `OBTAINING_DATA` **заполнять и передавать не нужно**, так как эти данные будет указывать сам покупатель при оформлении предмета.
        :type data_fields: `list[playerokapi.types.GameCategoryDataField]`

        :param attachments: Массив файлов-приложений предмета. Пути к файлам или байты.
        :type attachments: `list[str | bytes]`

        :return: Объект созданного предмета.
        :rtype: `playerokapi.types.Item`
        """
        payload_attributes = options if isinstance(options, dict) else {option.field: option.value for option in options}
        payload_data_fields = [{"fieldId": field.id, "value": field.value} for field in data_fields]

        headers = {"accept": "*/*"}
        operations = {
            "operationName": "createItem",
            "query": QUERIES.get("createItem"),
            "variables": {
                "input": {
                    "gameCategoryId": game_category_id,
                    "obtainingTypeId": obtaining_type_id,
                    "name": name,
                    "price": int(price),
                    "description": description,
                    "attributes": payload_attributes,
                    "dataFields": payload_data_fields
                },
                "attachments": [None] * len(attachments)
            }
        }
        
        map = {}
        files = {}
        
        for i, att in enumerate(attachments, start=1):
            filename, file_obj, content_type = self._resolve_image_file(att)
            map[str(i)] = [f"variables.attachments.{i-1}"]
            files[str(i)] = (filename, file_obj, content_type)
        
        payload = {
            "operations": json.dumps(operations),
            "map": json.dumps(map)
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload, files).json()
        return item(r["data"]["createItem"])
    
    def update_item(
        self, 
        id: str, 
        name: str | None = None, 
        price: int | None = None, 
        description: str | None = None, 
        options: list[GameCategoryOption] | None = None, 
        data_fields: list[GameCategoryDataField] | None = None, 
        remove_attachments: list[str] | None = None, 
        add_attachments: list[str | bytes] | None = None  # ← было: list[str] | None
    ) -> types.Item:
        """
        Обновляет предмет аккаунта.

        :param id: ID предмета.
        :type id: `str`

        :param name: Название предмета.
        :type name: `str` or `None`

        :param price: Цена предмета.
        :type price: `int` or `str` or `None`

        :param description: Описание предмета.
        :type description: `str` or `None`

        :param options: Массив **выбранных** опций (аттрибутов) предмета.
        :type options: `list[playerokapi.types.GameCategoryOption]` or `None`

        :param data_fields: Массив полей с данными предмета. \n
            !!! Должны быть заполнены данные с типом поля `ITEM_DATA`, то есть те данные, которые указываются при заполнении информации о товаре.
            Поля с типом `OBTAINING_DATA` **заполнять и передавать не нужно**, так как эти данные будет указывать сам покупатель при оформлении предмета.
        :type data_fields: `list[playerokapi.types.GameCategoryDataField]` or `None`

        :param remove_attachments: Массив ID файлов-приложений предмета, которые нужно удалить.
        :type remove_attachments: `list[str]` or `None`

        :param add_attachments: Массив файлов-приложений предмета, которые нужно добавить. Пути к файлам или байты.
        :type add_attachments: `list[str | bytes]` or `None`

        :return: Объект обновлённого предмета.
        :rtype: `playerokapi.types.Item`
        """
        payload_attributes = {option.field: option.value for option in options} if options is not None else None
        payload_data_fields = [{"fieldId": field.id, "value": field.value} for field in data_fields] if data_fields is not None else None
        
        headers = {"accept": "*/*"}
        operations = {
            "operationName": "updateItem",
            "query": QUERIES.get("updateItem"),
            "variables": {
                "input": {
                    "id": id
                },
                "addedAttachments": [None] * len(add_attachments) if add_attachments else None
            }
        }
        if name: operations["variables"]["input"]["name"] = name
        if price: operations["variables"]["input"]["price"] = int(price)
        if description: operations["variables"]["input"]["description"] = description
        if options: operations["variables"]["input"]["attributes"] = payload_attributes
        if data_fields: operations["variables"]["input"]["dataFields"] = payload_data_fields
        if remove_attachments: operations["variables"]["input"]["removedAttachments"] = remove_attachments

        map = {}
        files = {}
        
        for i, att in enumerate(add_attachments or [], start=1):
            filename, file_obj, content_type = self._resolve_image_file(att)
            map[str(i)] = [f"variables.addedAttachments.{i-1}"]
            files[str(i)] = (filename, file_obj, content_type)
        
        payload = {
            "operations": json.dumps(operations),
            "map": json.dumps(map)
        }
        
        r = self.request("post", f"{self.base_url}/graphql", headers, payload if files else operations, files if files else None).json()
        return item(r["data"]["updateItem"])

    def remove_item(
        self, 
        id: str
    ) -> bool:
        """
        Полностью удаляет предмет вашего аккаунта.

        :param id: ID предмета.
        :type id: `str`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "removeItem",
            "query": QUERIES.get("removeItem"),
            "variables": {
                "id": id,
            }
        }
        
        self.request("post", f"{self.base_url}/graphql", headers, payload)
        return True
    
    def publish_item(
        self, 
        item_id: str, 
        priority_status_id: str, 
        transaction_provider_id: TransactionProviderIds = TransactionProviderIds.LOCAL
    ) -> types.Item:
        """
        Выставляет предмет на продажу.

        :param item_id: ID предмета.
        :type item_id: `str`

        :param priority_status_id: ID статуса приоритета предмета, под которым его нужно выставить на продажу.
        :type priority_status_id: `str`

        :param transaction_provider_id: ID провайдера транзакции.
        :type transaction_provider_id: `playerokapi.types.TransactionProviderIds`

        :return: Объект опубликованного предмета.
        :rtype: `playerokapi.types.Item`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "publishItem",
            "query": QUERIES.get("publishItem"),
            "variables": {
                "input": {
                    "transactionProviderId": transaction_provider_id.name,
                    "priorityStatuses": [priority_status_id],
                    "itemId": item_id
                }
            }
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return item(r["data"]["publishItem"])

    def get_my_items(
        self, 
        game_id: str | None = None, 
        category_id: str | None = None, 
        obtaining_type_id: str | None = None, 
        statuses: list[ItemStatuses] = [ItemStatuses.APPROVED], 
        count: int = 24,
        after_cursor: str | None = None
    ) -> types.ItemProfileList:
        """
        Получает предметы вашего аккаунта.

        :param game_id: ID игры/приложения, _опционально_.
        :type game_id: `str` or `None`

        :param category_id: ID категории игры/приложения, _опционально_.
        :type category_id: `str` or `None`

        :param obtaining_type_id: ID типа получения товара, _опционально_.
        :type obtaining_type_id: `str` or `None`

        :param statuses: Статусы, предметы которых нужно получать.
        :type statuses: `list[playerokapi.enums.ItemStatuses]`

        :param count: Кол-во предеметов, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница профилей предметов.
        :rtype: `playerokapi.types.ItemProfileList`
        """
        
        headers = {"accept": "*/*"}
        filter = {
            "userId": self.id, 
            "status": [st.name for st in statuses if st] if statuses else None
        }
        if game_id: 
            filter["gameId"] = game_id
        elif category_id: 
            filter["gameCategoryId"] = category_id

        if obtaining_type_id:
            filter["obtainingTypeId"] = obtaining_type_id
            
        payload = {
            "operationName": "items",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": filter,
                "showForbiddenImage": True
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("items")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return item_profile_list(r["data"]["items"])

    def get_items(
        self, 
        game_id: str | None = None, 
        category_id: str | None = None, 
        obtaining_type_id: str | None = None, 
        statuses: list[ItemStatuses] = [ItemStatuses.APPROVED], 
        count: int = 24,
        after_cursor: str | None = None
    ) -> types.ItemProfileList:
        """
        Получает предметы игры/приложения.\n
        Можно получить по любому из двух параметров: `game_id`, `category_id`.

        :param game_id: ID игры/приложения, _опционально_.
        :type game_id: `str` or `None`

        :param category_id: ID категории игры/приложения, _опционально_.
        :type category_id: `str` or `None`

        :param obtaining_type_id: ID типа получения товара, _опционально_.
        :type obtaining_type_id: `str` or `None`

        :param statuses: Статусы, предметы которых нужно получать.
        :type statuses: `list[playerokapi.enums.ItemStatuses]`

        :param count: Кол-во предеметов, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница профилей предметов.
        :rtype: `playerokapi.types.ItemProfileList`
        """

        if not any((game_id, category_id)):
            raise TypeError("Не был передан ни один из обязательных аргументов: game_id, category_id")
        
        headers = {"accept": "*/*"}
        if not category_id:
            filter = {"gameId": game_id, "status": [st.name for st in statuses if st]}
        else:
            filter = {"gameCategoryId": category_id, "status": [st.name for st in statuses if st]}

        if obtaining_type_id:
            filter["obtainingTypeId"] = obtaining_type_id
            
        payload = {
            "operationName": "items",
            "variables": json.dumps({
                "pagination": {
                    "first": count,
                    "after": after_cursor
                },
                "filter": filter
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("items")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return item_profile_list(r["data"]["items"])

    def get_item(
        self, 
        id: str | None = None, 
        slug: str | None = None
    ) -> types.MyItem | types.Item | types.ItemProfile:
        """
        Получает предмет (товар).\n
        Можно получить по любому из двух параметров:

        :param id: ID предмета, _опционально_.
        :type id: `str` or `None`

        :param slug: Имя страницы предмета, _опционально_.
        :type slug: `str` or `None`
        
        :return: Объект предмета.
        :rtype: `playerokapi.types.MyItem` or `playerokapi.types.Item` or `playerokapi.types.ItemProfile`
        """

        if not any((id, slug)):
            raise TypeError("Не был передан ни один из обязательных аргументов: id, slug")
        
        headers = {"accept": "*/*"}
        payload = {
            "operationName": "item",
            "variables": json.dumps({
                "id": id,
                "slug": slug,
                "hasSupportAccess": False,
                "showForbiddenImage": True
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("item")
                }
            })
        }
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return item_by_typename(r["data"]["item"])

    def get_item_priority_statuses(
        self, 
        item_id: str, 
        item_price: int | str
    ) -> list[types.ItemPriorityStatus]:
        """
        Получает статусы приоритетов для предмета.

        :param item_id: ID предмета.
        :type item_id: `str`

        :param item_price: Цена предмета.
        :type item_price: `int` or `str`
        
        :return: Массив статусов приоритета предмета.
        :rtype: `list[playerokapi.types.ItemPriorityStatus]`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "itemPriorityStatuses",
            "variables": json.dumps({
                "itemId": item_id,
                "price": int(item_price)
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES.get("itemPriorityStatuses")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return [item_priority_status(status) for status in r["data"]["itemPriorityStatuses"]]

    def increase_item_priority_status(
        self, 
        item_id: str, 
        priority_status_id: str, 
        payment_method_id: TransactionPaymentMethodIds | None = None, 
        transaction_provider_id: TransactionProviderIds = TransactionProviderIds.LOCAL
    ) -> types.Item:
        """
        Повышает статус приоритета предмета.

        :param item_id: ID предмета.
        :type item_id: `str`

        :param priority_status_id: ID статуса приоритета, на который нужно изменить.
        :type priority_status_id: `int` or `str`

        :param payment_method_id: Метод оплаты, _опционально_.
        :type payment_method_id: `playerokapi.enums.TransactionPaymentMethodIds` or `None`

        :param transaction_provider_id: ID провайдера транзакции (LOCAL - с баланса кошелька на сайте).
        :type transaction_provider_id: `playerokapi.enums.TransactionProviderIds`
        
        :return: Объект обновлённого предмета.
        :rtype: `playerokapi.types.Item`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "increaseItemPriorityStatus",
            "query": QUERIES.get("increaseItemPriorityStatus"),
            "variables": {
                "input": {
                    "itemId": item_id,
                    "priorityStatuses": [priority_status_id],
                    "transactionProviderData": {
                        "paymentMethodId": payment_method_id.name if payment_method_id else None
                    },
                    "transactionProviderId": transaction_provider_id.name
                }
            }
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return item(r["data"]["increaseItemPriorityStatus"])

    def get_transaction_providers(
        self, 
        direction: TransactionProviderDirections = TransactionProviderDirections.IN
    ) -> list[types.TransactionProvider]:
        """
        Получает всех провайдеров транзакций.

        :param direction: Направление транзакций (пополнение/вывод).
        :type direction: `playerokapi.enums.TransactionProviderDirections`
        
        :return: Список провайдеров транзакий.
        :rtype: `list` of `playerokapi.types.TransactionProvider`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "transactionProviders",
            "variables": json.dumps({
                "filter": {
                    "direction": direction.name if direction else None
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("transactionProviders")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return [transaction_provider(provider) for provider in r["data"]["transactionProviders"]]

    def get_transactions(
        self, 
        status: TransactionStatuses | None = None,
        operation: TransactionOperations | None = None, 
        provider_id: TransactionProviderIds | None = None, 
        min_value: int | None = None,
        max_value: int | None = None, 
        from_date: datetime | None = None,
        to_date: datetime | None = None, 
        count: int = 24, 
        after_cursor: str | None = None
    ) -> TransactionList:
        """
        Получает все транзакции аккаунта.

        :param status: Статус транзакции, _опционально_.
        :type status: `playerokapi.enums.TransactionStatuses` or `None`

        :param operation: Операция транзакции, _опционально_.
        :type operation: `playerokapi.enums.TransactionOperations` or `None`

        :param provider_id: ID провайдера транзакции, _опционально_.
        :type provider_id: `playerokapi.enums.TransactionProviderIds` or `None`

        :param min_value: Минимальная сумма транзакции, _опционально_.
        :type min_value: `int` or `None`

        :param max_value: Максимальная сумма транзакции, _опционально_.
        :type max_value: `int` or `None`

        :param from_date: Минимальная дата транзакции, _опционально_.
        :type from_date: `datetime` or `None`

        :param to_date: Максимальная дата транзакции, _опционально_.
        :type to_date: `datetime` or `None`

        :param count: Кол-во транзакциий которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница транзакций.
        :rtype: `playerokapi.types.TransactionList`
        """

        if not self._is_initiated:
            raise NotInitiatedError()
        
        headers = {"accept": "*/*"}
        payload = {
            "operationName": "transactions",
            "variables": {
                "pagination": {
                    "first": count, 
                    "after": after_cursor
                }, 
                "filter": {
                    "userId": self.id
                }, 
                "hasSupportAccess": False
            },
            "extensions": {
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("transactions")
                }
            }
        }
        
        if status: payload["variables"]["filter"]["status"] = [status.name]
        if operation: payload["variables"]["filter"]["operation"] = [operation.name]
        if provider_id: payload["variables"]["filter"]["providerId"] = [provider_id.name]
        
        if min_value or max_value:
            payload["variables"]["filter"]["value"] = {}
            if min_value: payload["variables"]["filter"]["value"]["min"] = str(min_value)
            if max_value: payload["variables"]["filter"]["value"]["max"] = str(max_value)
        
        if from_date or to_date:
            payload["variables"]["filter"]["dateRange"] = {}
            if from_date: payload["variables"]["filter"]["dateRange"]["from"] = from_date.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            if to_date: payload["variables"]["filter"]["dateRange"]["to"] = to_date.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        payload["variables"] = json.dumps(payload["variables"])
        payload["extensions"] = json.dumps(payload["extensions"])
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return transaction_list(r["data"]["transactions"])
    
    def get_sbp_bank_members(self) -> list[SBPBankMember]:
        """
        Получает всех членов банка СБП.

        :return: Объект провайдера транзакции.
        :rtype: `list` of `playerokapi.types.SBPBankMember`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "SbpBankMembers",
            "variables": {},
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("SbpBankMembers")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return [sbp_bank_member(member) for member in r["data"]["sbpBankMembers"]]
    
    def get_verified_cards(
        self, 
        count: int = 24, 
        after_cursor: str | None = None,
        direction: SortDirections = SortDirections.ASC
    ) -> types.UserBankCardList:
        """
        Получает верифицированные карты аккаунта.

        :param count: Кол-во банковских карт, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`

        :param direction: Тип сортировки банковских карт.
        :type direction: `playerokapi.enums.SortDirections`
        
        :return: Страница банковских карт пользователя.
        :rtype: `playerokapi.types.UserBankCardList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "verifiedCards",
            "variables": json.dumps({
                "pagination": {
                    "first": count, 
                    "after": after_cursor
                }, 
                "sort": {
                    "direction": direction.name
                }, 
                "field": "createdAt"
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("verifiedCards")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return user_bank_card_list(r["data"]["verifiedCards"])
    
    def delete_card(
        self, 
        card_id: str
    ) -> bool:
        """
        Удаляет карту из сохранённых в аккаунте.

        :param card_id: ID банковской карты.
        :type card_id: `str`
        
        :return: True, если карта удалилась, иначе False
        :rtype: `bool`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "deleteCard",
            "query": QUERIES.get("deleteCard"),
            "variables": {
                "input": {
                    "cardId": card_id
                }
            }
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return r["data"]["deleteCard"]
    
    def request_withdrawal(
        self, 
        provider: TransactionProviderIds, 
        account: str, 
        value: int,
        payment_method_id: TransactionPaymentMethodIds | None = None,
        sbp_bank_member_id: str | None = None
    ) -> types.Transaction:
        """
        Создаёт запрос на вывод средств с баланса аккаунта.

        :param provider: Провайдер транзакции.
        :type provider: `playerokapi.enums.TransactionProviderIds`

        :param account: ID добавленной карты (или номер телефона, если провайдер СБП), на которую нужно совершить вывод.
        :type account: `str`

        :param value: Сумма вывода.
        :type value: `int`

        :param payment_method_id: ID платёжного метода, _опционально_.
        :type payment_method_id: `playerokapi.enums.TransactionPaymentMethodIds` or `None`

        :param sbp_bank_member_id: ID члена банка СБП (только если указан провайдер СБП), _опционально_.
        :type sbp_bank_member_id: `str` or `None`
        
        :return: Объект транзакции вывода.
        :rtype: `playerokapi.types.Transaction`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "requestWithdrawal",
            "query": QUERIES.get("requestWithdrawal"),
            "variables": {
                "input": {
                    "provider": provider.name,
                    "account": account,
                    "value": value,
                    "providerData": {
                        "paymentMethodId": payment_method_id.name if payment_method_id else None,
                        "sbpBankMemberId": sbp_bank_member_id if sbp_bank_member_id else None
                    }
                }
            }
        }
        
        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return transaction(r["data"]["requestWithdrawal"])
    
    def remove_transaction(
        self, 
        transaction_id: str
    ) -> types.Transaction:
        """
        Удаляет транзакцию (например, можно отменить вывод).

        :param transaction_id: ID транзакции.
        :type transaction_id: `str`
        
        :return: Объект отменённой транзакции.
        :rtype: `playerokapi.types.Transaction`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "removeTransaction",
            "query": QUERIES.get("removeTransaction"),
            "variables": {
                "id": transaction_id
            }
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return transaction(r["data"]["removeTransaction"])
    
    def get_message_templates(
        self, 
        type: MessageTemplateTypes = MessageTemplateTypes.ACTIVE_DEAL_PROBLEM,
        count: int = 24, 
        after_cursor: str | None = None
    ) -> types.MessageTemplateList:
        """
        Получает шаблонные сообщения.

        :param type: Тип шаблонных сообщений.
        :type type: `playerokapi.enums.MessageTemplateTypes`

        :param count: Кол-во сообщений, которые нужно получить (не более 24 за один запрос).
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница шаблонных сообщений.
        :rtype: `playerokapi.types.MessageTemplateList`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "messageTemplates",
            "variables": json.dumps({
                "pagination": {
                    "first": count, 
                    "after": after_cursor
                }, 
                "filter": {
                    "type": type.name
                }
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("messageTemplates")
                }
            })
        }

        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return message_template_list(r["data"]["messageTemplates"])
    
    def report_deal_problem(
        self, 
        deal_id: str,
        description: str,
        problem_type_id: str
    ) -> types.ItemDeal:
        """
        Создаёт проблему в сделке.

        :param deal_id: ID сделки.
        :type deal_id: `str`

        :param description: Описание проблемы.
        :type description: `str`

        :param problem_type_id: ID типа проблемы (шаблонного сообщения в `get_message_templates()`).
        :type problem_type_id: `str`
        
        :return: Объект обновлённой сделки.
        :rtype: `playerokapi.types.ItemDeal`
        """

        headers = {"accept": "*/*"}
        payload = {
            "operationName": "reportDealProblem",
            "query": QUERIES.get("reportDealProblem"),
            "variables": {
                "input": {
                    "dealId": deal_id,
                    "description": description,
                    "problemTypeId": problem_type_id
                }
            }
        }

        r = self.request("post", f"{self.base_url}/graphql", headers, payload).json()
        return transaction(r["data"]["reportDealProblem"])
    
    def get_my_reviews(
        self, 
        status: ReviewStatuses = ReviewStatuses.APPROVED, 
        comment_required: bool = False, 
        rating: int | None = None, 
        game_id: str | None = None, 
        category_id: str | None = None, 
        min_item_price: int | None = None, 
        max_item_price: int | None = None, 
        sort_direction: SortDirections = SortDirections.DESC, 
        sort_field: str = "createdAt", 
        count: int = 24, 
        after_cursor: str | None = None
    ) -> ReviewList:
        """
        Получает отзывы вашего аккаунта.

        :param status: Тип отзывов, которые нужно получить.
        :type status: `playerokapi.enums.ReviewStatuses`

        :param comment_required: Обязателен ли комментарий в отзыве, _опционально_.
        :type comment_required: `bool`

        :param rating: Рейтинг отзывов (1-5), _опционально_.
        :type rating: `int` or `None`

        :param game_id: ID игры отзывов, _опционально_.
        :type game_id: `str` or `None`

        :param category_id: ID категории отзывов, _опционально_.
        :type category_id: `str` or `None`

        :param min_item_price: Минимальная цена предмета отзыва, _опционально_.
        :type min_item_price: `bool` or `None`

        :param max_item_price: Максимальная цена предмета отзыва, _опционально_.
        :type max_item_price: `bool` or `None`

        :param sort_direction: Тип сортировки.
        :type sort_direction: `playerokapi.enums.SortDirections`

        :param sort_field: Поле, по которому будет идти сортировка (по умолчанию `createdAt` - по дате)
        :type sort_field: `str`

        :param count: Кол-во отзывов, которые нужно получить (не более 24 за один запрос), _опционально_.
        :type count: `int`

        :param after_cursor: Курсор, с которого будет идти парсинг (если нету - ищет с самого начала страницы), _опционально_.
        :type after_cursor: `str` or `None`
        
        :return: Страница отзывов.
        :rtype: `PlayerokAPI.types.ReviewList`
        """
        
        headers = {"Accept": "*/*"}
        filters = {
            "userId": self.id, 
            "hasComment": comment_required,
            "status": [status.name] if status else None
        }
        if game_id is not None:
            filters["gameId"] = game_id
        if category_id is not None:
            filters["categoryId"] = category_id
        if rating is not None:
            filters["rating"] = rating
        if min_item_price is not None or max_item_price is not None:
            item_price = {}
            if min_item_price is not None:
                item_price["min"] = min_item_price
            if max_item_price is not None:
                item_price["max"] = max_item_price
            filters["itemPrice"] = item_price
        
        payload = {
            "operationName": "testimonials",
            "variables": json.dumps({
                "pagination": {
                    "first": count, 
                    "after": after_cursor
                }, 
                "filter": filters, 
                "sort": {
                    "direction": sort_direction.name if sort_direction else None, 
                    "field": sort_field
                },
                "hasSupportAccess": False
            }),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1, 
                    "sha256Hash": PERSISTED_QUERIES.get("testimonials")
                }
            })
        }
        
        r = self.request("get", f"{self.base_url}/graphql", headers, payload).json()
        return review_list(r["data"]["testimonials"])