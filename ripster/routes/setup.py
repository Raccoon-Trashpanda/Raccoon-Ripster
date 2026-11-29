"""
Setup, tools and wrapper management routes.

  GET  /api/tools               — check installed tools
  POST /api/setup               — run full auto-installer
  GET  /api/amd/wrapper-status  — публичный wrapper-manager (lite-API) статус
  GET  /api/wrapper-status      — Docker wrapper health
  POST /api/wrapper/start       — start wrapper container
  POST /api/wrapper/stop        — stop wrapper container
  POST /api/wrapper/pull        — pull wrapper image
  POST /api/wrapper/2fa         — submit 2FA code to wrapper
  GET  /api/wrapper/accounts        — list Apple accounts in the wrapper pool
  POST /api/wrapper/accounts/add    — add an account, start its wrapper slot
  POST /api/wrapper/accounts/{slot}/remove — remove an added account (not slot 0)
  GET  /api/deezer/accounts         — list Deezer ARL accounts in the load-balance pool
  POST /api/deezer/accounts/add     — add an ARL account
  POST /api/deezer/login            — sign in with login/password (multi), get ARLs
  POST /api/deezer/accounts/{slot}/remove — remove an added account (not slot 0)
  GET  /api/qobuz/accounts          — list Qobuz accounts in the load-balance pool
  POST /api/qobuz/accounts/add      — add an account (token or email/password mode)
  POST /api/qobuz/accounts/{slot}/remove — remove an added account (not slot 0)
  GET  /api/soundcloud/accounts     — list SoundCloud accounts in the load-balance pool
  POST /api/soundcloud/accounts/add — add a token
  POST /api/soundcloud/accounts/{slot}/remove — remove an added account (not slot 0)
  GET  /api/yandex/accounts         — list Yandex accounts in the load-balance pool
  POST /api/yandex/accounts/add     — add a token
  POST /api/yandex/accounts/{slot}/remove — remove an added account (not slot 0)
  GET  /api/orpheus/status      — OrpheusDL-Spotify install/auth status
  POST /api/orpheus/login-start — start PKCE OAuth flow, returns Spotify auth URL
  DELETE /api/orpheus/login-cancel — cancel in-progress OAuth
  DELETE /api/orpheus/logout    — remove saved credentials
  GET  /api/soundcloud/status   — Lucida/SoundCloud install status
  POST /api/soundcloud/install  — npm install Lucida into tools/lucida/
  POST /api/fix-gamdl-deps      — fix protobuf/pywidevine
  GET  /api/install-log         — stream install log
  POST /api/restart             — graceful app restart

Install: setup.install(app, cfg, broadcast_fn, base_dir)
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import httpx

from fastapi import APIRouter, Depends, HTTPException, Request

from ripster.i18n_msg import imsg   # новые ручки отдают ключ+параметры,
                                    # а не готовую русскую строку
from ripster import auth as _auth
from ripster import setup as _setup
from ripster import amd as _amd
from ripster import apple_router as _router


def _require_owner(request: Request) -> None:
    if not _auth.is_owner_request(request):
        raise HTTPException(403, "Owner access required")


router = APIRouter(dependencies=[Depends(_require_owner)])

_cfg:        dict = {}
_broadcast         = None
_base_dir:   Path = Path(".")
_save_config       = None


def install(app, ctx) -> None:
    global _cfg, _broadcast, _base_dir, _save_config
    _cfg         = ctx.config
    _broadcast   = ctx.broadcast
    _base_dir    = ctx.base_dir
    _save_config = ctx.save_config
    app.include_router(router)


# ── Widevine L3 (DRM SoundCloud) ──────────────────────────────────────────────
# Each user mints their OWN device.wvd locally; Ripster ships none. The minting
# pipeline (Android AVD + KeyDive) is interactive, multi-GB and admin-touching, so
# it runs in its own console window — we launch the guided wizard, the user follows
# it. The resulting .wvd is uploaded + shown installed in the SoundCloud SETTINGS
# tab (that part deliberately stays there); this is only the "mint a new one" help.

def _wvd_venv_python() -> "str | None":
    """The isolated pywidevine venv interpreter, if provisioned. pywidevine pins
    deps (protobuf>=6.33) that OTHER engines (OrpheusDL→protobuf 3.15.8) clobber in
    the shared bundled python, so we keep it in tools/wvdvenv and call it as a
    subprocess. See the ripster-dependency-versions skill."""
    for sub in (("Scripts", "python.exe"), ("bin", "python")):
        cand = _base_dir / "tools" / "wvdvenv" / sub[0] / sub[1]
        if cand.is_file():
            return str(cand)
    return None


def _validate_wvd(path: Path) -> tuple[bool, str]:
    """Return (valid, error). Validate in the ISOLATED venv if present (robust
    against a polluted shared env), else fall back to in-process import."""
    vpy = _wvd_venv_python()
    if vpy:
        import subprocess
        code = ("from pywidevine.device import Device;"
                "Device.load(r'''" + str(path) + "''');print('WVD_OK')")
        try:
            r = subprocess.run([vpy, "-c", code], capture_output=True, text=True,
                               timeout=25,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0 and "WVD_OK" in (r.stdout or ""):
                return True, ""
            tail = [l for l in (r.stderr or "").splitlines() if l.strip()]
            return False, (tail[-1] if tail else "load failed")
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
    # No isolated venv — best-effort in-process (may fail on a polluted env).
    try:
        from pywidevine.device import Device
        Device.load(path)
        return True, ""
    except Exception as e:
        return False, str(e)


@router.get("/api/widevine/status")
async def widevine_status():
    # Honour a user-configured device path first, then the bundled default —
    # same resolution order as /api/soundcloud/wvd-status so the Setup badge and
    # the SoundCloud settings status never disagree. Validation runs in the
    # isolated pywidevine venv so a polluted shared env can't make a good .wvd
    # read as invalid (the device.wvd-shows-as-missing tester bug).
    p_cfg = (_cfg.get("sc-widevine-device") or "").strip()
    candidates = [Path(p_cfg)] if p_cfg else []
    candidates.append(_base_dir / "tools" / "widevine" / "device.wvd")
    for c in candidates:
        if c and c.is_file():
            valid, err = _validate_wvd(c)
            out = {"installed": True, "path": str(c), "size": c.stat().st_size,
                   "valid": valid}
            if not valid:
                out["error"] = err
            return out
    return {"installed": False, "path": str(candidates[-1])}


@router.post("/api/widevine/mint-wizard")
async def widevine_mint_wizard():
    import subprocess
    bat = _base_dir / "_widevine_setup" / "wvd.bat"
    if sys.platform != "win32":
        return {"ok": False, "error": "Мастер WVD доступен только на Windows.",
                "error_key": "su.wvd_windows_only", "error_args": {}}
    if not bat.exists():
        return {"ok": False, "error": "_widevine_setup/wvd.bat не найден в установке.",
                "error_key": "su.wvd_bat_missing", "error_args": {}}
    try:
        subprocess.Popen(
            ["cmd", "/c", "start", "Ripster WVD L3 minter", "cmd", "/k", str(bat)],
            cwd=str(bat.parent),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
    except Exception as e:
        return {"ok": False, "error": f"не удалось запустить мастер: {e}",
                "error_key": "su.wvd_launch_failed", "error_args": {"e": str(e)}}
    return {"ok": True, "msg": "Мастер WVD открылся в отдельном окне — следуй инструкциям там.",
            "msg_key": "su.wvd_opened", "params": {}}


@router.post("/api/widevine/mint-auto")
async def widevine_mint_auto():
    """Fully automated device.wvd mint — installs the JRE17 + cmdline-tools + SDK
    packages + AEHD toolchain first (idempotent, skips anything already present),
    THEN runs wvd_console.ps1 -Auto (boot emulator → KeyDive extract → install →
    verify → stop) headless, streaming progress to the Setup console. No
    interactive menu, no separate window — this is the single one-click button.
    Previously this skipped straight to the ps1, which assumes cmdline-tools/
    sdkmanager already exist — on a clean box nothing had ever installed them
    (setup_widevine_toolchain lived behind an unreferenced endpoint), so
    Ensure-Sdk failed immediately and every step after it stayed uninstalled."""
    if sys.platform != "win32":
        return {"ok": False, "error_key": "err.wvd_mint_windows_only",
                "error": "Авто-минт WVD доступен только на Windows."}
    ps1 = _base_dir / "_widevine_setup" / "wvd_console.ps1"
    if not ps1.exists():
        return {"ok": False, "error_key": "err.wvd_ps1_missing",
                "error": "_widevine_setup/wvd_console.ps1 не найден в установке."}

    async def _do():
        await _setup.ilog("── Widevine L3: авто-минт device.wvd "
                          "(тулчейн → boot → extract → install → verify) ──", "info")
        await _setup.ilog("Займёт несколько минут (эмулятор + KeyDive). Не закрывай окно.", "info")
        if not await _setup.setup_widevine_toolchain():
            await _setup.ilog("✗ Тулчейн (JRE/SDK/AEHD) не установился — авто-минт остановлен, "
                              "смотри лог выше.", "error")
            return
        rc, out = await _setup.irun(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(ps1), "-Auto"],
            cwd=str(ps1.parent), timeout=2400)
        if "AUTO_RESULT: OK" in (out or ""):
            await _setup.ilog("✓ device.wvd сминчен и установлен — SoundCloud DRM готов.", "success")
            if _broadcast:
                await _broadcast({"type": "widevine_minted"})
        else:
            await _setup.ilog(f"✗ Авто-минт не завершился (rc={rc}). Смотри лог выше; "
                              "если KeyDive застрял на Chrome — открой «Мастер WVD» и доведи вручную.",
                              "error")
    asyncio.create_task(_do())
    return {"ok": True, "msg_key": "setup.wvd_mint_started",
            "msg": "Авто-минт запущен — следи за консолью Setup."}


# ── Setup checklist: install ONE component synchronously ──────────────────────
# The redesigned Setup tab is a checklist; each ticked row calls this and AWAITS
# completion (progress streams to the Setup console via WS log/step events). Async
# install_* helpers yield to the loop, so WS broadcasts keep flowing meanwhile.
# SoundCloud + WVD keep their own dedicated endpoints (npm build / console wizard).

# Инструмент, по наличию которого судим об исходе компонента. Нужен, чтобы
# отличить «уже было» от «поставили»: см. _run_setup_component ниже.
_SETUP_PROBE = {
    "ffmpeg":     "ffmpeg",
    "mp4decrypt": "mp4decrypt",
    "node":       "node",
}


async def _run_setup_component(key: str) -> dict:
    """Поставить один компонент и вернуть ЧЕСТНЫЙ исход.

    Раньше ответ был `{"ok": bool(tool_path(name))}`, и это давало ложный
    зелёный: `tool_path()` первым делом смотрит в СИСТЕМНЫЙ PATH, поэтому на
    машине разработчика, где ffmpeg/git/go уже стоят, проверка не могла
    провалиться в принципе. 23.08.2026 замерено на чистой установке: с обычным
    PATH все три компонента вернули `ok:true`, не скачав НИЧЕГО, — реально
    установился один mp4decrypt. Ровно поэтому жалобу «установка зависимостей
    падает» полтора месяца не удавалось воспроизвести.

    Теперь исход трёхзначный: `already` — было и без нас, `installed` — мы
    поставили, `failed` — не смогли, и тогда рядом лежит причина.
    """
    probe  = _SETUP_PROBE.get(key)
    before = bool(_setup.tool_path(probe)) if probe else None
    # Отметка, с которой начинается ЭТОТ компонент: причину отказа берём только
    # из его собственных строк, а не из чужих, оставшихся выше по прогону.
    log_mark = len(_setup.install_log)
    try:
        if key == "ffmpeg":
            await _setup.install_ffmpeg_windows()
            done = bool(_setup.tool_path("ffmpeg"))
        elif key == "mp4decrypt":
            await _setup.install_mp4decrypt_windows()
            done = bool(_setup.tool_path("mp4decrypt"))
        elif key == "node":
            await _setup.install_node_windows()
            done = bool(_setup.tool_path("node"))
        elif key == "soundcloud":
            done = await _install_soundcloud_component()
        elif key == "orpheus":
            done = await _install_orpheus_component()
        elif key == "beatport":
            done = await _install_beatport_component()
        elif key == "jiosaavn":
            done = await _install_jiosaavn_component()
        elif key == "zhaarey":
            # Advanced: the Go downloader toolchain (own premium Apple ID + Docker).
            # Success = main.go exists AND MP4Box found AND mp4decrypt found.
            # Docker is informational (needed for lossless Apple), not a condition.
            await _setup.ensure_git()
            if not _setup.tool_path("go"):
                await _setup.install_go_windows()
            clone_ok = await _setup.clone_downloader()
            main_go_path = _base_dir / "main.go"
            if not clone_ok and not main_go_path.exists():
                await _setup.ilog("✗ zhaarey: клонирование не удалось — main.go отсутствует",
                                  "error")
            if not _setup.tool_path("MP4Box"):
                await _setup.install_gpac_windows()
            await _setup.install_mp4decrypt_windows()
            await _setup.go_mod_download()
            missing = []
            if not main_go_path.exists():
                missing.append("main.go")
            if not _setup.tool_path("MP4Box"):
                missing.append("MP4Box")
            if not _setup.tool_path("mp4decrypt"):
                missing.append("mp4decrypt")
            if missing:
                await _setup.ilog(f"✗ zhaarey: не хватает {', '.join(missing)}", "error")
                done = False
            else:
                done = True
        elif key == "widevine":
            # 5–15 min (downloads JRE + Android SDK + system-image + AEHD). Run
            # detached so the request returns now; progress streams to the Setup
            # console via ilog. Zero manual steps (one UAC for the kernel driver).
            asyncio.create_task(_setup.setup_widevine_toolchain())
            done = True
        else:
            return {"ok": False, "state": "failed",
                    "error_key": "err.unknown_component", "error_args": {"key": key},
                    "error": f"неизвестный компонент: {key}"}
    except Exception as e:                                # noqa: BLE001
        await _setup.ilog(f"✗ {key}: {e}", "error")
        return {"ok": False, "state": "failed", "error": str(e)}

    after = bool(_setup.tool_path(probe)) if probe else bool(done)
    if probe and before:
        return {"ok": True, "state": "already"}
    if after:
        return {"ok": True, "state": "installed"}
    # Отказ обязан назвать себя. Установщики компонентов возвращают голый bool, а
    # настоящая причина уходит строкой в консоль Setup — и там и оставалась:
    # человеку доставался общий «✗ ошибка», из-за чего единственной обратной
    # связью от гостей было слово «падает» без единой строки текста. Достаём
    # последнюю содержательную строку этого компонента и кладём её в ответ.
    return {"ok": False, "state": "failed", "error": _last_failure_reason(log_mark)}


def _last_failure_reason(mark: int) -> str:
    """Последняя осмысленная строка отказа из консоли Setup, начиная с `mark`."""
    tail = _setup.install_log[mark:]
    for e in reversed(tail):
        text = (e.get("text") or "").strip()
        if not text:
            continue
        low = text.lower()
        if e.get("level") == "error" or "error:" in low or text.startswith("✗"):
            # Префикс раннера не несёт смысла для человека — срезаем.
            for pref in ("[irun] ", "✗ "):
                if text.startswith(pref):
                    text = text[len(pref):]
            return text[:300]
    return "причина не определена — смотри консоль Setup ниже"


@router.post("/api/setup/component/{key}")
async def setup_component(key: str):
    """Запустить установку компонента и вернуться СРАЗУ.

    Раньше запрос ждал всю работу. Для ffmpeg это больше пятнадцати минут:
    замер 23.08.2026 — zip 106 МБ на скорости ~120 КБ/с, клиент отвалился по
    таймауту через 880 с, а загрузка спокойно доехала уже без него. Человек в
    это время видит крутящуюся кнопку, потом обрыв соединения и НИЧЕГО: ни
    успеха, ни ошибки. Это и есть «установка падает» в жалобах — она не падает,
    она не отвечает.

    Теперь так же, как давно сделано у Widevine: работа уходит в фон, итог
    приезжает событием `setup_component_done`, а прогресс — в консоль Setup.
    """
    known = {"apple", "ffmpeg", "mp4decrypt", "node", "soundcloud",
             "orpheus", "beatport", "jiosaavn", "zhaarey", "widevine"}
    if key not in known:
        return {"ok": False, "state": "failed",
                "error_key": "err.unknown_component", "error_args": {"key": key},
                "error": f"неизвестный компонент: {key}"}

    async def _bg():
        res = await _run_setup_component(key)
        st = res.get("state")
        if st == "already":
            await _setup.ilog(f"= {key}: уже установлено, ничего не делал", "success")
        elif st == "installed":
            await _setup.ilog(f"✓ {key}: установлено", "success")
        else:
            await _setup.ilog(f"✗ {key}: не установлено — {res.get('error') or 'причина не определена'}",
                              "error")
        if _broadcast:
            await _broadcast({"type": "setup_component_done", "key": key, **res})

    asyncio.create_task(_bg())
    return {"ok": True, "started": True, "key": key}


# ── Tools / Setup ─────────────────────────────────────────────────────────────

@router.get("/api/tools")
async def get_tools():
    return await _setup.check_tools()


@router.post("/api/setup")
async def run_setup():
    asyncio.create_task(_setup.run_full_setup())
    return {"ok": True, "msg": "Setup started — watch Setup tab"}


# ── Публичный wrapper ─────────────────────────────────────────────────────────

@router.get("/api/amd/wrapper-status")
async def amd_wrapper_status_ep():
    """Публичный wrapper-manager — ЧЕТЫРЕ разных состояния, а не точка.

    `working` / `refusing` (сервер жив, но нас не обслуживает: 401 без
    API-ключа, пустой пул, непривычный ответ) / `unreachable` / `not_configured`.
    Транспорт — Wrapper-Lite HTTP API (прежний gRPC-клиент снят 02.09.2026);
    wm.wol.moe перешёл на HTTP и закрылся ключом — и из старого ответа нельзя было
    сказать владельцу главное: сломано НЕ у нас, сервис просит ключ.
    Рядом кладём и защёлку движка (`down`, `next_probe_in`, `fail_streak`) —
    это память о РЕАЛЬНЫХ проваленных задачах, чего один дешёвый запрос не знает.
    """
    probe = await asyncio.to_thread(_router.public_wrapper_probe, _cfg)
    probe.update(_router.public_wrapper_state())
    # Карточка режимов (24.09.2026) показывает честное состояние выбора:
    # какой режим живёт в конфиге, сколько РАЗНЫХ релизов сегодня уже ушло
    # в пул, какой кап выставлен и сколько осталось до самовозврата после 429.
    probe["mode"] = _router.public_mode(_cfg)
    probe["used_today"] = _router.public_daily_used(_cfg)
    probe["daily_cap"] = int(_cfg.get("amd-daily-cap") or 0)
    probe["pause_remaining_h"] = int(_router.public_pause_remaining() // 3600)
    probe["regions_pool"] = probe.get("regions") or []
    if probe.get("state") != "working":
        # `error` — для старых потребителей интерфейса (cookies_ui.js); без него
        # они молча показали бы «не готово» без причины.
        probe["error"] = f'{probe.get("state")}:{probe.get("reason") or "unknown"}'
    return probe


# ── Docker wrapper ────────────────────────────────────────────────────────────

@router.get("/api/wrapper-status")
async def get_wrapper_status():
    running               = await _amd.check_wrapper_running()
    docker_ok, docker_msg = _amd.check_docker_installed()
    mode                  = _amd._wrapper_mode()
    has_session           = _amd._has_saved_session()
    # Живой враппер с сессией = текущая slot-0 учётка рабочая → держим снимок
    # «последней рабочей» свежим, чтобы было на что откатиться при вводе битой
    # учётки (ripster/apple_autoheal.py). Снимок пишется только при изменении.
    if running and has_session:
        try:
            _amd._remember_good_apple()
        except Exception:  # noqa: BLE001
            pass
    return {
        "running":        running,
        "has_session":    has_session,
        "port":           _cfg.get("decrypt-port", "127.0.0.1:10020"),
        "docker":         docker_ok,
        "docker_msg":     docker_msg,
        "mode":           mode,
        "has_local_bin":  _amd._wrapper_bin().exists(),
        "wsl_ok":         _amd.check_wsl_available(),
    }


# ── WRAPPER LITE: честный статус второго бэкенда ────────────────────────────
# Четыре разных состояния — «недоступен», «жив, но учётка не залогинена»,
# «нет Temari», «работает» — каждое названо своими словами, как у публичного
# wrapper'а выше. Ответ кэшируется в маршрутизаторе (60 с), manual=True —
# принудительная перепроверка по клику.
@router.get("/api/apple-lite/status")
async def apple_lite_status(manual: bool = False):
    import asyncio as _aio
    st = await _aio.to_thread(_router.lite_wrapper_state, _cfg, True if manual else False)

    def _extra():
        from ripster import lite as _lite, lite_shim as _shim
        try:
            st["cached_keys"] = _lite.get_client(_cfg).cache.count()
        except Exception:
            st["cached_keys"] = 0
        st["shim_up"] = _shim._shim is not None
        st["decrypt_port"] = str(_cfg.get("apple-lite-decrypt-port") or "127.0.0.1:12345")
        st["m3u8_port"]    = str(_cfg.get("apple-lite-m3u8-port") or "127.0.0.1:12346")

    await _aio.to_thread(_extra)
    return st


@router.post("/api/wrapper/start")
async def wrapper_start():
    asyncio.create_task(_amd.start_wrapper(force_login=False))
    return {"ok": True, "msg": "Starting wrapper — watch the banner"}


@router.post("/api/wrapper/relogin")
async def wrapper_relogin():
    has_session = _amd._has_saved_session()
    asyncio.create_task(_amd.start_wrapper(force_login=True))
    return {
        "ok": True,
        "had_session": has_session,
        "msg_key": "setup.wrapper_relogin_started",
        "msg": "Re-login started — ожидай 2FA на телефоне",
    }


@router.post("/api/wrapper/device-info")
async def wrapper_set_device_info():
    """Явное действие владельца: назначить слоту 0 уникальный `-I` отпечаток.

    Слот 0 — единственная живая учётка, и новый device-info для Apple = новое
    устройство (риск device_limit), поэтому молча подставлять отпечаток нельзя
    (см. ripster/amd.py::_slot0_device_info — он читает реестр, но сам ничего не
    вычисляет). Сюда значение кладёт ТОЛЬКО владелец по кнопке. Применяется при
    следующем «Войти заново (2FA)»: перелогин за владельца не делаем — он жжёт
    слот устройства и требует 2FA.

    Солёмка генерится один раз и пишется штатным конфиг-райтером; в ответ и в
    логи не попадает (печатается только сам отпечаток — он не секрет).
    """
    apple_id = str(_cfg.get("wrapper-apple-id") or "").strip()
    if not apple_id:
        raise HTTPException(400, imsg("w.fingerprint_no_account",
                                      "Apple ID слота 0 не задан — назначать отпечаток не для кого."))
    salt = str(_cfg.get("apple-device-salt") or "")
    if not salt:
        import secrets as _sec
        salt = _sec.token_hex(16)
        _cfg["apple-device-salt"] = salt
        if not _save_config:
            raise HTTPException(500, imsg("err.cfg_save_unavailable",
                                          "сохранение конфига недоступно"))
        try:
            _save_config(_cfg)
        except Exception as e:                              # noqa: BLE001
            raise HTTPException(500, imsg("err.cfg_save_failed",
                                          "не сохранил конфиг: {e}", e=str(e)))
    # Локаль берём по фактической витрине аккаунта (не по ссылке). Синхронно,
    # без сети-бросания: при отсутствии сессии вернёт '' — тогда конфиг-витрина.
    cc = ""
    try:
        cc = (await asyncio.to_thread(_router.local_wrapper_storefront, _cfg)) or ""
    except Exception:                                       # noqa: BLE001
        cc = ""
    cc = cc or str(_cfg.get("storefront") or "")
    from ripster import wrapper_device_info as _di
    fp = _di.owner_reroll(apple_id, salt, cc)
    return {"ok": True, "msg_key": "w.fingerprint_set", "params": {"fp": fp},
            "msg": f"Отпечаток назначен: {fp}. Нажми «Войти заново (2FA)», "
                   f"чтобы он применился.",
            "device_info": fp}


@router.get("/api/wrapper/session-status")
async def wrapper_session_status():
    return {
        "has_session": _amd._has_saved_session(),
        "running":     await _amd.check_wrapper_running(),
        "mode":        _amd._wrapper_mode(),
    }


@router.post("/api/wrapper/stop")
async def wrapper_stop():
    return await _amd.stop_wrapper()


@router.post("/api/wrapper/pull")
async def wrapper_pull():
    asyncio.create_task(_amd.pull_wrapper_image())
    return {"ok": True, "msg": "Pulling/building image — watch the banner"}


@router.post("/api/wrapper/build")
async def wrapper_build():
    asyncio.create_task(_amd.build_wrapper_image())
    return {"ok": True, "msg": "Building local image — watch the banner"}


@router.post("/api/wrapper/2fa")
async def wrapper_2fa(body: dict):
    code = (body.get("code") or "").strip()
    if not code:
        return {"ok": False, "msg_key": "setup.no_2fa_code", "params": {},
                "msg": "Нет кода"}
    # Deliver to the interactive login process's STDIN (primary) + files (fallback).
    fed = await _amd.submit_2fa(code)
    return {"ok": True, "fed_stdin": fed}


# ── Multi-account Apple wrapper pool ────────────────────────────────────────
# Each account gets its OWN wrapper container + its OWN fresh device identity
# (ripster/wrapper_pool.py) — one account cannot sustain 2+ concurrent
# sessions, and reusing another slot's device identity collides the same way
# (found 2026-07-22, project_service_gating_2026-07-22 memory). Slot 0 is
# always the primary wrapper-apple-id/wrapper-password account (the existing
# single-wrapper Settings UI); slots 1+ come from here.

@router.get("/api/wrapper/accounts")
async def wrapper_accounts_list():
    from ripster import wrapper_pool as _pool
    accounts = _pool._configured_accounts(_cfg)
    pool = _pool.get_pool(_cfg)
    status_by_slot = {s["slot"]: s for s in pool.status()} if pool else {}
    # Slot 0 (the primary wrapper) runs independently of "pool mode" — it's
    # the same always-on amd-wrapper the single-account UI already manages,
    # so its real status is available even with < 2 accounts configured
    # (when the pool object itself doesn't exist yet).
    if 0 not in status_by_slot:
        status_by_slot[0] = {"running": await _amd.check_wrapper_running(), "busy": False}
    # priority/enabled — для перетаскивания в настройках: без них фронт не знает
    # текущий порядок, и строка после сброса отскакивала бы на старое место.
    # Хранятся там же, где их пишет /prefs: у слота 0 — wrapper-primary-*,
    # у остальных — в записи wrapper-accounts.
    extras = list(_cfg.get("wrapper-accounts") or [])
    def _pref(i: int, key: str, default):
        if i == 0:
            v = _cfg.get(f"wrapper-primary-{key}")
        else:
            e = extras[i - 1] if i - 1 < len(extras) and isinstance(extras[i - 1], dict) else {}
            v = e.get(key)
        return default if v is None else v
    # Состояние по учётке, а не по контейнеру (см. credential_health.
    # apple_account_states): до 24.09.2026 список показывал шесть одинаковых
    # строк, хотя проверялись три поднятых контейнера, и мёртвая учётка
    # выглядела живого хуже — её вообще не было видно. Здесь их честно четыре:
    # живая / не проверена / N из 5 неудач / удалена.
    try:
        from ripster import credential_health as _ch
        states = {s["slot"]: s for s in _ch.apple_account_states(_cfg)}
    except Exception:                                     # noqa: BLE001
        states = {}
    # Снятые автоматикой учётки: из списка их вычеркнул реестр (`strip_from_config`
    # на загрузке), и молчаливое исчезновение строки владелец читает как «я её
    # не заводил». Отдаём хвост, причину и дату — их и показывает панель.
    retired_rows: list[dict] = []
    try:
        from ripster import retired_credentials as _retired
        retired_rows = [{"tail": r.get("tail", ""), "reason": r.get("reason", ""),
                         "at": r.get("at", "")}
                        for r in _retired.listing() if r.get("kind") == "apple_account"]
    except Exception:                                     # noqa: BLE001
        pass
    return {
        "pool_enabled": _pool.pool_enabled(_cfg),
        "retired": retired_rows,
        "accounts": [
            {"slot": i, "label": _pool.display_label(a), "primary": i == 0,
             "priority": _pref(i, "priority", i),
             "enabled": bool(_pref(i, "enabled", True)),
             # kind/country — чтобы настройки могли ЧЕСТНО сказать, что
             # media-user-token-запись враппер не поднимает. Сам токен наружу не
             # уходит никогда: ни в ответе, ни в журнал.
             "kind": a.get("kind") or "login",
             "country": a.get("country") or "",
             "has_token": bool(a.get("token")),
             **(states.get(i) or {}),
             **status_by_slot.get(i, {"running": False, "busy": False})}
            for i, a in enumerate(accounts)
        ],
    }


@router.post("/api/wrapper/accounts/order")
async def wrapper_accounts_order(body: dict):
    """Переставить Apple-аккаунты: тело {"order": [2, 0, 1]} — новые позиции
    по СТАРЫМ номерам слотов. Первый в списке становится основным.

    Зачем отдельная ручка, а не правка конфига руками: основной аккаунт живёт в
    `wrapper-apple-id`/`wrapper-password`, а остальные — в списке
    `wrapper-accounts`. Перестановка обязана переписать И то, и другое
    согласованно, иначе аккаунт задвоится или пропадёт.

    Безопасность: каталоги device-identity с 09.08.2026 именуются по аккаунту,
    а не по номеру слота, поэтому перестановка НЕ приводит к тому, что два
    аккаунта делят одну identity (это давало device-limit). Контейнеры при этом
    надо перезапустить — сделает следующий запуск пула, повторный логин
    неизбежен.
    """
    from ripster import wrapper_pool as _pool
    accounts = _pool._configured_accounts(_cfg)
    order = body.get("order") or []
    if sorted(order) != list(range(len(accounts))):
        raise HTTPException(400, imsg(
            "err.order_not_permutation",
            f"order должен быть перестановкой 0..{len(accounts)-1}, получено {order}",
            n=len(accounts) - 1, order=order))
    new = [accounts[i] for i in order]
    head, tail = new[0], new[1:]
    _cfg["wrapper-apple-id"]  = head["id"]
    _cfg["wrapper-password"]  = head["password"]
    _cfg["wrapper-accounts"]  = [{"id": a["id"], "password": a["password"],
                                  "label": a.get("label") or a["id"]} for a in tail]
    # Именно _save_config из контекста, а не config_service.save_config: у
    # последнего сигнатура (cfg, config_file, tokens_dir), и вызов с одним
    # аргументом упал бы в рантайме — при синтаксической корректности файла.
    if not _save_config:
        raise HTTPException(500, imsg("err.cfg_save_unavailable",
                                      "сохранение конфига недоступно"))
    try:
        _save_config(_cfg)
    except Exception as e:
        raise HTTPException(500, imsg("err.cfg_save_failed",
                                      "не сохранил конфиг: {e}", e=str(e)))
    return {"ok": True,
            "primary": _pool.display_label(head),
            "order": [_pool.display_label(a) for a in new],
            "note": "контейнеры перезапустятся при следующем запуске пула — "
                    "каждый аккаунт останется на своей identity"}


@router.post("/api/wrapper/accounts/prefs")
async def wrapper_accounts_prefs(body: dict):
    """Приоритет и включение Apple-слотов.

    Тело: {"slots": [{"slot": 0, "priority": 2, "enabled": true}, …]}.
    Оба поля необязательны; переданное — записывается, остальное не трогается.

    Почему это ОТДЕЛЬНАЯ ручка, а не `/order`. `/order` физически переставляет
    записи, и для Apple это допустимо лишь потому, что каталоги device-identity
    именуются по аккаунту. Но перестановка меняет НОМЕР СЛОТА, то есть
    контейнер, а значит требует перелогина — а каждый перелогин жжёт слот
    устройства у Apple (скилл ripster-apple-wrapper). Приоритет ничего не
    переставляет: записи и контейнеры остаются на местах, меняется только
    очередь опроса. Это разные операции с разной ценой, и путать их нельзя.

    Приоритет действует ВНУТРИ витрины, а не поверх неё: страна решает, есть ли
    релиз вообще (`apple_accounts.pick_slot_for`).
    """
    slots = body.get("slots")
    if not isinstance(slots, list) or not slots:
        raise HTTPException(400, imsg("err.slots_required",
                                      "нужен непустой список slots"))
    from ripster import wrapper_pool as _pool
    n = len(_pool._configured_accounts(_cfg))
    extras = list(_cfg.get("wrapper-accounts") or [])
    changed = 0
    for item in slots:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("slot"))
        except (TypeError, ValueError):
            continue
        if not (0 <= idx < n):
            raise HTTPException(400, imsg("err.slot_range",
                                          "слот {i} вне диапазона 0..{max}",
                                          i=idx, max=n - 1))
        has_p, has_e = "priority" in item, "enabled" in item
        if not (has_p or has_e):
            continue
        if idx == 0:
            if has_p and _cfg.get("wrapper-primary-priority") != item["priority"]:
                _cfg["wrapper-primary-priority"] = item["priority"]; changed += 1
            if has_e and _cfg.get("wrapper-primary-enabled") != bool(item["enabled"]):
                _cfg["wrapper-primary-enabled"] = bool(item["enabled"]); changed += 1
        else:
            e = extras[idx - 1]
            if not isinstance(e, dict):
                continue
            if has_p and e.get("priority") != item["priority"]:
                e["priority"] = item["priority"]; changed += 1
            if has_e and e.get("enabled") != bool(item["enabled"]):
                e["enabled"] = bool(item["enabled"]); changed += 1
    _cfg["wrapper-accounts"] = extras
    if not _save_config:
        raise HTTPException(500, imsg("err.cfg_save_unavailable",
                                      "сохранение конфига недоступно"))
    try:
        _save_config(_cfg)
    except Exception as e:
        raise HTTPException(500, imsg("err.cfg_save_failed",
                                      "не сохранил конфиг: {e}", e=str(e)))
    # Число, а не «готово»: массовое действие без счётчика неотличимо от
    # действия вхолостую (урок вишлиста, 22.08.2026).
    return {"ok": True, "changed": changed, "slots": n}


# Вердикт пробы → i18n-ключ по тому же контракту, что WS-логи (`msg_key` +
# `params`): клиент разворачивает ключ через ti(), русский `msg` остаётся
# fallback для бота, healthcheck и языков без перевода. Ключи «why» отличаются
# от заголовочных acc.token_rejected/acc.token_bad_request именно деталями:
# заголовок отвечает «что», подписью уходит «почему и что делать».
_PROBE_MSG_KEYS = {
    "token_rejected": "acc.token_rejected_why",
    "bad_request":    "acc.token_bad_request_why",
    "empty":          "acc.token_empty",
    "malformed":      "acc.token_malformed",
}


async def _wrapper_account_add_token(token: str, country: str, label: str) -> dict:
    """Запись аккаунта по media-user-token: сначала спросить Apple, потом писать.

    Почему проверка обязательна: токен, который Apple не принимает, в списке
    учёток выглядит как живая учётка, а вести себя будет как отказ на каждой
    задаче. Дешевле один запрос здесь.

    Ответ никогда не содержит токен — ни целиком, ни кусочками.
    """
    from ripster import apple_cookies

    probe = await asyncio.to_thread(apple_cookies.probe_media_user_token, token)
    state = probe.get("state") or "unknown"
    if state != "ok":
        # Каждое состояние называется отдельно, потому что советы у них
        # взаимоисключающие: при 403 «вставь свежий токен», при 401 «токен мог
        # быть цел, сломан запрос».
        return {"ok": False, "state": state,
                "msg": probe.get("reason") or "токен не проверен",
                "msg_key": _PROBE_MSG_KEYS.get(state, "acc.token_unverified"),
                "params": {}}

    cc = (probe.get("storefront") or country or "").lower()
    existing = list(_cfg.get("wrapper-accounts") or [])
    if any(str(a.get("token") or "") == token for a in existing if isinstance(a, dict)):
        return {"ok": False, "state": "duplicate",
                "msg": "Такой токен уже добавлен",
                "msg_key": "acc.token_duplicate", "params": {}}
    from ripster.wrapper_pool import _looks_like_media_user_token, display_label as _disp
    # Метку, совпадающую с токеном, не пишем НИКОГДА: ровно так 22.09 в конфиге
    # оказался 246-символьный blob, который потом уезжал в HTTP-ответ настроек.
    if not label or _looks_like_media_user_token(label):
        label = f"token · {cc}" if cc else "token"
    entry = {"token": token, "country": cc, "label": label}
    existing.append(entry)
    _cfg["wrapper-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "started": False, "state": "ok", "country": cc,
            "label": _disp({**entry, "kind": "token"}),
            "msg_key": "acc.token_saved_wrapper_note", "params": {},
            "msg": ("Аккаунт по токену сохранён. Враппер под него НЕ поднимается: "
                    "media-user-token даёт каталог, тексты и AAC, но не ALAC/Atmos — "
                    "для них нужен аккаунт с логином.")}


@router.post("/api/wrapper/accounts/add")
async def wrapper_accounts_add(body: dict):
    """Add an additional Apple account to the pool and start its wrapper.
    Does NOT touch the primary wrapper-apple-id/wrapper-password (slot 0).

    Два входа: логин+пароль (годится врапперу — ALAC/Atmos) и media-user-token
    (каталог, тексты, AAC-путь; расшифровать им нечем). Токен проверяется СРАЗУ
    и честно: 403 — Apple отвергает сам токен, 401 — сломан наш запрос.
    """
    apple_id = (body.get("id") or "").strip()
    password = (body.get("password") or "").strip()
    token    = (body.get("token") or "").strip()
    country  = str(body.get("country") or "").strip().lower()[:2]
    label    = (body.get("label") or "").strip()

    if token:
        return await _wrapper_account_add_token(token, country, label)

    if not apple_id or not password:
        return {"ok": False, "msg": "Нужны id и password",
                "msg_key": "acc.need_id_password", "params": {}}
    # Токен, вставленный в поле «Apple ID», — не абстракция: до появления
    # отдельного поля владелец записывал его именно так, и пул скармливал его
    # врапперу как логин, сжигая слот устройства.
    from ripster.wrapper_pool import _looks_like_media_user_token
    if _looks_like_media_user_token(apple_id):
        return {"ok": False, "msg_key": "acc.token_in_id_field", "params": {},
                "msg": "Это похоже на media-user-token, а не на Apple ID — "
                       "вставьте его в поле «токен»"}

    existing = list(_cfg.get("wrapper-accounts") or [])
    # меткой может приехать и токен (форма раньше принимала его в любое поле)
    if not label or _looks_like_media_user_token(label):
        label = apple_id
    if any(a.get("id") == apple_id for a in existing):
        return {"ok": False, "msg": "Этот аккаунт уже добавлен",
                "msg_key": "acc.account_duplicate", "params": {}}
    existing.append({"id": apple_id, "password": password, "label": label})
    _cfg["wrapper-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}

    from ripster import wrapper_pool as _pool
    if not _pool.pool_enabled(_cfg):
        return {"ok": True, "started": False,
                "msg": "Аккаунт сохранён. Включи apple-pool, чтобы поднять враппер под него.",
                "msg_key": "acc.saved_pool_off", "params": {}}

    def _do():
        try:
            p = _pool.get_pool(_cfg)
            slot = len(_pool._configured_accounts(_cfg)) - 1
            p.ensure(slot + 1)
        except Exception as e:
            print(f"[wrapper-pool] failed to start slot for new account: {e}", flush=True)
    asyncio.create_task(asyncio.to_thread(_do))
    return {"ok": True, "msg": "Аккаунт добавлен, запускаю враппер…",
            "msg_key": "acc.wrapper_starting", "params": {}, "started": True}


@router.post("/api/wrapper/accounts/{slot}/remove")
async def wrapper_accounts_remove(slot: int):
    """Remove an additional account (slot >= 1 only — slot 0 is the primary
    account, managed via the regular wrapper-apple-id/wrapper-password UI)."""
    if slot < 1:
        return {"ok": False, "msg": "Слот 0 — основной аккаунт, убирается через обычные настройки Apple",
                "msg_key": "acc.slot0_apple", "params": {}}
    existing = list(_cfg.get("wrapper-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такого аккаунта",
                "msg_key": "acc.no_account", "params": {}}
    removed = existing.pop(idx)
    _cfg["wrapper-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}

    def _stop():
        try:
            from ripster.wrapper_pool import _client, NAME_PREFIX
            c = _client()
            c.containers.get(f"{NAME_PREFIX}{slot}").remove(force=True)
        except Exception:
            pass
        # Порт освобождён — значит и мемо страны, и карта аккаунт↔слот больше
        # не должны говорить, что здесь живая сессия: иначе `all_slots()`
        # вернёт этот слот в перебор с чужой витриной.
        try:
            from ripster import apple_accounts as _aa
            _aa.release_container(f"{NAME_PREFIX}{slot}")
        except Exception:
            pass
    await asyncio.to_thread(_stop)
    # Метка наружу — только masked (см. wrapper_pool.display_label): у token-
    # записей поле `label` в конфиге и есть сам media-user-token.
    from ripster.wrapper_pool import display_label as _disp
    shown = _disp({"label": removed.get("label") or "",
                   "token": removed.get("token") or "",
                   "id": removed.get("id") or "",
                   "country": removed.get("country") or "",
                   "kind": "token" if (removed.get("token")
                                        or removed.get("kind") == "token") else "login"})
    return {"ok": True, "msg": f"Аккаунт {shown} убран",
            "msg_key": "acc.account_removed", "params": {"label": shown}}


# ── Deezer multi-account pool (load-balanced, no Docker) ───────────────────────
#   GET  /api/deezer/accounts        — list ARL accounts in the pool
#   POST /api/deezer/accounts/add    — add an ARL account
#   POST /api/deezer/accounts/{slot}/remove — remove an added account (not slot 0)

@router.get("/api/deezer/accounts")
async def deezer_accounts_list(probe: int = 0):
    """Учётки Deezer. С ?probe=1 — дополнительно спрашивает КАЖДЫЙ ARL о его
    стране, тарифе и сроке.

    Почему опцией, а не всегда: проба — это сетевой запрос на учётку, а список
    открывают часто. Без пробы отдаём то же, что и раньше, мгновенно.

    Зачем вообще: до 09.08.2026 страна была известна только у ОСНОВНОЙ учётки —
    пул хранил ARL, но ничего о его владельце. Для Apple такое незнание стоило
    целой ночи разбирательств (задача #17), поэтому закрываем ту же дыру здесь,
    не дожидаясь повторения.
    """
    from ripster import deezer_pool as _dzp
    base = _dzp.live_status(_cfg)
    if not probe:
        return base
    try:
        from ripster import deezer_accounts as _dza
        return {**(base if isinstance(base, dict) else {"pool": base}),
                "probe": await _dza.survey(_cfg)}
    except Exception as e:
        return {**(base if isinstance(base, dict) else {"pool": base}),
                "probe_error": f"{type(e).__name__}: {e}"}


def _readmit(kind: str, secret: str) -> None:
    """Владелец осознанно добавляет учётку — это сильнее реестра снятых.

    Без этого ТА ЖЕ строка, однажды снятая (автоматикой или кнопкой «удалить»),
    после продления подписки добавлялась «успешно» и молча вычищалась первым же
    сохранением (`retired_credentials.strip_from_config`). `unretire` для этого
    и был написан, но ни одна ручка добавления его не звала (28.09.2026).
    """
    try:
        from ripster import retired_credentials as _r
        if _r.unretire(kind, secret):
            print(f"[accounts] {kind} …{(secret or '')[-6:]} возвращена владельцем "
                  f"из реестра снятых", flush=True)
    except Exception:  # noqa: BLE001
        pass


async def _deezer_add_one(body: dict):
    """Add an additional Deezer ARL to the pool. Does NOT touch the primary
    deezer-arl (slot 0) — takes effect on the NEXT queued Deezer download that
    goes through the pool dispatch (ripster/runner.py), no restart needed."""
    arl   = (body.get("arl") or "").strip()
    label = (body.get("label") or "").strip() or "account"
    if not arl:
        return {"ok": False, "msg": "Нужен ARL",
                "msg_key": "acc.need_arl", "params": {}}

    existing = list(_cfg.get("deezer-accounts") or [])
    if any(a.get("arl") == arl for a in existing):
        return {"ok": False, "msg": "Этот ARL уже добавлен",
                "msg_key": "acc.arl_duplicate", "params": {}}
    _readmit("deezer_arl", arl)
    existing.append({"arl": arl, "label": label})
    _cfg["deezer-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "msg": f"ARL добавлен как «{label}»",
            "msg_key": "acc.arl_added", "params": {"label": label}}


def _remove_via_actions(service: str, pool_key: str, idx: int) -> dict | None:
    """Удаление учётки из пула настроек ПК — той же серверной логикой, что у
    панели бота (`ripster/account_actions.py`): по отпечатку секрета, через
    реестр снятых (удалённое не воскресает из tokens/ и копий), с сохранением
    конфига и с записью в журнал удалённых (`backups/removed_accounts.json`,
    30 дней на возврат). Раньше ПК вынимал запись по номеру и в реестр не
    писал. None — удалено; dict — ответ для экрана (ошибка либо честное
    предупреждение: каталоги соседних слотов не сдвинулись)."""
    from ripster import account_actions as _aa
    existing = list(_cfg.get(pool_key) or [])
    entry = existing[idx] if 0 <= idx < len(existing) else None
    sec = _aa.entry_secret(service, entry) if isinstance(entry, dict) else ""

    def _save(c):
        if _save_config:
            _save_config(c)
    try:
        if sec:
            r = _aa.remove(service, _aa.account_key(sec), _cfg, _save)
            # Ключевое слово «warnings»: удаление удалось, но каталоги
            # соседних слотов не сдвинулись (заняты загрузкой). Спрятать это за
            # обычным «убрано» — значит соврать про привязку сессий.
            return None if (r.get("ok") and not r.get("warnings")) else r
        # Пустая заготовка слота без секрета: удалять из реестра нечего.
        existing.pop(idx)
        _cfg[pool_key] = existing
        _save(_cfg)
        return None
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}


@router.post("/api/deezer/accounts/{slot}/remove")
async def deezer_accounts_remove(slot: int):
    """Remove an additional account (slot >= 1 only — slot 0 is the primary
    ARL, managed via the regular deezer-arl field in Settings → Deezer)."""
    if slot < 1:
        return {"ok": False, "msg": "Слот 0 — основной ARL, убирается через обычные настройки Deezer",
                "msg_key": "acc.slot0_deezer", "params": {}}
    existing = list(_cfg.get("deezer-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такого аккаунта",
                "msg_key": "acc.no_account", "params": {}}
    removed = existing[idx] if isinstance(existing[idx], dict) else {}
    err = _remove_via_actions("deezer", "deezer-accounts", idx)
    if err:
        return err
    return {"ok": True, "msg": f"Аккаунт {removed.get('label', '')} убран",
            "msg_key": "acc.account_removed", "params": {"label": removed.get('label', '')}}


# ── Spotify multi-account pool (librespot corridors + browser OAuth per slot) ──
#   GET  /api/spotify/accounts             — список слотов (без секретов)
#   POST /api/spotify/accounts/add         — забронировать следующий слот
#   POST /api/spotify/accounts/{slot}/remove — убрать доп. учётку (не слот 0)
#
#   Вход в забронированный слот — тот же /api/spotify/auth/start, но с
#   {"slot": i}; он пишет blob в коридор i, а основной (слот 0) не трогает.

def _spotify_owner_ok(request: Request) -> bool:
    """Только владелец, по куке сессии. Тот же закон, что у
    routes/spotify.py::_owner_request: годная кука — владелец; пароль не задан и
    туннеля нет — локальный владелец; голого loopback недостаточно — туннель
    приходит как 127.0.0.1 и не является доказательством."""
    try:
        from ripster import auth as _auth
        if _auth.verify_session_cookie(request.cookies.get("ripster-session", "")):
            return True
        if _auth.is_enabled():
            return False
    except Exception:                                    # noqa: BLE001
        return False
    return not bool(_cfg.get("remote-enabled", False))


def _require_spotify_owner(request: Request) -> None:
    if not _spotify_owner_ok(request):
        raise HTTPException(401, imsg("err.owner_required", "Нужен вход владельца"))


@router.get("/api/spotify/accounts")
async def spotify_accounts_list(request: Request):
    """Слоты Spotify: метка, есть ли blob, логин/страна (если известны),
    здоровье из кэша. Секретов (сам blob) не отдаём."""
    _require_spotify_owner(request)
    from ripster import spotify_pool as _sp
    out = []
    primary_label = _cfg.get("spotify-account-label") or "primary"
    if _sp.live_blob().exists():
        out.append({
            "slot": 0, "label": primary_label, "primary": True, "has_blob": True,
            "login": _sp.read_login(_sp.live_blob()), "country": "",
            "enabled": True,
            "health": _sp.health_rank(_cfg.get("spotify-account-label") or primary_label),
        })
    accounts = _cfg.get("spotify-accounts") or []
    for k, a in enumerate(accounts):
        slot = k + 1
        blob = _sp.corridor_blob(slot)
        has_blob = blob.exists()
        login = (a.get("login") or "").strip() or (_sp.read_login(blob) if has_blob else "")
        out.append({
            "slot": slot, "label": a.get("label") or f"account{slot}", "primary": False,
            "has_blob": has_blob, "login": login, "country": a.get("country") or "",
            "enabled": a.get("enabled", True),
            "health": _sp.health_rank(login or a.get("label") or ""),
        })
    return {"accounts": out}


@router.post("/api/spotify/accounts/add")
async def spotify_accounts_add(request: Request, body: dict = None):
    """Забронировать следующий слот: создать коридор и дописать запись в
    ``spotify-accounts`` через штатный config-сервис (не прямой записью yaml).
    Сам вход — за /api/spotify/auth/start {"slot": <вернувшийся слот>}."""
    _require_spotify_owner(request)
    from ripster import spotify_pool as _sp
    body = body or {}
    label = (body.get("label") or "").strip() or "account"
    existing = list(_cfg.get("spotify-accounts") or [])
    slot = len(existing) + 1                       # слот 0 — основной, доп. с 1
    try:
        _sp.ensure_corridor(slot)
    except Exception as e:                         # noqa: BLE001
        return {"ok": False, "msg": f"Не удалось создать коридор: {e}",
                "msg_key": "acc.corridor_failed", "params": {"e": str(e)}}
    existing.append({"label": label, "enabled": True, "priority": None})
    _cfg["spotify-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:                     # noqa: BLE001
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "slot": slot, "label": label,
            "msg_key": "acc.slot_booked", "params": {"slot": slot},
            "msg": f"Слот {slot} забронирован — войди в Spotify для этой учётки"}


@router.post("/api/spotify/accounts/{slot}/remove")
async def spotify_accounts_remove(request: Request, slot: int):
    """Убрать доп. учётку: удалить запись и коридор. Слот 0 (основной вход
    владельца) убирается через обычный «Выйти» в настройках Spotify, не здесь."""
    _require_spotify_owner(request)
    from ripster import spotify_pool as _sp
    if slot < 1:
        raise HTTPException(400, imsg(
            "err.sp_slot0_primary",
            "Слот 0 — основной аккаунт, убирается через обычные настройки Spotify"))
    existing = list(_cfg.get("spotify-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такого аккаунта",
                "msg_key": "acc.no_account", "params": {}}
    removed = existing.pop(idx)
    _cfg["spotify-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:                     # noqa: BLE001
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    try:                                           # коридор учётки — на диск не смотрим, жалеем место
        import shutil
        shutil.rmtree(_sp.corridor_dir(slot), ignore_errors=True)
    except Exception:                              # noqa: BLE001
        pass
    return {"ok": True, "msg": f"Аккаунт {removed.get('label', '')} убран",
            "msg_key": "acc.account_removed", "params": {"label": removed.get('label', '')}}


# ── Tidal multi-account pool ───────────────────────────────────────────────────
#   GET  /api/tidal/accounts         — список учёток Tidal в пуле (основной + доп.),
#                                      страна/тариф/«жива» — из той же пробы, по
#                                      которой ростер расставляет порядок
#   POST /api/tidal/accounts/add     — добавить учётку по refresh-токену
#   POST /api/tidal/accounts/{slot}/remove   — убрать доп. учётку (не слот 0)
#   POST /api/tidal/accounts/{slot}/primary  — сделать доп. учётку основной
#   Общая запись пула — `tidal_pool_append`, ею же пользуется device-flow
#   (`/api/tidal/auth/poll` с `target: "pool"`).

@router.get("/api/tidal/accounts")
async def tidal_accounts_list(probe: int = 0):
    """Учётки Tidal: основной (`tidal-refresh`) + пул (`tidal-accounts`).

    Без `probe` список строится БЫСТРО: из конфига плюс последнее измерение из
    кэша `tidal_accounts` (та же проба, по которой ростер расставляет слоты —
    `tidal_pool.health_rank` читает её же). Поэтому страна/подписка/«жива» в
    панели и в порядке пула не могут разойтись: враньё о том, какая учётка
    lossless-ная, и стоило владельцу нескольких вечеров.

    С ?probe=1 — каждая учётка спрашивается заново (страна/тариф/срок/lossless).
    """
    from ripster import tidal_accounts as _ta
    from ripster import tidal_pool as _tp
    accts = _tp.configured_accounts(_cfg)
    out = {"pool": [{"slot": i,
                     "label": a.get("label") or ("основной" if i == 0 else f"слот {i}"),
                     # Название слота едет КЛЮЧОМ: бот и CLI читают русский выше,
                     # а интерфейс обязан показать перевод — иначе в английском UI
                     # стояло «слот 1» дословно. Свою метку не переводим.
                     **({} if a.get("label") else
                        ({"label_key": "acc.primary"} if i == 0
                         else {"label_key": "acc.slot", "label_args": {"n": i}})),
                     "country": (a.get("tidal-country") or a.get("country") or "").upper(),
                     "primary": i == 0,
                     # Для перетаскивания порядка и выключателя: без них панель
                     # не знала текущего порядка, и Tidal оставался без drag.
                     "enabled": a.get("enabled", True),
                     "priority": a.get("priority", i)}
                    for i, a in enumerate(accts)]}
    # Кэш измерений: `alive: None` — «сеть не ответила», отсутствующий ключ —
    # «не спрашивали». Разводить их обязаны: неспрошенную учётку показываем
    # серой, а не мёртвой.
    for row, a in zip(out["pool"], accts):
        info = _ta.known(_ta.account_secret(a)) or {}
        if info:
            row["measured"] = True
            for k in ("alive", "plan", "quality", "lossless", "valid_until"):
                if k in info:
                    row[k] = info[k]
            row["country"] = row["country"] or (info.get("country") or "").upper()
            if info.get("reason"):
                row["reason"] = info["reason"]
    if not probe:
        return out
    try:
        probed = []
        for i, a in enumerate(accts):
            info = await _ta.account_info(a, fresh=True)
            probed.append({"slot": i, "alive": info.get("alive"),
                           "country": info.get("country", ""), "plan": info.get("plan", ""),
                           "quality": info.get("quality", ""), "lossless": info.get("lossless"),
                           "valid_until": info.get("valid_until", "")})
        out["probe"] = probed
    except Exception as e:  # noqa: BLE001
        out["probe_error"] = f"{type(e).__name__}: {e}"
    return out


def _tidal_token_uid(refresh: str) -> str:
    """user_id ПРЯМО из refresh-JWT Tidal (claim `uid`) — надёжный идентификатор
    учётки без сети. Сетевая проверка (`_tidal_check_refresh`) порой возвращает
    чужой или пустой uid, и дедуп пула отвергал ЗАВЕДОМО НОВЫЙ токен как «уже
    добавлен» (15.10.2026, владелец: отпугивание новых токенов). Токен сам знает,
    чей он: claim `uid` в payload-части JWT."""
    try:
        import base64 as _b64
        import json as _json
        payload = (refresh or "").split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return str((_json.loads(_b64.urlsafe_b64decode(payload)) or {}).get("uid") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def tidal_pool_append(refresh: str = "", country: str = "", label: str = "",
                      user_id: "int | str" = "") -> dict:
    """Записать учётку Tidal в пул `tidal-accounts` и сохранить конфиг.

    ЕДИНЫЙ путь добавления для обоих входов: вклейки refresh-токена
    (`/api/tidal/accounts/add`) и device-flow (`/api/tidal/auth/poll` с
    `target: "pool"`). Правила дедупа разъедутся в двух копиях — и пул начнёт
    плодить дубли той же учётки, а это ровно то, за что автопромоут потом
    перетасовывает слоты впустую.
    """
    refresh = (refresh or "").strip()
    country = (country or "").strip().upper()
    label   = (label or "").strip()
    uid     = str(user_id or "").strip()
    if not refresh:
        return {"ok": False, "msg": "Нужен refresh-токен Tidal (eyJ…)",
                "msg_key": "err.tidal_pool_no_token"}
    existing = [a for a in (_cfg.get("tidal-accounts") or []) if isinstance(a, dict)]
    primary_refresh = (_cfg.get("tidal-refresh") or "").strip()
    primary_uid     = str(_cfg.get("tidal-user-id") or "").strip()
    # Личность учётки берём из САМОГО токена (claim `uid` в JWT), а не из
    # переданного user_id: тот приходит из сетевой проверки, которая могла
    # вернуть чужой/пустой uid и отвергнуть НОВЫЙ токен как дубль (15.10.2026).
    # Так же декодируем уже записанные (их refresh), чтобы сверка шла по одному
    # надёжному ключу с обеих сторон. Второй ключ дедупа — точное совпадение
    # refresh (ловит повторную вклейку того же токена).
    cand_uid = _tidal_token_uid(refresh) or uid

    def _entry_uid(a: dict) -> str:
        r = (a.get("refresh") or a.get("tidal-refresh") or "").strip()
        return _tidal_token_uid(r) or str(a.get("user_id") or "").strip()

    primary_tok_uid = _tidal_token_uid(primary_refresh) or primary_uid
    if (refresh == primary_refresh
            or any((a.get("refresh") or a.get("tidal-refresh") or "").strip() == refresh
                   for a in existing)
            or (cand_uid and cand_uid == primary_tok_uid)
            or any(cand_uid and _entry_uid(a) == cand_uid for a in existing)):
        return {"ok": False,
                "msg": "Эта учётка уже добавлена. Если входите по ссылке: браузер уже вошёл в Tidal "
                       "под ней — откройте ссылку в приватном окне (или выйдите из Tidal) и войдите "
                       "под другой учёткой.",
                "msg_key": "err.tidal_pool_duplicate"}
    if not label:
        # Страна в метке — не украшение: пять безымянных «account» с телефона не
        # различить, а порядок пула решают именно страны (NZ-учётка даёт релизы
        # на сутки раньше).
        n = len(existing) + 1
        label = f"Tidal {country} #{n}" if country else f"Tidal #{n}"
    _readmit("tidal_account", refresh)
    entry: dict = {"label": label, "refresh": refresh}
    if country:
        entry["country"] = country
    if cand_uid:                       # надёжный uid из токена — для будущего дедупа и панели
        entry["user_id"] = cand_uid
    existing.append(entry)
    _cfg["tidal-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:  # noqa: BLE001
            _cfg["tidal-accounts"] = [a for a in existing if a is not entry]
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    # Слот = позиция в `configured_accounts`: 0 — основной, пул начинается с 1.
    return {"ok": True, "msg": f"Учётка добавлена как «{label}»",
            "msg_key": "acc.pool_added", "params": {"label": label},
            "label": label, "slot": len(existing), "country": country, "user_id": uid}


async def _tidal_check_refresh(refresh: str) -> dict:
    """Проверить вклеенный refresh-токен Tidal ДО записи в пул.

    {'state': 'ok'|'invalid'|'unknown', 'user_id', 'country'}. «invalid» — только на
    явный ответ Tidal `invalid_grant` (токен просрочен/неверный): любой другой сбой
    (сеть, другой код, нет TV client_id) — «unknown», и токен принимается как раньше,
    чтобы наша проверка не отвергла живую учётку. При «ok» получаем user_id и страну —
    тогда дедуп по user_id ловит и ту же учётку под другим токеном (30.09: вклейка
    испорченного токена молча попадала в пул и отсеивалась сторожем через часы)."""
    try:
        import httpx as _httpx
        from ripster.engines.tidal import _tv_client
        from ripster.routes.core import _TIDAL_AUTH_BASE
        cid, csec = _tv_client()
        if not cid:
            return {"state": "unknown"}
        async with _httpx.AsyncClient(timeout=15) as c:
            r = await c.post(_TIDAL_AUTH_BASE + "oauth2/token",
                             data={"client_id": cid, "client_secret": csec,
                                   "refresh_token": refresh, "grant_type": "refresh_token",
                                   "scope": "r_usr w_usr"})
        if r.status_code == 200:
            u = (r.json() or {}).get("user") or {}
            return {"state": "ok", "user_id": str(u.get("userId") or ""),
                    "country": (u.get("countryCode") or "").upper()}
        try:
            err = str((r.json() or {}).get("error") or "")
        except Exception:                                           # noqa: BLE001
            err = ""
        if r.status_code == 400 and err == "invalid_grant":
            return {"state": "invalid"}
    except Exception:                                               # noqa: BLE001
        pass
    return {"state": "unknown"}


# ── Мультивставка токенов (владелец 30.09): по строке/пробелу/запятой ─────────────────
# «1. NZ 🇳🇿» над токеном — подпись страны: становится меткой учётки. Для ОДНОГО токена
# (или непонятного ввода) вызывается прежний обработчик с прежним телом — ничего не меняется.
_MULTI_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-.=+/]{8,}$")


def _parse_multi(raw) -> list:
    """[(токен, подсказка_страны)] — токены длиннее 8 знаков без пробелов; двухбуквенное слово
    ЗАГЛАВНЫМИ перед токеном («NZ») — подсказка для него; всё прочее (нумерация, эмодзи) — шум."""
    out, seen, hint = [], set(), ""
    for line in str(raw or "").splitlines():
        for piece in re.split(r"[\s,;]+", line):
            if not piece:
                continue
            if _MULTI_TOKEN_RE.match(piece):
                if piece not in seen:
                    seen.add(piece)
                    out.append((piece, hint))
                hint = ""
            elif len(piece) == 2 and piece.isalpha() and piece.isascii() and piece.isupper():
                hint = piece
    return out


async def _fan_out(body: dict, key: str, one, prefix: str) -> dict:
    toks = _parse_multi(body.get(key))
    if len(toks) <= 1:
        return await one(body)                          # прежнее поведение дословно
    results, ok_n = [], 0
    for t, hint in toks[:20]:
        r = await one({**body, key: t, "label": f"{prefix} {hint}" if hint else ""})
        ok_n += 1 if r.get("ok") else 0
        results.append({"tail": t[-6:], "ok": bool(r.get("ok")), "label": (r.get("params") or {}).get("label", ""),
                        "msg_key": r.get("msg_key") or "", "msg": r.get("msg") or ""})
    fails = "; ".join(f"…{x['tail']} — {x['msg']}" for x in results if not x["ok"])
    return {"ok": ok_n > 0, "msg": f"Добавлено {ok_n} из {len(results)}." + (f" Не добавлены: {fails}" if fails else ""),
            "msg_key": "acc.pool_added_many", "params": {"n": ok_n, "m": len(results)}, "results": results}


async def _qobuz_check_token(token: str) -> dict:
    """{'state': 'ok'|'invalid'|'unknown', 'user_id', 'country'} — токен Qobuz без user_id:
    `user/login` по токену отдаёт пользователя. Только явный 401 — «invalid»."""
    try:
        import httpx as _httpx
        from ripster.qobuz_accounts import _LOGIN, _DEFAULT_APP_ID
        app_id = str(_cfg.get("qobuz-app-id") or "").strip() or _DEFAULT_APP_ID
        async with _httpx.AsyncClient(timeout=20) as c:
            r = await c.post(_LOGIN, params={"user_auth_token": token, "app_id": app_id})
        if r.status_code == 401:
            return {"state": "invalid"}
        if r.status_code == 200:
            u = (r.json() or {}).get("user") or {}
            if u.get("id"):
                return {"state": "ok", "user_id": str(u["id"]),
                        "country": str(u.get("country_code") or "").upper()}
    except Exception:                                               # noqa: BLE001
        pass
    return {"state": "unknown"}


@router.post("/api/deezer/accounts/add")
async def deezer_accounts_add(body: dict):
    return await _fan_out(body, "arl", _deezer_add_one, "Deezer")


async def _deezer_store_arl(arl: str, label: str) -> dict:
    """Свежий ARL — в конфиг: пустой основной становится основным, занятый —
    уходит в пул. Основную НЕ перезаписываем: при мультивходе так пропадала
    бы учётка, добавленная строкой выше (та же ловушка, что у Tidal 15.10.2026)."""
    main = str(_cfg.get("deezer-arl") or "").strip()
    if not main:
        _readmit("deezer_arl", arl)
        _cfg["deezer-arl"] = arl
        _cfg["deezer-arl-label"] = label
        if _save_config:
            try:
                _save_config(_cfg)
            except Exception as e:                              # noqa: BLE001
                return {"ok": False, "msg_key": "err.cfg_save_failed",
                        "msg": f"Не сохранил конфиг: {e}"}
        return {"ok": True, "primary": True, "msg": "сохранён как основной ARL"}
    if arl == main:
        return {"ok": True, "primary": True, "msg": "этот ARL уже основной"}
    existing = list(_cfg.get("deezer-accounts") or [])
    if any(isinstance(a, dict) and a.get("arl") == arl for a in existing):
        return {"ok": True, "msg": "этот ARL уже в пуле"}
    return await _deezer_add_one({"arl": arl, "label": label})


@router.post("/api/deezer/login")
async def deezer_login_multi(body: dict):
    """Вход в Deezer по логину и паролю — по паре на строку, последовательно.

    Владелец присылает два текста: логины и пароли, строка = аккаунт. Каждый
    вход идёт СВОЕЙ сессией (куки одного аккаунта не должны достаться другому),
    полученный ARL проверяется и сохраняется: первый — в основной, остальные —
    в пул. Пароли наружу не возвращаются, в ответе только исход и метаданные.

    21.10.2026: ручка больше НЕ держит запрос открытым до конца пачки. Вход
    20 аккаунтов шёл минуты, а туннель (serveo) в это время отдаёт пустой 502 —
    владелец видел «сервер недоступен», хотя вход уже шёл. Теперь запускается
    фоновая задача, а страница опрашивает `/api/deezer/login/status/{job}`.
    """
    from ripster import deezer_login as _dz
    pairs, err = _dz.parse_pairs(body.get("logins"), body.get("passwords"))
    if err:
        return {**err, "results": []}
    _dz_jobs_gc()
    jid = uuid.uuid4().hex[:12]
    _DZ_LOGIN_JOBS[jid] = {
        "state": "running", "total": len(pairs), "done": 0, "ok_count": 0,
        "results": [], "msg": "", "msg_key": "", "params": {},
        "started_at": time.time(), "finished_at": None,
    }
    task = asyncio.create_task(_deezer_login_job(jid, pairs))
    # Ссылку на задачу держим в самой записи: event loop хранит задачи слабо,
    # и без ссылки пачка может исчезнуть на середине (документация asyncio).
    _DZ_LOGIN_JOBS[jid]["task"] = task
    return {"ok": True, "job": jid, "state": "running",
            "total": len(pairs), "done": 0, "results": [],
            "msg_key": "acc.deezer_login_started",
            "msg": "Вход выполняется на сервере — можно закрыть страницу.",
            "params": {"n": len(pairs)}}


# Завершённые задачи входа живут час: страница забирает итог опросом, а пароли
# в задаче вообще не лежат (только маскированные логины и сообщения).
_DZ_LOGIN_JOBS: dict[str, dict] = {}
_DZ_JOB_TTL_S = 3600
_DZ_JOB_KEEP = 20


def _dz_jobs_gc() -> None:
    now = time.time()
    for jid in [j for j, v in _DZ_LOGIN_JOBS.items()
                if v.get("finished_at") and now - v["finished_at"] > _DZ_JOB_TTL_S]:
        _DZ_LOGIN_JOBS.pop(jid, None)
    done = sorted((v.get("finished_at") or 0, j)
                  for j, v in _DZ_LOGIN_JOBS.items() if v.get("finished_at"))
    for _, jid in done[:-_DZ_JOB_KEEP]:
        _DZ_LOGIN_JOBS.pop(jid, None)


def _dz_job_view(job: dict) -> dict:
    return {"ok": True, "state": job.get("state") or "running",
            "total": job.get("total") or 0, "done": job.get("done") or 0,
            "ok_count": job.get("ok_count") or 0,
            "results": list(job.get("results") or []),
            "msg": job.get("msg") or "", "msg_key": job.get("msg_key") or "",
            "params": dict(job.get("params") or {})}


@router.get("/api/deezer/login/status/{job_id}")
async def deezer_login_status(job_id: str):
    job = _DZ_LOGIN_JOBS.get(job_id)
    if not job:
        return {"ok": False, "state": "unknown", "results": [],
                "msg_key": "acc.deezer_login_lost",
                "msg": ("Задача входа не найдена — сервер перезапускался. "
                        "Аккаунты, сохранённые до перезапуска, остались в пуле; "
                        "проверь список и повтори неудачные.")}
    return _dz_job_view(job)


async def _deezer_login_job(job_id: str, pairs: list[tuple[str, str]]) -> None:
    """Фоновая пачка входов. Обновляет задачу по ходу, чтобы страница видела
    прогресс; пароли остаются только в локальных переменных и не пишутся в
    задачу."""
    from ripster import deezer_login as _dz
    job = _DZ_LOGIN_JOBS.get(job_id)
    if not job:
        return
    results, ok_n = [], 0
    try:
        for i, (mail, pwd) in enumerate(pairs, 1):
            r = await _dz.login(mail, pwd)
            row = {"i": i, "login": _dz.mask_login(mail), "ok": bool(r.get("ok"))}
            if r.get("ok"):
                info = r.get("info") or {}
                country = str(info.get("country") or "").upper()
                label = f"Deezer {country}" if country else "Deezer"
                add = await _deezer_store_arl(r["arl"], label)
                row.update({"ok": bool(add.get("ok")), "label": label,
                            "country": country, "plan": str(info.get("plan") or ""),
                            "primary": bool(add.get("primary")),
                            "msg": add.get("msg") or "",
                            "msg_key": add.get("msg_key") or ""})
                ok_n += 1 if row["ok"] else 0
            else:
                row["msg"] = r.get("msg") or "Вход не удался."
                row["msg_key"] = r.get("msg_key") or ""
            results.append(row)
            job["results"] = list(results)
            job["done"] = i
            job["ok_count"] = ok_n
            if i < len(pairs):
                await asyncio.sleep(0.8)      # не долбим форму входа очередью
        fails = "; ".join(f"{x['login']} — {x['msg']}" for x in results if not x["ok"])
        job.update({"msg": f"Вошли {ok_n} из {len(results)}." + (f" Не вошли: {fails}" if fails else ""),
                    "msg_key": "acc.deezer_login_many",
                    "params": {"n": ok_n, "m": len(results)}})
    except asyncio.CancelledError:
        job.update({"msg": "Вход прерван остановкой сервера. Сохранённые аккаунты остались в пуле.",
                    "msg_key": "acc.deezer_login_interrupted"})
        raise
    except Exception as e:                                        # noqa: BLE001
        job.update({"msg": f"Вход прерван ошибкой: {type(e).__name__}.",
                    "msg_key": "acc.deezer_login_interrupted"})
    finally:
        job["state"] = "done"
        job["finished_at"] = time.time()


@router.post("/api/soundcloud/accounts/add")
async def soundcloud_accounts_add(body: dict):
    return await _fan_out(body, "token", _soundcloud_add_one, "SoundCloud")


@router.post("/api/yandex/accounts/add")
async def yandex_accounts_add(body: dict):
    return await _fan_out(body, "token", _yandex_add_one, "Yandex")


async def _qobuz_add_token(tok: str, hint: str, body: dict) -> dict:
    chk = await _qobuz_check_token(tok)
    if chk["state"] == "invalid":
        return {"ok": False, "msg_key": "err.qobuz_token_invalid",
                "msg": "Qobuz не принял этот токен (просрочен или неверный)."}
    if chk["state"] != "ok":
        return {"ok": False, "msg_key": "err.qobuz_token_unknown",
                "msg": "Не удалось определить аккаунт по токену (Qobuz не ответил) — повторите позже."}
    label = f"Qobuz {hint}" if hint else (f"Qobuz {chk['country']}" if chk.get("country") else "")
    return await _qobuz_add_one({**body, "auth_token": tok, "user_id": chk["user_id"], "label": label})


@router.post("/api/qobuz/accounts/add")
async def qobuz_accounts_add(body: dict):
    """Один аккаунт как прежде (user_id+auth_token ИЛИ email+password) — либо ТОКЕНЫ без user_id,
    по одному в строке (можно с подписью страны): user_id определяется по токену."""
    if (body.get("user_id") or body.get("email")) or not (body.get("auth_token") or "").strip():
        return await _qobuz_add_one(body)
    toks = _parse_multi(body.get("auth_token")) or [(str(body["auth_token"]).strip(), "")]
    if len(toks) == 1:
        return await _qobuz_add_token(toks[0][0], toks[0][1], body)
    results, ok_n = [], 0
    for t, hint in toks[:20]:
        r = await _qobuz_add_token(t, hint, {**body, "label": ""})
        ok_n += 1 if r.get("ok") else 0
        results.append({"tail": t[-6:], "ok": bool(r.get("ok")), "label": (r.get("params") or {}).get("label", ""),
                        "msg_key": r.get("msg_key") or "", "msg": r.get("msg") or ""})
    fails = "; ".join(f"…{x['tail']} — {x['msg']}" for x in results if not x["ok"])
    return {"ok": ok_n > 0, "msg": f"Добавлено {ok_n} из {len(results)}." + (f" Не добавлены: {fails}" if fails else ""),
            "msg_key": "acc.pool_added_many", "params": {"n": ok_n, "m": len(results)}, "results": results}


async def _tidal_add_one(refresh: str, body: dict) -> dict:
    """Один токен: проверка → запись в пул (см. `tidal_accounts_add`)."""
    chk = await _tidal_check_refresh(refresh) if refresh else {"state": "unknown"}
    if chk["state"] == "invalid":
        return {"ok": False, "msg_key": "err.tidal_refresh_invalid",
                "msg": "Tidal не принял этот токен (просрочен или неверный) — скопируйте свежий "
                       "refresh-токен и вставьте снова."}
    return tidal_pool_append(refresh=refresh,
                             country=chk.get("country") or body.get("country") or "",
                             label=body.get("label") or "",
                             user_id=chk.get("user_id", ""))


@router.post("/api/tidal/accounts/add")
async def tidal_accounts_add(body: dict):
    """Добавить учётку(и) Tidal в пул по refresh-токену. Основной (`tidal-refresh`,
    слот 0) не трогает. Вступает в силу на следующей загрузке через пул —
    рестарт не нужен. Автопромоут (`promote_best_tidal`) поднимет её основной,
    если она реально отдаёт lossless, а текущая основная — нет.

    Токен проверяется сразу (`_tidal_check_refresh`): явно негодный не записывается.
    Можно вставить НЕСКОЛЬКО токенов разом (по одному на строку или через пробел/запятую):
    каждый проходит тот же путь, ответ — сводка «добавлено N из M» и результат по каждому
    (`results`, токен опознаётся только хвостом из 6 знаков; сам токен наружу не уходит)."""
    toks = _parse_multi(body.get("refresh") or body.get("token") or "")
    if len(toks) <= 1:
        raw = str(body.get("refresh") or body.get("token") or "").strip()
        return await _tidal_add_one(toks[0][0] if toks else raw, body)
    results, ok_n = [], 0
    for t, hint in toks[:20]:
        r = await _tidal_add_one(t, {**body, "label": f"Tidal {hint}" if hint else ""})
        ok_n += 1 if r.get("ok") else 0
        results.append({"tail": t[-6:], "ok": bool(r.get("ok")), "label": r.get("label") or "",
                        "msg_key": r.get("msg_key") or "", "msg": r.get("msg") or ""})
    fails = "; ".join(f"…{x['tail']} — {x['msg']}" for x in results if not x["ok"])
    msg = f"Добавлено {ok_n} из {len(results)}." + (f" Не добавлены: {fails}" if fails else "")
    return {"ok": ok_n > 0, "msg": msg, "msg_key": "acc.pool_added_many",
            "params": {"n": ok_n, "m": len(results)}, "results": results}


@router.post("/api/tidal/accounts/{slot}/remove")
async def tidal_accounts_remove(slot: int):
    """Убрать доп. учётку Tidal (slot >= 1; слот 0 — основной, через обычное поле)."""
    if slot < 1:
        return {"ok": False, "msg_key": "err.tidal_slot0_main", "params": {},
                "msg": "Слот 0 — основная учётка, убирается через поле Tidal"}
    existing = list(_cfg.get("tidal-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такой учётки",
                "msg_key": "err.tidal_pool_gone", "params": {}}
    removed = existing[idx] if isinstance(existing[idx], dict) else {}
    err = _remove_via_actions("tidal", "tidal-accounts", idx)
    if err:
        return err
    return {"ok": True, "msg": f"Учётка {removed.get('label', '')} убрана",
            "msg_key": "setup.account_removed"}


@router.post("/api/tidal/accounts/{slot}/primary")
async def tidal_accounts_set_primary(slot: int):
    """Сделать учётку пула Tidal основной (слот >= 1). Прежняя основная не
    выбрасывается, а переежает в пул — она может быть жива и годиться на AAC.

    Порядок тот же, что у автопромоута (`credential_health.promote_best_tidal`):
    сперва СЕССИЯ движка, и только потом конфиг. Качает не конфиг, а
    `loginstorage.bin`, и обратный порядок дал бы пустую вывеску: панель показала
    бы новую учётку, а загрузки шли бы прежней.
    """
    from ripster import tidal_accounts as _ta
    from ripster import tidal_pool as _tp

    if slot < 1:
        return {"ok": False, "msg": "Слот 0 — основная учётка",
                "msg_key": "err.tidal_primary_is_zero"}
    existing = [a for a in (_cfg.get("tidal-accounts") or []) if isinstance(a, dict)]
    idx = slot - 1
    if idx >= len(existing):
        return {"ok": False, "msg": "Нет такой учётки", "msg_key": "err.tidal_pool_gone"}
    entry = existing[idx]
    new_refresh = (entry.get("refresh") or entry.get("tidal-refresh") or "").strip()
    if not new_refresh:
        return {"ok": False, "msg": "У этой учётки нет refresh-токена — сделать её основным нельзя",
                "msg_key": "err.tidal_primary_no_token"}
    old_refresh = (_cfg.get("tidal-refresh") or "").strip()
    new_country = (entry.get("country") or entry.get("tidal-country") or "").strip().upper()
    old_country = (_cfg.get("tidal-country") or "").strip().upper()
    if new_refresh == old_refresh:
        return {"ok": False, "msg": "Эта учётка уже основная",
                "msg_key": "err.tidal_already_primary"}

    rep = _tp.write_session(0, new_refresh, new_country)
    if not rep.get("ok"):
        return {"ok": False, "msg": f"Сессия не переписана, основная не изменена: {rep.get('why')}",
                "msg_key": "err.tidal_session_write_failed", "params": {"why": rep.get("why") or ""}}

    old = {"refresh": old_refresh, "country": old_country,
           "user_id": str(_cfg.get("tidal-user-id") or "").strip()}
    existing.pop(idx)
    if old["refresh"]:
        demoted = {"label": (f"Tidal {old['country']} — прежняя основная" if old["country"]
                             else "Прежняя основная"),
                   "refresh": old["refresh"]}
        if old["country"]:
            demoted["country"] = old["country"]
        if old["user_id"]:
            demoted["user_id"] = old["user_id"]
        existing.append(demoted)
    _cfg["tidal-accounts"] = existing
    _cfg["tidal-refresh"] = new_refresh
    _cfg["tidal-country"] = new_country
    # Прежние access-токен, uid и срок принадлежат СТАРОЙ учётке и живут ещё
    # сутки: оставить их — значит кормить поиск/телефон чужой парой.
    _cfg["tidal-user-id"] = str(entry.get("user_id") or "")
    for k in ("tidal-token", "tidal-token-expiry"):
        if k in _cfg:
            _cfg[k] = ""
    try:  # кэш токена движка: иначе поиск достанется прежней учётке до истечения
        from ripster.engines import tidal as _te
        _te._AT_CACHE.update({"token": "", "exp": 0.0, "country": "", "user_id": ""})
    except Exception:  # noqa: BLE001
        pass
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:  # noqa: BLE001
            # Движок уже качает новой учёткой: откатываем и его, иначе панель
            # врёт ровно в ту сторону, ради которой всё и делалось.
            if old["refresh"]:
                _tp.write_session(0, old["refresh"], old["country"])
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    info = _ta.known(new_refresh) or {}
    shown = entry.get("label") or new_country or "Tidal"
    return {"ok": True,
            "msg": f"Основной сделана учётка «{shown}»",
            "msg_key": "acc.primary_made", "params": {"label": shown},
            "label": entry.get("label") or "", "country": new_country,
            "plan": info.get("plan") or ""}


# ── Qobuz multi-account pool (load-balanced, no Docker) ────────────────────────
#   GET  /api/qobuz/accounts        — list accounts in the pool
#   POST /api/qobuz/accounts/add    — add an account (token or email/password mode)
#   POST /api/qobuz/accounts/{slot}/remove — remove an added account (not slot 0)

@router.get("/api/qobuz/accounts")
async def qobuz_accounts_list():
    from ripster import qobuz_pool as _qzp
    return _qzp.live_status(_cfg)


async def _qobuz_add_one(body: dict):
    """Add an additional Qobuz account to the pool — either token mode
    (user_id+auth_token) or email mode (email+password). Does NOT touch the
    primary qobuz-* config keys (slot 0). Takes effect on the NEXT queued
    Qobuz download that goes through the pool dispatch, no restart needed."""
    user_id    = (body.get("user_id") or "").strip()
    auth_token = (body.get("auth_token") or "").strip()
    email      = (body.get("email") or "").strip()
    password   = (body.get("password") or "").strip()
    label      = (body.get("label") or "").strip() or email or user_id or "account"
    if not ((user_id and auth_token) or email):
        return {"ok": False, "msg": "Нужны user_id+auth_token ИЛИ email+password",
                "msg_key": "acc.need_qobuz_creds", "params": {}}

    existing = list(_cfg.get("qobuz-accounts") or [])
    # Дубль — по ТОКЕНУ (или почте), а НЕ по user_id: у Qobuz один аккаунт выдаёт разные токены
    # (по странам/входам), user_id у них один, и каждый токен — своя строка пула (здоровье и
    # порядок ключуются токеном). Сравнение по user_id отвергало все токены после первого
    # (владелец 30.09). Тот же токен, что основной или уже в пуле, — по-прежнему дубль.
    if (auth_token and auth_token == str(_cfg.get("qobuz-auth-token") or "").strip()) or any(
            (auth_token and a.get("auth_token") == auth_token)
            or (not auth_token and user_id and a.get("user_id") == user_id and not a.get("auth_token"))
            or (email and a.get("email") == email)
            for a in existing):
        return {"ok": False, "msg": "Этот аккаунт уже добавлен",
                "msg_key": "acc.account_duplicate", "params": {}}
    _readmit("qobuz_account", auth_token or email)
    existing.append({"user_id": user_id, "auth_token": auth_token,
                     "email": email, "password": password, "label": label})
    _cfg["qobuz-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "msg": f"Аккаунт добавлен как «{label}»",
            "msg_key": "acc.account_added_as", "params": {"label": label}}


@router.post("/api/qobuz/accounts/{slot}/remove")
async def qobuz_accounts_remove(slot: int):
    """Remove an additional account (slot >= 1 only — slot 0 is the primary
    account, managed via the regular Settings → Qobuz fields)."""
    if slot < 1:
        return {"ok": False, "msg": "Слот 0 — основной аккаунт, убирается через обычные настройки Qobuz",
                "msg_key": "acc.slot0_qobuz", "params": {}}
    existing = list(_cfg.get("qobuz-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такого аккаунта",
                "msg_key": "acc.no_account", "params": {}}
    removed = existing[idx] if isinstance(existing[idx], dict) else {}
    err = _remove_via_actions("qobuz", "qobuz-accounts", idx)
    if err:
        return err
    return {"ok": True, "msg": f"Аккаунт {removed.get('label', '')} убран",
            "msg_key": "acc.account_removed", "params": {"label": removed.get('label', '')}}


# ── SoundCloud multi-account pool (load-balanced, token is a plain CLI arg) ────
#   GET  /api/soundcloud/accounts        — list accounts in the pool
#   POST /api/soundcloud/accounts/add    — add a token
#   POST /api/soundcloud/accounts/{slot}/remove — remove an added account (not slot 0)

@router.get("/api/soundcloud/accounts")
async def soundcloud_accounts_list():
    from ripster import soundcloud_pool as _scp
    return _scp.live_status(_cfg)


async def _soundcloud_add_one(body: dict):
    token = (body.get("token") or "").strip()
    label = (body.get("label") or "").strip() or "account"
    if not token:
        return {"ok": False, "msg": "Нужен токен",
                "msg_key": "acc.need_token", "params": {}}
    existing = list(_cfg.get("soundcloud-accounts") or [])
    if any(a.get("token") == token for a in existing):
        return {"ok": False, "msg": "Этот токен уже добавлен",
                "msg_key": "acc.token_already", "params": {}}
    _readmit("soundcloud_token", token)
    existing.append({"token": token, "label": label})
    _cfg["soundcloud-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "msg": f"Аккаунт добавлен как «{label}»",
            "msg_key": "acc.account_added_as", "params": {"label": label}}


@router.post("/api/soundcloud/accounts/{slot}/remove")
async def soundcloud_accounts_remove(slot: int):
    if slot < 1:
        return {"ok": False, "msg": "Слот 0 — основной токен, убирается через обычные настройки SoundCloud",
                "msg_key": "acc.slot0_soundcloud", "params": {}}
    existing = list(_cfg.get("soundcloud-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такого аккаунта",
                "msg_key": "acc.no_account", "params": {}}
    removed = existing[idx] if isinstance(existing[idx], dict) else {}
    err = _remove_via_actions("soundcloud", "soundcloud-accounts", idx)
    if err:
        return err
    return {"ok": True, "msg": f"Аккаунт {removed.get('label', '')} убран",
            "msg_key": "acc.account_removed", "params": {"label": removed.get('label', '')}}


# ── Yandex Music multi-account pool (load-balanced, token is a plain CLI arg) ──
#   GET  /api/yandex/accounts        — list accounts in the pool
#   POST /api/yandex/accounts/add    — add a token
#   POST /api/yandex/accounts/{slot}/remove — remove an added account (not slot 0)

# ── Приоритет и включение учёток — ОБЩЕЕ для всех пулов ───────────────────────
# Отдельной вкладки «учётные записи» нет намеренно: приоритет живёт там же, где
# сама учётка, то есть внутри вкладки своего сервиса. Иначе человеку пришлось бы
# держать в голове соответствие между двумя списками.
#
# У Apple своя ручка (`/api/wrapper/accounts/prefs`): там слот это контейнер, и
# приоритет действует ВНУТРИ витрины, потому что страна решает, существует ли
# релиз вообще. Здесь всё проще — приоритет это просто очередь.
_PREFS_POOLS = ("deezer", "qobuz", "soundcloud", "yandex", "tidal")


@router.post("/api/{service}/accounts/prefs")
async def pool_accounts_prefs(service: str, body: dict):
    """Тело: {"slots": [{"slot": 0, "priority": 2, "enabled": true}, …]}.

    Слот 0 — ОСНОВНАЯ учётка: у неё нет своего словаря, она размазана по плоским
    ключам конфига, поэтому её настройки лежат в `<svc>-primary-priority` и
    `<svc>-primary-enabled`. Имена собирает `account_fallback.primary_src` — не
    повторять их здесь по памяти: общий ключ `priority` был бы один на все
    сервисы сразу.

    Возвращает число ИЗМЕНЁННЫХ полей: действие над списком без счётчика
    неотличимо от действия вхолостую (урок вишлиста, 22.08.2026).
    """
    svc = (service or "").strip().lower()
    if svc not in _PREFS_POOLS:
        raise HTTPException(404, imsg("err.prefs_no_pool",
                                      "у сервиса {svc} нет пула учёток", svc=svc))
    slots = body.get("slots")
    if not isinstance(slots, list) or not slots:
        raise HTTPException(400, imsg("err.slots_required", "нужен непустой список slots"))

    extras = list(_cfg.get(f"{svc}-accounts") or [])
    changed = 0
    for item in slots:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("slot"))
        except (TypeError, ValueError):
            continue
        if not (0 <= idx <= len(extras)):
            raise HTTPException(400, imsg("err.slot_range",
                                          "слот {i} вне диапазона 0..{max}",
                                          i=idx, max=len(extras)))
        if "priority" in item:
            try:
                val = float(item["priority"])
            except (TypeError, ValueError):
                raise HTTPException(400, imsg("err.priority_number",
                                              "приоритет должен быть числом"))
            if idx == 0:
                if _cfg.get(f"{svc}-primary-priority") != val:
                    _cfg[f"{svc}-primary-priority"] = val
                    changed += 1
            elif extras[idx - 1].get("priority") != val:
                extras[idx - 1]["priority"] = val
                changed += 1
        if "enabled" in item:
            val = bool(item["enabled"])
            if idx == 0:
                if bool(_cfg.get(f"{svc}-primary-enabled", True)) != val:
                    _cfg[f"{svc}-primary-enabled"] = val
                    changed += 1
            elif bool(extras[idx - 1].get("enabled", True)) != val:
                extras[idx - 1]["enabled"] = val
                changed += 1

    if changed:
        _cfg[f"{svc}-accounts"] = extras
        if _save_config:
            try:
                _save_config(_cfg)
            except Exception as e:
                return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "changed": changed, "slots": len(extras) + 1}


@router.get("/api/yandex/accounts")
async def yandex_accounts_list():
    from ripster import yandex_pool as _yxp
    return _yxp.live_status(_cfg)


async def _yandex_add_one(body: dict):
    token = (body.get("token") or "").strip()
    label = (body.get("label") or "").strip() or "account"
    if not token:
        return {"ok": False, "msg": "Нужен токен",
                "msg_key": "acc.need_token", "params": {}}
    existing = list(_cfg.get("yandex-accounts") or [])
    if any(a.get("token") == token for a in existing):
        return {"ok": False, "msg": "Этот токен уже добавлен",
                "msg_key": "acc.token_already", "params": {}}
    _readmit("yandex_token", token)
    existing.append({"token": token, "label": label})
    _cfg["yandex-accounts"] = existing
    if _save_config:
        try:
            _save_config(_cfg)
        except Exception as e:
            return {"ok": False, "msg": f"Не сохранил конфиг: {e}",
                    "msg_key": "err.cfg_save_failed", "params": {"e": str(e)}}
    return {"ok": True, "msg": f"Аккаунт добавлен как «{label}»",
            "msg_key": "acc.account_added_as", "params": {"label": label}}


@router.post("/api/yandex/accounts/{slot}/remove")
async def yandex_accounts_remove(slot: int):
    if slot < 1:
        return {"ok": False, "msg": "Слот 0 — основной токен, убирается через обычные настройки Yandex",
                "msg_key": "acc.slot0_yandex", "params": {}}
    existing = list(_cfg.get("yandex-accounts") or [])
    idx = slot - 1
    if idx < 0 or idx >= len(existing):
        return {"ok": False, "msg": "Нет такого аккаунта",
                "msg_key": "acc.no_account", "params": {}}
    removed = existing[idx] if isinstance(existing[idx], dict) else {}
    err = _remove_via_actions("yandex", "yandex-accounts", idx)
    if err:
        return err
    return {"ok": True, "msg": f"Аккаунт {removed.get('label', '')} убран",
            "msg_key": "acc.account_removed", "params": {"label": removed.get('label', '')}}


# ── OrpheusDL-Spotify ─────────────────────────────────────────────────────────

def _orpheus_dir() -> Path:
    return _base_dir / "orpheus"

def _orpheus_creds_path() -> Path:
    return _orpheus_dir() / "config" / "credentials.json"

_oauth_proc: asyncio.subprocess.Process | None = None
# URL последнего login-start — чтобы login-open мог открыть его системным
# браузером. Держим на сервере, а не принимаем от клиента: открывать любой
# присланный URL на машине хозяина нельзя.
_oauth_url: str = ""


@router.get("/api/orpheus/status")
async def orpheus_status():
    from ripster.engines.orpheus_spotify import is_installed, is_authenticated, session_kind
    # Sync real username + credentials on every status check (cheap, idempotent)
    asyncio.create_task(_sync_orpheus_username())
    creds_p = _orpheus_creds_path()
    username = ""
    if creds_p.exists():
        try:
            d = json.loads(creds_p.read_text(encoding="utf-8"))
            username = d.get("spotify_username", "")
        except Exception:
            pass
    return {
        "installed":      is_installed(),
        "authenticated":  is_authenticated(),
        # "blob" = постоянная сессия librespot (то, чем реально качается),
        # "oauth" = слабая PKCE-сессия, "" = входа нет. Без этого различия UI
        # показывал одинаково зелёное «✓ Авторизован» в обоих случаях.
        "session":        session_kind(),
        "username":       username,
        "mode":           _cfg.get("spotify-engine", "convert"),
        "quality":        _cfg.get("orpheus-quality", "hifi"),
    }


@router.post("/api/orpheus/login-start")
async def orpheus_login_start():
    """Start PKCE OAuth flow. Returns Spotify auth URL for the browser popup."""
    global _oauth_proc, _oauth_url

    if not (_orpheus_dir() / "orpheus.py").exists():
        return {"ok": False, "error": "OrpheusDL не установлен — OrpheusDL отсутствует в папке orpheus/",
                "error_key": "op.orpheus_missing", "error_args": {}}

    # Kill any existing OAuth process
    if _oauth_proc is not None:
        try:
            _oauth_proc.kill()
            await _oauth_proc.wait()
        except Exception:
            pass
        _oauth_proc = None

    helper_p = _orpheus_dir() / "_auth_helper.py"
    if not helper_p.exists():
        return {"ok": False, "error": f"Auth helper не найден: {helper_p}",
                "error_key": "op.helper_missing", "error_args": {"p": str(helper_p)}}

    # RIPSTER_RETURN_URL: the helper's callback page bounces the browser back
    # here when it's done, so the in-window login option has somewhere to
    # return to and the UI re-checks auth without an app restart.
    from ripster.routes.core import _return_url
    env = {**os.environ, "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION": "python",
           "PYTHONIOENCODING": "utf-8",
           "RIPSTER_RETURN_URL": _return_url()}
    try:
        _oauth_proc = await asyncio.create_subprocess_exec(
            sys.executable, str(helper_p),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
            cwd=str(_orpheus_dir()),
            env=env,
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}

    # Read stdout until we see ORPHEUS_AUTH_URL (timeout 15 s)
    auth_url = None
    try:
        async def _read_url():
            nonlocal auth_url
            async for raw in _oauth_proc.stdout:
                line = raw.decode(errors="replace").strip()
                if line.startswith("ORPHEUS_AUTH_URL:"):
                    auth_url = line[len("ORPHEUS_AUTH_URL:"):]
                    break
                if line.startswith("ORPHEUS_AUTH_FAILED:"):
                    raise RuntimeError(line[len("ORPHEUS_AUTH_FAILED:"):])
        await asyncio.wait_for(_read_url(), timeout=15)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "Auth helper не выдал URL — возможно, порт 4381 занят",
                "error_key": "op.no_url", "error_args": {}}
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}

    _oauth_url = auth_url or ""
    asyncio.create_task(_watch_orpheus_oauth())
    return {"ok": True, "url": auth_url}


def _owner_at_the_machine(request: Request) -> bool:
    """Владелец И физически за этой машиной — два условия, оба обязательны.

    Раньше здесь стояла голая проверка `client.host == 127.0.0.1`, и она
    авторизацией НЕ является: при включённом `remote-enabled` туннель приходит
    на 127.0.0.1, а uvicorn работает без `proxy_headers`, поэтому ЛЮБОЙ запрос
    с публичного адреса туннеля выглядел локальным. Гость по туннельной ссылке
    мог заставить браузер владельца открыть произвольную страницу входа. Тот же
    класс, что утечка учёток через `/api/pair/*` 18.09.2026.

    «Владелец» переиспользуем у `_spotify_owner_ok` — второй почти такой же
    гейт рядом неизбежно разъехался бы с первым. Петля добавляется сверху и
    имеет собственный смысл: браузер открывается НА ЭТОЙ машине, поэтому
    запрос с другой её открывать не должен, даже с годной кукой.
    """
    if not _spotify_owner_ok(request):
        return False
    host = (request.client.host if request.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost")


@router.post("/api/orpheus/login-open")
async def orpheus_login_open(request: Request):
    """Открыть страницу входа Spotify системным браузером.

    Окно Ripster.exe — это WebView2, и он молча режет window.open(): попап
    приходит null, фронт показывал «Popup заблокирован» и отменял вход. То есть
    из exe залогиниться было невозможно в принципе, а из браузерного ярлыка тот
    же самый билд работал — так и обнаружили (два пользователя, 27.07.2026).

    Открываем только URL, который сам же выдал login-start, и только если
    запрос пришёл с этой машины: через туннель браузер хозяина открывать нельзя.
    """
    if not _owner_at_the_machine(request):
        return {"ok": False, "error_key": "err.browser_local_only",
                "error": "Открыть браузер можно только на этой машине — "
                         "скопируй ссылку входа вручную"}
    if not _oauth_url:
        return {"ok": False, "error_key": "err.no_login_url",
                "error": "Нет активной ссылки входа — нажми «Войти в Spotify» заново"}

    def _open() -> bool:
        import webbrowser
        try:
            if webbrowser.open(_oauth_url):
                return True
        except Exception:
            pass
        try:                       # запасной путь: штатный обработчик URL Windows
            os.startfile(_oauth_url)  # type: ignore[attr-defined]
            return True
        except Exception:
            return False

    if not await asyncio.to_thread(_open):
        return {"ok": False, "error_key": "err.browser_open_failed_copy",
                "error": "Не удалось открыть браузер — скопируй ссылку входа вручную"}
    return {"ok": True}


async def _sync_orpheus_username() -> str:
    """Fetch real Spotify user ID from /me and write it into credentials.json + settings.json."""
    creds_p = _orpheus_creds_path()
    settings_p = _orpheus_dir() / "config" / "settings.json"

    # Always clean client_id/client_secret from settings.json FIRST, even if credentials.json
    # doesn't exist. This ensures re-authentication always uses OrpheusDL's built-in PKCE client
    # (65b708073f...) rather than any previously-written Ripster client_id.
    if settings_p.exists():
        try:
            cfg = json.loads(settings_p.read_text(encoding="utf-8"))
            sp_mod = cfg.setdefault("modules", {}).setdefault("spotify", {})
            sp_mod["client_id"] = ""
            sp_mod["client_secret"] = ""
            settings_p.write_text(json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    if not creds_p.exists():
        return ""
    try:
        creds = json.loads(creds_p.read_text(encoding="utf-8"))
        token = creds.get("access_token", "")
        user_id = ""
        if token:
            try:
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.get("https://api.spotify.com/v1/me",
                                    headers={"Authorization": f"Bearer {token}"})
                    if r.status_code == 200:
                        user_id = r.json().get("id", "")
            except Exception:
                pass
        if not user_id:
            user_id = creds.get("spotify_username", "")
        if user_id and user_id != creds.get("spotify_username"):
            creds["spotify_username"] = user_id
            creds_p.write_text(json.dumps(creds, indent=2), encoding="utf-8")
        # Sync username into settings.json (client_id already cleared above)
        if settings_p.exists() and user_id:
            try:
                cfg = json.loads(settings_p.read_text(encoding="utf-8"))
                sp_mod = cfg.setdefault("modules", {}).setdefault("spotify", {})
                sp_mod["username"] = user_id
                settings_p.write_text(json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        return user_id
    except Exception:
        return ""


async def _watch_orpheus_oauth():
    """Wait for PKCE callback, then broadcast orpheus_authed."""
    global _oauth_proc
    if _oauth_proc is None:
        return
    try:
        remaining = await _oauth_proc.stdout.read()
        await _oauth_proc.wait()
        text = remaining.decode(errors="replace")
        if "ORPHEUS_AUTH_DONE" in text:
            username = await _sync_orpheus_username()
            if not username:
                creds_p = _orpheus_creds_path()
                try:
                    username = json.loads(creds_p.read_text()).get("spotify_username", "")
                except Exception:
                    pass
            if _broadcast:
                await _broadcast({"type": "orpheus_authed", "username": username})
        elif "ORPHEUS_AUTH_FAILED:" in text:
            msg = text.split("ORPHEUS_AUTH_FAILED:", 1)[-1].strip()
            if _broadcast:
                await _broadcast({"type": "log", "msg": f"✗ Spotify login failed: {msg}",
                                  "level": "error"})
    except Exception:
        pass
    finally:
        _oauth_proc = None


@router.delete("/api/orpheus/login-cancel")
async def orpheus_login_cancel():
    global _oauth_proc, _oauth_url
    _oauth_url = ""
    if _oauth_proc is not None:
        try:
            _oauth_proc.kill()
            await _oauth_proc.wait()
        except Exception:
            pass
        _oauth_proc = None
    return {"ok": True}


@router.delete("/api/orpheus/logout")
async def orpheus_logout():
    p = _orpheus_creds_path()
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    return {"ok": True}


# ── SoundCloud / Lucida ───────────────────────────────────────────────────────

_LUCIDA_REPO = "https://codeberg.org/lucida/lucida.git"


def _lucida_dir() -> Path:
    return _base_dir / "tools" / "lucida"


@router.get("/api/soundcloud/status")
async def soundcloud_status():
    import shutil
    from ripster.engines.soundcloud import is_installed, _runner_path
    node_ok = shutil.which("node") is not None
    node_ver = ""
    if node_ok:
        try:
            import asyncio as _aio
            p = await _aio.create_subprocess_exec(
                "node", "--version",
                stdout=_aio.subprocess.PIPE, stderr=_aio.subprocess.DEVNULL,
            )
            out, _ = await p.communicate()
            node_ver = out.decode().strip()
        except Exception:
            pass
    return {
        "installed":  is_installed(),
        "runner":     str(_runner_path()),
        "node_ok":    node_ok,
        "node_ver":   node_ver,
        "npm_dir":    str(_lucida_dir()),
    }


@router.get("/api/beatport/status")
async def beatport_status():
    from ripster.engines.orpheus_beatport import is_installed, _module_path, _orpheus_dir
    return {
        "orpheus_installed": (_orpheus_dir() / "orpheus.py").exists(),
        "module_installed":  is_installed(),
        "module_path":       str(_module_path()),
    }


@router.get("/api/jiosaavn/status")
async def jiosaavn_status():
    from ripster.engines.orpheus_jiosaavn import is_installed, _module_path
    from ripster.engines.orpheus_beatport import _orpheus_dir as _od
    return {
        "orpheus_installed": (_od() / "orpheus.py").exists(),
        "module_installed":  is_installed(),
        "module_path":       str(_module_path()),
    }


@router.post("/api/setup/beatport")
async def beatport_install():
    """Clone orpheusdl-beatport into orpheus/modules/beatport/ and install its
    requirements. Progress streams to the Setup console (install_log)."""
    async def _do():
        await _install_beatport_component()
    asyncio.create_task(_do())
    return {"ok": True, "msg_key": "setup.install_started",
            "msg": "Установка запущена — смотри Setup-лог"}


async def _install_soundcloud_component() -> bool:
    """SoundCloud/Lucida turnkey: ensure git + node, clone the Lucida source,
    `npm install` its deps (incl. TypeScript) and build it (TypeScript → build/).

    A plain `npm install` of the git package does NOT work: lucida ships
    ``files:["build/**"]`` with a non-build ``prepare`` script, so the npm tarball
    contains no code at all — clone + `npm run build` is required.

    Streams every line to the SETUP console (install_log) — NOT the main log — so
    the Setup tab shows live progress. Returns True iff build/index.js was produced.
    """
    import shutil
    lucida_dir = _lucida_dir()
    lucida_dir.mkdir(parents=True, exist_ok=True)
    src_dir = lucida_dir / "lucida-src"

    await _setup.ilog("── SoundCloud (Lucida) ─────────────────", "info")
    if not (lucida_dir / "runner.mjs").exists():
        await _setup.ilog("✗ runner.mjs не найден в tools/lucida/ — обнови/переустанови "
                          "Ripster (файл должен идти в сборке).", "error")
        return False

    # Turnkey on a fresh PC: SoundCloud/Lucida needs git + node(npm), which a clean
    # machine lacks. Provision both here so the user never installs anything by hand.
    await _setup.ensure_git()
    await _setup.install_node_windows()
    if not _setup.tool_path("node"):
        await _setup.ilog("✗ Node.js не установлен — поставь компонент «Node.js» отдельной "
                          "строкой выше.", "error")
        return False
    git = shutil.which("git") or "git"
    npm = shutil.which("npm") or "npm"

    # 1 — clone (or update) the Lucida source at the pinned commit
    if not await _setup.clone_pinned("lucida-src", dest=src_dir):
        return False

    # 2 — install Lucida's own deps. --ignore-scripts skips the husky `prepare` hook.
    await _setup.ilog("⬇ npm install зависимостей Lucida (~1–2 мин)…", "info")
    rc, _ = await _setup.irun([npm, "install", "--ignore-scripts"], cwd=str(src_dir), timeout=1200)
    if rc != 0:
        await _setup.ilog(f"✗ npm install: код {rc}", "error")
        return False

    # 3 — build TypeScript → build/
    await _setup.ilog("🔧 Сборка Lucida (tsc)…", "info")
    await _setup.irun([npm, "run", "build"], cwd=str(src_dir), timeout=600)

    if (src_dir / "build" / "index.js").exists():
        await _setup.ilog("✓ Lucida установлена и собрана — SoundCloud готов", "success")
        if _broadcast:
            await _broadcast({"type": "soundcloud_installed"})
        return True
    await _setup.ilog("✗ Сборка не дала build/index.js — смотри лог выше", "error")
    return False


def _orpheus_venv_python() -> "str | None":
    """The isolated OrpheusDL venv interpreter, if provisioned (tools/orpheusvenv)."""
    for sub in (("Scripts", "python.exe"), ("bin", "python")):
        cand = _base_dir / "tools" / "orpheusvenv" / sub[0] / sub[1]
        if cand.is_file():
            return str(cand)
    return None


async def _ensure_orpheus_venv() -> "str | None":
    """Create (if needed) the isolated OrpheusDL venv and return its python path,
    or None on failure (caller falls back to the shared interpreter). Keeps
    OrpheusDL's protobuf==3.15.8 out of the shared bundled python."""
    vpy = _orpheus_venv_python()
    if vpy:
        return vpy
    venv = _base_dir / "tools" / "orpheusvenv"
    try:
        await _setup.irun([sys.executable, "-m", "venv", str(venv)], timeout=300)
        if not _orpheus_venv_python():
            # Bundled embeddable python lacks the stdlib `venv` module → virtualenv.
            await _setup.irun([sys.executable, "-m", "pip", "install", "-q",
                               "--break-system-packages", "virtualenv"], timeout=900)
            await _setup.irun([sys.executable, "-m", "virtualenv", str(venv)], timeout=300)
    except Exception as e:
        await _setup.ilog(f"⚠ OrpheusDL venv не создан ({e}) — ставлю в общий python", "warn")
        return None
    return _orpheus_venv_python()


async def _install_orpheus_component() -> bool:
    """OrpheusDL core + Spotify module + pip deps. Clones the OFFICIAL repos at
    install time — NO secrets/config shipped (the dev's orpheus/config holds personal
    Spotify/Tidal credentials and must never be packaged). This is the base that
    Spotify and Beatport sit on. NOTE: native Spotify *decryption* additionally needs
    Spotify.dll (~42 MB, not in any repo) — separate; this gets the engine installed
    so Beatport + metadata work and Spotify login can be set up."""
    import shutil
    orph_dir = _orpheus_dir()
    await _setup.ilog("── OrpheusDL (база Spotify / Beatport) ──", "info")
    await _setup.ensure_git()

    if not await _setup.clone_pinned("orpheus", dest=orph_dir, preserve_existing=True):
        return False
    if not (orph_dir / "orpheus.py").exists():
        await _setup.ilog("✗ OrpheusDL склонирован не полностью", "error")
        return False

    # Spotify module (separate repo) → orpheus/modules/spotify
    (orph_dir / "modules").mkdir(parents=True, exist_ok=True)
    sp_dir = orph_dir / "modules" / "spotify"
    if not await _setup.clone_pinned("orpheus-spotify", dest=sp_dir):
        return False

    # Resilient module init: a newer Spotify module imports symbols the bundled
    # utils lacks (find_system_ffmpeg / vendor_bootstrap) → ImportError that aborts
    # init for ALL modules, taking Beatport/Tidal-via-orpheus down too. Wrap the
    # per-module import so a broken module is skipped, not fatal. Idempotent.
    try:
        _core_py = orph_dir / "orpheus" / "core.py"
        if _core_py.exists():
            _src = _core_py.read_text(encoding="utf-8", errors="replace")
            _old = ("        for module in module_list:  # Loading module information into module_settings\n"
                    "            module_information: ModuleInformation = getattr("
                    "importlib.import_module(f'modules.{module}.interface'), 'module_information', None)\n")
            _new = ("        for module in module_list:  # Loading module information into module_settings\n"
                    "            try:\n"
                    "                _iface = importlib.import_module(f'modules.{module}.interface')\n"
                    "            except Exception as _e:\n"
                    "                logging.warning(f'Orpheus: skipping module \"{module}\" — failed to import: {_e}')\n"
                    "                continue\n"
                    "            module_information: ModuleInformation = getattr(_iface, 'module_information', None)\n")
            if "_iface = importlib.import_module" not in _src and _old in _src:
                _core_py.write_text(_src.replace(_old, _new, 1), encoding="utf-8")
                await _setup.ilog("✓ Patched orpheus/core.py (resilient module init — Beatport fix)", "success")
    except Exception as _e:
        await _setup.ilog(f"⚠ orpheus/core.py patch skipped: {_e}", "warn")

    # Corridor de config: без патча core.py резолвит 'config' строго относительно
    # CWD, то есть все движки Orpheus делили ОДИН settings.json — а полосы очереди
    # у них разные (beatport и jiosaavn качают параллельно) и прогон перебивал
    # качество/папку чужому. Контракт живёт в движке: `orpheus_cmd` выставляет
    # ORPHEUS_CONFIG_DIR / ORPHEUS_SESSION_STORAGE, патч идемпотентен.
    try:
        from ripster.engines.orpheus_beatport import orpheus_core_corridor_patch
        _core_py = orph_dir / "orpheus" / "core.py"
        if _core_py.exists():
            _src = _core_py.read_text(encoding="utf-8", errors="replace")
            _patched = orpheus_core_corridor_patch(_src)
            if _patched != _src:
                _core_py.write_text(_patched, encoding="utf-8")
                await _setup.ilog("✓ Patched orpheus/core.py (per-engine config corridor)", "success")
            elif "ORPHEUS_CONFIG_DIR" not in _src:
                await _setup.ilog("⚠ orpheus/core.py: config-corridor patch did not apply "
                                  "(upstream changed) — Orpheus engines share one settings.json",
                                  "warn")
    except Exception as _e:
        await _setup.ilog(f"⚠ orpheus/core.py config-corridor patch skipped: {_e}", "warn")

    # Isolate OrpheusDL in its OWN venv: its requirements pin protobuf==3.15.8,
    # which — installed into the shared bundled python — breaks the Apple paths
    # and pywidevine (both need protobuf>=6.33). The engines run orpheus under this
    # venv's python (_orpheus_python). See the ripster-dependency-versions skill.
    pip_py = await _ensure_orpheus_venv() or sys.executable
    if pip_py != sys.executable:
        await _setup.ilog("⚙ OrpheusDL → изолированный venv (tools/orpheusvenv)", "info")
    req = orph_dir / "requirements.txt"
    if req.exists():
        await _setup.ilog("📦 pip install OrpheusDL requirements…", "info")
        await _setup.irun([pip_py, "-m", "pip", "install", "-r", str(req), "--quiet"],
                          cwd=str(orph_dir), timeout=900)

    from ripster.engines.orpheus_spotify import is_installed
    ok = is_installed()
    if ok:
        await _setup.ilog("✓ OrpheusDL установлен. Spotify-вход — Настройки → Spotify. "
                          "Нативный Spotify-декрипт требует ещё Spotify.dll (отдельно).", "success")
    else:
        await _setup.ilog("✗ OrpheusDL не определяется (нет orpheus.py) — смотри лог.", "error")
    return ok


async def _install_beatport_component() -> bool:
    """Beatport (orpheusdl-beatport): clone into orpheus/modules/beatport + pip
    deps. Needs OrpheusDL present. Streams to the SETUP console. Returns
    is_installed()."""
    import shutil
    from ripster.engines.orpheus_beatport import _module_path, _orpheus_dir, is_installed
    mod_path = _module_path()
    orph_dir = _orpheus_dir()

    await _setup.ilog("── Beatport (orpheusdl-beatport) ───────", "info")
    # Beatport is a module ON TOP of OrpheusDL. Auto-install the base if it's
    # missing so a single click just works (turnkey).
    if not (orph_dir / "orpheus.py").exists():
        await _setup.ilog("ℹ OrpheusDL не найден — ставлю его сначала (база для Beatport)…", "info")
        if not await _install_orpheus_component():
            await _setup.ilog("✗ Не удалось поставить OrpheusDL — Beatport прерван.", "error")
            return False
    (orph_dir / "modules").mkdir(parents=True, exist_ok=True)

    if not await _setup.clone_pinned("orpheus-beatport", dest=mod_path):
        return False

    req = mod_path / "requirements.txt"
    if req.exists():
        # Into the SAME isolated OrpheusDL venv (Beatport runs on top of OrpheusDL).
        pip_py = await _ensure_orpheus_venv() or sys.executable
        await _setup.ilog("📦 pip install requirements.txt (OrpheusDL venv)…", "info")
        await _setup.irun([pip_py, "-m", "pip", "install", "-r", str(req), "--quiet"],
                          cwd=str(mod_path), timeout=900)

    ok = is_installed()
    await _setup.ilog("✓ orpheusdl-beatport установлен." if ok
                      else "✗ Модуль не определяется как установленный — смотри лог.",
                      "success" if ok else "error")
    return ok


async def _install_jiosaavn_component() -> bool:
    """JioSaavn (orpheusdl-jiosaavn): clone into orpheus/modules/jiosaavn. The
    module has NO requirements.txt (it only uses OrpheusDL's own utils/requests),
    so nothing is pip-installed and no shared pin (protobuf/construct) is touched.
    Needs OrpheusDL; installs it first when missing. Returns is_installed()."""
    import shutil
    from ripster.engines.orpheus_jiosaavn import (_module_path, is_installed,
                                                  REPO_URL, _ensure_module_init)
    from ripster.engines.orpheus_beatport import _orpheus_dir as _od
    mod_path = _module_path()
    orph_dir = _od()

    await _setup.ilog("── JioSaavn (orpheusdl-jiosaavn) ───────", "info")
    if not (orph_dir / "orpheus.py").exists():
        await _setup.ilog("ℹ OrpheusDL не найден — ставлю его сначала (база для JioSaavn)…", "info")
        if not await _install_orpheus_component():
            await _setup.ilog("✗ Не удалось поставить OrpheusDL — JioSaavn прерван.", "error")
            return False
    (orph_dir / "modules").mkdir(parents=True, exist_ok=True)
    await _setup.ensure_git()

    if not await _setup.clone_pinned("orpheus-jiosaavn", dest=mod_path):
        return False
    _ensure_module_init()

    ok = is_installed()
    await _setup.ilog("✓ orpheusdl-jiosaavn установлен (логин не нужен)." if ok
                      else "✗ Модуль не определяется как установленный — смотри лог.",
                      "success" if ok else "error")
    return ok


@router.post("/api/soundcloud/install")
async def soundcloud_install():
    """Install/build Lucida (SoundCloud). Progress streams to the Setup console;
    the SC settings tab polls scEngineCheck and reacts to the WS
    'soundcloud_installed' on completion."""
    async def _do():
        await _install_soundcloud_component()
    asyncio.create_task(_do())
    return {"ok": True, "msg": "Installing Lucida — watch Setup log"}


# ── gamdl deps ────────────────────────────────────────────────────────────────

@router.post("/api/fix-gamdl-deps")
async def fix_gamdl_deps():
    async def _fix():
        await _setup.ilog("🔧 Fixing gamdl dependencies…", "info")
        rc1, o1 = await _setup.irun([sys.executable, "-m", "pip", "install",
                                      "protobuf>=4.21.0", "--upgrade",
                                      "--break-system-packages", "-q"], timeout=900)
        if rc1 == 0:
            await _setup.ilog("   ✓ protobuf upgraded", "success")
        else:
            await _setup.ilog(f"   ✗ protobuf upgrade failed: {o1[:100]}", "error")
        # pywidevine пинится (25.09.2026, аудит): без пина «--upgrade» тянул
        # последний мажор, а пин construct рядом — детерминированная пара из
        # requirements.lock (1.9.0). Один клик не должен уносить движок вдаль.
        rc2, o2 = await _setup.irun([sys.executable, "-m", "pip", "install",
                                      "pywidevine==1.9.0", "--upgrade",
                                      "--break-system-packages", "-q"], timeout=900)
        if rc2 == 0:
            await _setup.ilog("   ✓ pywidevine upgraded", "success")
        else:
            await _setup.ilog(f"   ✗ pywidevine failed: {o2[:100]}", "error")

        # ── construct: пин, без которого Apple перестаёт качать целиком ──────
        #
        # `pywidevine/device.py` пишет `Const(Int8ub, 2)`. Этот порядок аргументов
        # принимает ТОЛЬКО construct 2.8.8 — замерено перебором версий 22.08.2026:
        # 2.8.22, 2.9.45 и вся ветка 2.10.x поднимают
        # `TypeError: subcon should be a Construct field`. Правильный для них
        # порядок — `Const(2, Int8ub)`, но чинить чужой пакет мы не будем.
        # Сам pywidevine пин не объявляет: 2.8.8 приезжает транзитивно от pymp4.
        #
        # Цена промаха несоразмерна: pywidevine импортируется на уровне модуля
        # всеми Apple-путями (gamdl, локальный враппер), поэтому кривой construct
        # убивает ВСЕ загрузки Apple на этапе BOOT — до единого сетевого запроса.
        # Именно так 22.08 человек получил три одинаковых трейсбека подряд.
        #
        # `--no-deps` обязателен: без него pip тянет за construct зависимости и
        # может снова сдвинуть версию, ради которой всё и делается.
        #
        # ВОССТАНОВЛЕНО 23.08.2026. Этот блок уже был здесь в 3.6.3 (89487d7) и
        # исчез в 30bfb0b: правка писалась поверх устаревшей копии файла и снесла
        # главную правку релиза заодно со своей целью. На этот раз покрыто
        # tests/test_fix_deps.py — тест читает ИСХОДНИК этой функции, поэтому
        # следующая такая запись упадёт, а не уедет в релиз молча.
        rc3, o3 = await _setup.irun([sys.executable, "-m", "pip", "install",
                                      "construct==2.8.8", "--no-deps",
                                      "--force-reinstall",
                                      "--break-system-packages", "-q"], timeout=900)
        if rc3 == 0:
            await _setup.ilog("   ✓ construct закреплён на 2.8.8 (нужен pywidevine)", "success")
        else:
            await _setup.ilog(f"   ✗ construct pin failed: {o3[:100]}", "error")

        # Проверка, которая МОЖЕТ провалиться: импорт, а не наличие файла.
        rc4, o4 = await _setup.irun([sys.executable, "-c",
            "from pywidevine.device import Device; print('WVD_IMPORT_OK')"], timeout=120)
        if rc4 == 0 and "WVD_IMPORT_OK" in (o4 or ""):
            await _setup.ilog("   ✓ pywidevine импортируется — Apple сможет качать", "success")
        else:
            await _setup.ilog("   ✗ pywidevine НЕ импортируется — загрузки Apple упадут "
                              f"на старте: {(o4 or '')[-160:]}", "error")
        rc_v, verify_out = await _setup.irun([sys.executable, "-c",
            "from gamdl.downloader import Downloader; print('gamdl OK')"], timeout=120)
        if rc_v == 0:
            await _setup.ilog("✅ gamdl imports OK — ready to download!", "success")
            if _broadcast:
                await _broadcast({"type": "gamdl_deps_fixed"})
        else:
            await _setup.ilog("✗ Still failing. Try: pip install gamdl --force-reinstall",
                               "error")
    asyncio.create_task(_fix())
    return {"ok": True}


# ── Self-update ───────────────────────────────────────────────────────────────

def _app_version() -> str:
    """Installed Ripster RELEASE tag (app.RELEASE_VERSION, e.g. '1.0.6') — this is
    what the self-updater compares against GitHub release tags. Falls back to the
    internal APP_VERSION, then 0.0.0. Read lazily to avoid a circular import at
    module load (app.py imports this routes module)."""
    try:
        import app as _app_mod
        return getattr(_app_mod, "RELEASE_VERSION", None) \
            or getattr(_app_mod, "APP_VERSION", "0.0.0")
    except Exception:
        return "0.0.0"


@router.get("/api/update/check")
async def update_check():
    """Is a newer Ripster release available on GitHub? (repo: config `ripster-repo`)."""
    from ripster import updater
    return await updater.check_for_update(_cfg, _app_version())


@router.post("/api/update/apply")
async def update_apply():
    """Pull new source (git), reconcile pinned pip deps, verify the tree imports.
    Heavy deps + user data untouched. On success the NEW code is already on disk —
    we then EXIT this server so the stale (old-version) process can't survive: the
    bundled headless server keeps running after the window is closed, and the
    launcher would otherwise re-attach to it on reopen → 'update did nothing'.
    Killing it means the launcher respawns (window open) or the user's reopen starts
    fresh — either way loading the new version. Heavy deps/user data untouched."""
    from ripster import updater
    res = await updater.apply_update(_cfg, _base_dir)
    if res.get("ok"):
        import threading, time as _t
        def _bye():
            _t.sleep(3.0)          # let the HTTP response reach the UI first
            _respawn_detached()    # guarantee a successor regardless of launcher state
            print(f"[lifecycle] pid={os.getpid()} exit for self-update (setup.py:2381)", flush=True)
            os._exit(0)            # overlay already wrote new code → fresh start = new version
        threading.Thread(target=_bye, daemon=True).start()
    return res


def _respawn_detached() -> bool:
    """Spawn a fresh, WINDOWLESS, detached server before this process exits — so a
    restart no longer depends on the launcher respawning us. The launcher only
    respawns a server it OWNS; when it merely ATTACHED to an already-running server
    (multiple Ripster.exe instances, or the owner launcher having died) nothing
    brings the server back after os._exit → the window hangs on a dead page. A
    self-spawned successor grabs the port regardless; a duelling launcher respawn
    just loses the bind and exits silently. CREATE_NO_WINDOW keeps it windowless,
    so this does NOT reintroduce the old 'cmd windows keep popping' flash."""
    try:
        import subprocess
        env   = {**os.environ, "RIPSTER_IS_RESTART": "1"}
        flags = 0
        if os.name == "nt":
            # Без DETACHED_PROCESS: он отменяет CREATE_NO_WINDOW, и настоящий
            # python.exe за перенаправителем венва открывает видимую консоль.
            # Подробно — app.py::_spawn_restart.
            flags = (subprocess.CREATE_NEW_PROCESS_GROUP
                     | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        subprocess.Popen([sys.executable, str(_base_dir / "app.py")],
                         cwd=str(_base_dir), env=env, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


# ── Log / restart ─────────────────────────────────────────────────────────────

@router.get("/api/install-log")
async def get_install_log():
    return _setup.install_log


@router.post("/api/restart")
async def restart_app():
    import threading

    def _do():
        import time
        time.sleep(1.5)
        # When started by the standalone launcher (Ripster.exe / ripster_launcher),
        # that process SUPERVISES us: a clean exit makes it respawn the server
        # WINDOWLESS. os.execv must NOT be used there — on Windows it spawns a fresh
        # console-subsystem python WITHOUT the no-window flag, flashing a cmd window
        # every restart, and races the launcher's respawn (the "cmd windows keep
        # popping" bug). Outside the launcher (dev `python app.py`), os.execv is
        # correct — it re-execs in the existing console.
        if os.environ.get("RIPSTER_LAUNCHER") == "1":
            _respawn_detached()    # don't rely on the launcher (it may have only attached)
            print(f"[lifecycle] pid={os.getpid()} exit for self-update (setup.py:2437)", flush=True)
            os._exit(0)
        elif os.name == "nt":
            # os.execv on Windows re-execs in a NEW console-subsystem process WITHOUT
            # the no-window flag → a cmd window pops. Use the windowless detached
            # respawn instead (same successor mechanism as the launcher path).
            _respawn_detached()
            print(f"[lifecycle] pid={os.getpid()} exit for self-update (setup.py:2443)", flush=True)
            os._exit(0)
        else:
            os.execv(sys.executable, [sys.executable] + sys.argv)

    threading.Thread(target=_do, daemon=True).start()
    return {"ok": True}


# ── Обзор аккаунтов: страны, часовые пояса, ранняя доступность ────────────────
# Владелец не видел, работает ли учётка, из какой она СТРАНЫ и какой ЧАСОВОЙ ПОЯС
# — а на этом держится стратегия ранней доступности (НЗ-Tidal ловит пятницу на
# полсуток раньше US-Apple). Этот обзор показывает по каждому сервису страну,
# местное время и НАСКОЛЬКО раньше он входит в новый день.
_COUNTRY_TZ = {
    "KI": ("Pacific/Kiritimati", "Кирибати", "🇰🇮"),
    "NZ": ("Pacific/Auckland", "Новая Зеландия", "🇳🇿"),
    "TO": ("Pacific/Tongatapu", "Тонга", "🇹🇴"),
    "WS": ("Pacific/Apia", "Самоа", "🇼🇸"),
    "FJ": ("Pacific/Fiji", "Фиджи", "🇫🇯"),
    "AU": ("Australia/Sydney", "Австралия", "🇦🇺"),
    "JP": ("Asia/Tokyo", "Япония", "🇯🇵"),
    "KR": ("Asia/Seoul", "Корея", "🇰🇷"),
    "CN": ("Asia/Shanghai", "Китай", "🇨🇳"),
    "SG": ("Asia/Singapore", "Сингапур", "🇸🇬"),
    "AE": ("Asia/Dubai", "ОАЭ", "🇦🇪"),
    "IN": ("Asia/Kolkata", "Индия", "🇮🇳"),
    "IL": ("Asia/Jerusalem", "Израиль", "🇮🇱"),
    "TR": ("Europe/Istanbul", "Турция", "🇹🇷"),
    "RU": ("Europe/Moscow", "Россия", "🇷🇺"),
    "ZA": ("Africa/Johannesburg", "ЮАР", "🇿🇦"),
    "DE": ("Europe/Berlin", "Германия", "🇩🇪"),
    "AT": ("Europe/Vienna", "Австрия", "🇦🇹"),
    "CH": ("Europe/Zurich", "Швейцария", "🇨🇭"),
    "FR": ("Europe/Paris", "Франция", "🇫🇷"),
    "IT": ("Europe/Rome", "Италия", "🇮🇹"),
    "ES": ("Europe/Madrid", "Испания", "🇪🇸"),
    "PT": ("Europe/Lisbon", "Португалия", "🇵🇹"),
    "NL": ("Europe/Amsterdam", "Нидерланды", "🇳🇱"),
    "BE": ("Europe/Brussels", "Бельгия", "🇧🇪"),
    "IE": ("Europe/Dublin", "Ирландия", "🇮🇪"),
    "GB": ("Europe/London", "Великобритания", "🇬🇧"),
    "SE": ("Europe/Stockholm", "Швеция", "🇸🇪"),
    "NO": ("Europe/Oslo", "Норвегия", "🇳🇴"),
    "DK": ("Europe/Copenhagen", "Дания", "🇩🇰"),
    "FI": ("Europe/Helsinki", "Финляндия", "🇫🇮"),
    "PL": ("Europe/Warsaw", "Польша", "🇵🇱"),
    "CZ": ("Europe/Prague", "Чехия", "🇨🇿"),
    "HU": ("Europe/Budapest", "Венгрия", "🇭🇺"),
    "GR": ("Europe/Athens", "Греция", "🇬🇷"),
    "BG": ("Europe/Sofia", "Болгария", "🇧🇬"),
    "RO": ("Europe/Bucharest", "Румыния", "🇷🇴"),
    "UA": ("Europe/Kyiv", "Украина", "🇺🇦"),
    "RS": ("Europe/Belgrade", "Сербия", "🇷🇸"),
    "BR": ("America/Sao_Paulo", "Бразилия", "🇧🇷"),
    "AR": ("America/Argentina/Buenos_Aires", "Аргентина", "🇦🇷"),
    "MX": ("America/Mexico_City", "Мексика", "🇲🇽"),
    "US": ("America/New_York", "США", "🇺🇸"),
    "CA": ("America/Toronto", "Канада", "🇨🇦"),
}


def _country_info(cc: str, reason: str = "") -> dict:
    """Страна и часовой пояс — ДВА независимых факта.

    Раньше они были склеены в один: клиент помечал строку «страна не
    определена», если не посчитан offset (auth_ui.js: `known = a.offset !=
    null`), а offset не считывался без IANA-базы на Windows. В итоге реально
    известная страна (CA у Apple, NZ у Tidal) уходила с панели из-за сбоя
    совсем другого шага. Здесь страна пишется ВСЕГДА, когда она известна, —
    часовые данные её не перекрывают.
    """
    from datetime import datetime, timezone as _tz
    cc = (cc or "").strip().upper()
    tz, name, flag = _COUNTRY_TZ.get(cc, (None, cc or "?", "🏳"))
    off_h, local = None, ""
    if tz:
        try:
            from zoneinfo import ZoneInfo
            now = datetime.now(ZoneInfo(tz))
            off_h = now.utcoffset().total_seconds() / 3600.0
            local = now.strftime("%a %H:%M")
        except Exception:                                               # noqa: BLE001
            # База таймзон недоступна (нет tzdata) — это ПРОБЕЛ В ПОЯСЕ, а не
            # в стране. Честно говорим о поясе, страну сохраняем.
            pass
    # Название страны НЕ отдаём: раньше оно уезжало по-русски и в английском
    # интерфейсе так и оставалось русским. Сервер отдаёт код и флаг, название
    # подставляет клиент по ключу cc.<КОД>.
    return {"country": cc, "flag": flag,
            "timezone": tz or "", "offset": off_h, "local_time": local,
            "tz_known": off_h is not None,
            "country_known": bool(cc),
            "country_reason": "" if cc else (reason or "unknown"),
            "tz_reason": "" if (not tz or off_h is not None) else "tz_unavailable"}


def _breakdown(slots: list[dict]) -> dict:
    from ripster import account_country as _ac
    return _ac.breakdown(slots)


def _schedule_country_heal(rows: list[dict]) -> None:
    """Кто показан «без страны» — того переспросить в фоне.

    Обзор читает только кэш (иначе он не дешёвый), поэтому без этого шага
    «не определено» прилипало до ручного «Проверить». Сети здесь нет: потоковая
    задачка догонит её сама, а следующий заход покажет уже измеренное.
    """
    from ripster import account_country as _ac
    for o in rows:
        svc = o.get("service") or ""
        try:
            _ac.schedule_heal(svc, o.get("slots") or [])
        except Exception as e:                              # noqa: BLE001
            # Один неудачный план не должен портить весь ответ.
            print(f"[accounts] план починки {svc} не состоялся: {e!r}", flush=True)


@router.get("/api/accounts/overview")
async def accounts_overview():
    """Единый обзор всех учёток: страна, часовой пояс, местное время, кто раньше
    входит в новый день (ранняя доступность). Дёшево — только из config, без
    сетевых запросов. Срок подписки/детальный статус — в валидации каждого сервиса."""
    from ripster import wrapper_pool as _pool

    def _has(k):
        v = _cfg.get(k)
        return bool(v.strip()) if isinstance(v, str) else bool(v)

    def _sub(svc: str) -> dict:
        """Срок подписки, запомненный последней пробой /api/test-auth/<svc>."""
        active = _cfg.get(f"{svc}-sub-active")
        end = _cfg.get(f"{svc}-sub-end") or ""
        if not end:
            return {"sub_end": "", "sub_days_left": None, "sub_active": active,
                    "checked_at": _cfg.get(f"{svc}-checked-at")}
        dl = _cfg.get(f"{svc}-sub-days-left")
        # Дни считаем от СЕГОДНЯ, а не берём число из кэша: оно было верным в
        # день проверки и с тех пор тихо устарело бы ровно на столько же дней.
        try:
            from datetime import date as _date
            y, m, d = (int(x) for x in str(end)[:10].split("-"))
            dl = (_date(y, m, d) - _date.today()).days
        except Exception:
            dl = dl if isinstance(dl, int) else None
        return {"sub_end": str(end)[:10], "sub_days_left": dl, "sub_active": active,
                "checked_at": _cfg.get(f"{svc}-checked-at")}

    def _pool_n(svc: str) -> int:
        """Сколько учёток у сервиса: основная + пул <svc>-accounts.

        Раньше всем, кроме Apple, проставлялась единица, и Deezer с двумя
        аккаунтами выглядел как один. Считаем честно."""
        extra = _cfg.get(f"{svc}-accounts")
        return 1 + (len(extra) if isinstance(extra, (list, tuple)) else 0)

    def _measured_slots(svc: str) -> list[dict]:
        """Страна, тариф и срок КАЖДОГО слота — из того, что уже измерено.

        Раньше эти поля заполняла только ручная проба `/api/test-auth/<svc>`, и
        то лишь для основной учётки: у пула страна была неизвестна в принципе
        («пул хранит логин/ARL, но не страну»), а срок подписки показывался
        ровно у одного сервиса — того, где владелец однажды нажал кнопку.
        Отсюда и ощущение, что даты со странами «пропали»: их и не было почти
        нигде.

        Теперь сторож здоровья опрашивает все слоты и складывает ответ рядом с
        конфигом, так что здесь достаточно прочитать кэш. Сети не касаемся —
        обзор обязан оставаться дешёвым.

        Apple и Tidal раньше в этот список не входили вовсе: у Tidal страна по
        слотам измеряется (4 учётки — NZ, NO, GB, BR), у Apple витрина подписки
        лежит в `slot_countries.json`. Панель про это не знала и показывала
        одну строку на сервис.
        """
        from ripster import account_country as _ac
        return _ac.slots(_cfg, svc)

    def _tier_info(svc: str, slots: list[dict], row: dict) -> dict:
        """Тариф учётки и ПОТОЛОК качества, который он покупает.

        Маппинг тариф→потолок живёт на сервере (`ripster/quality_tiers.py`,
        рядом с движками), а не в UI: две независимые оценки разъезжаются на
        первом же изменении тарифной сетки. Источник тарифа — пробы
        /api/test-auth/<svc> (запоминаются сюда же: `<svc>-tier`) и измеренные
        план-кэши сторожа здоровья.

        Честность: истёкшая или мёртвая учётка читается СЛОМАННОЙ, а не старым
        тарифом. Показать «Go+» на аккаунте, у которого подписка кончилась
        вчера, — обещание AAC 256, которого никто не получит.
        """
        from ripster import quality_tiers as _qt
        dl = row.get("sub_days_left")
        # Прошедшая дата сама по себе тариф не прячет: у автопродлеваемых подписок
        # end_date показывает прошлый период, а учётка отдаёт lossless сейчас.
        # Прячем как «истёкший» только при ЖИВОМ отказе (sub_active=False) или
        # когда дата прошла И качать нечем (eligible/lossless/hires пусты). Живой
        # сигнал сильнее арифметики по дате (владелец 23.10.2026).
        _any_live_slot = any(
            s.get("alive") is not False
            and (s.get("eligible") or s.get("lossless") or s.get("hires"))
            and not s.get("expired")
            for s in (slots or [])
        )
        _eligible = bool(row.get("eligible") or row.get("lossless") or row.get("hires") or _any_live_slot)
        if not _any_live_slot and (row.get("sub_active") is False or (isinstance(dl, int) and dl < 0 and not _eligible)):
            return {"tier": "", "ceiling": None, "tier_hidden": "expired"}
        alive = [s.get("alive") for s in slots if s.get("alive") is not None]
        if alive and all(a is False for a in alive):
            return {"tier": "", "ceiling": None, "tier_hidden": "dead"}
        tier = str(_cfg.get(f"{svc}-tier") or "").strip()
        # Ручной пробы основной учётки могло и не быть — тогда говорим планом
        # измеренного слота. Первым живым: мёртвый «Family» не обещает FLAC.
        if not tier:
            for s in slots:
                p = str(s.get("plan") or "").strip()
                if p and s.get("alive") is not False:
                    tier = p
                    break
            else:
                for s in slots:
                    p = str(s.get("plan") or "").strip()
                    if p:
                        tier = p
                        break
        flags: dict = {}
        for f in ("lossless", "hires"):
            v = _cfg.get(f"{svc}-{f}")
            if isinstance(v, bool):
                flags[f] = v
        q = str(_cfg.get(f"{svc}-quality") or "").strip()
        if q:
            flags["quality"] = q
        if isinstance(row.get("sub_active"), bool):
            flags["sub_active"] = row["sub_active"]
        # Замеренные флаги слотов подмешиваются ТОЛЬКО к тем слотам, чей тариф на
        # строке и показан. Пул владельца SoundCloud — «free», «free», «Go+»:
        # строка с надписью «тариф free» и потолком «AAC 256» обещала бы то, чего
        # эта учётка не покупает. Проба `svc-tier` описывает одну (основную)
        # учётку — ей про потолок пула молчать вообще нечем.
        # Что умеет каждый слот — честно показано деревом под строкой.
        if not str(_cfg.get(f"{svc}-tier") or "").strip():
            same = [s for s in slots if str(s.get("plan") or "").strip() == tier] or slots
            meas = [s.get("lossless") for s in same if isinstance(s.get("lossless"), bool)]
            if meas:
                flags["lossless"] = bool(flags.get("lossless")) or any(meas)
                if svc == "soundcloud":  # у слота lossless — это и есть go_plus
                    flags["go_plus"] = any(meas)
        return {"tier": tier, "ceiling": _qt.ceiling(svc, tier, flags)}

    def _entry(svc, label, configured, accounts, cc, reason: str = ""):
        # Страну мы знали только у ОСНОВНОЙ учётки: пул хранит логин/ARL, а у
        # пулового аккаунта она вполне может быть другой — на этом и держится
        # ранняя доступность. Помечаем, чтобы панель не выдавала страну
        # основной за страну всего пула.
        slots = _measured_slots(svc)
        row = {"service": svc, "label": label, "configured": configured,
               "accounts": accounts,
               "country_is_primary_only": accounts > 1,
               **_country_info(cc, reason), **_sub(svc)}
        if slots:
            row["slots"] = slots
            # Разбивка ПО АККАУНТАМ: страны различаются — это и есть ответ на
            # вопрос «где релиз появится раньше».
            bd = _breakdown(slots)
            row.update(bd)
            # Страна пула перестала быть загадкой: если измерены все слоты,
            # оговорка «только основная» больше не нужна.
            row["country_is_primary_only"] = any(
                not s.get("country_known") for s in slots) or bd["varies"]
            # Срок берём ближайший из тех, что известны: именно он наступит
            # первым и именно о нём стоит предупредить.
            ends = sorted(s["sub_end"] for s in slots if s.get("sub_end"))
            if ends and not row.get("sub_end"):
                row.update(_sub_from_date(ends[0]))
            _dl0 = row.get("sub_days_left")
            if row.get("sub_active") is False or (isinstance(_dl0, int) and _dl0 < 0):
                _live_ends = sorted(
                    s["sub_end"] for s in slots
                    if s.get("sub_end") and s.get("alive") is not False
                    and (s.get("eligible") or s.get("lossless") or s.get("hires"))
                    and not s.get("expired")
                )
                if _live_ends:
                    from datetime import date as _dt_date
                    _today = _dt_date.today().isoformat()
                    _future = [d for d in _live_ends if d >= _today]
                    _pick = _future[0] if _future else _live_ends[-1]
                    row.update(_sub_from_date(_pick))
                    row["sub_active"] = True
        # Тариф и потолок — после всего, что влияет на срок подписки:
        # истёкшая должна погасить тариф, а не показывать его по инерции.
        row.update(_tier_info(svc, slots, row))
        return row

    def _sub_from_date(end: str) -> dict:
        """Пересчёт «сколько осталось» от СЕГОДНЯ — кэшированное число дней
        устарело бы ровно на столько же дней, сколько пролежало."""
        try:
            from datetime import date as _date
            y, m, d = (int(x) for x in str(end)[:10].split("-"))
            return {"sub_end": str(end)[:10], "sub_days_left": (_date(y, m, d) - _date.today()).days}
        except Exception:
            return {"sub_end": str(end)[:10], "sub_days_left": None}

    out = []

    # Apple — страна ПО ПРОБЕ, если она была: config `storefront` это то, что
    # человек вписал, а /v1/me/storefront отвечает, где учётка на самом деле
    # (у владельца было записано US, а аккаунт оказался CA).
    #
    # «us» в конце — молчаливая выдумка: на свежей установке без пробы панель
    # показала бы «США», которых нет. Неверная страна стоит дороже честного
    # «не знаю»: под «us» мы будем ждать релиз, который уже вышел в НЗ.
    apple_cc = (_cfg.get("apple-country") or "").upper()
    pool_n = len(_pool._configured_accounts(_cfg)) if hasattr(_pool, "_configured_accounts") else 1
    out.append(_entry("apple", "Apple Music", True, pool_n, apple_cc,
                      "" if apple_cc else "never_probe"))

    # Tidal — страна автоопределяется из аккаунта (tidal-country), ключевой для НЗ-форы
    if _has("tidal-token") or _has("tidal-country"):
        t_cc = _cfg.get("tidal-country") or ""
        out.append(_entry("tidal", "Tidal", _has("tidal-token"), _pool_n("tidal"),
                          t_cc, "" if t_cc else "never_probe"))

    # Остальные: страну кладёт проба сервиса в <svc>-country (см.
    # routes/auth.py:_remember_probe). Пока человек ни разу не жал «проверить»,
    # страна честно неизвестна — выдумывать её неоткуда.
    if _has("deezer-arl"):
        d_cc = _cfg.get("deezer-country") or ""
        out.append(_entry("deezer", "Deezer", True, _pool_n("deezer"),
                          d_cc, "" if d_cc else "never_probe"))
    if _has("qobuz-auth-token") or (_has("qobuz-email") and _has("qobuz-password")):
        q_cc = _cfg.get("qobuz-country") or ""
        out.append(_entry("qobuz", "Qobuz", True, _pool_n("qobuz"),
                          q_cc, "" if q_cc else "never_probe"))
    if _has("spotify-client-id") or _has("spotify-sp-dc"):
        # У Spotify страна аккаунта в профиле НЕ отдаётся — есть только market
        # запроса. Раньше под ним подсовывали витрину, и панель врала.
        s_cc = _cfg.get("spotify-country") or ""
        out.append(_entry("spotify", "Spotify", True, _pool_n("spotify"),
                          s_cc, "" if s_cc else "no_country_field"))
    if _has("soundcloud-oauth-token"):
        sc_cc = _cfg.get("soundcloud-country") or ""
        out.append(_entry("soundcloud", "SoundCloud", True, _pool_n("soundcloud"),
                          sc_cc, "" if sc_cc else "never_probe"))

    # ранняя доступность: чем больше offset, тем раньше входит в новый день.
    # Считаем ПО КАЖДОМУ аккаунту, а не только по основной учётке сервиса:
    # смысл панели в том, что релиз выходит в НЗ на полсуток раньше Европы, и
    # ловить его должен конкретный слот, а не «Tidal вообще».
    candidates = []
    for o in out:
        if o.get("offset") is not None:
            candidates.append({"service": o["service"], "label": o["label"],
                               "flag": o["flag"], "country": o["country"],
                               "offset": o["offset"], "slot": None})
        for s in o.get("slots") or []:
            ci = _country_info(s.get("country") or "")
            if ci["offset"] is not None:
                # Метка обязательно с именем сервиса: «NO 201044403» без слова
                # Tidal — загадка, а подсказка должна говорить, КАКОЙ слот КАКОГО
                # сервиса входит в новый день первым.
                candidates.append({"service": o["service"], "label": o["label"],
                                   "account": s.get("label") or "",
                                   "flag": ci["flag"], "country": ci["country"],
                                   "offset": ci["offset"], "slot": s.get("slot")})
    candidates.sort(key=lambda c: c["offset"], reverse=True)
    seen: set = set()
    for i, c in enumerate(candidates):
        if c["slot"] is None:
            if c["service"] in seen:
                continue
            o = next((x for x in out if x["service"] == c["service"]), None)
            if o is not None:
                o["early_rank"] = i + 1
            seen.add(c["service"])
    earliest = candidates[0] if candidates else None
    apple_off = next((o["offset"] for o in out if o["service"] == "apple"
                      and o["offset"] is not None), None)
    # Подсказку отдаём РАЗОБРАННОЙ, а не готовой фразой: собранный на сервере
    # русский текст нельзя перевести на клиенте, он так и приезжал русским в
    # английский интерфейс. Здесь — только числа и коды, фраза собирается из
    # ключа s.acc_hint.
    hint = None
    if earliest and apple_off is not None and earliest["offset"] > apple_off:
        hint = {"flag": earliest["flag"], "label": earliest["label"],
                "account": earliest.get("account") or "",
                "country": earliest["country"],
                "hours": round(earliest["offset"] - apple_off),
                "vs": "Apple", "service": earliest["service"],
                "slot": earliest["slot"]}
    _schedule_country_heal(out)
    return {"ok": True, "accounts": out,
            "earliest": earliest["service"] if earliest else None, "hint": hint}
