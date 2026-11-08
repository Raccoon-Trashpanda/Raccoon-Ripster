"""Вход в Deezer по логину и паролю → ARL.

Зачем: пул учёток Deezer пополнялся только вставкой cookie `arl` из DevTools.
Для одного аккаунта это терпимо, для десятков — нет. Владелец присылает пары
«логин/пароль», сервер сам входит и забирает ARL.

КАК (тот же путь, которым ходит страница входа deezer.com):
  1. GET /login — сервер заводит гостевую сессию и кладёт свои куки.
  2. gw-light.php `deezer.getUserData` — отдаёт одноразовый `checkFormLogin`.
  3. POST ajax/action.php `type=login` с mail/password/checkFormLogin.
  4. Успех — cookie `arl`; подтверждаем её вторым `deezer.getUserData`.

Пароль и ARL никуда не пишутся и не возвращаются наружу: результат — только
исход и метаданные учётки. Клиент — СВОЙ на каждую пару, а не общий: общий
держит куки уровня клиента, и вторая учётка получила бы сессию первой
(ровно эта ошибка была в проверке ARL 04.09.2026, см. deezer_accounts.py).
"""
from __future__ import annotations

import re

_LOGIN_PAGE = "https://www.deezer.com/login"
_GW = "https://www.deezer.com/ajax/gw-light.php"
_ACTION = "https://www.deezer.com/ajax/action.php"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

MAX_ACCOUNTS = 20

_EMAIL_HINT = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _new_client():
    """httpx-клиент под одну учётку. Вынесен отдельно, чтобы тесты подменяли
    его целиком и наружу не уходило ни одного живого запроса."""
    import httpx
    return httpx.AsyncClient(
        follow_redirects=True,
        timeout=30,
        headers={"User-Agent": _UA,
                 "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"},
    )


def mask_login(login: str) -> str:
    """Логин для отчёта: владельцу хватает узнать строку, но не скопировать
    весь список из ответа API. Почтовый домен оставляем — по нему аккаунты и
    различаются."""
    s = (login or "").strip()
    if "@" in s:
        name, _, dom = s.partition("@")
        return (name[:2] + "…@" + dom) if len(name) > 2 else ("…@" + dom)
    return (s[:2] + "…") if len(s) > 2 else s


def _arl_cookie(c) -> str:
    """ARL из банки клиента. `cookies.get("arl")` бросает CookieConflict, если
    имя встречается у двух доменов, — а нам нужен просто непустой ARL."""
    try:
        for ck in c.cookies.jar:
            if ck.name == "arl" and ck.value:
                return str(ck.value).strip()
    except Exception:                                           # noqa: BLE001
        pass
    try:
        return str(c.cookies.get("arl") or "").strip()
    except Exception:                                           # noqa: BLE001
        return ""


def _split_logins(raw) -> list[str]:
    out = []
    for ln in str(raw or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = ln.strip()
        if s:
            out.append(s)
    return out


def _split_passwords(raw) -> list[str]:
    """Пароли режем ТОЛЬКО по переводу строки: пробел внутри или по краям
    может быть частью пароля, и молчаливая обрезка превратила бы рабочий
    пароль в неверный. Пустые строки выбрасываем — пароль из них не собрать."""
    out = []
    for ln in str(raw or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if ln.strip():
            out.append(ln)
    return out


def parse_pairs(logins_raw, passwords_raw) -> tuple[list[tuple[str, str]] | None, dict | None]:
    """Строки → пары «логин/пароль». Порядок строк — порядок входа.

    Ошибка вместо догадки: если строк не поровну, неясно, какой пароль к
    какому логину относится, и подставлять «похожий» — значит гадать над
    чужими паролями.
    """
    logins = _split_logins(logins_raw)
    passwords = _split_passwords(passwords_raw)
    if not logins or not passwords:
        return None, {"ok": False, "msg_key": "err.deezer_login_fields",
                      "msg": "Нужны логин и пароль — по одному в строке.",
                      "params": {}}
    if len(logins) != len(passwords):
        return None, {"ok": False, "msg_key": "err.deezer_login_mismatch",
                      "msg": (f"Логинов {len(logins)}, паролей {len(passwords)}. "
                              "Строки должны идти в одинаковом порядке и количестве."),
                      "params": {"logins": len(logins), "passwords": len(passwords)}}
    if len(logins) > MAX_ACCOUNTS:
        return None, {"ok": False, "msg_key": "err.deezer_login_too_many",
                      "msg": f"За один раз не больше {MAX_ACCOUNTS} аккаунтов.",
                      "params": {"max": MAX_ACCOUNTS}}
    return list(zip(logins, passwords)), None


async def login(mail: str, password: str) -> dict:
    """Войти в Deezer и вернуть ARL.

    Успех: {"ok": True, "arl": …, "info": {country, plan, …}, "verified": bool}.
    Отказ: {"ok": False, "msg": …, "msg_key": …}. Пароль не возвращается и не
    попадает в текст ошибки ни при каком исходе.
    """
    mail = (mail or "").strip()
    password = password or ""
    if not mail or not password:
        return {"ok": False, "msg_key": "err.deezer_login_fields",
                "msg": "Нужны логин и пароль."}
    if not _EMAIL_HINT.match(mail):
        # Deezer входит по почте; «логин без @» — почти всегда опечатка или
        # строка не на своём месте. Говорим об этом до запроса к сервису.
        return {"ok": False, "msg_key": "err.deezer_login_bad_mail",
                "msg": f"«{mask_login(mail)}» не похоже на почту аккаунта Deezer."}

    try:
        async with _new_client() as c:
            # Гостевая страница не обязательна для getUserData, но именно она
            # даёт полный набор кук (`sid` и т.п.), с которым форма входа
            # выглядит для Deezer обычным браузером.
            try:
                await c.get(_LOGIN_PAGE)
            except Exception:                                   # noqa: BLE001
                pass

            try:
                r = await c.post(
                    _GW,
                    params={"api_version": "1.0", "input": "3",
                            "api_token": "", "method": "deezer.getUserData"},
                    json={})
            except Exception as e:                              # noqa: BLE001
                return {"ok": False, "msg_key": "err.deezer_login_network",
                        "msg": f"Deezer не ответил ({type(e).__name__})."}
            if r.status_code != 200:
                return {"ok": False, "msg_key": "err.deezer_login_network",
                        "msg": f"Deezer не ответил (HTTP {r.status_code})."}
            try:
                guest = (r.json() or {}).get("results") or {}
            except Exception:                                   # noqa: BLE001
                guest = {}
            check_form = str(guest.get("checkFormLogin") or "").strip()
            if not check_form:
                return {"ok": False, "msg_key": "err.deezer_login_no_form",
                        "msg": "Deezer не выдал форму входа — повтори позже."}

            try:
                r = await c.post(
                    _ACTION,
                    data={"type": "login", "mail": mail, "password": password,
                          "checkFormLogin": check_form, "reCaptchaToken": ""},
                    headers={"Content-Type":
                             "application/x-www-form-urlencoded; charset=UTF-8",
                             "X-Requested-With": "XMLHttpRequest",
                             "Origin": "https://www.deezer.com",
                             "Referer": _LOGIN_PAGE})
            except Exception as e:                              # noqa: BLE001
                return {"ok": False, "msg_key": "err.deezer_login_network",
                        "msg": f"Deezer не ответил ({type(e).__name__})."}

            text = (r.text or "").strip().lower()
            arl = _arl_cookie(c)
            if not arl:
                if "captcha" in text:
                    return {"ok": False, "msg_key": "err.deezer_login_captcha",
                            "msg": ("Deezer потребовал капчу. Этот вход не умеет её "
                                    "проходить — войди через браузер (🔐 Войти в Deezer) "
                                    "или повтори позже.")}
                if r.status_code != 200:
                    return {"ok": False, "msg_key": "err.deezer_login_network",
                            "msg": f"Deezer отклонил запрос входа (HTTP {r.status_code})."}
                if text:
                    return {"ok": False, "msg_key": "err.deezer_login_rejected",
                            "msg": "Deezer отклонил логин или пароль."}
                return {"ok": False, "msg_key": "err.deezer_login_no_arl",
                        "msg": "Deezer не выдал ARL после входа."}
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "msg_key": "err.deezer_login_network",
                "msg": f"Вход не удался ({type(e).__name__})."}

    # Подтверждаем ARL тем же запросом, которым пользуется пул: вход мог
    # «пройти», но учётка способна оказаться в состоянии, где ARL не работает.
    # Сетевой сбой проверки — не приговор: ARL уже есть, отмечаем verified=False.
    try:
        from ripster import deezer_accounts as _accounts
        info = await _accounts.arl_info(arl, fresh=True)
    except Exception:                                           # noqa: BLE001
        info = {"alive": None, "unreachable": True, "reason": "проверка не прошла"}
    if info.get("alive") is False and not info.get("unreachable"):
        return {"ok": False, "msg_key": "err.deezer_login_dead_arl",
                "msg": f"Вход прошёл, но ARL не принят: {info.get('reason') or 'Deezer отказал'}."}
    return {"ok": True, "arl": arl, "mail": mail, "info": info,
            "verified": bool(info.get("alive"))}
