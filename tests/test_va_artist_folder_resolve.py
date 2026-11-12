"""VA-сингл deemix: «Various Artists/Various Artists - <альбом>/01 - … .flac».

Провод 12.11.2026, задача ae4030c8 (Deezer, гость бота): резолвер по времени
поднялся из папки альбома в общую «Various Artists/» (свежий mtime от новой
подпапки, 115 чужих треков), release-split унёс оттуда только обложку и маркер
в «Various Artists [deezer-N]», и манифест записал задачу с 0 файлов.
"""
from __future__ import annotations

import time
from pathlib import Path

from ripster import release_folders as rf
from ripster.routes import download as D


def _flac(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"fLaC" + b"\0" * 64)
    return p


def _va_layout(tmp_path: Path):
    base = tmp_path / "deezer" / "FLAC"
    va = base / "Various Artists"
    old = _flac(va / "Various Artists - Old Comp" / "01 - Someone - Old.flac")
    past = time.time() - 3 * 3600
    import os
    os.utime(old, (past, past)); os.utime(old.parent, (past, past))
    mine = _flac(va / "Various Artists - LSZEE Presents_ Synergy"
                 / "01 - Lsdream & Effin,  - DIZZY SPELL.flac")
    (va / "cover.jpg").write_bytes(b"jpg")      # обложка, которую пишет пост-обработка
    return base, va, mine


def test_time_scan_stays_in_album_folder_not_shared_artist_folder(monkeypatch, tmp_path):
    base, va, mine = _va_layout(tmp_path)
    monkeypatch.setattr(D, "_all_save_roots", lambda: [tmp_path])
    now = time.time()
    task = {"title": "DIZZY SPELL", "artist": "Lsdream", "album": "LSZEE Presents: Synergy",
            "_base_save_path": str(base), "_start_time": now - 60, "_done_time": now}
    assert D._get_task_dir(task) == mine.parent


def test_multi_disc_promotion_still_works(monkeypatch, tmp_path):
    base = tmp_path / "q"
    _flac(base / "Art" / "Album" / "CD 1" / "01.flac")
    _flac(base / "Art" / "Album" / "CD 2" / "01.flac")
    monkeypatch.setattr(D, "_all_save_roots", lambda: [tmp_path])
    now = time.time()
    task = {"title": "x", "artist": "Nobody", "album": "Nomatch",
            "_base_save_path": str(base), "_start_time": now - 60, "_done_time": now}
    assert D._get_task_dir(task) == base / "Art" / "Album"


def test_recorded_dir_without_audio_is_not_trusted(monkeypatch, tmp_path):
    """Испорченная запись (_save_dir → папка с одной обложкой) не перекрывает
    настоящую папку с аудио."""
    base, va, mine = _va_layout(tmp_path)
    bad = base / "Various Artists [deezer-3250656451]"
    bad.mkdir()
    (bad / "cover.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(D, "_all_save_roots", lambda: [tmp_path])
    now = time.time()
    task = {"title": "DIZZY SPELL", "artist": "Lsdream", "album": "LSZEE Presents: Synergy",
            "_save_dir": str(bad), "_base_save_path": str(base),
            "_start_time": now - 60, "_done_time": now}
    assert D._get_task_dir(task) == mine.parent


def test_split_moves_nothing_when_no_own_audio_at_this_level(monkeypatch, tmp_path):
    _base, va, _mine = _va_layout(tmp_path)
    monkeypatch.setattr(rf, "foreign_claims",
                        lambda *a, **k: [("other", {"files": [], "ts": 0})])
    task = {"id": "ae4030c8", "url": "https://www.deezer.com/track/3250656451"}
    assert rf.separate_collided_files(task, va, "deezer", task["url"]) is None
    assert (va / "cover.jpg").exists()
    assert not (va.parent / "Various Artists [deezer-3250656451]").exists()
