"""Deezer: добор недокачки — ТОЛЬКО недостающие треки, а не весь альбом.

Жалоба 15.11.2026: «120%», «качает очень долго», треки «_2». Авто-добор
перезапускал deemix на весь альбом; готовые файлы уже переименованы/перенесены,
deemix их не видит → качал всё заново → слияние давало дубли.
Гарантии:
* недостающие считаются по ТЕГАМ (ISRC, затем диск+трек) в папке релиза,
  рекурсивно (CD 1/CD 2) — имя файла не участвует (его переписывает rename);
* «не знаю» (не альбом / пустая папка / API молчит / ничего не узнали) → [] —
  добор идёт прежним путём, ничего не ломаем;
* движок с _deezer_topup_urls зовёт deemix на эти ссылки вместо альбома.
"""
import shutil
import subprocess

import pytest

import ripster.runner as RN
from ripster.engines import deezer as DZ

try:
    from ripster.ffmpeg_path import ensure_ffmpeg_on_path
    ensure_ffmpeg_on_path()                 # PATH процесса тестов не обязан знать ffmpeg
except Exception:
    pass
FF = shutil.which("ffmpeg")
needs_ff = pytest.mark.skipif(not FF, reason="нужен ffmpeg для FLAC с тегами")

ALBUM_URL = "https://www.deezer.com/en/album/302127"
TRACKS = [
    {"id": 11, "isrc": "AAA000000001", "track_position": 1, "disk_number": 1},
    {"id": 22, "isrc": "AAA000000002", "track_position": 2, "disk_number": 1},
    {"id": 33, "isrc": "AAA000000003", "track_position": 3, "disk_number": 1},
]


def _flac(path, tn, isrc=None, disc=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = ["-metadata", f"tracknumber={tn}", "-metadata", f"discnumber={disc}"]
    if isrc:
        meta += ["-metadata", f"ISRC={isrc}"]
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-t", "0.1", *meta, str(path)], check=True)


@pytest.fixture
def api(monkeypatch):
    import ripster.routes.releases as R
    calls = {"n": 0}

    async def fake(c, url, **kw):
        calls["n"] += 1
        assert url.endswith("/album/302127/tracks")
        return {"data": TRACKS}
    monkeypatch.setattr(R, "_deezer_get_json", fake)
    return calls


@needs_ff
@pytest.mark.asyncio
async def test_only_missing_by_isrc_and_position(tmp_path, api):
    _flac(tmp_path / "01. A - x.flac", 1, "AAA000000001")
    _flac(tmp_path / "CD 1" / "whatever.flac", 3)          # без ISRC — по диску+треку
    urls = await RN._dz_missing_track_urls({"url": ALBUM_URL}, tmp_path)
    assert urls == ["https://www.deezer.com/track/22"]


@needs_ff
@pytest.mark.asyncio
async def test_unknown_means_old_path(tmp_path, api):
    # не альбом
    assert await RN._dz_missing_track_urls({"url": "https://www.deezer.com/track/5"}, tmp_path) == []
    # пустая папка — ничего не узнали
    assert await RN._dz_missing_track_urls({"url": ALBUM_URL}, tmp_path) == []
    # нет папки
    assert await RN._dz_missing_track_urls({"url": ALBUM_URL}, None) == []
    # всё на месте → нечего добирать
    for t in TRACKS:
        _flac(tmp_path / f"{t['id']}.flac", t["track_position"], t["isrc"])
    assert await RN._dz_missing_track_urls({"url": ALBUM_URL}, tmp_path) == []


@needs_ff
@pytest.mark.asyncio
async def test_unrelated_files_do_not_shrink_to_zero(tmp_path, api):
    """Ни один файл не совпал с треклистом → «не знаю» ([]), а не «качай всё по трекам»."""
    _flac(tmp_path / "x.flac", 9, "ZZZ999999999", disc=4)
    assert await RN._dz_missing_track_urls({"url": ALBUM_URL}, tmp_path) == []


def test_engine_uses_topup_urls(tmp_path, monkeypatch):
    monkeypatch.setattr(DZ, "_write_deemix_config", lambda **k: None)
    monkeypatch.setattr(DZ, "_ensure_media_patch", lambda: None)
    monkeypatch.setattr(DZ, "_ensure_deemix_barcode_patch", lambda: None)
    monkeypatch.setattr(DZ, "_expand_short_link", lambda u: u)
    eng = DZ.DeezerEngine() if hasattr(DZ, "DeezerEngine") else None
    if eng is None:
        cls = [v for v in vars(DZ).values() if isinstance(v, type) and hasattr(v, "build_cmd")
               and v.__module__ == DZ.__name__][0]
        eng = cls()
    cfg = {"save-path": str(tmp_path), "_deezer_topup_urls": ["https://www.deezer.com/track/22"]}
    cmd = eng.build_cmd(ALBUM_URL, "flac", cfg)
    assert cmd[-1] == "https://www.deezer.com/track/22" and ALBUM_URL not in cmd
    cmd2 = eng.build_cmd(ALBUM_URL, "flac", {"save-path": str(tmp_path)})
    assert cmd2[-1] == ALBUM_URL
