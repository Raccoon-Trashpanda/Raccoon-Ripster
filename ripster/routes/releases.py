"""
Multi-service release radar — Qobuz and Tidal.

Uses asyncio concurrency (semaphore) so 200 artists scan in ~15s instead of hours.

Каждый источник читает подписки СВОЕГО аккаунта — и ровно из-за этого артист
виден только тому сервису, в котором на него подписаны. Витрины наполняются
вразнобой, аккаунты у владельца в разных странах, и та витрина, где релиз
появляется РАНЬШЕ всех, до ленты не доходила вовсе: в служебном Tidal-аккаунте
0 подписок, поэтому Tidal-источник всегда отдавал пустоту, хотя новозеландская
пятница наступает раньше всех остальных (разбор 29.07.2026, Sultan + Shepard —
«Centuries»: релиз лежал в Tidal NZ за сутки до мировой даты).

Поэтому список артистов каждого источника — это подписки его аккаунта ПЛЮС те,
за кем следят в других сервисах. Кого из них считать «тем же артистом», решает НЕ
имя: `ripster.artist_identity` подтверждает тождество общими работами (ISRC/UPC,
пересечение дискографий, лейблы) и хранит подтверждённый id на самой подписке.
Выключается кросс-обход ключом `radar-cross-service: false`.
"""
from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timedelta

import httpx
from contextvars import ContextVar
from fastapi import APIRouter, Request

from ripster import artist_xref as _xref
from ripster import artist_identity as _ident
from ripster import owner_anchor as _anchor

router     = APIRouter()
_config: dict = {}
_broadcast    = None
_watchlist: list = []
_save_watchlist  = None
_base_dir        = None

_TIDAL_API   = "https://api.tidal.com/v1"
_QOBUZ_API   = "https://www.qobuz.com/api.json/0.2"
_CONCURRENCY = 10   # parallel artist→album requests per service
_TIMEOUT     = httpx.Timeout(connect=10, read=20, write=10, pool=5)


def install(app, ctx) -> None:
    global _config, _broadcast, _watchlist, _save_watchlist, _base_dir
    _config    = ctx.config
    _broadcast = ctx.broadcast
    _watchlist = ctx.watchlist
    _save_watchlist = getattr(ctx, "save_watchlist", None)
    _base_dir  = ctx.base_dir
    _xref.configure(ctx.config, ctx.base_dir)
    global _REL_CACHE_FILE
    _REL_CACHE_FILE = _base_dir / "releases_cache.json"
    _rel_cache_load()
    app.include_router(router)


# ── Releases cache (serve-stale-while-revalidate) ─────────────────────────────
# Радар фан-аутит сотни артистов из вишлиста → живой скан 50–70 с (замер
# 13.11.2026: qobuz 50 с, deezer 69 с). Через туннель (телефон) ответ режется
# пустым 502 на ~10.8 с → владелец видит ПУСТОЙ радар, хотя релизы есть. Поэтому
# отдаём последний кэш МГНОВЕННО (туннель-безопасно), а устаревший обновляем в
# фоне. force=1 (кнопка «обновить» на десктопе, где можно подождать) всегда гонит
# живой скан. Кэш переживает рестарт (диск). Кэшируем только ok-результаты —
# ошибка токена не должна залипать.
_REL_CACHE: dict = {}
_REL_CACHE_FILE = None
_REL_CACHE_TTL = 20 * 60          # 20 мин — радар не ежесекундная вещь
# Фоновое обновление уступает идущим загрузкам (общая квота каталогов — см.
# runner.downloads_running). Устаревший кэш отдаётся как обычно; совсем старый
# (> _BG_MAX_DEFER × TTL) обновляется всё равно — иначе на вечно занятом сервере
# лента застыла бы. Ручное «Обновить» (force) не ждёт никогда.
_BG_MAX_DEFER = 3


def _downloads_busy() -> bool:
    try:
        from ripster.runner import downloads_running
        return downloads_running() > 0
    except Exception:                                             # noqa: BLE001
        return False
_rel_refreshing: set = set()


def _rel_cache_load() -> None:
    global _REL_CACHE
    try:
        if _REL_CACHE_FILE and _REL_CACHE_FILE.exists():
            _REL_CACHE = json.loads(_REL_CACHE_FILE.read_text(encoding="utf-8")) or {}
    except Exception as e:                                        # noqa: BLE001
        print(f"[radar] releases cache load error: {e}", flush=True)
        _REL_CACHE = {}


def _rel_cache_save() -> None:
    try:
        from ripster.atomic_io import atomic_write_text
        if _REL_CACHE_FILE:
            atomic_write_text(_REL_CACHE_FILE, json.dumps(_REL_CACHE, ensure_ascii=False))
    except Exception as e:                                        # noqa: BLE001
        print(f"[radar] releases cache save error: {e}", flush=True)


# ── Per-tenant radar (Phase 3, MVP) ───────────────────────────────────────────
# Владелец → модульные глобалы, путь БАЙТ-В-БАЙТ как раньше (tenant = None: все
# геттеры ниже возвращают owner-дефолт, ветка кэша owner-идентична).
# Гость → свой вишлист (guests/<id>/watchlist.json), БЕЗ подписок аккаунта
# владельца (это чужие артисты — утечка), свой кэш ТОЛЬКО в памяти (на диск не
# льём, иначе owner-save утащил бы гостевые ключи в releases_cache.json),
# on-demand (без фонового рефреша).
#
# ЧЬИМИ ТОКЕНАМИ сканирует гость (то же правило, что у Apple-реле, relay._forward_cfg):
#   "own"  — гость задал СВОЙ токен сервиса в «Моих токенах» (guest_tokens) → скан
#            идёт его учёткой, и его же подписки (избранные артисты) тоже читаются —
#            это его данные. Нагрузка ложится на ЕГО аккаунт, не на владельца.
#   "ours" — своего токена нет, но гость премиум (или легаси-ссылка владельца без
#            guest_uid) → токены владельца, подписки владельца НЕ читаются, и
#            действуют потолок вишлиста + троттлинг force (бан бьёт по владельцу).
#   "none" — free-гость без своего токена → сервис не сканируем вовсе (честный
#            ответ need_own_token), токены владельца не трогаем.
_GT_TO_CFG = {"deezer": {"deezer-arl": "deezer-arl"},
              "qobuz":  {"qobuz-token": "qobuz-auth-token", "qobuz-app-id": "qobuz-app-id"},
              "tidal":  {"tidal-token": "tidal-token"}}
#: ключи-«личность» аккаунта владельца: при своём токене гостя их вычищаем, иначе
#: скан гостя на его токене мог бы обратиться к id владельца.
_OWNER_IDENTITY_KEYS = {"tidal": ("tidal-user-id",), "qobuz": ("qobuz-user-id",),
                        "deezer": ("deezer-user-id",)}


class _RadarTenant:
    __slots__ = ("watchlist", "save", "base_dir", "prefix", "disk", "modes", "cfg")

    def __init__(self, watchlist, save, base_dir, prefix, disk, modes=None, cfg=None):
        self.watchlist = watchlist; self.save = save; self.base_dir = base_dir
        self.prefix = prefix; self.disk = disk
        self.modes = modes or {}; self.cfg = cfg

_radar_tenant: ContextVar = ContextVar("radar_tenant", default=None)
_REL_CACHE_GUEST: dict = {}          # гостевой кэш — только память, НЕ на диск

def _cur_wl() -> list:
    t = _radar_tenant.get();  return _watchlist if t is None else (t.watchlist or [])
def _cur_save():
    t = _radar_tenant.get();  return _save_watchlist if t is None else t.save
def _cur_base():
    t = _radar_tenant.get();  return _base_dir if t is None else t.base_dir
def _cur_mode(service: str) -> str:
    t = _radar_tenant.get();  return "owner" if t is None else t.modes.get(service, "none")
def _cur_subs(service: str) -> bool:
    """Читать ли подписки аккаунта: владелец — да; гость — только СВОЕЙ учёткой."""
    return _cur_mode(service) in ("owner", "own")
def _cur_cfg() -> dict:
    t = _radar_tenant.get()
    return _config if (t is None or t.cfg is None) else t.cfg
def _cur_has_creds(service: str) -> bool:
    if _radar_tenant.get() is None:
        return _xref.has_credentials(service)
    c = _cur_cfg() or {}
    if service == "tidal":
        return bool(str(c.get("tidal-token") or "").strip())
    if service == "qobuz":
        return bool(str(c.get("qobuz-auth-token") or "").strip())
    return service == "deezer"
def _cur_disk() -> bool:
    t = _radar_tenant.get();  return True if t is None else bool(t.disk)
def _cur_prefix() -> str:
    t = _radar_tenant.get();  return "" if t is None else t.prefix
def _cache_store() -> dict:
    return _REL_CACHE if _radar_tenant.get() is None else _REL_CACHE_GUEST

def _resolve_radar_tenant(request):
    """None → владелец (глобалы, байт-в-байт). Иначе арендатор (гость/аноним)."""
    try:
        from ripster.tenant import tenant_id, tenant_root, TENANT_OWNER
        from ripster import tenant_store
    except Exception:                                             # noqa: BLE001
        return None
    try:
        tid = tenant_id(request)
    except Exception:                                             # noqa: BLE001
        tid = None
    if tid == TENANT_OWNER:
        return None
    if tid is None:                     # аноним: радара нет — пусто, ничего не пишем
        return _RadarTenant([], (lambda _it: None), _base_dir, "anon:", False)
    wl = tenant_store.load_json(request, _base_dir, "watchlist.json", [])
    if not isinstance(wl, list):
        wl = []
    from ripster import guest_identity as _gi
    _gi.hydrate(wl, _base_dir)            # личности артистов — из общего кэша гостей
    def _save(items):
        try:
            # в кабинет — только строки; identity → общий кэш (guest_identity)
            tenant_store.save_json(request, _base_dir, "watchlist.json",
                                   _gi.strip(items, _base_dir))
        except Exception: pass                                    # noqa: BLE001
    try: groot = tenant_root(request, _base_dir)
    except Exception: groot = _base_dir                           # noqa: BLE001
    modes, cfg = _guest_token_plan(request)
    # Отпечаток вишлиста — в ключ кэша: иначе гость, добавивший артиста, ещё 20 минут
    # получал закэшированную пустоту прежнего списка («проверено 0», живая проверка
    # 22.11.2026). Режим токенов тоже: свой токен ≠ наш — разные ленты.
    import hashlib as _hl
    _fp_src = "|".join(sorted(f"{e.get('kind','')}:{e.get('service','')}:{e.get('artist_id','')}:"
                              f"{str(e.get('name','')).strip().lower()}"
                              for e in wl if isinstance(e, dict)))
    _fp_src += "#" + ",".join(f"{k}={v}" for k, v in sorted(modes.items()))
    fp = _hl.sha1(_fp_src.encode("utf-8")).hexdigest()[:10]
    return _RadarTenant(wl, _save, groot, f"{tid}:{fp}:", False, modes, cfg)


def _guest_link(request):
    from ripster.tenant import get_manager
    gm = get_manager()
    sid = gm.get_session_id_from_request(request)
    return (gm.get_session(sid) if sid else None) or {}, sid


def _guest_token_plan(request):
    """→ (modes{service: own|ours|none}, cfg-копия с токенами гостя).
    Любой сбой распознавания — безопасно: "none" (токены владельца не трогаем)."""
    modes = {s: "none" for s in _GT_TO_CFG}
    try:
        link, sid = _guest_link(request)
    except Exception:                                             # noqa: BLE001
        return modes, None
    uid = str(link.get("guest_uid") or link.get("token") or sid or "")
    try:
        from ripster import guest_tokens as _gt
        own = _gt.get_tokens(uid) if uid else {}
    except Exception:                                             # noqa: BLE001
        own = {}
    guid = str(link.get("guest_uid") or "").strip()
    if not guid:
        fallback = "ours"          # легаси-ссылка владельца: как раньше, наши учётки
    else:
        try:
            from ripster import cabinet
            fallback = "ours" if cabinet.standing(guid) == "premium" else "none"
        except Exception:                                         # noqa: BLE001
            fallback = "none"
    cfg = dict(_config or {})
    for svc, fmap in _GT_TO_CFG.items():
        primary = next(iter(fmap))
        if str((own or {}).get(primary) or "").strip():
            modes[svc] = "own"
            for cfg_k in fmap.values():      # токен/app-id владельца с гостевым не смешиваем
                cfg.pop(cfg_k, None)
            for gk, cfg_k in fmap.items():
                v = str((own or {}).get(gk) or "").strip()
                if v:
                    cfg[cfg_k] = v
            for k in _OWNER_IDENTITY_KEYS.get(svc, ()):
                cfg.pop(k, None)
        else:
            modes[svc] = fallback
            if fallback == "none":
                for cfg_k in fmap.values():
                    cfg.pop(cfg_k, None)
    return modes, cfg

# Гость сканирует ТОКЕНАМИ ВЛАДЕЛЬЦА → бан сервиса бьёт по владельцу. Поэтому:
# в скан идёт не больше _GUEST_SCAN_CAP записей вишлиста, а force гостя
# уважается не чаще раза в _GUEST_FORCE_MIN_S (иначе F5 = скан на каждый клик).
_GUEST_SCAN_CAP = 150
_GUEST_FORCE_MIN_S = 120

def _guest_force_ok(service: str, days: int) -> bool:
    import time as _time
    ent = _REL_CACHE_GUEST.get(f"{_cur_prefix()}{service}:{days}")
    if not ent:
        return True
    return (_time.time() - float(ent.get("at", 0))) >= _GUEST_FORCE_MIN_S

async def _radar_route(request, service: str, days: int, force: int, run):
    """Поставить tenant-контекст на время запроса и снять после."""
    tok = _radar_tenant.set(_resolve_radar_tenant(request))
    try:
        f = bool(force)
        if _radar_tenant.get() is not None:
            if _cur_mode(service) == "none":
                return {"ok": False, "releases": [], "reason": "need_own_token",
                        "service": service,
                        "error_key": "err.radar_need_own_token",
                        "error_args": {"service": service},
                        "error": (f"Для радара {service} нужен свой токен сервиса "
                                  f"(«Мои токены») или премиум-ключ")}
            if f and not _guest_force_ok(service, days):
                f = False
        return await _cached_releases(service, days, f, run)
    finally:
        _radar_tenant.reset(tok)


async def _cached_releases(service: str, days: int, force: bool, run):
    """Отдать кэш мгновенно (туннель-безопасно), устаревший обновить в фоне.

    `run` — корутина-фабрика без аргументов: делает живой скан, возвращает dict
    вида {"ok": bool, "releases": [...], ...}. Кэшируем только ok=True.

    Владелец (tenant=None, disk=True): поведение прежнее — свежий кэш отдаём,
    устаревший отдаём сразу и обновляем в ФОНЕ (SWR), кладём на диск. Гость
    (disk=False): свежий кэш из памяти, устаревший пересканируем СИНХРОННО
    (без фона и диска) — радар гостя on-demand и редкий.
    """
    import time as _time
    store = _cache_store()
    owner = _cur_disk()
    key = f"{_cur_prefix()}{service}:{days}"
    ent = store.get(key)
    now = _time.time()
    if ent and not force and isinstance(ent.get("data"), dict) and ent["data"].get("ok"):
        age = now - float(ent.get("at", 0))
        if owner:
            if (age > _REL_CACHE_TTL and key not in _rel_refreshing
                    and not (_downloads_busy() and age < _BG_MAX_DEFER * _REL_CACHE_TTL)):
                _rel_refreshing.add(key)

                async def _bg():
                    try:
                        fresh = await run()
                        if fresh.get("ok"):
                            store[key] = {"at": _time.time(), "data": fresh}
                            _rel_cache_save()
                    except Exception as e:                        # noqa: BLE001
                        print(f"[radar] {service} bg refresh error: {e}", flush=True)
                    finally:
                        _rel_refreshing.discard(key)

                asyncio.create_task(_bg())
            return {**ent["data"], "cached": True, "cache_age": int(age)}
        # Гость: свежий отдаём, устаревший — вниз на синхронный пересскан (но пока
        # идут загрузки и кэш не совсем старый — тоже отдаём: квота общая).
        if age <= _REL_CACHE_TTL or (_downloads_busy() and age < _BG_MAX_DEFER * _REL_CACHE_TTL):
            return {**ent["data"], "cached": True, "cache_age": int(age)}
    # Холодный кэш или force (или устаревший гостевой) — живой скан.
    res = await run()
    if isinstance(res, dict) and res.get("ok"):
        store[key] = {"at": now, "data": res}
        if owner:
            _rel_cache_save()
    return res


@router.get("/api/releases/qobuz")
async def qobuz_releases(request: Request, days: int = 30, force: int = 0):
    return await _radar_route(request, "qobuz", days, force, lambda: _scan_qobuz(days))


@router.get("/api/releases/tidal")
async def tidal_releases(request: Request, days: int = 30, force: int = 0):
    return await _radar_route(request, "tidal", days, force, lambda: _scan_tidal(days))


@router.get("/api/releases/deezer")
async def deezer_releases(request: Request, days: int = 30, force: int = 0):
    return await _radar_route(request, "deezer", days, force, lambda: _scan_deezer(days))


async def _identity_door(releases: list, service: str) -> list:
    """Единая дверь личности для кросс-сервисных лент — Qobuz, Tidal, Deezer.

    Прежняя стояла только на складе радара (`routes/radar.py`), и именно
    поэтому жалоба «в радаре по-прежнему не тот Соломон Грей» пережила правку
    23.09: кластер, который владелец уже назвал чужим, приезжал в ленту из
    Deezer и Qobuz в обход гейта. Теперь вердикт один для всех источников
    (`artist_identity.feed_filter`: сверка id, склейка страниц, якорь
    владельца).

    Перед вердиктом — шаг доказательств: витрина отдаёт список релизов не
    всегда и без лейбла, и без жанра; такое карточка честно уносит в «нечем
    судить», а добытое одним публичным запросом ложится на диск и начинает
    работать в следующем чтении.
    """
    try:
        await _anchor.evidence(releases)
    except Exception as e:                                 # noqa: BLE001
        print(f"[releases] {service}: обогащение карточек: {e}", flush=True)
    return _ident.feed_filter(releases, _cur_wl() or [], _cur_base(),
                              _cur_save())


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_retry(c: httpx.AsyncClient, url: str, *, tries: int = 3, **kw) -> httpx.Response:
    """GET that retries a transient upstream failure (5xx / timeout) before
    giving up. The radar's per-service scans hard-fail the WHOLE feed on the
    first non-200, so a single Tidal/Qobuz 500 blip zeroed the entire radar
    (жалоба 03.09.2026: «⚠ Tidal API 500» в релиз-радаре). 4xx is returned
    as-is — that's a real answer (401 = token, 404 = gone), not a blip."""
    last: httpx.Response | None = None
    for attempt in range(tries):
        try:
            r = await c.get(url, **kw)
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt == tries - 1:
                raise
            await asyncio.sleep(0.6 * (attempt + 1))
            continue
        if r.status_code < 500:
            return r
        last = r
        if attempt < tries - 1:
            await asyncio.sleep(0.6 * (attempt + 1))
    return last  # type: ignore[return-value]


def _cutoff(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

def _qobuz_app_id() -> str:
    return (_cur_cfg().get("qobuz-app-id") or "").strip() or "312369995"

def _qobuz_token() -> str:
    return (_cur_cfg().get("qobuz-auth-token") or "").strip()

def _tidal_token() -> str:
    return (_cur_cfg().get("tidal-token") or "").strip()

def _tidal_country() -> str:
    return (_cur_cfg().get("tidal-country") or "US").strip().upper() or "US"

def _tidal_cover(uuid: str, size: int = 320) -> str:
    if not uuid:
        return ""
    return f"https://resources.tidal.com/images/{uuid.replace('-', '/')}/{size}x{size}.jpg"

def _decode_jwt(token: str) -> dict:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    padded = parts[1] + "=" * (4 - len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return {}

async def _watchlist_artists(service: str, artists: list,
                             include_same_service: bool = False) -> list[dict]:
    """Дополнить подписки сервиса теми, за кем следят в ДРУГИХ сервисах.

    Смысл ровно один: релиз должен искаться там, где он появляется раньше, а не
    только там, где на артиста подписан аккаунт. Пока этого не было, Tidal-
    источник с нулём подписок отдавал пустоту, и новозеландское опережение на
    полсуток пропадало впустую.

    Имена берём из вишлиста — это то, чего владелец действительно ждёт, и это
    десятки записей, а не тысячи. Лейблы и SoundCloud пропускаем — там артиста нет.

    КТО именно «тот же артист» решает НЕ имя. `artist_identity` подтверждает
    тождество общими работами (ISRC/UPC, пересечение дискографий, лейблы) и
    хранит подтверждённый id НА самой подписке. Без подтверждения подписка в
    чужую витрину не добавляется вовсе: пропущенная находка мешает владельцу
    меньше, чем чужой релиз в ленте (жалоба с 03.09.2026 — «BOP», «Solomon
    Grey»). Привязка идёт по чуть-чуть на скане, в темпе радара; подтверждённое
    не протухает.
    """
    if (_cur_cfg() or {}).get("radar-cross-service") is False:
        return []
    if not _cur_has_creds(service):
        return []

    have = {str(a.get("id")) for a in (artists or [])}
    # Владелец: same-service артисты УЖЕ в подписках аккаунта → их из вишлиста не
    # добавляем (include_same_service=False). Гость: подписок нет вовсе, поэтому
    # берём ВСЕ записи вишлиста, включая этот же сервис (include_same_service=True).
    _wl = _cur_wl()
    entries = [e for e in (_wl or [])
               if e.get("kind") != "label" and str(e.get("name") or "").strip()
               and (include_same_service or (e.get("service") or "apple") != service)]
    if _radar_tenant.get() is not None:
        entries = entries[:_GUEST_SCAN_CAP]      # гость: потолок на скан
    if not entries:
        return []

    # Имя здесь только находит кандидатов; в скан уходит id, подтверждённый
    # общими работами подписки и витрины.
    _save = _cur_save()
    if await _ident.bind_pass(entries, None, _cur_cfg(),
                              spotify_state=(_ident.load_spotify_state(_cur_base())
                                             if _cur_base() else None)) and _save:
        _save(_wl)

    found = _ident.confirmed_map(entries, service)
    if _radar_tenant.get() is not None:
        # Гость: подписок аккаунта у него нет (или они на чужой учётке), поэтому
        # запись вишлиста, заведённая В ЭТОМ ЖЕ сервисе с его id, — и есть
        # подписка. Id выбран в самом каталоге сервиса, это не «имя», а личность,
        # подтверждать её через другие витрины не нужно. Без этого гость,
        # добавивший deadmau5 в Deezer с id 160, получал «проверено 0 артистов»
        # (живая проверка 22.11.2026).
        for e in entries:
            nm = str(e.get("name") or "").strip()
            aid = str(e.get("artist_id") or "").strip()
            if (nm and aid and nm not in found
                    and (e.get("service") or "apple") == service):
                found[nm] = {"id": aid, "name": e.get("name", "")}
    if len(entries) > len(found):
        print(f"[radar] {service}: {len(entries) - len(found)} of {len(entries)} "
              f"watchlist artists have no confirmed id - skipped: a name is not "
              f"an identity", flush=True)

    extra = [{"id": v["id"], "name": v.get("name") or nm, "via_xref": True}
             for nm, v in found.items() if str(v.get("id")) not in have]
    if extra:
        print(f"[radar] {service}: subscriptions {len(artists)}, added from watchlist "
              f"{len(extra)} (confirmed of {len(entries)} names)", flush=True)
    return extra


async def _tidal_user_id() -> str:
    token = _tidal_token()
    if not token:
        return ""
    uid = str(_decode_jwt(token).get("uid", "") or "")
    if uid:
        return uid
    return (_cur_cfg().get("tidal-user-id") or "").strip()


# ── Qobuz ─────────────────────────────────────────────────────────────────────

async def _qobuz_fetch_artist(sem: asyncio.Semaphore, c: httpx.AsyncClient,
                               artist: dict, app_id: str, headers: dict, cutoff: str) -> list[dict]:
    async with sem:
        try:
            r = await _get_retry(c, f"{_QOBUZ_API}/artist/get",
                params={"artist_id": artist["id"], "extra": "albums",
                        "limit": 100, "app_id": app_id},
                headers=headers, tries=2)
            if r.status_code != 200:
                return []
            items = (r.json().get("albums") or {}).get("items") or []
            out   = []
            for alb in items:
                date = (alb.get("release_date_original") or "")[:10]
                if not date or date < cutoff:
                    continue
                alb_id  = str(alb.get("id", ""))
                lbl_raw = alb.get("label")
                label   = lbl_raw.get("name", "") if isinstance(lbl_raw, dict) else str(lbl_raw or "")
                img_raw = alb.get("image")
                cover   = img_raw.get("large", "") if isinstance(img_raw, dict) else ""
                out.append({
                    "id":      alb_id,
                    "title":   alb.get("title", ""),
                    "artist":  artist.get("name", ""),
                    "type":    (alb.get("release_type") or "album").lower(),
                    "date":    date, "year": date[:4],
                    "tracks":  alb.get("tracks_count"),
                    "label":   label, "cover": cover,
                    "url":     alb.get("url", "") or f"https://open.qobuz.com/album/{alb_id}",
                    "hires":   alb.get("hires", False),
                    "artist_id": str(artist.get("id", "")),   # чтобы имя было кликабельно → страница артиста
                    "service": "qobuz",
                })
            return out
        except Exception:
            return []


async def _scan_qobuz(days: int = 30):
    app_id = _qobuz_app_id()
    token  = _qobuz_token()
    if not token:
        return {"ok": False, "error_key": "err.qobuz_no_token", "error": "Qobuz auth-token не настроен (Settings → Qobuz)", "releases": []}

    headers = {"X-User-Auth-Token": token, "X-App-Id": app_id}
    cutoff  = _cutoff(days)

    try:
        # 1 — paginate followed artists
        artists: list[dict] = []
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            offset = 0
            while _cur_subs("qobuz"):   # гость: подписки только СВОЕЙ учёткой
                r = await _get_retry(c, f"{_QOBUZ_API}/favorite/getUserFavorites",
                    params={"type": "artists", "limit": 50, "offset": offset, "app_id": app_id},
                    headers=headers)
                if r.status_code == 401:
                    return {"ok": False, "error_key": "err.qobuz_token_expired", "error": "Qobuz: токен истёк. Обнови qobuz-auth-token в Settings.", "releases": []}
                if r.status_code != 200:
                    if artists:
                        break   # частичный радар лучше пустого
                    return {"ok": False, "error": f"Qobuz API {r.status_code}", "releases": []}
                data  = r.json()
                items = (data.get("artists") or {}).get("items") or []
                artists.extend(items)
                total_rep = (data.get("artists") or {}).get("total", len(artists))
                if len(items) < 50 or len(artists) >= total_rep:
                    break
                offset += 50

        artists += await _watchlist_artists("qobuz", artists,
                                            include_same_service=_radar_tenant.get() is not None)
        if not artists:
            return {"ok": True, "releases": [], "artists_checked": 0}

        total = len(artists)
        if _broadcast:
            await _broadcast({"type": "releases_scan_start", "phase": "albums",
                               "total": total, "service": "qobuz"})

        # 2 — concurrent fan-out: 10 artists at a time
        completed  = [0]
        found_so_far = [0]
        step = max(1, total // 20)

        async with httpx.AsyncClient(timeout=_TIMEOUT, limits=httpx.Limits(max_connections=20)) as c:
            sem = asyncio.Semaphore(_CONCURRENCY)

            async def _fetch_one(artist: dict) -> list[dict]:
                result = await _qobuz_fetch_artist(sem, c, artist, app_id, headers, cutoff)
                completed[0] += 1
                found_so_far[0] += len(result)
                if _broadcast and (completed[0] % step == 0 or completed[0] == total):
                    await _broadcast({
                        "type": "releases_scan_progress",
                        "current": completed[0], "total": total,
                        "artist": artist.get("name", "?"),
                        "found":  found_so_far[0],
                        "service": "qobuz",
                    })
                return result

            batches = await asyncio.gather(*[_fetch_one(a) for a in artists])

        releases: list[dict] = []
        seen: set[str]       = set()
        for batch in batches:
            for rel in batch:
                if rel["id"] not in seen:
                    seen.add(rel["id"])
                    releases.append(rel)

        releases.sort(key=lambda x: x["date"], reverse=True)
        releases = await _identity_door(releases, "qobuz")

        if _broadcast:
            await _broadcast({"type": "releases_scan_done", "artists_checked": total,
                               "releases_count": len(releases), "service": "qobuz"})

        return {"ok": True, "releases": releases, "artists_checked": total}

    except Exception as e:
        return {"ok": False, "error": str(e), "releases": []}


# ── Tidal ─────────────────────────────────────────────────────────────────────

async def _tidal_fetch_artist(sem: asyncio.Semaphore, c: httpx.AsyncClient,
                               artist: dict, cc: str, hdr: dict, cutoff: str) -> list[dict]:
    async with sem:
        try:
            # paginate — some artists have 100+ releases
            items: list[dict] = []
            offset = 0
            while True:
                from ripster import tidal_cooldown as _tcd
                if _tcd.active():
                    break                       # бан пойман другим запросом — дальше не идём
                r = await _get_retry(c, f"{_TIDAL_API}/artists/{artist['id']}/albums",
                    params={"limit": 100, "offset": offset, "countryCode": cc, "filter": "ALL"},
                    headers=hdr, tries=2)
                if _tcd.note_response(r) or r.status_code != 200:
                    break
                page = r.json().get("items") or []
                items.extend(page)
                if len(page) < 100:
                    break
                offset += 100
            out = []
            for alb in items:
                date = (alb.get("releaseDate") or "")[:10]
                if not date or date < cutoff:
                    continue
                alb_id    = str(alb.get("id", ""))
                alb_type  = alb.get("type", "ALBUM").lower()
                type_norm = {"album": "album", "ep": "ep", "single": "single",
                             "compilation": "compilation"}.get(alb_type, "album")
                out.append({
                    "id":      alb_id,
                    "title":   alb.get("title", ""),
                    "artist":  artist.get("name", ""),
                    "type":    type_norm,
                    "date":    date, "year": date[:4],
                    "tracks":  alb.get("numberOfTracks"),
                    # Витрина даёт лейбл прямо в списке релизов — берём, пока он
                    # бесплатный: правило якоря судит по нему, а отдельного
                    # запроса на это не просит.
                    "label":   str(alb.get("label") or ""),
                    "cover":   _tidal_cover(alb.get("cover", "")),
                    "url":     f"https://listen.tidal.com/album/{alb_id}",
                    "artist_id": str(artist.get("id", "")),   # чтобы имя было кликабельно → страница артиста
                    "service": "tidal",
                    # Дата у Tidal бывает завтрашней, а файл уже отдаётся — это и
                    # есть новозеландское опережение. Отличить «уже можно взять»
                    # от анонса позволяет только этот флаг, поэтому несём его
                    # дальше вместо того, чтобы резать всё будущее по дате.
                    "stream_ready": bool(alb.get("streamReady", True)),
                })
            return out
        except Exception:
            return []


_TIDAL_CONCURRENCY = 3     # 10 разом на 351 артиста выжигали токен: 429 на ~5 ч (22.11)


async def _scan_tidal(days: int = 30):
    from ripster import tidal_cooldown as _tcd
    if _tcd.active():
        # Бан Tidal: не долбим (продлили бы), честно отдаём причину; кэш ленты цел.
        return {"ok": False, "error_key": "err.tidal_rate_limited",
                "error_args": {"until": _tcd.until_hhmm()},
                "error": f"Tidal временно ограничил запросы (до {_tcd.until_hhmm()})",
                "releases": []}
    token = _tidal_token()
    if not token:
        return {"ok": False, "error_key": "err.tidal_no_token", "error": "Tidal token не настроен (Settings → Tidal)", "releases": []}

    hdr    = {"Authorization": f"Bearer {token}"}
    cc     = _tidal_country()
    cutoff = _cutoff(days)

    try:
        user_id = await _tidal_user_id()
        if not user_id:
            return {"ok": False, "error_key": "err.tidal_no_user_id", "error": "Не удалось определить Tidal user_id", "releases": []}

        # 1 — paginate favourite artists
        artists: list[dict] = []
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            offset = 0
            while _cur_subs("tidal"):   # гость: подписки только СВОЕЙ учёткой
                r = await _get_retry(c, f"{_TIDAL_API}/users/{user_id}/favorites/artists",
                    params={"limit": 100, "offset": offset, "countryCode": cc},
                    headers=hdr)
                if r.status_code == 401:
                    return {"ok": False, "error_key": "err.tidal_token_expired_settings", "error": "Tidal: токен истёк. Обнови в Settings → Tidal.", "releases": []}
                if r.status_code != 200:
                    # Отдали то, что уже собрали до сбоя — частичный радар лучше пустого.
                    if artists:
                        break
                    return {"ok": False, "error": f"Tidal API {r.status_code}", "releases": []}
                data  = r.json()
                items = data.get("items") or []
                for it in items:
                    a = it.get("item") or it
                    if a.get("id"):
                        artists.append(a)
                if len(items) < 100:
                    break
                offset += 100

        # Служебный Tidal-аккаунт держат ради новозеландской витрины, а не ради
        # подписок — их там ноль. Без этой строки источник всегда пуст.
        artists += await _watchlist_artists("tidal", artists,
                                            include_same_service=_radar_tenant.get() is not None)
        if not artists:
            return {"ok": True, "releases": [], "artists_checked": 0}

        total = len(artists)
        if _broadcast:
            await _broadcast({"type": "releases_scan_start", "phase": "albums",
                               "total": total, "service": "tidal"})

        # 2 — concurrent fan-out
        completed    = [0]
        found_so_far = [0]
        step = max(1, total // 20)

        async with httpx.AsyncClient(timeout=_TIMEOUT, limits=httpx.Limits(max_connections=20)) as c:
            sem = asyncio.Semaphore(_TIDAL_CONCURRENCY)

            async def _fetch_one(artist: dict) -> list[dict]:
                result = await _tidal_fetch_artist(sem, c, artist, cc, hdr, cutoff)
                completed[0] += 1
                found_so_far[0] += len(result)
                if _broadcast and (completed[0] % step == 0 or completed[0] == total):
                    await _broadcast({
                        "type": "releases_scan_progress",
                        "current": completed[0], "total": total,
                        "artist": artist.get("name", "?"),
                        "found":  found_so_far[0],
                        "service": "tidal",
                    })
                return result

            batches = await asyncio.gather(*[_fetch_one(a) for a in artists])

        releases: list[dict] = []
        seen: set[str]       = set()
        for batch in batches:
            for rel in batch:
                if rel["id"] not in seen:
                    seen.add(rel["id"])
                    releases.append(rel)

        releases.sort(key=lambda x: x["date"], reverse=True)
        releases = await _identity_door(releases, "tidal")

        if _broadcast:
            await _broadcast({"type": "releases_scan_done", "artists_checked": total,
                               "releases_count": len(releases), "service": "tidal"})

        return {"ok": True, "releases": releases, "artists_checked": total}

    except Exception as e:
        return {"ok": False, "error": str(e), "releases": []}


# ── Deezer ────────────────────────────────────────────────────────────────────
# Последний источник, которого не хватало радару: Spotify, Qobuz, Tidal, Apple,
# BBC и SoundCloud уже были. ARL — это полноценная сессия аккаунта, и любимые
# артисты читаются из неё напрямую, без отдельного OAuth.

async def _deezer_user_session(arl: str) -> tuple[str, str]:
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, cookies={"arl": arl}) as c:
            r = await c.post("https://www.deezer.com/ajax/gw-light.php",
                             params={"method": "deezer.getUserData",
                                     "api_version": "1.0", "api_token": ""})
        res = (r.json() or {}).get("results") or {}
        uid = str((res.get("USER") or {}).get("USER_ID") or "")
        tok = str(res.get("checkForm") or "")
        return uid, tok
    except Exception:
        return "", ""


async def _deezer_user_id(arl: str) -> str:
    uid, _ = await _deezer_user_session(arl)
    return uid


# Публичный API Deezer: 50 запросов за 5 с, превышение приходит как HTTP 200 с
# {"error": {"code": 4, "message": "Quota limit exceeded"}} — _get_retry его не
# видит (повторяет только 5xx). Скан на ~400 артистов с параллелизмом 10 пробивал
# лимит, и треть ответов молча становилась «у артиста нет релизов»: два скана
# подряд одним кодом давали 116 и 97 релизов (замер 22.11.2026: из 150 запросов
# 50 — code 4). Поэтому code 4 повторяем с паузой на окно лимита.
_DZ_QUOTA_CODE = 4
_DZ_QUOTA_TRIES = 5
_DZ_QUOTA_WAIT_S = 2.0
_dz_quota_failed = 0          # счётчик артистов, не добранных и после повторов


async def _deezer_get_json(c: httpx.AsyncClient, url: str, **kw) -> dict:
    """GET к api.deezer.com с повтором на исчерпанную квоту. Возвращает JSON;
    если квота так и не отпустила — JSON с ошибкой (вызывающий решает сам)."""
    j: dict = {}
    for attempt in range(_DZ_QUOTA_TRIES):
        r = await _get_retry(c, url, tries=2, **kw)
        try:
            j = r.json() or {}
        except Exception:                                         # noqa: BLE001
            return {}
        err = j.get("error") if isinstance(j, dict) else None
        if not (isinstance(err, dict) and err.get("code") == _DZ_QUOTA_CODE):
            return j
        await asyncio.sleep(_DZ_QUOTA_WAIT_S * (attempt + 1))
    return j


async def _deezer_fetch_artist(sem: asyncio.Semaphore, c: httpx.AsyncClient,
                               artist: dict, cutoff: str,
                               gw_token: str = "") -> list[dict]:
    global _dz_quota_failed
    async with sem:
        try:
            aid = str(artist.get("id") or "")
            if not aid:
                return []
            # Prefer authenticated gw-light.php when gw_token is available:
            # avoids public API quota (code 4) and sees NZ/early storefront releases.
            if gw_token:
                try:
                    rg = await c.post(
                        "https://www.deezer.com/ajax/gw-light.php",
                        params={"method": "album.getDiscography", "api_version": "1.0", "api_token": gw_token},
                        json={"art_id": aid, "filter_role_id": [0, 5], "lang": "en",
                              "nb": 40, "nb_songs": 0, "start": 0},
                    )
                    if rg.status_code == 200:
                        items = ((rg.json() or {}).get("results") or {}).get("data") or []
                        if items:
                            out = []
                            _type_map = {"0": "single", "1": "album", "2": "compilation", "3": "ep"}
                            for alb in items:
                                date = str(alb.get("DIGITAL_RELEASE_DATE") or alb.get("PHYSICAL_RELEASE_DATE") or "")[:10]
                                if not date or date < cutoff:
                                    continue
                                alb_id = str(alb.get("ALB_ID") or "")
                                if not alb_id:
                                    continue
                                pic = str(alb.get("ALB_PICTURE") or "")
                                cover = f"https://e-cdns-images.dzcdn.net/images/cover/{pic}/250x250-000000-80-0-0.jpg" if pic else ""
                                rt = _type_map.get(str(alb.get("TYPE") or "1"), "album")
                                out.append({
                                    "id":      f"dz{alb_id}",
                                    "title":   alb.get("ALB_TITLE", ""),
                                    "artist":  artist.get("name", ""),
                                    "type":    rt,
                                    "date":    date, "year": date[:4],
                                    "tracks":  alb.get("NUMBER_TRACK"),
                                    "label":   str(alb.get("LABEL_NAME") or ""),
                                    "cover":   cover,
                                    "url":     f"https://www.deezer.com/album/{alb_id}",
                                    "artist_id": aid,
                                    "service": "deezer",
                                })
                            return out
                except Exception:
                    pass

            j = await _deezer_get_json(c, f"https://api.deezer.com/artist/{aid}/albums",
                                       params={"limit": 50})
            if isinstance(j.get("error"), dict):
                _dz_quota_failed += 1
                return []
            out = []
            for alb in (j.get("data") or []):
                date = str(alb.get("release_date") or "")[:10]
                if not date or date < cutoff:
                    continue
                alb_id = str(alb.get("id") or "")
                if not alb_id:
                    continue
                rt = (alb.get("record_type") or "album").lower()
                out.append({
                    "id":      f"dz{alb_id}",
                    "title":   alb.get("title", ""),
                    "artist":  artist.get("name", ""),
                    "type":    {"album": "album", "ep": "ep", "single": "single",
                                "compile": "compilation"}.get(rt, rt),
                    "date":    date, "year": date[:4],
                    "tracks":  alb.get("nb_tracks"),
                    # Витрина даёт лейбл прямо в списке релизов — берём, пока он
                    # бесплатный: правило якоря судит по нему, а отдельного
                    # запроса на это не просит.
                    "label":   str(alb.get("label") or ""),
                    "cover":   alb.get("cover_medium") or alb.get("cover") or "",
                    "url":     alb.get("link") or f"https://www.deezer.com/album/{alb_id}",
                    "artist_id": aid,
                    "service": "deezer",
                })
            return out
        except Exception:
            return []


async def _scan_deezer(days: int = 30):
    arl = (_cur_cfg().get("deezer-arl") or "").strip() if _cur_cfg() else ""
    if not arl:
        return {"ok": False, "error_key": "err.deezer_no_arl", "error": "Deezer ARL не настроен (Settings → Deezer)", "releases": []}

    uid, gw_token = await _deezer_user_session(arl)
    if not uid:
        return {"ok": False, "error_key": "err.deezer_arl_invalid", "error": "Deezer: ARL недействителен или истёк — обнови его в Settings.",
                "releases": []}

    cutoff = _cutoff(days)
    try:
        artists: list[dict] = []
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            index = 0
            while _cur_subs("deezer"):   # гость: подписки только СВОЕЙ учёткой
                j = await _deezer_get_json(c, f"https://api.deezer.com/user/{uid}/artists",
                                           params={"limit": 100, "index": index})
                if j.get("error"):
                    return {"ok": False,
                            "error": f"Deezer API: {str(j.get('error'))[:120]}", "releases": []}
                items = j.get("data") or []
                artists.extend(items)
                if len(items) < 100 or not j.get("next"):
                    break
                index += 100

        artists += await _watchlist_artists("deezer", artists,
                                            include_same_service=_radar_tenant.get() is not None)
        if not artists:
            return {"ok": True, "releases": [], "artists_checked": 0}

        total = len(artists)
        if _broadcast:
            await _broadcast({"type": "releases_scan_start", "phase": "albums",
                              "total": total, "service": "deezer"})

        completed = [0]
        found_so_far = [0]
        step = max(1, total // 20)

        async with httpx.AsyncClient(timeout=_TIMEOUT,
                                     cookies={"arl": arl},
                                     limits=httpx.Limits(max_connections=20)) as c:
            sem = asyncio.Semaphore(_CONCURRENCY)

            async def _fetch_one(a: dict) -> list[dict]:
                res = await _deezer_fetch_artist(sem, c, a, cutoff, gw_token=gw_token)
                completed[0] += 1
                found_so_far[0] += len(res)
                if _broadcast and (completed[0] % step == 0 or completed[0] == total):
                    await _broadcast({"type": "releases_scan_progress",
                                      "current": completed[0], "total": total,
                                      "artist": a.get("name", "?"),
                                      "found": found_so_far[0], "service": "deezer"})
                return res

            global _dz_quota_failed
            _dz_quota_failed = 0
            batches = await asyncio.gather(*[_fetch_one(a) for a in artists])
        if _dz_quota_failed:
            print(f"[radar] deezer: {_dz_quota_failed} of {total} artists not fetched "
                  f"(Deezer error after {_DZ_QUOTA_TRIES} tries) - their releases are "
                  f"missing from this scan", flush=True)

        releases: list[dict] = []
        seen: set[str] = set()
        for batch in batches:
            for rel in batch:
                if rel["id"] not in seen:
                    seen.add(rel["id"])
                    releases.append(rel)
        releases.sort(key=lambda x: x["date"], reverse=True)
        releases = await _identity_door(releases, "deezer")

        if _broadcast:
            await _broadcast({"type": "releases_scan_done", "artists_checked": total,
                              "releases_count": len(releases), "service": "deezer"})
        return {"ok": True, "releases": releases, "artists_checked": total}
    except Exception as e:
        return {"ok": False, "error": str(e), "releases": []}
