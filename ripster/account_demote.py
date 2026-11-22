"""Временная демоция учётки, которую сервис ЗАБАНИЛ на живой загрузке.

Зачем отдельно от `account_fallback` и от кэшей здоровья (`qobuz_accounts` и
т.п.). Перебор пула внутри ОДНОЙ задачи уже работает: отказ `banned` уводит на
следующую учётку (`account_fallback.RETRY_WITH_NEXT_ACCOUNT`). Но СЛЕДУЮЩАЯ
задача снова стартовала с той же мёртвой учётки — `order_indices` не знал, что
её только что забанили, и каждая новая загрузка тратила одну попытку на труп,
прежде чем добраться до живой. Жалоба владельца 15.11.2026: «переборка аккаунтов
должна работать как часы», «ни я, ни гости не должны этого ощущать».

Кэш здоровья (`qobuz_accounts.known`) для этого не годится: он отражает ответ
ЛОГИН-пробы, а бан виден на СТРИМЕ (логин может ещё проходить). Записать туда
«мёртв» значило бы соврать про измерение и запустить осцилляцию с фоновым
re-probe. Поэтому демоция — свой тонкий слой с явным сроком.

Правила:
* Ключ — непрозрачная строка вида ``"<service>:<secret>"``; наружу (и на диск)
  уходит только её короткий хеш, сам секрет — никогда.
* Срок короткий (``_BAN_COOLDOWN``). По истечении слот снова пробуется: бан мог
  сняться. Если нет — отказ повторно демотирует его, холостой ход максимум один
  на срок, а не на каждую задачу.
* Переавторизация учётки МЕНЯЕТ секрет → ключ не совпадает → новый токен не
  демотирован и работает сразу, не дожидаясь срока. Это свойство, не баг.

Хранилище — `dist/account_demote.json` (рядом с пулами, в .gitignore). Память +
диск: переживает перезапуск app, чтобы бан не «забывался» на каждом рестарте.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

# Сколько держать забаненную учётку в хвосте. Два часа — компромисс: достаточно,
# чтобы новые задачи не спотыкались о труп весь день, и достаточно мало, чтобы
# снятый бан подхватился сам в тот же сеанс.
_BAN_COOLDOWN = 2 * 3600.0

_MEM: dict[str, float] = {}       # keyhash -> until_ts


def _key(opaque: str) -> str:
    return hashlib.sha256((opaque or "").strip().encode()).hexdigest()[:16]


def _path() -> Path:
    import os
    base = Path(os.environ.get("RIPSTER_BASE_DIR")
                or Path(__file__).resolve().parent.parent)
    p = base / "dist" / "account_demote.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:       # noqa: BLE001
        return {}


def _save(d: dict) -> None:
    try:
        from ripster.atomic_io import atomic_write_text
        atomic_write_text(_path(), json.dumps(d, ensure_ascii=False, indent=1),
                          encoding="utf-8")
    except Exception:       # noqa: BLE001
        pass


def _until(keyhash: str, now: float) -> float:
    """Срок демоции из памяти или диска; 0 — если нет или истёк."""
    u = _MEM.get(keyhash)
    if u is None:
        rec = _load().get(keyhash)
        try:
            u = float(rec) if rec is not None else 0.0
        except (TypeError, ValueError):
            u = 0.0
        _MEM[keyhash] = u
    return u if u > now else 0.0


def demote(opaque_key: str, seconds: float = _BAN_COOLDOWN,
           now: float | None = None) -> None:
    """Отправить учётку в хвост ротации на `seconds`. Идемпотентно продлевает."""
    if not opaque_key:
        return
    now = time.time() if now is None else now
    k = _key(opaque_key)
    until = now + max(60.0, float(seconds or _BAN_COOLDOWN))
    # Продлеваем, но не укорачиваем уже назначенный срок.
    if until <= _until(k, now):
        return
    _MEM[k] = until
    d = _load(); d[k] = until
    # Подметаем истёкшие заодно, чтобы файл не рос.
    d = {kk: vv for kk, vv in d.items()
         if isinstance(vv, (int, float)) and vv > now}
    _save(d)


def active(opaque_key: str, now: float | None = None) -> bool:
    """В демоции ли учётка сейчас."""
    if not opaque_key:
        return False
    now = time.time() if now is None else now
    return _until(_key(opaque_key), now) > now


def remaining(opaque_key: str, now: float | None = None) -> float:
    """Сколько секунд демоции осталось (0 — не демотирована)."""
    if not opaque_key:
        return 0.0
    now = time.time() if now is None else now
    return max(0.0, _until(_key(opaque_key), now) - now)


def clear(opaque_key: str) -> None:
    """Снять демоцию досрочно (учётка снова ответила успехом)."""
    if not opaque_key:
        return
    k = _key(opaque_key)
    _MEM.pop(k, None)
    d = _load()
    if k in d:
        d.pop(k, None)
        _save(d)
