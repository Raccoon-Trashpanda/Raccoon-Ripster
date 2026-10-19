"""Эфемерные голосовые токены: клиент не видит рабочий ключ голосового провайдера.

Принцип (владелец 19.10). Раньше клиент получал голос как услугу сервера и в
некоторых схемах мог держать рабочий ключ у себя. Теперь ключ живёт ТОЛЬКО на
сервере владельца, а клиент короткими порциями получает эфемерный токен с истёкшим
сроком: extracting из клиента нечего — там нет ни ключа, ни способа его получить.

Где что лежит — это и есть защита:
  * `_voice/` (вне git, не в зеркале `github_setup/`) — рабочие ключи, пул с
    ротацией/карантином, signing secret и сам алгоритм минта;
  * этот файл (в git) — только ПРОВОД: находит слой по возможности `mint_token`,
    зовёт его и честно объясняет, почему голоса нет. Ни ключей, ни алгоритма здесь
    нет и быть не должно.

Деградация — норма, а не авария: сборки без `_voice/` (любая отгруженная) получают
понятную причину (`no_layer`), а не traceback. Тесты строят тот же провод на
самодельном фиктивном слое во временном каталоге — реальные ключи в тестах не
фигурируют.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

# Кэш загрузки: запоминаем и «слоя нет», чтобы не долбиться в диск на каждый вызов.
_RUNTIME: dict = {"key": None, "loaded": False, "mod": None}

# Причина отказа → что сказать человеку. Внешний код не знает имён файлов слоя.
REASONS = {
    "no_layer": "Голосовой слой не установлен на этом сервере.",
    "no_keys": "Нет рабочих ключей: сервер ещё не получил ни одного.",
    "mint_failed": "Сервер не смог выдать эфемерный токен.",
}


class VoiceKeyvaultError(RuntimeError):
    """Голос токен выдать не может. `.reason` — машиночитаемо (`no_layer`,
    `no_keys`, …), `.speech` — по-человечески для клиента."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.speech = REASONS.get(reason, REASONS["mint_failed"])
        super().__init__(f"{reason}: {detail or self.speech}"[:200])


def _base_key(base_dir: str) -> str:
    return str(Path(base_dir or ".").resolve())


def _mint_layer(base_dir: str):
    """Лениво подгрузить минт-слой из `_voice/`, если он на диске.

    Ищем ПО ВОЗМОЖНОСТИ (`mint_token`), а не по имени файла: в отслеживаемом коде
    не должно ни имён провайдера, ни имён секретных модулей. Грузим по явному
    пути — слой не обязан быть в sys.path и в отгружаемой сборке просто отсутствует.
    """
    key = _base_key(base_dir)
    if _RUNTIME["loaded"] and _RUNTIME["key"] == key:
        return _RUNTIME["mod"]
    _RUNTIME.update({"key": key, "loaded": True, "mod": None})
    mod = None
    try:
        vdir = Path(key) / "_voice"
        if vdir.is_dir():
            # Соседние модули слоя импортируют друг друга по имени (пул, путь
            # провайдера). Без каталога в sys.path импорт молча падает, и минт
            # остаётся без ключей — слой тогда грузится, но работать не может.
            d = str(vdir)
            if d not in sys.path:
                sys.path.insert(0, d)
            for path in sorted(vdir.glob("*.py")):
                if path.name.startswith(("test_", "_")):
                    continue
                try:
                    spec = importlib.util.spec_from_file_location(
                        "_rip_voice_mint_" + path.stem, str(path))
                    if not (spec and spec.loader):
                        continue
                    m = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(m)
                except Exception:  # noqa: BLE001 — один битый файл не валит поиск
                    continue
                if callable(getattr(m, "mint_token", None)):
                    mod = m
                    break
    except Exception as e:  # noqa: BLE001 — слой опционален, падать нельзя
        print(f"[voice_keyvault] layer load failed: {type(e).__name__}", flush=True)
        mod = None
    _RUNTIME["mod"] = mod
    return mod


def reset_cache() -> None:
    """Забыть загруженный слой. Для тестов и для смены корня сервера на лету."""
    _RUNTIME.clear()
    _RUNTIME.update({"key": None, "loaded": False, "mod": None})


def available(base_dir: str = ".") -> bool:
    """Есть ли на этом сервере минт-слой (то есть может ли голос выдавать токены)."""
    return _mint_layer(base_dir) is not None


def issue_token(device_uuid: str = "", base_dir: str = ".",
                ttl: int | None = None, *, pool=None) -> dict:
    """Выдать клиенту эфемерный токен.

    → {"token", "expires_at", "ttl", "credential_id"} — значения ключа здесь НЕТ.
    Бросает VoiceKeyvaultError с `.reason`, если выдать нечего: нет слоя (`no_layer`)
    или пул пуст (`no_keys`). Молчаливого фолбэка на «сырой ключ клиенту» нет — это
    ровно то, ради чего весь модуль.

    `pool` — точка для теста: подставить фиктивный пул, не касаясь рабочих ключей.
    Продакшн-вызовы его не передают.
    """
    mod = _mint_layer(base_dir)
    if mod is None:
        raise VoiceKeyvaultError("no_layer")
    kw = {} if ttl is None else {"ttl": ttl}
    if pool is not None:
        kw["pool"] = pool
    out = mod.mint_token(str(device_uuid or ""), **kw)
    if not isinstance(out, dict):
        raise VoiceKeyvaultError("mint_failed", type(out).__name__)
    if out.get("token"):
        return {"token": out["token"], "expires_at": float(out.get("expires_at") or 0),
                "ttl": int(out.get("ttl") or 0),
                "credential_id": str(out.get("credential_id") or "")}
    raise VoiceKeyvaultError(str(out.get("reason") or "mint_failed"))


def verify_token(token: str, device_uuid: str = "", base_dir: str = ".") -> dict:
    """Проверить токен сервером. Нет слоя / не годится → ok=False с причиной."""
    mod = _mint_layer(base_dir)
    if mod is None or not callable(getattr(mod, "verify_token", None)):
        return {"ok": False, "reason": "no_layer"}
    return mod.verify_token(str(token or ""), str(device_uuid or ""))


def revoke_token(token: str, base_dir: str = ".") -> bool:
    """Отозвать токен (утечка клиента, подозрительная активность)."""
    mod = _mint_layer(base_dir)
    if mod is None or not callable(getattr(mod, "revoke", None)):
        return False
    return bool(mod.revoke(str(token or "")))
