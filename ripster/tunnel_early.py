"""Долгие запросы через туннель: ранний ответ + фоновый расчёт + короткий кэш.

У serveo ДВА предела (замер 10.11.2026 на отдельном туннеле к пробному серверу):
  * первый байт ответа обязан прийти за ~5.6 с — иначе пустой 502;
  * весь ответ обязан уложиться в ~10.8 с — даже если байты идут непрерывно
    (пробел каждые 0.5 с, 2 КБ в секунду — всё равно обрыв на 10.8 с).
Через туннель это давало «502 после кнопки поиска» и ПУСТОЙ радар на телефоне:
обход Qobuz/Tidal/Deezer считается 14–18 с и физически не помещается в ответ.

Поэтому для известных долгих GET через прокси (есть X-Forwarded-For):
  1. Расчёт идёт ФОНОМ — внутренним запросом в то же приложение (ASGI, без сети),
     не привязанным к соединению клиента; одинаковые запросы не плодят расчёт.
  2. Ответ готов за 3 с — отдаём как есть, со своим статусом.
  3. Иначе сразу 200 + пробелы (JSON их допускает перед значением) и ждём до
     ~9 с: успел — тело результата; не успел — свежий кэш, если есть, иначе
     {"ok": false, "pending": true, "error_key": "err.tunnel_pending"}. Клиент
     повторяет запрос (app.js `api()`, радар в sc_tab.js), и повтор забирает
     готовый результат из кэша мгновенно.
Цена: у ответа, начатого пробелами, статус всегда 200 — ошибку несёт тело
({detail} / {ok:false}); клиенты этих путей читают тело, а не статус.

Напрямую с ПК (loopback без XFF) ничего не меняется.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time

EARLY_PATHS = ("/api/releases/", "/api/spotify/releases", "/api/search")
EARLY_AFTER_S = 3.0      # ответ быстрее — отдаём как есть, со своим статусом
TICK_S = 2.0             # пробел раз в 2 с — первый байт до предела 5.6 с
BUDGET_S = 6.5           # весь ответ — до предела ~10.8 с: запас на дорогу туннеля (~1 с)
                         # и на последний тик (10.11: 9 с давали обрыв на 11.4)
FRESH_S = 600.0          # результат годен для повтора/обычного запроса 10 мин
FRESH_FORCE_S = 90.0     # для force=1 — только совсем свежий (повтор того же)
_CACHE_MAX = 200
INTERNAL_HDR = "x-ripster-internal"

_cache: dict[str, tuple[float, int, str, bytes]] = {}
_inflight: dict[str, "asyncio.Task"] = {}


def wants_early(method: str, path: str, headers) -> bool:
    return (method == "GET"
            and headers.get("x-forwarded-for") is not None
            and headers.get(INTERNAL_HDR) is None
            and path.startswith(EARLY_PATHS))


def _key(request) -> str:
    # Ответ зависит от того, КТО спрашивает (владелец/гость/сессия) — ключ
    # включает отпечаток куки, сами куки в памяти ключом не лежат.
    ck = hashlib.sha256((request.headers.get("cookie") or "").encode()).hexdigest()[:16]
    return f"{request.url.path}?{request.url.query}#{ck}"


def _remember(key: str, status: int, ctype: str, body: bytes) -> None:
    if status >= 400:
        return                                   # ошибки не кэшируем
    _cache[key] = (time.time(), status, ctype, body)
    if len(_cache) > _CACHE_MAX:
        for k in sorted(_cache, key=lambda k: _cache[k][0])[: len(_cache) - _CACHE_MAX]:
            _cache.pop(k, None)


def _fresh(key: str, force: bool):
    hit = _cache.get(key)
    if not hit:
        return None
    age = time.time() - hit[0]
    return hit if age <= (FRESH_FORCE_S if force else FRESH_S) else None


def _pending_body() -> bytes:
    return json.dumps({"ok": False, "pending": True, "error_key": "err.tunnel_pending",
                       "error": "Сервис отвечает долго — результат почти готов, повтори через пару секунд",
                       "releases": [], "results": []}, ensure_ascii=False).encode()


def install(app) -> None:
    import httpx
    from fastapi import Request
    from fastapi.responses import Response, StreamingResponse

    async def _compute(request: Request, key: str):
        """Тот же запрос внутрь приложения, без сети и без связи с клиентом."""
        hdrs = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")}
        hdrs[INTERNAL_HDR] = "1"
        transport = httpx.ASGITransport(app=app, client=(request.client.host if request.client else "127.0.0.1", 0))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:7799",
                                     timeout=180) as c:
            r = await c.get(request.url.path, params=request.url.query, headers=hdrs)
        ctype = r.headers.get("content-type", "application/json")
        _remember(key, r.status_code, ctype, r.content)
        return r.status_code, ctype, r.content

    def _job(request: Request, key: str) -> "asyncio.Task":
        t = _inflight.get(key)
        if t is None or t.done():
            t = asyncio.ensure_future(_compute(request, key))
            _inflight[key] = t
            t.add_done_callback(lambda _t, k=key: _inflight.pop(k, None) if _inflight.get(k) is _t else None)
        return t

    @app.middleware("http")
    async def _tunnel_early_bytes(request: Request, call_next):
        if not wants_early(request.method, request.url.path, request.headers):
            return await call_next(request)
        key = _key(request)
        force = "force=1" in (request.url.query or "")
        hit = _fresh(key, force)
        if hit:
            _ts, st, ct, body = hit
            return Response(content=body, status_code=st, media_type=ct,
                            headers={"Cache-Control": "no-store", "X-Ripster-Early": "cache"})
        task = _job(request, key)
        done, _ = await asyncio.wait({task}, timeout=EARLY_AFTER_S)
        if done:
            try:
                st, ct, body = task.result()
            except Exception as e:                              # noqa: BLE001
                st, ct, body = 200, "application/json", json.dumps(
                    {"ok": False, "error": f"{type(e).__name__}: {e}"}).encode()
            return Response(content=body, status_code=st, media_type=ct,
                            headers={"Cache-Control": "no-store"})

        t0 = time.monotonic()

        async def _body():
            while not task.done():
                left = (BUDGET_S - EARLY_AFTER_S) - (time.monotonic() - t0)
                if left <= 0:
                    break
                yield b" "
                await asyncio.wait({asyncio.shield(task)}, timeout=min(TICK_S, left))
            if task.done():
                try:
                    yield task.result()[2]
                    return
                except Exception as e:                          # noqa: BLE001
                    yield json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}).encode()
                    return
            yield _pending_body()                               # расчёт идёт дальше — повтор заберёт

        return StreamingResponse(_body(), media_type="application/json",
                                 headers={"Cache-Control": "no-store", "X-Ripster-Early": "1"})
