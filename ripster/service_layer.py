"""
Service resolution — URL detection, quality defaults, engine routing.

All functions that map URLs / service-names to capabilities live here so
app.py does not need to own domain logic.

Call install(config) once at startup so quality / engine lookups see the
live, mutable config dict without any extra plumbing.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse, urlunparse

_config: dict = {}


def install(config: dict) -> None:
    global _config
    _config = config


# ── Recognised music service hostnames ────────────────────────────────────────

ALLOWED_HOSTS: frozenset[str] = frozenset({
    "music.apple.com",
    "qobuz.com", "www.qobuz.com", "open.qobuz.com",
    "deezer.com", "www.deezer.com", "deezer.page.link",
    "tidal.com", "listen.tidal.com",
    "spotify.com", "open.spotify.com", "spotify.link", "spotify.app.link",
    "soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com",
    "beatport.com", "www.beatport.com",
    "jiosaavn.com", "www.jiosaavn.com",
    "music.yandex.ru", "music.yandex.com", "music.yandex.kz", "music.yandex.by",
    "bbc.co.uk", "www.bbc.co.uk",
    # YouTube: витрина, мобильная страница, короткая ссылка «Поделиться» и
    # музыкальная витрина (music.youtube.com — оттот туда же, на тот же движок).
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be",
    # Sber Zvuk: витрина релиза/трека/плейлиста. `music.zvuk.com` — та же
    # витрина с поддомена, `sber-zvuk.com` изредка встречается в share-ссылках.
    "zvuk.com", "www.zvuk.com", "m.zvuk.com", "music.zvuk.com",
    "sber-zvuk.com", "www.sber-zvuk.com",
})


def validate_url(url: str) -> bool:
    """Return True if *url* belongs to any supported music service."""
    try:
        h = (urlparse(url).hostname or "").lower()
        return any(h == d or h.endswith("." + d) for d in ALLOWED_HOSTS)
    except Exception:
        return False


# Хосты-псевдонимы, которые сервисы отдают своей же кнопкой «Поделиться», но
# которые их собственные инструменты не разбирают.
_HOST_ALIASES = {
    # Apple Music делится ссылками через geo.music.apple.com — редирект на
    # витрину по стране. Регексы Go-загрузчика принимают только music /
    # beta.music / classical.music, поэтому такая ссылка не разбиралась вовсе:
    # инструмент отвечал «Failed to get album response» и выходил с кодом 0,
    # то есть провал выглядел как успех. Поймано 28.07.2026 на задаче, где
    # альбом целиком качался, а отдельный трек по share-ссылке — нет.
    "geo.music.apple.com": "music.apple.com",
}


def jiosaavn_canonical_url(url: str) -> str:
    """Страница текста песни JioSaavn → страница самой песни.

    Сайт отдаёт кнопкой «Поделиться» и поисковикам ссылку на страницу текста:
    `/lyrics/<slug>-lyrics/<TOKEN>`. Хвост — тот же кодированный id трека, что и
    в `/song/<slug>/<TOKEN>`, но модуль OrpheusDL знает только song/album/
    playlist/featured/artist: на `/lyrics/` он печатает `Invalid URL` и выходит
    с кодом 0, то есть провал выглядит как «ничего не случилось». Поймано
    28.09.2026 на госте бота (`/lyrics/kobita-lyrics/KQATZD5ZTlU`)."""
    try:
        p = urlparse(url)
        if "jiosaavn.com" not in (p.hostname or "").lower():
            return url
        parts = [s for s in p.path.split("/") if s]
        if len(parts) >= 3 and parts[0].lower() == "lyrics":
            slug = re.sub(r"-lyrics$", "", parts[1], flags=re.I) or parts[1]
            return urlunparse(p._replace(path=f"/song/{slug}/{parts[-1]}",
                                         query="", fragment=""))
    except Exception:
        pass
    return url


# Короткие ссылки «Поделиться» Spotify: `open.spotify.com/s/<код>` (новый вид из
# приложения), `spotify.link/<код>` и `spotify.app.link/<код>`. Ни Orpheus, ни
# Go-загрузчик, ни конвертер их не знают — задача уходила в очередь и падала
# «error» на качестве HiFi (владелец 30.09.2026, /s/FHerf2S). Разворачиваем в
# канонический `open.spotify.com/<тип>/<id>` один раз на входе.
_RE_SP_SHORT = re.compile(
    r"^https?://(?:open\.spotify\.com/s/[\w-]+|spotify\.link/[\w-]+|spotify\.app\.link/[\w-]+)",
    re.I)
_RE_SP_CANON = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?"
    r"(track|album|playlist|artist|episode|show)/([A-Za-z0-9]{22})", re.I)


_RE_SP_SCHEME_CFG = re.compile(
    r'id="urlSchemeConfig"[^>]*>\s*([A-Za-z0-9+/=_-]+)\s*<', re.I)


def canonical_spotify_from_page(html: str) -> str:
    """Настоящий ответ `open.spotify.com/s/<код>` (замер Qwen 30.09, снимок 022):
    200 БЕЗ редиректа, адрес лежит только в `<script id="urlSchemeConfig">` как
    base64 от JSON с `redirectUrl`. Сначала он, потом обычные каноны в тексте."""
    m = _RE_SP_SCHEME_CFG.search(html or "")
    if m:
        try:
            import base64
            import json
            raw = m.group(1)
            cfg = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            for key in ("redirectUrl", "urlScheme"):
                got = canonical_spotify_from_text(str(cfg.get(key) or "")) or \
                    _from_scheme(str(cfg.get(key) or ""))
                if got:
                    return got
        except Exception:                                   # noqa: BLE001
            pass
    return canonical_spotify_from_text(html)


def _from_scheme(text: str) -> str:
    m = re.match(r"spotify://(track|album|playlist|artist|episode|show)/([A-Za-z0-9]{22})", text or "", re.I)
    return f"https://open.spotify.com/{m.group(1).lower()}/{m.group(2)}" if m else ""


def is_spotify_short_link(url: str) -> bool:
    return bool(_RE_SP_SHORT.match((url or "").strip()))


def canonical_spotify_from_text(text: str) -> str:
    """Первая каноническая ссылка Spotify в тексте (адрес после редиректа или
    HTML страницы-заглушки: og:url / canonical). Пусто — не нашли."""
    from urllib.parse import unquote
    m = _RE_SP_CANON.search(unquote(text or ""))
    return f"https://open.spotify.com/{m.group(1).lower()}/{m.group(2)}" if m else ""


def expand_spotify_short_link(url: str, *, timeout: float = 10.0) -> str:
    """Синхронно (звать через to_thread из async). Не короткая ссылка — как есть;
    не развернулась — как есть же, и вызывающий решает, что сказать человеку."""
    if not is_spotify_short_link(url):
        return url
    try:
        import httpx
        ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
        with httpx.Client(follow_redirects=True, timeout=timeout,
                          headers={"User-Agent": ua}) as c:
            r = c.get(url.strip())
            for h in list(r.history) + [r]:
                for cand in (str(h.url), h.headers.get("location", "")):
                    got = canonical_spotify_from_text(cand)
                    if got:
                        return got
            got = canonical_spotify_from_page(r.text[:400_000])
            if got:
                return got
    except Exception as e:                                  # noqa: BLE001
        print(f"[spotify] short link not expanded: {type(e).__name__}: {e}", flush=True)
    return url


def normalize_url(url: str) -> str:
    """Привести ссылку к виду, который понимают движки. Пустое/чужое — как есть."""
    try:
        url = jiosaavn_canonical_url(url)
        p = urlparse(url)
        host = (p.hostname or "").lower()
        target = _HOST_ALIASES.get(host)
        if not target:
            return url
        netloc = target + (f":{p.port}" if p.port else "")
        return urlunparse(p._replace(netloc=netloc))
    except Exception:
        return url


def detect_service(url: str) -> str:
    """Map a music URL to its service key."""
    u = url.lower()
    if "music.apple.com" in u: return "apple"
    if "qobuz.com"       in u: return "qobuz"
    if "deezer.com"      in u: return "deezer"
    if "deezer.page"     in u: return "deezer"
    if "tidal.com"       in u: return "tidal"
    if "spotify.com"     in u: return "spotify"
    if "spotify.link"    in u or "spotify.app.link" in u: return "spotify"
    if "soundcloud.com"  in u: return "soundcloud"
    if "beatport.com"    in u: return "beatport"
    if "jiosaavn.com"    in u: return "jiosaavn"
    if "music.yandex."   in u: return "yandex"
    if "bbc.co.uk"       in u: return "bbc"
    # Порядок важен: `music.youtube.` проверяем раньше `youtube.com`, иначе
    # музыкальная ссылка тоже падала бы в общую ветку (результат тот же движок,
    # но читаемость правила теряется).
    if "music.youtube."  in u: return "youtube"
    if "youtube.com"     in u or "youtu.be" in u: return "youtube"
    # Одна ветка накрывает и `sber-zvuk.com`: подстрока `zvuk.com` есть и в нём.
    if "zvuk.com"        in u: return "zvuk"
    return "unknown"


# Apple music-video detection lives in the single Apple-routing source of truth
# (ripster/apple_router.py); re-exported here for backward compatibility.
from ripster.apple_router import is_apple_music_video  # noqa: F401,E402


def default_quality(svc: str) -> str:
    """Return the configured default quality string for a given service."""
    if svc == "spotify" and _config.get("spotify-engine") == "orpheus_spotify":
        return _config.get("orpheus-quality", "hifi")
    # SoundCloud: with a Go+ OAuth token the CDM/Lucida engines unlock AAC 256
    # ("hq"). Default to it so the quality label + save folder match what is
    # actually downloaded — otherwise an AAC-256 file lands in an "MP3 128"
    # folder. Falls back to the free MP3 128 stream when no token is set.
    sc_default = "hq" if (_config.get("soundcloud-oauth-token") or "").strip() else "mp3"
    return {
        "apple":      _config.get("quality", "alac"),
        "qobuz":      _config.get("qobuz-quality", "27"),
        "deezer":     _config.get("deezer-quality", "flac"),
        "tidal":      _config.get("tidal-quality", "lossless"),
        "spotify":    _config.get("quality", "alac"),   # will be converted
        "soundcloud": sc_default,
        "beatport":   _config.get("beatport-quality", "hifi"),
        "jiosaavn":   _config.get("jiosaavn-quality", "high"),
        "yandex":     _config.get("yandex-quality", "flac"),
        "bbc":        "mp3",
        # Единственный тир движка: лучший AAC, который YouTube отдаёт анонимно
        # (замер — 128 кбит/с; 256 существует только в DRM-ветке Music Premium).
        "youtube":    "aac_128",
        # Зеркало tiers ZvukEngine (flac/mp3_320/mp3_128); id качества совпадает
        # с _QUALITY_MAP движка, иначе движок молча подставит flac.
        "zvuk":       _config.get("zvuk-quality", "flac"),
    }.get(svc, "alac")


def engine_for_svc(svc: str) -> str:
    """Map a service key to the engine name that should handle it."""
    from ripster import source_mode as _sm
    if _sm.use_flex(_config, svc):          # режим «Премиум Ripster» (ПК-клиент, ключ поддержки активен)
        return "flex"
    if svc == "spotify":
        if _config.get("spotify-engine") == "orpheus_spotify":
            return "orpheus_spotify"
    if svc == "beatport":
        return "orpheus_beatport"
    if svc == "jiosaavn":
        return "orpheus_jiosaavn"
    if svc == "soundcloud":
        # Prefer the pywidevine engine when a device file is available — handles
        # DRM-protected tracks (now the majority of SC content) that Lucida
        # cannot decrypt. Falls back to Lucida for the public/non-DRM ones.
        try:
            from ripster.engines.sc_widevine import is_available
            if is_available(_config):
                return "sc_widevine"
        except Exception:
            pass
        return "soundcloud"
    return {
        "apple":      _config.get("engine", "zhaarey"),
        "deezer":     "deezer",
        "qobuz":      "qobuz",
        "tidal":      "tidal",
        "soundcloud": "soundcloud",
        "yandex":     "yandex",
        "bbc":        "bbc",
        "youtube":    "youtube",
        # Маршрут привязан заранее: без токена движок отвечает отказом ещё до
        # старта дочернего процесса (runner._zvuk_preflight), а не падает в
        # Apple-ветку с чужим качеством.
        "zvuk":       "zvuk",
    }.get(svc, _config.get("engine", "zhaarey"))
