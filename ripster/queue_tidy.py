"""Auto-tidy for the download queue: removes stale done/error cards and
converts long-waiting guest queued cards to error with a clear reason.

Config keys (read live from the shared config dict every 30-s pass, no restart):
  queue-tidy-done-minutes  int 0..30, default 0 (=off)
  queue-tidy-instant       bool, default false — done removed after 5-s delay
  queue-tidy-error-hours   int 0..168, default 24 — guest error/cancelled
  queue-stale-hours        int 0..168, default 24 — guest queued -> error

Never touches: running, SCHEDULED, _preorder, paused, owner's error cards.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)

_INSTANT_DELAY_SECS = 5

_GUEST_DONE_NO_CONFIRM_SECS = 30 * 60

_FIRST_SEEN: dict[str, float] = {}


def _safe_int(val, lo: int, hi: int, default: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _safe_bool(val, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return default


def _is_guest(task: dict) -> bool:
    if task.get("session_id"):
        return True
    meta = task.get("meta") or {}
    return bool(meta.get("tg_user"))


def _is_protected(task: dict) -> bool:
    status = task.get("status", "")
    if status in ("running", "scheduled"):
        return True
    if task.get("_preorder"):
        return True
    if status == "paused":
        return True
    return False


def _guest_done_delivered(task: dict) -> bool:
    try:
        from ripster.download_manifest import lookup
        entry = lookup(task.get("id", ""))
        if entry and entry.get("delivered_ts"):
            return True
    except Exception:
        pass
    return False


def _read_config(cfg: dict) -> tuple[int, bool, int, int]:
    done_min = _safe_int(cfg.get("queue-tidy-done-minutes"), 0, 30, 0)
    instant = _safe_bool(cfg.get("queue-tidy-instant"), False)
    error_h = _safe_int(cfg.get("queue-tidy-error-hours"), 0, 168, 24)
    stale_h = _safe_int(cfg.get("queue-stale-hours"), 0, 168, 24)
    return done_min, instant, error_h, stale_h


def _first_seen_ts(task: dict, now: float) -> float:
    tid = task.get("id", "")
    if tid in _FIRST_SEEN:
        return _FIRST_SEEN[tid]
    _FIRST_SEEN[tid] = now
    return now


def _is_pinned(task: dict) -> bool:
    return bool(task.get("_pinned") or task.get("pinned"))


def _has_failed_tracks(task: dict) -> bool:
    meta = task.get("meta") or {}
    return bool(task.get("_failed_tracks") or meta.get("_failed_tracks"))


_TERMINAL_KINDS = frozenset({"done", "error", "cancelled"})


def tidy_candidates(queue: list, kinds: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Return (removed, kept) for the given kinds filter.

    One function for the HTTP endpoint and the auto-tidy loop — they must
    agree on what counts as removable (QUEUE_TIDY_SPEC.md §2, §5).

    kinds: subset of {"done","error","cancelled"}. None = all terminal.
    removed: tasks that pass every filter and can be deleted.
    kept: tasks that look removable by status but are held back, with reason.
    """
    wanted = _TERMINAL_KINDS if kinds is None else (
        _TERMINAL_KINDS & set(kinds)
    )
    if not wanted:
        return [], []

    removed: list[dict] = []
    kept: list[dict] = []

    for t in queue:
        status = t.get("status", "")
        if status not in wanted:
            continue
        if _is_protected(t):
            continue

        tid = t.get("id", "")

        if status == "done":
            if _has_failed_tracks(t):
                kept.append({"id": tid, "reason": "partial"})
                continue
            if _is_pinned(t):
                kept.append({"id": tid, "reason": "pinned"})
                continue
            if _is_guest(t) and not _guest_done_delivered(t):
                kept.append({"id": tid, "reason": "awaiting_delivery"})
                continue
            removed.append(t)

        elif status in ("error", "cancelled"):
            if _is_pinned(t):
                kept.append({"id": tid, "reason": "pinned"})
                continue
            removed.append(t)

    return removed, kept


def _cleanup_first_seen(queue: list):
    live_ids = {t.get("id") for t in queue}
    for tid in [k for k in _FIRST_SEEN if k not in live_ids]:
        del _FIRST_SEEN[tid]


async def tidy_pass(queue: list, cfg: dict) -> int:
    """One tidy pass over the queue. Returns number of cards removed/changed.

    Mutates the queue list in-place (same object as app.queue / routes._queue).
    Caller is responsible for broadcasting queue_update afterwards.
    """
    done_min, instant, error_h, stale_h = _read_config(cfg)

    if not (done_min or instant or error_h or stale_h):
        return 0

    now = time.time()
    changed = 0
    remove_ids: set[str] = set()

    for t in queue:
        if _is_protected(t):
            continue

        status = t.get("status", "")
        tid = t.get("id", "")
        is_guest = _is_guest(t)
        done_time = float(t.get("_done_time") or 0)

        if status == "done":
            if is_guest:
                delivered = _guest_done_delivered(t)
                if delivered:
                    if instant and done_time and (now - done_time) >= _INSTANT_DELAY_SECS:
                        remove_ids.add(tid)
                        changed += 1
                    elif done_min and done_time and (now - done_time) >= done_min * 60:
                        remove_ids.add(tid)
                        changed += 1
                else:
                    safe_secs = max(
                        done_min * 60 if done_min else 0,
                        _GUEST_DONE_NO_CONFIRM_SECS,
                    )
                    if safe_secs and done_time and (now - done_time) >= safe_secs:
                        remove_ids.add(tid)
                        changed += 1
            else:
                if instant and done_time and (now - done_time) >= _INSTANT_DELAY_SECS:
                    remove_ids.add(tid)
                    changed += 1
                elif done_min and done_time and (now - done_time) >= done_min * 60:
                    remove_ids.add(tid)
                    changed += 1

        elif status in ("error", "cancelled") and is_guest and error_h:
            if done_time and (now - done_time) >= error_h * 3600:
                remove_ids.add(tid)
                changed += 1

        elif status == "queued" and is_guest and stale_h:
            added_ts = _first_seen_ts(t, now)
            if (now - added_ts) >= stale_h * 3600:
                t["status"] = "error"
                t["error"] = f"queue_stale:{stale_h}"
                t["_done_time"] = now
                changed += 1

    if remove_ids:
        queue[:] = [t for t in queue if t.get("id") not in remove_ids]

    _cleanup_first_seen(queue)

    return changed


async def queue_tidy_loop(queue: list, cfg: dict, broadcast_fn, snapshot_fn):
    """Background loop: runs tidy_pass every 30 seconds, broadcasts on changes."""
    while True:
        try:
            n = await tidy_pass(queue, cfg)
            if n:
                try:
                    await broadcast_fn({
                        "type": "queue_update",
                        "queue": snapshot_fn(),
                    })
                except Exception as _e:
                    log.warning("[queue-tidy] broadcast error: %s", _e)
        except Exception as _e:
            log.warning("[queue-tidy] pass error: %s", _e)
        await asyncio.sleep(30)
