"""Периодический обход учёток: сам замечает, что что-то протухло.

Пробы живости в Ripster были для каждого сервиса, но запускались ТОЛЬКО по
нажатию кнопки в настройках. То есть обхода не существовало — существовала
ручная проверка. Цена этого видна на живом примере: 09.08.2026 у gamdl
кончилась подписка, и узнали мы об этом в момент падения загрузки, а не за две
недели, когда её ещё можно было продлить спокойно.

Что делает этот модуль:
  • раз в несколько часов обходит все настроенные учётки теми же пробами;
  • сравнивает с прошлым разом и сообщает владельцу ТОЛЬКО ИЗМЕНЕНИЯ;
  • отдельно предупреждает о подписках, которым осталось меньше двух недель.

Почему только изменения. Ежедневное «всё хорошо» люди перестают читать через
неделю, и настоящее «Deezer умер» тонет вместе с остальным. Сообщение приходит,
когда есть о чём сообщить.

Состояние лежит на диске: после перезапуска приложения молчание не должно
означать «ничего не менялось» — оно должно означать именно то, что было.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

_STATE = "dist/accounts_watch.json"
_PERIOD = 6 * 3600.0
_FIRST_DELAY = 180.0          # дать приложению подняться и не толкаться на старте
_EXPIRY_WARN_DAYS = 14


def _state_path(base_dir) -> Path:
    p = Path(base_dir) / _STATE
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load(base_dir) -> dict:
    try:
        return json.loads(_state_path(base_dir).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(base_dir, data: dict) -> None:
    try:
        _state_path(base_dir).write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    except Exception:
        pass


async def _survey() -> list[dict]:
    """Тот же обход, что и у ручки /api/accounts/survey — намеренно."""
    from ripster.routes.auth import accounts_survey
    res = await accounts_survey()
    return res.get("accounts") or []


def _svc_name(svc: str) -> str:
    """Человеческое имя службы для сообщения в бот.

    Технический ключ в тексте владельцу — загадка вместо новости:
    «apple_wrapper» не говорит ни что сломалось, ни куда идти чинить. Сам текст
    лежит в реестре `ripster/i18n.py` (ключи `svc.*`), а не здесь: в Ripster
    видимые человеку строки по месту не пишутся. Ключа нет — отдаём как есть,
    это лучше пустоты.
    """
    try:
        from ripster import i18n as _i18n
        key = f"svc.{svc}"
        if key in _i18n.FALLBACK:
            return _i18n.tr(key)
    except Exception:
        pass
    return svc


def _diff(old: dict, rows: list[dict]) -> list[str]:
    """Только изменения статуса. Первый прогон изменениями не считается."""
    msgs = []
    for r in rows:
        svc, ok = r["service"], bool(r["ok"])
        was = old.get(svc)
        if was is None:
            continue                      # первое знакомство — не новость
        if was.get("ok") != ok:
            if ok:
                msgs.append(f"✅ {_svc_name(svc)}: снова отвечает")
            else:
                msgs.append(f"🔴 {_svc_name(svc)}: перестал отвечать — {r.get('error') or 'без причины'}")
    return msgs


def _days_left(d: str) -> int | None:
    try:
        from datetime import date
        y, m, dd = (int(x) for x in str(d)[:10].split("-"))
        return (date(y, m, dd) - date.today()).days
    except Exception:
        return None


async def _expiring(config: dict) -> list[str]:
    """Подписки, которым осталось меньше двух недель.

    Раньше спрашивался ТОЛЬКО Deezer — и спрашивался не о том. Его
    `expiration_timestamp` это срок годности набора опций, а не дата окончания
    оплаты: 04.09.2026 три разные учётки вернули один и тот же момент, ровно
    15.00 суток от ответа. Предупреждение молчало лишь потому, что порог 14
    дней оказался чуть меньше этого окна; сдвинь Deezer окно до десяти — и
    владелец получил бы вечное «подписка кончается» на бесплатном аккаунте.
    Deezer настоящей даты не отдаёт, поэтому про него мы молчим честно.

    Qobuz даты отдаёт настоящие и разные по учёткам (28.09, 15.08, 14.10) —
    там предупреждать есть о чём, и там оно теперь и работает. Истёкшую
    подписку называем прямо: «истекла», а не «осталось −20 дней».
    """
    out: list[str] = []
    try:
        from ripster import qobuz_accounts as _qa
        for a in await _qa.survey(config):
            if not a.get("alive"):
                continue
            left = _days_left(a.get("expires") or "")
            if left is None:
                continue
            label = a.get("label") or "?"
            if left < 0:
                # Дата в прошлом ≠ «истекла». У автопродлеваемых подписок
                # `end_date` показывает конец ПРОШЛОГО оплаченного периода, а
                # качать учётка может прямо сейчас. Жмём на ЖИВУЮ возможность
                # (eligible/lossless/hires), а не на арифметику по дате — иначе
                # шлём владельцу ложное «истекла, исключена» по рабочей
                # продлённой учётке (владелец 23.10.2026). Настоящую потерю
                # доступа поймает eligible=False, и тогда предупреждение честно.
                if a.get("eligible") or a.get("lossless") or a.get("hires"):
                    continue
                out.append(f"🔴 Qobuz «{label}»: подписка истекла "
                           f"{str(a.get('expires'))[:10]} — учётка из перебора исключена")
            elif left <= _EXPIRY_WARN_DAYS:
                out.append(f"⏳ Qobuz «{label}»: подписка кончается "
                           f"{str(a.get('expires'))[:10]} (осталось {left} дн.)")
    except Exception:
        pass
    return out


def _bot_cfg_path(base_dir=None) -> Path:
    """tgbot/config.json приложения — от BASE_DIR, а не от CWD (как telemetry._bot_cfg)."""
    return (Path(base_dir) if base_dir else Path()) / "tgbot" / "config.json"


async def _default_notify(text: str, base_dir=None) -> None:
    """Сообщить владельцу в его бот.

    Отдельная функция, а не переиспользование telemetry.notify_owner_bot: тот
    шлёт отчёт об ошибке вместе с архивом, здесь нужен просто текст. Токен
    берём из tgbot/config.json — ключ там `bot_token`, а не `token` (на этом
    уже спотыкались).
    """
    import json as _j
    import urllib.parse as _up
    import urllib.request as _ur
    try:
        cfg = _j.loads(_bot_cfg_path(base_dir).read_text(encoding="utf-8-sig"))
        data = _up.urlencode({"chat_id": str(cfg["owner_id"]), "text": text,
                              "disable_web_page_preview": "true"}).encode()
        await asyncio.to_thread(
            _ur.urlopen,
            f"https://api.telegram.org/bot{cfg['bot_token']}/sendMessage", data, 30)
    except Exception as e:
        print(f"[accounts-watch] notification not sent: {type(e).__name__}: {e}", flush=True)


async def run(config: dict, base_dir, notify=None) -> None:
    """Вечный цикл обхода. `notify(text)` — как сообщить владельцу.

    Исключения глушим намеренно и с записью: сторож, роняющий приложение при
    недоступности чужого API, хуже отсутствующего сторожа.
    """
    # base_dir доезжает до доставки: конфиг бота лежит в каталоге приложения, а
    # не там, откуда его запустили (планировщик/сервис меняют CWD).
    notify = notify or (lambda text: _default_notify(text, base_dir))
    await asyncio.sleep(_FIRST_DELAY)
    while True:
        try:
            rows = await _survey()
            st = _load(base_dir)
            old = st.get("services") or {}
            msgs = _diff(old, rows)

            # Про сроки напоминаем не чаще раза в сутки, иначе это шум.
            last_exp = float(st.get("expiry_notified_at") or 0)
            if time.time() - last_exp > 86400:
                exp = await _expiring(config)
                if exp:
                    msgs += exp
                    st["expiry_notified_at"] = time.time()

            st["services"] = {r["service"]: {"ok": bool(r["ok"]),
                                             "error": r.get("error", "")} for r in rows}
            st["checked_at"] = int(time.time())
            _save(base_dir, st)

            if msgs and notify:
                dead = [r["service"] for r in rows if not r["ok"]]
                tail = f"\n\nЖивых: {len(rows) - len(dead)} из {len(rows)}."
                await notify("🔎 Обход учёток\n\n" + "\n".join(msgs) + tail)
            print(f"[accounts-watch] survey: {len(rows)} accounts, "
                  f"changes {len(msgs)}", flush=True)
        except Exception as e:
            print(f"[accounts-watch] survey failed: {type(e).__name__}: {e}", flush=True)
        await asyncio.sleep(_PERIOD)
