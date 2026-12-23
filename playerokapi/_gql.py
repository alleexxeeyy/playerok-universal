from __future__ import annotations

import json
from typing import Any

from curl_cffi import Response

from ._http import Transport, is_unauthenticated
from ._queries import PERSISTED_QUERIES, QUERIES
from .errors import GraphQLError, HTTPError


def _is_mutation(operation: str) -> bool:
    return QUERIES.get(operation, "").lstrip().startswith("mutation")


def _parse_response(operation: str, resp: Response) -> dict[str, Any]:
    try: data = resp.json()
    except ValueError: data = None

    if isinstance(data, dict) and data.get("errors"):
        raise GraphQLError(operation, data["errors"])
    if resp.status_code != 200:
        raise HTTPError(str(resp.url), resp.status_code, resp.text or "")
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise HTTPError(str(resp.url), resp.status_code, f"Ответ не похож на GraphQL: {(resp.text or '')[:200]}")
    return data["data"]


async def _send(transport: Transport, operation: str, variables: dict[str, Any]) -> Response:
    headers = transport.graphql_headers(operation) # заново на каждый запрос: куки могли обновиться

    if operation in PERSISTED_QUERIES and not transport.api_key:
        params = {
            "operationName": operation,
            "variables": json.dumps(variables),
            "extensions": json.dumps({
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": PERSISTED_QUERIES[operation]
                }
            })
        }
        return await transport.request("GET", transport.graphql_url, headers=headers, params=params)
    elif operation in QUERIES:
        payload = {
            "operationName": operation,
            "query": QUERIES[operation],
            "variables": variables
        }
        return await transport.request(
            "POST", transport.graphql_url, headers=headers, json=payload, idempotent=not _is_mutation(operation)
        )
    raise KeyError(f"Неизвестная операция GraphQL: {operation}")


async def execute(
    transport: Transport,
    operation: str,
    variables: dict[str, Any] | None = None
) -> dict[str, Any]:
    variables = variables or {}
    if operation not in PERSISTED_QUERIES and operation not in QUERIES:
        raise KeyError(f"Неизвестная операция GraphQL: {operation}")

    if transport.api_key:
        return _parse_response(operation, await transport.send_with_key(lambda: _send(transport, operation, variables)))

    await transport.ensure_fresh_access()
    generation = transport.auth_generation
    resp = await _send(transport, operation, variables)

    # access истёк или Playerok отозвал токен — продлеваем сессию и повторяем запрос
    if is_unauthenticated(resp) and await transport.refresh_session(generation) == "refreshed":
        resp = await _send(transport, operation, variables)
    return _parse_response(operation, resp)


async def upload(
    transport: Transport,
    operation: str,
    variables: dict[str, Any],
    files: dict[str, tuple[str, str, bytes]]
) -> dict[str, Any]:
    # files: {"variables.file": (имя файла, content-type, байты)}
    if operation not in QUERIES:
        raise KeyError(f"Неизвестная операция GraphQL: {operation}")
    paths = list(files)
    operations = {
        "operationName": operation,
        "query": QUERIES[operation],
        "variables": variables
    }
    form = {
        "operations": json.dumps(operations),
        "map": json.dumps({str(i): [path] for i, path in enumerate(paths, 1)})
    }
    parts = [(str(i), *files[path]) for i, path in enumerate(paths, 1)]

    async def send() -> Response:
        headers = transport.graphql_headers(operation)
        del headers["content-type"] # boundary multipart'а проставит curl
        return await transport.request("POST", transport.graphql_url, headers=headers, form=form, files=parts, idempotent=False)

    if transport.api_key:
        return _parse_response(operation, await transport.send_with_key(send))

    await transport.ensure_fresh_access()
    generation = transport.auth_generation
    resp = await send()
    # байты файлов у нас в памяти — после продления сессии загрузку можно повторить
    if is_unauthenticated(resp) and await transport.refresh_session(generation) == "refreshed":
        resp = await send()
    return _parse_response(operation, resp)
