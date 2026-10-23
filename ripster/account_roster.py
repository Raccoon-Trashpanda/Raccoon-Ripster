"""Единый вид учётки: флаг страны, тип подписки, дата окончания, статус.

Владелец 13.09.2026: «у каждого аккаунта есть страна и дата окончания подписки,
это я и любой пользователь ПК/мобилки должны видеть — чётко с флагом страны, с
датой окончания и прочими реквизитами».

Один источник правды для всех трёх поверхностей (отчёт боту, настройки ПК,
мобилка), чтобы «активна/в запасе/снята» и реквизиты рисовались одинаково и не
разъезжались. Меру берём из уже существующих `*_accounts.account_info`
(country, plan, valid_until/expiry, признак премиума) — здесь только показ.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any


def country_flag(cc: str) -> str:
    """ISO-3166 alpha-2 → эмодзи-флаг. Пусто/мусор → 🏳 (не роняем строку)."""
    cc = (cc or "").strip().upper()
    if len(cc) != 2 or not cc.isalpha():
        return "\U0001F3F3"  # белый флаг = страна неизвестна
    base = 0x1F1E6  # regional indicator 'A'
    return chr(base + (ord(cc[0]) - 65)) + chr(base + (ord(cc[1]) - 65))


def _expiry_epoch(valid_until: Any) -> float | None:
    """Дату окончания → unix, из ISO-строки или миллисекунд. None — не знаем."""
    if not valid_until:
        return None
    if isinstance(valid_until, (int, float)):
        # Tidal отдаёт миллисекунды, иногда — секунды. > 1e12 ⇒ мс.
        v = float(valid_until)
        return v / 1000.0 if v > 1e12 else v
    s = str(valid_until).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s.replace("+0000", "+00:00")
                                   if fmt.endswith("%z") else s[:19], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:  # noqa: BLE001
            continue
    return None


def expiry_date(valid_until: Any) -> str:
    """Человекочитаемая дата 'YYYY-MM-DD' или '' если не знаем."""
    ep = _expiry_epoch(valid_until)
    if ep is None:
        return ""
    return datetime.fromtimestamp(ep, tz=timezone.utc).strftime("%Y-%m-%d")


def is_expired(valid_until: Any) -> bool:
    ep = _expiry_epoch(valid_until)
    return ep is not None and ep < datetime.now(tz=timezone.utc).timestamp()


#: Статусы учётки в пуле — ровно те, что утвердил владелец 13.09.2026.
ACTIVE = "active"    # используется сейчас
BENCH = "bench"      # живая, премиум, в запасе
RETIRED = "retired"  # истекла / не премиум / мертва — из автоотбора вон, в UI серым


def classify(info: dict, *, is_active: bool, premium: bool) -> str:
    """Статус учётки по РОЛИ, а не только по здоровью.

    Активная — это ФАКТ (её сейчас использует сервис), и прятать её нельзя,
    даже если она не премиум: наоборот, владелец обязан это видеть. Поэтому
    активная всегда `active` (а «активна без премиума» показывается отдельной
    пометкой через [is_degraded]). Не активная: живая премиум → `bench`;
    мёртвая / не премиум → `retired` (серым, вне автоотбора). Истёкшую ПО ДАТЕ,
    но премиум по живой пробе — НЕ `retired`: см. ниже.
    """
    if is_active:
        return ACTIVE
    alive = info.get("alive")
    if alive is False:
        return RETIRED
    if not premium:
        return RETIRED
    # Жива и премиум по ЖИВОЙ пробе (lossless / hi-res / Go+ / Plus прямо сейчас)
    # → подписка активна ПО ФАКТУ. Дату окончания приговором НЕ считаем: у
    # автопродлеваемых подписок `end_date` в ответе нередко показывает конец
    # ПРОШЛОГО оплаченного периода, хотя качать учётка может сейчас. Живой сигнал
    # «отдаёт lossless» сильнее арифметики по дате — иначе рабочую продлённую
    # учётку нечестно загоняло в ряд истёкших (владелец 23.10.2026). Если
    # подписка и правда кончилась — живая проба вернёт params пустыми, premium
    # станет False, и ветка выше честно отдаст RETIRED.
    return BENCH


def is_degraded(info: dict, *, premium: bool) -> bool:
    """Активная учётка «не тянет»: жива, но не премиум, срок вышел — либо ЕЮ НЕ
    КАЧАЮТ. Последнее важнее всех: 23.09.2026 активная карточка была зелёной при
    мёртвой сессии движка, и «✅ активна» означало ровно противоположное тому,
    что видел пользователь в логе загрузок."""
    if info.get("session_drift"):
        return True
    # Истёкшую ПО ДАТЕ, но премиум по живой пробе (автопродление), degraded НЕ
    # считаем: живой lossless сильнее даты (владелец 23.10.2026). Деградация
    # активной — это НЕ премиум по живой пробе либо снос сессии движка (выше).
    return info.get("alive") is not False and not premium


# «вне автоотбора», а НЕ «снята»: RETIRED — это РОЛЬ (не премиум / истекла /
# мертва → не участвует в автовыборе, серым), учётка при этом ОСТАЁТСЯ в конфиге
# и не удаляется. Настоящее удаление помечается отдельно («💀 … архивирована»).
_BADGE = {ACTIVE: "✅ активна", BENCH: "🟢 запас", RETIRED: "⚪ вне автоотбора"}


def engine_drift(*, is_active: bool, engine_secret: str, own_secret: str,
                 own_alive=None, engine_info: dict | None = None) -> str:
    """Почему «✅ активна» этой строки НЕ значит, что следующая загрузка выйдет.

    Пусто — значит значит. Текст один для обеих поверхностей (JSON-ростер и
    текстовый отчёт боту в `credential_health`): расходиться им нельзя, ровно на
    расхождении и попались 23.09.2026 — бот писал «✅ активна» про учётку из
    config.yaml, а падала загрузка, потому что качает сессия OrpheusDL.
    """
    if not is_active:
        return ""
    info = engine_info or {}
    if not engine_secret:
        return "у движка нет сессии Tidal — качать нечем"
    if engine_secret != own_secret:
        why = "движок качает другой учёткой"
        if info.get("alive") is False:
            why += f": {info.get('reason') or 'отклонена Tidal'}"
        return why
    if own_alive is False:
        return ("сессия, которой качаем, отклонена Tidal: "
                f"{info.get('reason') or 'без причины'}")
    return ""


def line(service: str, label: str, info: dict, status: str, *, premium: bool = True) -> str:
    """Одна строка ростера для текстового отчёта.

    Пример: `🇳🇿 Tidal · NZ · PREMIUM · до 2026-10-07 · ✅ активна`
    """
    cc = (info.get("country") or "").strip().upper()
    plan = (info.get("plan") or info.get("type") or "").strip() or "?"
    exp = expiry_date(_expiry_raw(info))
    exp_s = f"до {exp}" if exp else "срок ?"
    badge = _BADGE.get(status, status)
    drift = str(info.get("session_drift") or "")
    if drift:
        # Зелёную галочку поверх этой строки ставить нельзя: она и была ложью.
        badge = f"⚠️ {drift}"
    elif status == ACTIVE and is_degraded(info, premium=premium):
        # Сюда попадаем только когда НЕ премиум (дрейф сессии обработан выше):
        # прошедшая дата → «истёк», иначе (free / премиума не было) → «без премиума».
        badge += " ⚠️ истёк" if is_expired(_expiry_raw(info)) else " ⚠️ без премиума"
    who = f" · {label}" if label else ""
    return f"{country_flag(cc)} {service}{who} · {cc or '??'} · {plan} · {exp_s} · {badge}"


#: Поля срока окончания у разных сервисов называются по-разному. Берём первое
#: непустое — так один рендер обслуживает все.
_EXPIRY_KEYS = ("valid_until", "expiry", "expires", "options_until_ts")


def _expiry_raw(info: dict):
    for k in _EXPIRY_KEYS:
        v = info.get(k)
        if v:
            return v
    return None


def as_dict(service: str, label: str, info: dict, status: str, *,
            masked: str = "", premium: bool = True) -> dict:
    """Машиночитаемая карточка учётки — для JSON API (ПК/мобилка рисуют сами)."""
    cc = (info.get("country") or "").strip().upper()
    exp_raw = _expiry_raw(info)
    # «Истёкшей» зовём учётку, только если дата прошла И премиум по живой пробе
    # не подтверждён. Премиум-учётку с прошедшей датой (автопродление) истёкшей
    # НЕ метим — иначе панель рисует рабочую подписку в ряду истёкших (23.10.2026).
    really_expired = is_expired(exp_raw) and not bool(premium)
    return {
        "service": service,
        "label": label,
        "country": cc,
        "flag": country_flag(cc),
        "plan": (info.get("plan") or info.get("type") or "").strip(),
        "expiry": expiry_date(exp_raw),
        "expired": really_expired,
        "status": status,
        "alive": info.get("alive"),
        "premium": bool(premium),
        "degraded": (status == ACTIVE and is_degraded(info, premium=premium)),
        # Чем КАЧАЕТ эта учётка: 'same' — сессия движка совпадает, 'other' —
        # движок сидит на другой, 'none' — сессии движка нет. Пусто для
        # сервисов без такого разделения.
        "engine_session": info.get("engine_session") or "",
        "session_drift": str(info.get("session_drift") or ""),
        "masked": masked,
    }


# ── Сбор карточек по ВСЕМ сервисам ───────────────────────────────────────────
#
# Владелец 13.09.2026: «для всех сервисов, на ПК и мобилке». Каждый сервис меряет
# себя по-своему (поля premium и „кто активен“ разные), поэтому здесь маленький
# адаптер на сервис, а показ — общий. Любой адаптер обёрнут в try/except: один
# упавший сервис не должен уносить весь ростер.


def _card(service: str, label: str, info: dict, *, is_active: bool, premium: bool,
          masked: str = "", checked_age: float | None = None) -> dict:
    status = classify(info, is_active=is_active, premium=premium)
    d = as_dict(service, label, info, status, masked=masked, premium=premium)
    # Для строкового отчёта пригодится готовая строка.
    d["line"] = line(service, label, info, status, premium=premium)
    # Возраст замера: панель обязана честно писать «проверено N мин назад»,
    # иначе вчерашняя правда выдаётся за сегодняшнюю (цена 24.09 — 502 в
    # туннеле вместо честной карточки с возрастом).
    if checked_age is not None:
        d["checked_age"] = int(checked_age)
        d["checked_at"] = int(time.time() - checked_age)
    else:
        d["checked_age"] = None
        d["checked_at"] = None
    return d


def _cached(mod, secret: str) -> tuple[dict, float | None]:
    """Последнее СОХРАНЁННОЕ измерение учётки — без единого сетевого запроса.

    Возвращает `(info, возраст_секунд)`. `({}, None)` — это «не спрашивали»,
    что по-прежнему отличается от «спрашивали, мертва» (урок 06.09.2026).
    Сначала файл кэша модуля (его пишут и другие процессы — знание переживает
    рестарт), затем память процесса, если она свежее.
    """
    secret = (secret or "").strip()
    if not secret:
        return {}, None
    try:
        k = mod._key(secret)
    except Exception:  # noqa: BLE001
        return {}, None
    ts: float | None = None
    info: dict = {}
    try:
        rec = mod._cache_load().get(k)
        if isinstance(rec, dict):
            c = rec.get("cached_at")
            if c:
                ts = float(c)
            info = {x: y for x, y in rec.items() if x != "cached_at"}
    except Exception:  # noqa: BLE001
        pass
    try:
        hit = mod._MEM.get(k)
        if isinstance(hit, tuple) and isinstance(hit[1], dict) \
                and (not info or float(hit[0]) > (ts or 0)):
            ts, info = float(hit[0]), dict(hit[1])
    except Exception:  # noqa: BLE001
        pass
    if not info:
        return {}, None
    return info, (max(0.0, time.time() - ts) if ts else None)


def _beatport_cached(bp) -> tuple[str, float | None]:
    """Тариф Beatport из кэша движка — ровно тот же known-good, что отдаёт
    `_tier_now` при сетевом сбое, но БЕЗ сетевой пробы на показе."""
    tier, ts = "", None
    try:
        d = json.loads(bp._TIER_CACHE.read_text(encoding="utf-8"))
        tier = str(d.get("tier") or "")
        ts = float(d.get("ts") or 0) or None
    except Exception:  # noqa: BLE001
        return "", None
    if ts is None:
        return "", None
    age = max(0.0, time.time() - ts)
    if age > getattr(bp, "_TIER_CACHE_TTL", 14 * 24 * 3600.0):
        return "", age          # как `_tier_cache_read`: протухло → «не знаю»
    return tier, age


def roster_cards(cfg: dict) -> dict:
    """{service: [card, ...]} по всем сервисам с учётками.

    ТОЛЬКО кэш (`_cached`): ни одного сетевого запроса, ни одного `asyncio.run`.
    Обещание «меру берём из кэша» раньше исполнялось лишь наполовину — у
    SoundCloud/Qobuz/Deezer ветка `fresh=False` заглядывала только в память
    процесса и на первом же показе после рестарта гоняла probing по сети
    (замер 24.09.2026: 21.8s прогона → 502 в туннеле через 10s у панели).
    Сеть делает фон: `refresh_measurements` (по одному обходу за показ,
    троттлинг в routes/accounts.py) и сторож accounts_watch по расписанию.
    Карточка при этом честная: `checked_age` говорит, когда мерили на самом
    деле.
    """
    out: dict[str, list] = {}

    # ── Tidal ────────────────────────────────────────────────────────────────
    try:
        from . import tidal_accounts as ta, tidal_pool as tp
        active = (cfg.get("tidal-refresh") or "").strip()
        # Мера — сессия движка, а не refresh из config.yaml: качает OrpheusDL
        # первой, и именно она умерла 23.09 в 19:37, пока карточка была зелёной.
        sess = ta.engine_session_secret()
        cards = []
        for i, acct in enumerate(tp.configured_accounts(cfg) or []):
            sec = ta.account_secret(acct)
            is_active = bool(sec and sec == active)
            uses = "none" if not sess else ("same" if sess == sec else "other")
            # Активную учётку тоже берём из кэша: её свежестью занят фон
            # (`refresh_measurements` меряет активную и сессию движка в первую
            # очередь), а показ обязан успевать до таймаута туннеля.
            info, age = _cached(ta, sec)
            info = dict(info)
            if not info:
                if not sec:
                    info = {"alive": False, "reason": "нет ни токена, ни почты"}
                elif not (acct.get("tidal-refresh") or "").strip():
                    info = {"alive": None, "reason": "вход по паролю — не измеряли"}
            info["engine_session"] = uses
            eng_info = info
            if is_active and uses == "other":
                # Сессия движка — другая учётка: спрашиваем именно её, потому
                # что решение о «можно качать» принимается по ней.
                eng_info, _ = _cached(ta, sess)
                if eng_info.get("alive") is False:
                    info["alive"] = False
                elif eng_info.get("country"):
                    info.setdefault("engine_country", eng_info["country"])
            if is_active:
                drift = engine_drift(is_active=True, engine_secret=sess, own_secret=sec,
                                     own_alive=info.get("alive"), engine_info=eng_info)
                if drift:
                    info["session_drift"] = drift
            cards.append(_card("tidal", acct.get("label") or f"слот {i}", info,
                               is_active=is_active,
                               premium=bool(info.get("lossless")), masked=_mask(sec),
                               checked_age=age))
        if cards:
            out["tidal"] = cards
    except Exception as e:  # noqa: BLE001
        out.setdefault("_errors", []).append(f"tidal: {type(e).__name__}")

    # ── SoundCloud ───────────────────────────────────────────────────────────
    try:
        from . import soundcloud_accounts as sa
        from . import soundcloud_pool as _scp
        # При пуле активна не primary-строка конфига, а учётка, которую пул
        # отдаёт загрузкам (тот же выбор, что `acquire()`).
        active = (_scp.active_token(cfg)
                  or (cfg.get("soundcloud-oauth-token") or "").strip())
        cards = []
        for a in sa.configured_accounts(cfg) or []:
            info, age = _cached(sa, a["token"])
            if not info and not (a.get("token") or "").strip():
                info = {"alive": False, "reason": "токен не задан"}
            cards.append(_card("soundcloud", a.get("label") or "?", info,
                               is_active=bool(a["token"] == active),
                               premium=bool(info.get("go_plus")), masked=_mask(a["token"]),
                               checked_age=age))
        if cards:
            out["soundcloud"] = cards
    except Exception as e:  # noqa: BLE001
        out.setdefault("_errors", []).append(f"soundcloud: {type(e).__name__}")

    # ── Qobuz ────────────────────────────────────────────────────────────────
    try:
        from . import qobuz_accounts as qa
        from . import qobuz_pool as _qp
        # При пустом primary «активной» была бы не подсвечена ни одна карточка;
        # берём ту, которую пул поставил бы первой (тот же приём, что у SoundCloud).
        active = ((cfg.get("qobuz-auth-token") or "").strip() or _qp.active_secret(cfg))
        cards = []
        for i, acct in enumerate(qa.configured_accounts(cfg) or []):
            sec = qa.account_secret(acct)
            info, age = _cached(qa, sec)
            if not info and not sec:
                info = {"alive": False, "reason": "нет ни токена, ни почты"}
            cards.append(_card("qobuz", acct.get("label") or f"слот {i}", info,
                               is_active=bool(sec and sec == active),
                               premium=bool(info.get("lossless") or info.get("hires")),
                               masked=_mask(sec), checked_age=age))
        if cards:
            out["qobuz"] = cards
    except Exception as e:  # noqa: BLE001
        out.setdefault("_errors", []).append(f"qobuz: {type(e).__name__}")

    # ── Deezer ───────────────────────────────────────────────────────────────
    try:
        from . import deezer_accounts as da
        cards = []
        for r in da.configured_arls(cfg) or []:
            # survey(fresh=False) раньше лез в сеть при холодном _MEM (тот же
            # класс ошибки, что и в докстринге выше); список ARL — локальный.
            info, age = _cached(da, r.get("arl") or "")
            cards.append(_card("deezer", r.get("label") or "?", info,
                               is_active=bool(r.get("primary")),
                               premium=bool(info.get("lossless")),
                               masked=_mask(r.get("arl") or ""), checked_age=age))
        if cards:
            out["deezer"] = cards
    except Exception as e:  # noqa: BLE001
        out.setdefault("_errors", []).append(f"deezer: {type(e).__name__}")

    # ── Yandex ───────────────────────────────────────────────────────────────
    try:
        from . import yandex_accounts as ya
        cards = []
        for tok in ya.configured_tokens(cfg) or []:
            # survey проносит флаг primary из configured_tokens — угадывать по
            # label больше нечем: «primary» может назвать себя и слот из пула.
            info, age = _cached(ya, tok.get("token") or "")
            cards.append(_card("yandex", tok.get("label") or "?", info,
                               is_active=bool(tok.get("primary")),
                               premium=bool(info.get("plus")),
                               masked=_mask(tok.get("token") or ""), checked_age=age))
        if cards:
            out["yandex"] = cards
    except Exception as e:  # noqa: BLE001
        out.setdefault("_errors", []).append(f"yandex: {type(e).__name__}")

    # ── Beatport (тариф из orpheus-модуля, одна учётка) ──────────────────────
    try:
        from .engines import orpheus_beatport as bp
        # _tier_now() — синхронная сетевая проба с рефрешем токена; на показе
        # она недопустима (24.09: 1.5s из 21.8s здесь). Берём known-good кэш.
        tier, age = _beatport_cached(bp)
        if tier or cfg.get("beatport-username"):
            info = {"alive": bool(tier) or None,
                    "plan": tier or "?",
                    "country": (cfg.get("beatport-country") or "").strip()}
            out["beatport"] = [_card(
                "beatport", cfg.get("beatport-username") or "аккаунт", info,
                is_active=True, premium=bool(tier and tier.startswith("bp_link_pro")),
                masked=_mask(cfg.get("beatport-username") or ""), checked_age=age)]
    except Exception as e:  # noqa: BLE001
        out.setdefault("_errors", []).append(f"beatport: {type(e).__name__}")

    return out


async def refresh_measurements(cfg: dict) -> None:
    """Сетевой обход всех учёток: обновляет кэш, из которого рисует
    `roster_cards`. Вызывается ТОЛЬКО из фона — routes/accounts.py по
    показу панели (троттлинг + один обход за раз) и сторож accounts_watch
    по расписанию. Исключения глушим по сервису: упавший API не должен
    ронять ни обход, ни показ.
    """
    try:
        from . import tidal_accounts as ta, tidal_pool as tp
        # Сессию движка и активную учётку меряем в первую очередь: по ним
        # решается «выйдет ли следующая загрузка» (урок 23.09.2026).
        sess = ta.engine_session_secret()
        if sess:
            await ta.account_info({"tidal-refresh": sess}, fresh=True)
        active = (cfg.get("tidal-refresh") or "").strip()
        accts = tp.configured_accounts(cfg) or []
        for acct in sorted(accts, key=lambda a: 0 if (ta.account_secret(a) == active
                              or ta.account_secret(a) == sess) else 1):
            await ta.account_info(acct, fresh=True)
    except Exception as e:  # noqa: BLE001
        print(f"[roster-refresh] tidal: {type(e).__name__}", flush=True)
    try:
        from . import soundcloud_accounts as sa
        for a in sa.configured_accounts(cfg) or []:
            await sa.account_info(a["token"], fresh=True)
    except Exception as e:  # noqa: BLE001
        print(f"[roster-refresh] soundcloud: {type(e).__name__}", flush=True)
    try:
        from . import qobuz_accounts as qa
        appid = (cfg.get("qobuz-app-id") or "").strip()
        for acct in qa.configured_accounts(cfg) or []:
            await qa.account_info(acct, appid, fresh=True)
    except Exception as e:  # noqa: BLE001
        print(f"[roster-refresh] qobuz: {type(e).__name__}", flush=True)
    try:
        from . import deezer_accounts as da
        await da.survey(cfg, fresh=True)
    except Exception as e:  # noqa: BLE001
        print(f"[roster-refresh] deezer: {type(e).__name__}", flush=True)
    try:
        from . import yandex_accounts as ya
        await ya.survey(cfg, fresh=True)
    except Exception as e:  # noqa: BLE001
        print(f"[roster-refresh] yandex: {type(e).__name__}", flush=True)
    try:
        import asyncio

        from .engines import orpheus_beatport as bp
        await asyncio.to_thread(bp._tier_now)
    except Exception as e:  # noqa: BLE001
        print(f"[roster-refresh] beatport: {type(e).__name__}", flush=True)


def _mask(secret: str) -> str:
    s = (secret or "").strip()
    return f"...{s[-6:]}" if len(s) > 6 else (s or "?")
