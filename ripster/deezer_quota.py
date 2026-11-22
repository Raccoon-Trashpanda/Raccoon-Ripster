"""Квота публичного API Deezer — прозрачный повтор для ВСЕХ httpx-клиентов.

Публичный api.deezer.com режет по ~50 запросов / 5 с на IP и сообщает об этом
НЕ кодом 429, а ответом HTTP 200 с телом
``{"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}``.
Код, который смотрит только на статус или делает ``r.json().get("data") or []``,
молча принимает это за «пусто». Замер 22.11.2026: из 150 запросов с параллелизмом 10
пятьдесят — code 4; радар Deezer терял почти половину ленты (97–116 → 209 после
повтора). Аудит (Gemini через шлюз, проверено вручную) нашёл ещё ~35 таких мест:
движок, лейблы, discovery, теггер.

Чинить каждое место — легко пропустить следующее. Поэтому повтор стоит на
транспорте httpx: ТОЛЬКО хост api.deezer.com, ТОЛЬКО ответ с error.code == 4;
пауза растёт с попыткой (окно лимита 5 с), после исчерпания попыток вызывающий
получает исходный ответ с ошибкой — как раньше, ничего не маскируем.
Остальные хосты и ответы не трогаются (тело даже не читается).
"""
from __future__ import annotations

import asyncio
import json
import time

HOST = "api.deezer.com"
QUOTA_CODE = 4
TRIES = 5
WAIT_S = 1.5


def _is_quota(resp) -> bool:
    if resp.status_code != 200:
        return False
    try:
        body = resp.content
        if b'"code"' not in body or b"error" not in body:
            return False
        err = json.loads(body).get("error")
    except Exception:
        return False
    return isinstance(err, dict) and err.get("code") == QUOTA_CODE


def wrap_async(orig):
    async def handle_async_request(self, request):
        if request.url.host != HOST:
            return await orig(self, request)
        resp = None
        for attempt in range(TRIES):
            resp = await orig(self, request)
            await resp.aread()
            if not _is_quota(resp) or attempt == TRIES - 1:
                return resp
            await resp.aclose()
            await asyncio.sleep(WAIT_S * (attempt + 1))
        return resp
    handle_async_request._ripster_dz_quota = True          # type: ignore[attr-defined]
    return handle_async_request


def wrap_sync(orig):
    def handle_request(self, request):
        if request.url.host != HOST:
            return orig(self, request)
        resp = None
        for attempt in range(TRIES):
            resp = orig(self, request)
            resp.read()
            if not _is_quota(resp) or attempt == TRIES - 1:
                return resp
            resp.close()
            time.sleep(WAIT_S * (attempt + 1))
        return resp
    handle_request._ripster_dz_quota = True                 # type: ignore[attr-defined]
    return handle_request


def install() -> bool:
    """Повесить повтор на транспорты httpx (идемпотентно)."""
    try:
        import httpx
    except Exception:
        return False
    a = httpx.AsyncHTTPTransport.handle_async_request
    if not getattr(a, "_ripster_dz_quota", False):
        httpx.AsyncHTTPTransport.handle_async_request = wrap_async(a)
    s = httpx.HTTPTransport.handle_request
    if not getattr(s, "_ripster_dz_quota", False):
        httpx.HTTPTransport.handle_request = wrap_sync(s)
    return True
