"""Truncation guard: a downloaded track can DECODE cleanly yet be cut short.

``integrity_verify._decode_check`` passes a 45-second fragment of a 3:30 song
exactly as happily as the whole thing — a truncated / «残血» (owner's "short-blood")
ALAC currently counts as a green "done". The silent-partial guard in the runner
only compares the NUMBER of files on disk to the expected track count, so a
release where every file exists but ONE is cut short slips straight through.

This module adds the one signal both of those are blind to: does a file's ACTUAL
playing time match the length the source catalog promised
(``trackTimeMillis`` / ``durationInMillis``)?

Honest and conservative by construction — it only flags a file when

  * the expected duration is CONFIDENTLY known for THAT file (matched by leading
    track number, or the unambiguous single-track case), and
  * the shortfall is large (actual below ``floor_frac`` of expected AND the gap
    exceeds ``floor_abs`` seconds),

so normal variance — a catalog length off by a few seconds, a trimmed silent
outro, a radio edit a bit shorter than listed — never raises a false alarm.
Anything it cannot match confidently is left as "unknown", never guessed.

Like ``integrity_verify`` it NEVER blocks delivery and NEVER rewrites the task's
success: it is an honest heads-up, not a gate. It also never touches the file —
``ffprobe`` only reads the container, samples are not decoded or re-encoded (see
the bit-exact rules in the ripster-audio-integrity skill).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

_CNW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PROBE_TIMEOUT = 30  # seconds; a stuck probe is skipped (→ unknown), never flagged

# Default thresholds. Deliberately lenient so only a REAL truncation trips them.
# A genuinely truncated download is almost always dramatically short (seconds to
# a fraction of the track), so "under half AND at least 20 s missing" catches the
# owner's case (0:45 of a 3:30 track) while a legitimately-short track matched to
# its own catalog entry stays clear.
_DEF_FRAC = 0.5
_DEF_ABS = 20.0

_AUDIO_SUFFIXES = (".flac", ".alac", ".m4a", ".mp3", ".aac",
                   ".ogg", ".opus", ".wav", ".aiff", ".aif", ".wv")


def probe_duration(path: Path) -> float | None:
    """Actual playing time of ``path`` in seconds, via ffprobe, or None.

    Reads the container's ``format=duration`` only — no decode, no re-encode, the
    samples are untouched. None on any failure (no ffprobe, unreadable, timeout):
    an unknown duration must leave the file UNFLAGGED, never falsely "short"."""
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=nw=1:nk=1", str(path)]
    try:
        r = subprocess.run(cmd, timeout=_PROBE_TIMEOUT, capture_output=True,
                           creationflags=_CNW)
    except Exception:
        return None
    out = (r.stdout or b"").decode(errors="replace").strip()
    try:
        d = float(out)
    except (TypeError, ValueError):
        return None
    return d if d > 0 else None


def _leading_track_no(name: str) -> int | None:
    """Leading track number from a delivered filename, or None.

    Handles the common rename templates: ``"03 Title"``, ``"03. Title"``,
    ``"03 - Artist - Title"`` and the multi-disc ``"1-03 Title"`` / ``"1.03"``
    forms (the track part is taken, not the disc). A bare year-like or oversized
    number isn't a track index, so values above 99 after a disc split are ignored.
    """
    stem = Path(name).stem.strip()
    # Multi-disc "D-TT" / "D.TT" → take the track part.
    m = re.match(r"^\s*(\d{1,2})[.\-](\d{1,2})(?:\D|$)", stem)
    if m:
        return int(m.group(2))
    m = re.match(r"^\s*(\d{1,3})(?:\D|$)", stem)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 999 else None
    return None


def _track_seconds(tr: dict) -> float | None:
    """Expected seconds from a tracklist entry, however the source spells it."""
    if not isinstance(tr, dict):
        return None
    # Our normalized entries carry "duration" in SECONDS; raw service payloads
    # carry *Millis in MILLISECONDS — tell them apart by the key, not the value.
    for k in ("trackTimeMillis", "durationInMillis", "duration_ms", "durationMs"):
        v = tr.get(k)
        if v:
            try:
                return float(v) / 1000.0
            except (TypeError, ValueError):
                pass
    v = tr.get("duration")
    if v:
        try:
            return float(v)
        except (TypeError, ValueError):
            pass
    return None


def _track_number(tr: dict) -> int | None:
    for k in ("track_no", "num", "trackNumber", "track_position", "position"):
        v = tr.get(k)
        if v:
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
    return None


def expected_by_track(tracks: list | None) -> dict[int, float]:
    """``{track_no: expected_seconds}`` from a start-time tracklist.

    Only entries with BOTH a track number and a positive duration are kept — a
    missing duration can't anchor a comparison. Later duplicates for the same
    number are ignored (first wins), so a malformed tracklist can't silently
    shadow a good entry."""
    out: dict[int, float] = {}
    for tr in tracks or []:
        n = _track_number(tr)
        secs = _track_seconds(tr)
        if n is not None and secs and secs > 0 and n not in out:
            out[n] = secs
    return out


def find_truncated(files: list, expected: dict[int, float], config: dict | None = None,
                   *, probe=probe_duration) -> dict:
    """Flag delivered audio files whose real length is far below the catalog's.

    ``files``: list of ``Path`` (the task's delivered files). ``expected``:
    ``{track_no: seconds}`` from :func:`expected_by_track`. Returns::

        {"checked": int,
         "short":   [{"name", "actual", "expected", "track_no"}, …],
         "unknown": [name, …]}   # couldn't confidently match or probe

    Never raises (a broken guard must not take down the download it checks) and
    never flags an unmatched or unprobeable file. Thresholds come from
    ``truncation-frac`` / ``truncation-abs`` in config, bounded to sane ranges."""
    summary: dict = {"checked": 0, "short": [], "unknown": []}
    cfg = config or {}
    try:
        frac = float(cfg.get("truncation-frac", _DEF_FRAC))
    except (TypeError, ValueError):
        frac = _DEF_FRAC
    try:
        floor_abs = float(cfg.get("truncation-abs", _DEF_ABS))
    except (TypeError, ValueError):
        floor_abs = _DEF_ABS
    frac = min(max(frac, 0.05), 0.95)        # never 0 (flags nothing) or ≥1 (flags all)
    floor_abs = max(floor_abs, 1.0)

    targets = [Path(f) for f in (files or [])
               if Path(f).suffix.lower() in _AUDIO_SUFFIXES]
    if not targets or not expected:
        return summary

    # Single unambiguous track: one expected entry + one audio file → compare
    # directly even when the filename has no leading number to parse.
    single = len(expected) == 1 and len(targets) == 1
    only_exp = next(iter(expected.values())) if single else None

    for f in targets:
        exp = only_exp
        tno = None
        if not single:
            tno = _leading_track_no(f.name)
            exp = expected.get(tno) if tno is not None else None
        if not exp or exp <= 0:
            summary["unknown"].append(f.name)
            continue
        actual = None
        try:
            actual = probe(f)
        except Exception:
            actual = None
        if actual is None:
            summary["unknown"].append(f.name)
            continue
        summary["checked"] += 1
        if actual < exp * frac and (exp - actual) > floor_abs:
            summary["short"].append({
                "name": f.name,
                "actual": round(actual, 1),
                "expected": round(exp, 1),
                "track_no": tno,
            })
    return summary
