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
from fastapi import APIRouter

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
# Радар фан-аутит сотни артистов из вишлиста → живой скан 50–70 с. Через туннель
# ответ режется пустым 502 на ~10.8 с → ПУСТОЙ радар, хотя релизы есть. Поэтому
# отдаём последний кэш МГНОВЕННО, а устаревший обновляем в фоне. force=1 всегда
# гонит живой скан. Кэш переживает рестарт. Кэшируем только ok-результаты.
_REL_CACHE: dict = {}
_REL_CACHE_FILE = None
_REL_CACHE_TTL = 20 * 60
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


async def _cached_releases(service: str, days: int, force: bool, run):
    """Отдать кэш мгновенно (туннель-безопасно), устаревший обновить в фоне."""
    import time as _time
    key = f"{service}:{days}"
    ent = _REL_CACHE.get(key)
    now = _time.time()
    if ent and not force and isinstance(ent.get("data"), dict) and ent["data"].get("ok"):
        age = now - float(ent.get("at", 0))
        if (age > _REL_CACHE_TTL and key not in _rel_refreshing
                and not (_downloads_busy() and age < _BG_MAX_DEFER * _REL_CACHE_TTL)):
            _rel_refreshing.add(key)

            async def _bg():
                try:
                    fresh = await run()
                    if fresh.get("ok"):
                        _REL_CACHE[key] = {"at": _time.time(), "data": fresh}
                        _rel_cache_save()
                except Exception as e:                            # noqa: BLE001
                    print(f"[radar] {service} bg refresh error: {e}", flush=True)
                finally:
                    _rel_refreshing.discard(key)

            asyncio.create_task(_bg())
        return {**ent["data"], "cached": True, "cache_age": int(age)}
    res = await run()
    if isinstance(res, dict) and res.get("ok"):
        _REL_CACHE[key] = {"at": now, "data": res}
        _rel_cache_save()
    return res


@router.get("/api/releases/qobuz")
async def qobuz_releases(days: int = 30, force: int = 0):
    return await _cached_releases("qobuz", days, bool(force), lambda: _scan_qobuz(days))


@router.get("/api/releases/tidal")
async def tidal_releases(days: int = 30, force: int = 0):
    return await _cached_releases("tidal", days, bool(force), lambda: _scan_tidal(days))


@router.get("/api/releases/deezer")
async def deezer_releases(days: int = 30, force: int = 0):
    return await _cached_releases("deezer", days, bool(force), lambda: _scan_deezer(days))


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
    return _ident.feed_filter(releases, _watchlist or [], _base_dir,
                              _save_watchlist)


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
    return (_config.get("qobuz-app-id") or "").strip() or "312369995"

def _qobuz_token() -> str:
    return (_config.get("qobuz-auth-token") or "").strip()

def _tidal_token() -> str:
    return (_config.get("tidal-token") or "").strip()

def _tidal_country() -> str:
    return (_config.get("tidal-country") or "US").strip().upper() or "US"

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

async def _watchlist_artists(service: str, artists: list) -> list[dict]:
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
    if (_config or {}).get("radar-cross-service") is False:
        return []
    if not _xref.has_credentials(service):
        return []

    have = {str(a.get("id")) for a in (artists or [])}
    entries = [e for e in (_watchlist or [])
               if e.get("kind") != "label" and str(e.get("name") or "").strip()
               and (e.get("service") or "apple") != service]
    if not entries:
        return []

    # Имя здесь только находит кандидатов; в скан уходит id, подтверждённый
    # общими работами подписки и витрины.
    if await _ident.bind_pass(entries, None, _config,
                              spotify_state=(_ident.load_spotify_state(_base_dir)
                                             if _base_dir else None)) and _save_watchlist:
        _save_watchlist(_watchlist)

    found = _ident.confirmed_map(entries, service)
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
    return (_config.get("tidal-user-id") or "").strip()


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
            while True:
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

        artists += await _watchlist_artists("qobuz", artists)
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
                r = await _get_retry(c, f"{_TIDAL_API}/artists/{artist['id']}/albums",
                    params={"limit": 100, "offset": offset, "countryCode": cc, "filter": "ALL"},
                    headers=hdr, tries=2)
                if r.status_code != 200:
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


async def _scan_tidal(days: int = 30):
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
            while True:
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
        artists += await _watchlist_artists("tidal", artists)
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
            sem = asyncio.Semaphore(_CONCURRENCY)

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

async def _deezer_user_id(arl: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, cookies={"arl": arl}) as c:
            r = await c.post("https://www.deezer.com/ajax/gw-light.php",
                             params={"method": "deezer.getUserData",
                                     "api_version": "1.0", "api_token": ""})
        return str((((r.json() or {}).get("results") or {}).get("USER") or {}).get("USER_ID") or "")
    except Exception:
        return ""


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
                               artist: dict, cutoff: str) -> list[dict]:
    global _dz_quota_failed
    async with sem:
        try:
            aid = str(artist.get("id") or "")
            if not aid:
                return []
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
    arl = (_config.get("deezer-arl") or "").strip() if _config else ""
    if not arl:
        return {"ok": False, "error_key": "err.deezer_no_arl", "error": "Deezer ARL не настроен (Settings → Deezer)", "releases": []}

    uid = await _deezer_user_id(arl)
    if not uid:
        return {"ok": False, "error_key": "err.deezer_arl_invalid", "error": "Deezer: ARL недействителен или истёк — обнови его в Settings.",
                "releases": []}

    cutoff = _cutoff(days)
    try:
        artists: list[dict] = []
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            index = 0
            while True:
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

        artists += await _watchlist_artists("deezer", artists)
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
                                     limits=httpx.Limits(max_connections=20)) as c:
            sem = asyncio.Semaphore(_CONCURRENCY)

            async def _fetch_one(a: dict) -> list[dict]:
                res = await _deezer_fetch_artist(sem, c, a, cutoff)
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
