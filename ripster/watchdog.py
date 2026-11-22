"""Сторож: поднимает упавший сервис сам, но знает, когда поднимать НЕЛЬЗЯ.

ЗАЧЕМ. 01.08.2026 за вечер падали враппер Apple, туннель и кипер токенов, и
каждый раз это замечал владелец, а не программа. Сторож закрывает разрыв между
«сломалось» и «кто-то увидел».

ПОЧЕМУ ЭТО НЕ ПРОСТО «ПЕРЕЗАПУСКАТЬ В ЦИКЛЕ». В тот же вечер именно цикл
перезапусков и стоил дороже всего: контейнер враппера перезаходил в Apple снова
и снова, каждый заход занимал слот устройства, и слоты у Apple ID кончились
насовсем. Поэтому сторож построен вокруг ЗАПРЕТОВ, а не вокруг попыток:

* **Диагноз важнее факта падения.** Есть причины, которые перезапуском не
  лечатся и от него только хуже — «device limit» у Apple первая из них. Увидел
  такую причину — не трогает и говорит владельцу.
* **Попыток мало и они дорожают.** Первая через 10 секунд, дальше пауза растёт.
  Больше `_MAX_TRIES` подряд — сдаётся до ручного вмешательства.
* **Успех сбрасывает счётчик, а не «прощает» бесконечно.** Сервис, который
  падает после каждого подъёма, чинится человеком, а не сторожем.
* **Сначала убедиться, что он вообще был жив.** Не поднимаем то, что владелец
  сам выключил: у сервиса должен быть предыдущий успешный опрос.
"""
from __future__ import annotations

import asyncio
import time

_FIRST_DELAY = 10.0        # владелец просил именно столько
_MAX_TRIES = 3             # дальше — только руками
_BACKOFF = (10.0, 60.0, 300.0)
_COOLDOWN = 1800.0         # столько молчим после сдачи

_state: dict = {}          # имя -> {"alive_seen", "tries", "next_try", "given_up"}
_broadcast = None
_config: dict = {}


def install(config: dict, broadcast=None) -> None:
    global _config, _broadcast
    _config = config or {}
    _broadcast = broadcast


def _st(name: str) -> dict:
    return _state.setdefault(name, {"alive_seen": False, "tries": 0,
                                    "next_try": 0.0, "given_up": 0.0})


async def _say(msg: str, level: str = "warn") -> None:
    print(f"[watchdog] {msg}", flush=True)
    if _broadcast:
        try:
            await _broadcast({"type": "log", "msg": f"[watchdog] {msg}", "level": level})
        except Exception:
            pass


# ── Apple-враппер ────────────────────────────────────────────────────────────

async def _apple_alive() -> bool:
    try:
        from ripster.apple_router import local_wrapper_session_alive
        return bool(await asyncio.to_thread(local_wrapper_session_alive))
    except Exception:
        return False


def _apple_blocked_reason() -> str:
    """Причина, по которой поднимать БЕССМЫСЛЕННО. Пустая строка — можно.

    Читаем журнал самого контейнера: «device limit» / lease 3062 означает, что
    у аккаунта кончились слоты устройств, и каждый новый вход занимает ещё один.
    """
    try:
        import subprocess
        from ripster import amd as _amd
        ok, dp = _amd.check_docker_installed()
        if not ok:
            return "docker недоступен"
        r = subprocess.run([dp, "logs", "--tail", "40", _amd.WRAPPER_CONTAINER_NAME],
                           capture_output=True, timeout=15, encoding="utf-8",
                           errors="replace")
        low = ((r.stdout or "") + (r.stderr or "")).lower()
        if "device limit" in low or "concurrent playing devices" in low or "lease code 3062" in low:
            return "у Apple ID исчерпан лимит устройств — перезапуск только съест ещё слот"
        if "login failed" in low or "check the account information" in low:
            return "Apple отверг вход — нужен верный пароль, перезапуск не поможет"
    except Exception:
        pass
    return ""


async def _apple_revive() -> bool:
    try:
        from ripster import amd as _amd
        await _amd.start_wrapper()
        return True
    except Exception as e:
        await _say(f"Apple: подъём не удался — {type(e).__name__}: {e}", "error")
        return False


# ── Кипер токенов Spotify ────────────────────────────────────────────────────

async def _sp_alive() -> bool:
    try:
        from ripster.routes.spotify import _sp_minted_bearer
        return bool(_sp_minted_bearer())
    except Exception:
        return False


async def _sp_revive() -> bool:
    """Перевыпустить Bearer тем же путём, что и фоновый кипер.

    ВНИМАНИЕ, ГРАБЛИ. До 10.08.2026 здесь искались `mint_now`/`refresh` — в
    `spotify_token_keeper` НЕТ И НИКОГДА НЕ БЫЛО ни той, ни другой. `getattr`
    возвращал None, ветка молча возвращала False, и сторож честно тратил три
    попытки НА НИЧЕГО, после чего каждые 30 минут писал «жду вмешательства».
    То есть ремонтник не работал ни разу за всё время жизни файла. Зовём
    настоящую точку входа — `mint_now` (она в кипере и заведена под этот вызов).
    """
    try:
        from ripster import spotify_token_keeper as _k
        return bool(await _k.mint_now())
    except Exception as e:
        await _say(f"Spotify: обновить токен не вышло — {type(e).__name__}: {e}", "error")
    return False


SERVICES = {
    "Apple-враппер": (_apple_alive, _apple_revive, _apple_blocked_reason),
    "Spotify-токен": (_sp_alive, _sp_revive, lambda: ""),
}


async def _tick(name: str, alive_fn, revive_fn, blocked_fn) -> None:
    st = _st(name)
    now = time.time()
    if await alive_fn():
        if st["tries"]:
            await _say(f"{name}: снова жив", "info")
        st.update({"alive_seen": True, "tries": 0, "next_try": 0.0, "given_up": 0.0})
        return

    if not st["alive_seen"]:
        return                      # никогда не был жив — возможно, выключен намеренно
    if st["given_up"] and now - st["given_up"] < _COOLDOWN:
        return
    if now < st["next_try"]:
        return

    reason = ""
    try:
        reason = blocked_fn() or ""
    except Exception:
        pass
    if reason:
        await _say(f"{name} лежит, но поднимать нельзя: {reason}", "error")
        st["given_up"] = now
        st["tries"] = _MAX_TRIES
        return

    if st["tries"] >= _MAX_TRIES:
        await _say(f"{name}: {_MAX_TRIES} попытки подряд не помогли — жду вмешательства", "error")
        st["given_up"] = now
        return

    st["tries"] += 1
    st["reviving_at"] = now         # см. revive_recent(): раннер ждёт подъёма, а не врёт
    await _say(f"{name} упал — поднимаю (попытка {st['tries']} из {_MAX_TRIES})")
    ok = await revive_fn()
    delay = _BACKOFF[min(st["tries"] - 1, len(_BACKOFF) - 1)]
    st["next_try"] = time.time() + delay
    if ok:
        await asyncio.sleep(3)
        if await alive_fn():
            await _say(f"{name}: поднят", "info")
            st.update({"tries": 0, "next_try": 0.0})


# ── Самопроверка: этот ли процесс отвечает на своём порту ────────────────────
# 22.11.2026: экземпляр перестал принимать соединения (слушающий сокет uvicorn
# умер, на Windows так бывает после ошибки в accept), но процесс ЖИЛ: event loop
# крутил фон, сторож туннеля переподнял ssh и держал адрес serveo — новый
# экземпляр (его поднял boot-оркестратор) не мог встать туннелем, два процесса
# параллельно писали состояние. Признаки зомби (по /api/ping с меткой экземпляра):
#   • ответил ЧУЖОЙ экземпляр → порт обслуживает другой: гасим свой туннель и
#     выходим БЕЗ сброса состояния (иначе затрём свежие файлы рабочего);
#   • соединение ОТКЛОНЕНО N раз подряд → наш сокет мёртв: штатный самоперезапуск.
# Таймаут зомби не считается: его даёт и собственный занятый event loop.
_self: dict = {"id": "", "port": 0, "on_dead": None, "on_superseded": None,
               "refused": 0, "grace_until": 0.0}
_SELF_REFUSED_LIMIT = 3
_SELF_GRACE_S = 90.0


def set_self_identity(instance_id: str, port: int, on_dead_socket, on_superseded) -> None:
    _self.update(id=instance_id, port=int(port or 0), on_dead=on_dead_socket,
                 on_superseded=on_superseded, refused=0,
                 grace_until=time.time() + _SELF_GRACE_S)


def _probe_self(port: int, timeout: float = 5.0) -> tuple[str, str]:
    """→ ("ok", instance) | ("refused", "") | ("timeout", "") | ("error", why)."""
    import json as _json
    import socket as _socket
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=timeout) as r:
            d = _json.loads(r.read().decode("utf-8", "replace") or "{}")
        return "ok", str(d.get("instance") or "")
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ConnectionRefusedError) or "10061" in str(reason):
            return "refused", ""
        if isinstance(reason, (_socket.timeout, TimeoutError)):
            return "timeout", ""
        return "error", str(reason)[:80]
    except (_socket.timeout, TimeoutError):
        return "timeout", ""
    except ConnectionRefusedError:
        return "refused", ""
    except Exception as e:                                        # noqa: BLE001
        return "error", f"{type(e).__name__}"


async def _self_check(now: float) -> None:
    if not _self["id"] or not _self["port"] or now < _self["grace_until"]:
        return
    state, inst = await asyncio.to_thread(_probe_self, _self["port"])
    if state == "ok":
        _self["refused"] = 0
        if inst and inst != _self["id"]:
            await _say("этот процесс больше не обслуживает порт — его держит другой "
                       "экземпляр Рипстера; гашу свой туннель и выхожу", "error")
            fn = _self.get("on_superseded")
            if fn:
                fn()
        return
    if state == "refused":
        _self["refused"] += 1
        if _self["refused"] >= _SELF_REFUSED_LIMIT:
            _self["refused"] = 0
            _self["grace_until"] = time.time() + 600      # не дёргать повторно, пока идёт рестарт
            await _say(f"порт {_self['port']} не принимает соединения "
                       f"{_SELF_REFUSED_LIMIT} проверки подряд, а процесс жив — сокет "
                       f"сервера умер; перезапускаюсь штатно", "error")
            fn = _self.get("on_dead")
            if fn:
                fn()
        return
    # timeout/error — не признак зомби (свой занятый event loop, сеть) — счётчик не трогаем


def revive_recent(name: str = "Apple-враппер", window: float = 180.0) -> bool:
    """Сторож поднимал `name` за последние `window` секунд.

    Зачем: рестарт сервера роняет враппер, сторож поднимает его за ~20 с. Задача,
    попавшая в это окно, получала Invalid CKC и честно-но-ложно объявлялась
    «сессия протухла — перелогинься» (22.11.2026, гость бота, Mixmag/Oakenfold:
    ошибка в 08:27:00, враппер поднят в 08:27:10, повтор скачал 16/16). Перелогин
    в таком случае ещё и вреден — жжёт device-lease. Раннер по этой метке ждёт
    подъёма и повторяет задачу, вместо отказа."""
    st = _state.get(name) or {}
    at = float(st.get("reviving_at") or 0.0)
    return bool(at) and (time.time() - at) <= window


async def run() -> None:
    """Фоновый цикл. Первая проверка — через 10 секунд после старта."""
    if str(_config.get("watchdog-enabled", True)).lower() in ("0", "false", "no"):
        print("[watchdog] disabled in settings", flush=True)
        return
    await asyncio.sleep(_FIRST_DELAY)
    while True:
        for name, (a, r, b) in SERVICES.items():
            try:
                await _tick(name, a, r, b)
            except Exception as e:
                print(f"[watchdog] {name}: {type(e).__name__}: {e}", flush=True)
        try:
            await _self_check(time.time())
        except Exception as e:
            print(f"[watchdog] self-check: {type(e).__name__}: {e}", flush=True)
        await asyncio.sleep(_FIRST_DELAY)
