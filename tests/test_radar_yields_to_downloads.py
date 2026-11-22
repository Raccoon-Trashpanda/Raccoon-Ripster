"""Фоновое обновление радара уступает идущим загрузкам (22.11.2026).

Квота публичного API Deezer (50/5 с) — на IP, общая для скана радара и deemix:
скан посреди загрузки отбирал у неё метаданные → недокачка. Гарантии:
* пока идёт загрузка, устаревший кэш отдаётся, фоновый скан НЕ стартует;
* совсем старый кэш (> _BG_MAX_DEFER × TTL) обновляется всё равно;
* ручное force (кнопка «Обновить») не ждёт никогда;
* без загрузок — поведение прежнее.
"""
import time

import pytest

import ripster.routes.radar as RD
import ripster.routes.releases as R
import ripster.runner as RN


def test_downloads_running_counts_running_only(monkeypatch):
    monkeypatch.setattr(RN, "_queue", [{"status": "running"}, {"status": "queued"},
                                       {"status": "done"}, {"status": "running"}])
    assert RN.downloads_running() == 2
    monkeypatch.setattr(RN, "_queue", [])
    assert RN.downloads_running() == 0


@pytest.fixture
def owner_cache(monkeypatch):
    monkeypatch.setattr(R, "_REL_CACHE", {})
    monkeypatch.setattr(R, "_rel_refreshing", set())
    monkeypatch.setattr(R, "_rel_cache_save", lambda: None)
    created = []
    monkeypatch.setattr(R.asyncio, "create_task", lambda coro: (created.append(1), coro.close()))
    return created


def _seed(age):
    R._REL_CACHE["qobuz:30"] = {"at": time.time() - age, "data": {"ok": True, "releases": [1]}}


async def _run():
    return {"ok": True, "releases": [2]}


@pytest.mark.asyncio
async def test_owner_stale_waits_while_downloading(owner_cache, monkeypatch):
    monkeypatch.setattr(R, "_downloads_busy", lambda: True)
    _seed(R._REL_CACHE_TTL + 60)
    res = await R._cached_releases("qobuz", 30, False, _run)
    assert res["cached"] and res["releases"] == [1] and owner_cache == []


@pytest.mark.asyncio
async def test_owner_very_stale_refreshes_anyway(owner_cache, monkeypatch):
    monkeypatch.setattr(R, "_downloads_busy", lambda: True)
    _seed(R._BG_MAX_DEFER * R._REL_CACHE_TTL + 60)
    await R._cached_releases("qobuz", 30, False, _run)
    assert owner_cache == [1]


@pytest.mark.asyncio
async def test_idle_behaves_as_before(owner_cache, monkeypatch):
    monkeypatch.setattr(R, "_downloads_busy", lambda: False)
    _seed(R._REL_CACHE_TTL + 60)
    await R._cached_releases("qobuz", 30, False, _run)
    assert owner_cache == [1]


@pytest.mark.asyncio
async def test_force_never_waits(owner_cache, monkeypatch):
    monkeypatch.setattr(R, "_downloads_busy", lambda: True)
    _seed(R._REL_CACHE_TTL + 60)
    res = await R._cached_releases("qobuz", 30, True, _run)
    assert res["releases"] == [2]


def test_radar_serve_or_refresh_waits(monkeypatch):
    created = []
    monkeypatch.setattr(RD.asyncio, "create_task", lambda coro: (created.append(1), coro.close()))
    monkeypatch.setattr(RD, "_refreshing", set())
    monkeypatch.setattr(RD, "_refilter", lambda k, ts, p: p)

    async def builder():
        return None
    monkeypatch.setattr(RD, "_downloads_busy", lambda: True)
    monkeypatch.setattr(RD, "_cache", {"k": (time.time() - RD._CACHE_TTL - 5, {"ok": True})})
    assert RD._serve_or_refresh("k", builder)["stale"] and created == []
    monkeypatch.setattr(RD, "_cache", {"k": (time.time() - RD._BG_MAX_DEFER * RD._CACHE_TTL - 5, {"ok": True})})
    RD._serve_or_refresh("k", builder)
    assert created == [1]
