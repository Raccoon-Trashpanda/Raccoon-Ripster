"""Один SSL-контекст на httpx-клиенты (ripster.net_ssl.install_httpx_ctx_cache).

Гарантии: создание клиента с проверкой по умолчанию больше не строит контекст
заново (замер 22.11.2026: 0.15–0.35 с синхронно в event loop на КАЖДЫЙ клиент);
verify=False по-прежнему без проверки и НЕ делит контекст с проверяющими;
HTTP/2 в проекте выключен — иначе общий контекст небезопасен (httpcore пишет ALPN
прямо на контекст на каждом соединении)."""
import pathlib
import re
import ssl
import time

import httpx

from ripster.net_ssl import install_httpx_ctx_cache

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_default_clients_share_one_context_and_are_cheap():
    assert install_httpx_ctx_cache()
    assert install_httpx_ctx_cache()                     # повтор — без двойной обёртки
    a = httpx._config.create_ssl_context()
    b = httpx._transports.default.create_ssl_context(verify=True)
    assert a is b and a.verify_mode == ssl.CERT_REQUIRED and a.check_hostname
    t = time.perf_counter()
    for _ in range(20):
        httpx.AsyncClient(timeout=5)
    assert (time.perf_counter() - t) / 20 < 0.05


def test_verify_false_stays_separate_and_unverified():
    install_httpx_ctx_cache()
    shared = httpx._config.create_ssl_context()
    nov = httpx._config.create_ssl_context(verify=False)
    assert nov is not shared and nov.verify_mode == ssl.CERT_NONE
    assert shared.verify_mode == ssl.CERT_REQUIRED


def test_http2_stays_off_everywhere():
    """Страж: общий контекст держится на том, что ALPN у всех клиентов одинаковый."""
    from ripster import http_client
    assert http_client._HTTP2 is False
    hits = []
    for base in ("ripster", "tgbot", "tools"):
        for p in (ROOT / base).rglob("*.py"):
            if any(part in ("site-packages", ".venv", "venv") or part.endswith("venv")
                   for part in p.parts):
                continue                      # чужие пакеты во вложенных venv — не наш код
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            if re.search(r"http2\s*=\s*True", txt):
                hits.append(str(p.relative_to(ROOT)))
    assert not hits, f"http2=True ломает общий SSL-контекст: {hits}"
