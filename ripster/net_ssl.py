"""ripster.net_ssl — единый SSL-контекст для всех загрузок проекта.

01.10.2026 (задача 079): на этом ПК системный магазин Windows содержит
просроченную кросс-подписанную копию ISRG Root X2 (истекла 15.09.2025), и
OpenSSL строит цепочку через неё вместо валидной ISRG Root X1. Хосты с
Let's Encrypt (bok.net, gyan.dev, codeberg.org…) падали с «certificate has
expired», хотя сертификаты живые. certifi-бандл эту проблему обходит.

Этот модуль — единственное место, где создаётся ssl-контекст для загрузок.
Все urllib-операции в ripster/ и tools/ берут контекст здесь, без дублей
``ssl.create_default_context(cafile=certifi.where())`` по файлам.
"""
from __future__ import annotations

import ssl
from functools import lru_cache
from typing import Optional


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """Вернуть лучший доступный контекст для проверки TLS.

    Порядок: certifi-бандл (Mozilla root store, свежий) → системный контекст
    Python (хранилище Windows). Никогда не отключает проверку сертификатов.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def ssl_context_or_none() -> Optional[ssl.SSLContext]:
    """Как ssl_context(), но None если certifi недоступен — вызывающий код
    сам решает, падать или использовать системный контекст."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def install_httpx_ctx_cache() -> bool:
    """Один SSL-контекст на все httpx-клиенты с проверкой по умолчанию.

    22.11.2026, замер: каждый ``httpx.AsyncClient()`` синхронно строит SSL-контекст
    (грузит CA-бандл) — 0.15–0.35 с ПРЯМО В EVENT LOOP. Клиентов в коде создаётся
    ~200 мест, многие — на каждый запрос; на открытии страницы/радара паузы
    складывались в секунды (пинг сервера ждал 2–3 с, туннель на этом рвёт 502).
    С общим контекстом создание клиента — ~0 с.

    Кэшируем ТОЛЬКО случай verify=True и cert=None (ключ — и SSL_CERT_FILE/DIR,
    которые httpx читает при trust_env). verify=False, свои контексты, клиентские
    сертификаты — прежним путём, каждый свой.

    Почему общий контекст безопасен: httpcore на каждом соединении ставит на
    контекст ALPN — ["http/1.1"] или ["http/1.1","h2"] по http2 клиента. HTTP/2 в
    проекте выключен (ripster.http_client._HTTP2 = False, клиентов с включённым HTTP/2 нет),
    значит ALPN у всех одинаков. Включаешь HTTP/2 — сначала убери этот кэш
    (страж: tests/test_httpx_ctx_cache.py).
    """
    import os
    try:
        import httpx
        import httpx._config as _cfg
        import httpx._transports.default as _td
    except Exception:
        return False
    orig = _cfg.create_ssl_context
    if getattr(orig, "_ripster_cached", False):
        return True
    cache: dict = {}

    def create_ssl_context(verify=True, cert=None, trust_env=True):
        if verify is True and cert is None:
            key = (bool(trust_env),
                   os.environ.get("SSL_CERT_FILE") if trust_env else None,
                   os.environ.get("SSL_CERT_DIR") if trust_env else None)
            ctx = cache.get(key)
            if ctx is None:
                ctx = cache[key] = orig(verify=True, cert=None, trust_env=trust_env)
            return ctx
        return orig(verify=verify, cert=cert, trust_env=trust_env)

    create_ssl_context._ripster_cached = True          # type: ignore[attr-defined]
    _cfg.create_ssl_context = create_ssl_context
    _td.create_ssl_context = create_ssl_context
    httpx.create_ssl_context = create_ssl_context
    return True
