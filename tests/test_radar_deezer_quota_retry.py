"""Квота публичного API Deezer (HTTP 200 + error.code=4) не должна молча
превращаться в «у артиста нет релизов».

22.11.2026: из 150 запросов с параллелизмом радара 50 вернули code 4; два скана
подряд одним кодом давали 116 и 97 релизов. С повтором на code 4 — 209, 209, 209.
Гарантии:
* code 4 → пауза и повтор, данные после отпускания квоты доходят до ленты;
* квота так и не отпустила → артист засчитан в _dz_quota_failed (виден в логе),
  а не тихо пуст;
* прочие ответы (данные, иная ошибка) возвращаются сразу, без повторов.
"""
import pytest

import ripster.routes.releases as R

QUOTA = {"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}


class _Resp:
    status_code = 200

    def __init__(self, j):
        self._j = j

    def json(self):
        return self._j


@pytest.fixture
def seq(monkeypatch):
    state = {"answers": [], "calls": 0}

    async def fake_get(c, url, tries=3, **kw):
        state["calls"] += 1
        return _Resp(state["answers"].pop(0) if state["answers"] else {"data": []})

    async def no_sleep(_s):
        return None
    monkeypatch.setattr(R, "_get_retry", fake_get)
    monkeypatch.setattr(R.asyncio, "sleep", no_sleep)
    return state


@pytest.mark.asyncio
async def test_quota_is_retried_until_data(seq):
    seq["answers"] = [QUOTA, QUOTA, {"data": [{"id": 1, "title": "X",
                                               "release_date": "2099-01-01"}]}]
    R._dz_quota_failed = 0
    out = await R._deezer_fetch_artist(R.asyncio.Semaphore(1), None,
                                       {"id": "160", "name": "deadmau5"}, "2000-01-01")
    assert [o["id"] for o in out] == ["dz1"] and seq["calls"] == 3
    assert R._dz_quota_failed == 0


@pytest.mark.asyncio
async def test_persistent_quota_is_counted_not_silent(seq):
    seq["answers"] = [QUOTA] * R._DZ_QUOTA_TRIES
    R._dz_quota_failed = 0
    out = await R._deezer_fetch_artist(R.asyncio.Semaphore(1), None,
                                       {"id": "160", "name": "deadmau5"}, "2000-01-01")
    assert out == [] and R._dz_quota_failed == 1
    assert seq["calls"] == R._DZ_QUOTA_TRIES


@pytest.mark.asyncio
async def test_other_answers_not_retried(seq):
    seq["answers"] = [{"error": {"code": 800, "message": "no data"}}]
    j = await R._deezer_get_json(None, "u")
    assert j["error"]["code"] == 800 and seq["calls"] == 1
    seq["answers"] = [{"data": []}]
    await R._deezer_get_json(None, "u")
    assert seq["calls"] == 2
