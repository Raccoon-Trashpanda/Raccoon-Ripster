"""
Multi-disc → per-disc subfolder organisation for the task runner.

Extracted from runner.py (2026-10-24 refactor), ZERO behaviour change: the
universal (every-service) multi-disc splitter that reads a track's disc number
from its tags (or the AMD-style "N-NN" filename prefix) and moves each track into
a `CD N/` subfolder. Pure filesystem/tag logic, no config, no network. runner.py
re-imports every name here, so `ripster.runner.X` keeps resolving.
"""
from __future__ import annotations

import re as _re
from pathlib import Path


# ── Multi-disc → per-disc subfolders (universal, all services) ────────────────
_DISC_AUDIO_EXTS = {".m4a", ".mp3", ".flac", ".ogg", ".opus", ".aac", ".wav", ".aiff", ".alac"}
_RE_DISC_PREFIX  = _re.compile(r"^(\d+)-\d+")   # AMD-именование треков "1-01 Title"


def _disc_number(f: "Path") -> int:
    """Best-effort disc number for a track: tag first (mutagen, format-agnostic
    via easy=True → 'discnumber' like '1' / '1/2'), then the AMD-style filename prefix
    'N-NN', else disc 1."""
    try:
        from mutagen import File as _MF
        mf = _MF(str(f), easy=True)
        if mf is not None:
            dn = mf.get("discnumber") or mf.get("disc")
            if dn:
                s = str(dn[0] if isinstance(dn, (list, tuple)) else dn)
                m = _re.match(r"\s*(\d+)", s)
                if m:
                    return int(m.group(1))
    except Exception:
        pass
    m = _RE_DISC_PREFIX.match(f.name)
    return int(m.group(1)) if m else 1


def _organize_discs(save_dir: str) -> int:
    """If a release spans multiple discs, move each track into a `CD N/` subfolder
    — universally, for every service. Reads the disc number from tags (or the AMD-style
    'N-NN' filename prefix). Operates ONLY on audio sitting directly in the album
    root: if an engine (deemix/streamrip) already split into CD/Disc subfolders,
    the root has no loose audio → this is a no-op (no double-nesting). A matching
    `.lrc` follows its track; cover/.cue stay at the album root. Returns moved
    count. Blocking — call via asyncio.to_thread."""
    try:
        root = Path(save_dir)
        if not root.is_dir():
            return 0
        files = [f for f in root.iterdir()
                 if f.is_file() and f.suffix.lower() in _DISC_AUDIO_EXTS]
        if len(files) < 2:
            return 0
        discs = {f: _disc_number(f) for f in files}
        distinct = sorted(set(discs.values()))
        # Genuinely multi-disc only: ≥2 distinct disc numbers present.
        if len(distinct) < 2:
            return 0
        moved = 0
        for f, dn in discs.items():
            sub = root / f"CD {dn}"
            try:
                sub.mkdir(parents=True, exist_ok=True)
                target = sub / f.name
                if target.resolve() == f.resolve():
                    continue
                if target.exists():
                    # A CD-folder copy is already there (left by an earlier run /
                    # the engine's own disc split). Don't strand a duplicate in the
                    # album root: drop the loose root copy when it's identical
                    # (same size); otherwise leave it untouched to be safe.
                    try:
                        if target.stat().st_size == f.stat().st_size:
                            f.unlink()
                            moved += 1
                    except Exception:
                        pass
                    continue
                f.rename(target)
                moved += 1
                # carry the sidecar lyrics file with its track
                lrc = f.with_suffix(".lrc")
                if lrc.is_file():
                    try:
                        lrc.rename(sub / lrc.name)
                    except Exception:
                        pass
            except Exception:
                pass
        return moved
    except Exception as e:
        print(f"[discs] organize error: {e}", flush=True)
        return 0
