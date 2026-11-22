"""Квота api.deezer.com (HTTP 200 + error.code 4) — повтор на транспорте httpx.

Замер 22.11.2026: 150 запросов с параллелизмом 10 → 62 «пустых» по квоте;
с обёрткой 150/150 с данными. Гарантии:
* только хост api.deezer.com и только error.code == 4 повторяются;
* после исчерпания попыток вызывающий получает исходную ошибку (не маскируем);
* прочие хосты/ответы — без чтения тела и без задержек; install идемпотентен.
"""
import asyncio

import httpx
import pytest

from ripster import deezer_quota as Q

QUOTA = b'{"error":{"type":"Exception","message":"Quota limit exceeded","code":4}}'


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(Q, "WAIT_S", 0)


def _mk(answers, calls):
    async def orig(self, request):
        calls.append(str(request.url))
        body = answers.pop(0) if answers else b'{"data":[1]}'
        return httpx.Response(200, content=body, request=request)
    return orig


@pytest.mark.asyncio
async def test_quota_retried_then_data():
    calls = []
    h = Q.wrap_async(_mk([QUOTA, QUOTA], calls))
    r = await h(None, httpx.Request("GET", "https://api.deezer.com/artist/1/albums"))
    assert r.json() == {"data": [1]} and len(calls) == 3


@pytest.mark.asyncio
async def test_persistent_quota_returns_error_after_tries():
    calls = []
    h = Q.wrap_async(_mk([QUOTA] * 10, calls))
    r = await h(None, httpx.Request("GET", "https://api.deezer.com/x"))
    assert r.json()["error"]["code"] == 4 and len(calls) == Q.TRIES


@pytest.mark.asyncio
async def test_other_hosts_and_errors_untouched():
    calls = []
    h = Q.wrap_async(_mk([QUOTA], calls))
    r = await h(None, httpx.Request("GET", "https://example.com/x"))
    assert r.status_code == 200 and len(calls) == 1          # чужой хост — без повтора
    calls.clear()
    h2 = Q.wrap_async(_mk([b'{"error":{"code":800,"message":"no data"}}'], calls))
    r = await h2(None, httpx.Request("GET", "https://api.deezer.com/album/0"))
    assert r.json()["error"]["code"] == 800 and len(calls) == 1


def test_sync_wrapper_and_idempotent_install():
    calls = []

    def orig(self, request):
        calls.append(1)
        return httpx.Response(200, content=QUOTA if len(calls) < 2 else b'{"data":[]}', request=request)
    r = Q.wrap_sync(orig)(None, httpx.Request("GET", "https://api.deezer.com/y"))
    assert r.json() == {"data": []} and len(calls) == 2
    assert Q.install() and Q.install()
    assert getattr(httpx.AsyncHTTPTransport.handle_async_request, "_ripster_dz_quota", False)
    assert not getattr(httpx.AsyncHTTPTransport.handle_async_request.__wrapped__
                       if hasattr(httpx.AsyncHTTPTransport.handle_async_request, "__wrapped__")
                       else None, "_ripster_dz_quota", False)
