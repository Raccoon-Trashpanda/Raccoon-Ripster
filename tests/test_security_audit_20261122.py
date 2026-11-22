"""Аудит безопасности 22.11.2026 — найденное и закрытое.

1. /api/rel-favs (открыт гостю): лайк сохранялся целиком — потолок был только на
   число. Теперь карточка — скаляры/короткие списки, ≤ 8 КБ; вложенное отбрасывается.
2. Тело ПО ЧАСТЯМ (chunked) без Content-Length обходило лимит 2 МБ → 411.
3. Вишлист: длины имени/ссылки/id ограничены.
"""
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import ripster.routes.radar as RD
import ripster.routes.watchlist as WL


def test_fav_clean_shapes_and_caps():
    good = {"service": "deezer", "id": "1", "title": "T" * 5000, "tracks": 9,
            "genres": ["a", "b"], "nested": {"x": 1}, "big_list": list(range(100))}
    c = RD._fav_clean(good)
    assert c["title"] == "T" * RD._FAV_STR_MAX and "nested" not in c and "big_list" not in c
    assert c["genres"] == ["a", "b"] and c["tracks"] == 9
    assert RD._fav_clean("str") is None and RD._fav_clean({}) is None
    huge = {f"k{i}": "x" * 900 for i in range(40)}           # > 8 КБ после усечения
    assert RD._fav_clean(huge) is None


@pytest.mark.asyncio
async def test_rel_favs_post_stores_cleaned_items_mirror(monkeypatch):
    """Зеркало: у rel_favs_post нет арендатора (одна сигнатура body)."""
    saved = {}
    monkeypatch.setattr(RD, "_favs_load", lambda *a: [])
    monkeypatch.setattr(RD, "_favs_save", lambda *a: saved.__setitem__("items", a[-1]))
    await RD.rel_favs_post({"item": {"service": "x", "id": "1", "blob": {"a": "b"}}})
    assert saved["items"] == [{"service": "x", "id": "1"}]


def test_chunked_body_without_length_is_rejected():
    import app as APP
    c = TestClient(APP.app)

    def gen():
        yield b'{"prefs": {"player-volume": 0.5}}'
    r = c.post("/api/guest/prefs", content=gen(), headers={"Content-Type": "application/json"})
    assert r.status_code == 411, r.status_code
