"""Ранний ответ для долгих запросов через туннель.

serveo обрывает запрос, если до ПЕРВОГО байта ответа проходит больше ~5.6 с, и
сам отдаёт пустой 502. Замер 10.11.2026 на отдельном туннеле к пробному серверу:
ответ через 3 с — 200, через 8 с — 502 на 5.6 с; заголовки сразу + пробел каждые
2 с — 200 и через 12 с. Через туннель это давало «502 после кнопки поиска» и
ПУСТОЙ радар на телефоне: обход Qobuz/Tidal/Deezer считается 14–18 с, и каждый
источник падал по 502.

Здесь долгий ответ начинается заранее: статус 200 + пробелы (JSON допускает
пробелы перед значением), затем само тело. Клиенты этих путей разбирают ТЕЛО, а
не статус (`api()` в app.js, fetch радара в sc_tab.js), поэтому ошибка внутри
доезжает как обычно — {detail} / {ok:false}. Цена: настоящий код ошибки (4xx/5xx)
у ответа, который не успел за порог, превращается в 200 с тем же телом.

Только GET, только запросы через туннель/прокси (есть X-Forwarded-For), только
список известных долгих путей. Напрямую с ПК (loopback без XFF) — как раньше.
"""
from __future__ import annotations

import asyncio
import json

EARLY_PATHS = ("/api/releases/", "/api/spotify/releases", "/api/search")
EARLY_AFTER_S = 3.0      # ответ быстрее — отдаём как есть, со своим статусом
TICK_S = 2.0             # пробел раз в 2 с держит соединение живым


def wants_early(method: str, path: str, headers) -> bool:
    return (method == "GET"
            and headers.get("x-forwarded-for") is not None
            and path.startswith(EARLY_PATHS))


def install(app) -> None:
    from fastapi import Request
    from fastapi.responses import StreamingResponse

    @app.middleware("http")
    async def _tunnel_early_bytes(request: Request, call_next):
        if not wants_early(request.method, request.url.path, request.headers):
            return await call_next(request)
        task = asyncio.ensure_future(call_next(request))
        done, _ = await asyncio.wait({task}, timeout=EARLY_AFTER_S)
        if done:
            return task.result()

        async def _body():
            while not task.done():
                yield b" "
                await asyncio.wait({task}, timeout=TICK_S)
            try:
                resp = task.result()
            except Exception as e:                              # noqa: BLE001
                yield json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}).encode()
                return
            async for chunk in resp.body_iterator:
                yield chunk if isinstance(chunk, bytes) else str(chunk).encode()

        return StreamingResponse(_body(), media_type="application/json",
                                 headers={"Cache-Control": "no-store", "X-Ripster-Early": "1"})
