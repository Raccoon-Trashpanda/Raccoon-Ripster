"""Sber Zvuk downloader — standalone script, no ripster import.

Launched by ``ripster/engines/zvuk.py`` as
``python zvuk_run.py -u <url> --quality <q> --dir <out>`` with the auth token in
the ``ZVUK_TOKEN`` env var (never argv — argv is visible in `ps`).
Talks to the Zvuk HTTP API with httpx and prints one line per event so the
engine's ``iter_events`` can parse progress:

    [N/M] <artist> — <title>       ← track start
    [N/M] saved <abs path>         ← file landed on disk (success marker)
    [N/M] ERROR: <reason>          ← this track failed
    ZVUK_AUTH_ERROR: …             ← token rejected (401/403)
    ZVUK_BOT_WALL: …               ← anti-bot answered HTML instead of JSON
    ZVUK_QUALITY_SHORTFALL: …      ← lossless asked, lossy delivered
    ZVUK_ACTUAL_QUALITY <q>        ← quality really delivered, once at the end

API KNOWLEDGE (19.10.2026) — endpoints, envelopes and field names were taken
from two independent, actively maintained public clients and cross-checked
against each other:
  * github.com/skarrok/zvuk-dl-rs  (Rust, src/zvuk/{client,dto,entities}.rs)
  * github.com/trudenboy/zvuk-music (Python, utils/request.py, graphql/*.graphql)
Both agree: host is ``zvuk.com`` itself (NOT api.zvuk.com — that vhost answers
404 to every path we tried), REST lives under ``/api/tiny`` and GraphQL under
``/api/v1/graphql``. Routing was then confirmed live, without an account:
/api/tiny/releases → 401 JSON, /api/v1/graphql → 401, /api/tiny/tracks → 404
nginx (so track metadata is GraphQL-only, and that is what gql_tracks does),
/api/tiny/track/stream → 418 HTML (anti-bot), and a made-up path → 404, which
is what makes the 401s mean "endpoint exists, token bad".

What is STILL unverified: every response BODY. Without a token nothing ever
answered JSON, so field names are "agreed on by two reference implementations",
not "observed" — anything the API says differently is tagged
``TODO(verify-live)``. See docs/ZVUK_ENGINE.md for the table and for what to
check first once a token exists.
"""
from __future__ import annotations

import sys

# Console muffler: the owner's terminal is cp1251, and a title with e.g. an
# arrow or CJK box-drawing char would crash stdout AFTER the work already
# succeeded. Silence only the un-encodable; keep Russian readable.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

# The script's own folder (ripster/engines) lands in sys.path[0] and holds
# files like base.py/errors.py. Drop it so a stdlib or third-party name is
# never shadowed by an engine module (same guard as deemix_hires_run.py).
import os
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

API_HOST = "https://zvuk.com"
TINY = f"{API_HOST}/api/tiny"
GRAPHQL_URL = f"{API_HOST}/api/v1/graphql"

# Marker prefixes — the engine keys off these strings, keep in sync with
# ripster/engines/zvuk.py.
MARK_NO_TOKEN = "ZVUK_NO_TOKEN"
MARK_AUTH = "ZVUK_AUTH_ERROR"
MARK_BOT = "ZVUK_BOT_WALL"
MARK_SHORTFALL = "ZVUK_QUALITY_SHORTFALL"
MARK_ACTUAL = "ZVUK_ACTUAL_QUALITY"

# quality param vocabulary of /api/tiny/track/stream, per both clients:
# "flac" | "high" (320) | "mid" (128).
_EXT_FOR_QUALITY = {"flac": "flac", "high": "mp3", "mid": "mp3"}
# lossy tiers, worst last — FLAC falls back to HIGH when a track has no lossless.
_FALLBACK = {"flac": "high", "high": "mid", "mid": ""}
# Better tier = higher number; used to report the WORST thing actually delivered.
# "" (0) — самый нижний уровень: _FALLBACK цепочкой доходит до него, и min() по
# доставленному не должен на пустом качестве ни упасть, ни выдать неверный итог.
_RANK = {"": 0, "mid": 1, "high": 2, "flac": 3}

# Playlist tracks come from GraphQL (the REST /api/tiny has no playlist path in
# either reference client). Selection mirrors zvuk-music's getPlaylistTracks.
_GQL_PLAYLIST = """query getPlaylistTracks($id: ID!, $limit: Int = 50, $offset: Int = 0) {
  playlistTracks(id: $id, limit: $limit, offset: $offset) {
    id
    title
    duration
    explicit
    artists { id title }
    release { id title date type image { src } }
  }
}"""

# Track metadata — selection mirrors zvuk-dl-rs' getFullTrack (flat `artistNames`
# and `hasFlac` are the fields we actually need: the lossless decision and the
# album/artist tags).
_GQL_FULL_TRACK = """query getFullTrack($ids: [ID!]!) {
  getTracks(ids: $ids) {
    id
    title
    position
    duration
    explicit
    artistNames
    hasFlac
    image { src }
    release { id title date type image { src } }
  }
}"""

_RE_ITEM = re.compile(
    r"https?://(?:www\.|m\.)?(?:sber-)?zvuk\.com/(release|track|playlist)/(\d+)",
    re.I,
)


class AuthError(RuntimeError):
    """Token missing/rejected — the run cannot produce any file."""


class BotWall(RuntimeError):
    """Anti-bot (servicepipe checkjs) answered HTML instead of JSON."""


def parse_item(url: str):
    """Return ("release"|"track"|"playlist", id) or None."""
    m = _RE_ITEM.search(url or "")
    if not m:
        return None
    return m.group(1).lower(), m.group(2)


def _headers(token: str) -> dict:
    # Zvuk reads the session from the `auth` cookie (that is what zvuk-dl-rs
    # installs into its jar); the X-Auth-Token header is what zvuk-music sends.
    # Sending both costs nothing and covers whichever the endpoint honours.
    # TODO(verify-live): confirm which of the two the stream endpoint accepts.
    return {
        "cookie": f"auth={token}",
        "x-auth-token": token,
        "accept": "application/json, text/plain, */*",
        "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "referer": f"{API_HOST}/",
        "origin": API_HOST,
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    }


def _json(client, method, url, **kw):
    """Request and decode JSON, translating Zvuk's failure modes into markers.

    The anti-bot answers 200/307 with an HTML page, so status alone is not
    enough — the content shape has to be checked too.
    """
    r = client.request(method, url, timeout=30, **kw)
    if r.status_code in (401, 403):
        raise AuthError(f"HTTP {r.status_code} from {url} — токен отвергнут")
    body = r.text or ""
    head = body.lstrip()[:200].lower()
    if "<html" in head or "<!doctype" in head or "bot activity" in head:
        raise BotWall(f"{url}: вместо JSON пришёл HTML (анти-бот servicepipe)")
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code} from {url}: {body[:160]}")
    try:
        data = json.loads(body)
    except ValueError as e:
        raise BotWall(f"{url}: ответ не JSON ({e}); начало ответа: {body[:120]!r}") from e
    errors = data.get("errors")
    if errors:
        raise RuntimeError(f"GraphQL/API error: {str(errors)[:200]}")
    return data


def _tiny_result(data: dict) -> dict:
    return data.get("result") or {}


def _graphql(client, query, operation, variables) -> dict:
    """POST /api/v1/graphql → the `data` object.

    401 here means the token is bad; this path is NOT behind the bot wall
    (measured 19.10.2026: /api/v1/graphql answers 401 to a dummy token, while
    /api/tiny/track/stream answers 418 HTML).
    """
    data = _json(client, "POST", GRAPHQL_URL, json={
        "query": query, "operationName": operation, "variables": variables})
    return data.get("data") or {}


def gql_tracks(client, ids) -> dict:
    """Track metadata by id via GraphQL `getFullTrack`.

    There is no REST /api/tiny/tracks — measured 19.10.2026 it answers 404
    while /api/tiny/releases answers 401. Reference clients get tracks (and
    `hasFlac`) from GraphQL only, so we must not knock ourselves out.
    """
    out: dict[str, dict] = {}
    ids = [str(i) for i in ids if str(i)]
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        res = _graphql(client, _GQL_FULL_TRACK, "getFullTrack", {"ids": chunk})
        rows = res.get("getTracks") or res.get("get_tracks") or []
        for t in rows:
            if isinstance(t, dict) and t.get("id") is not None:
                out[str(t["id"])] = t
    return out


def _abs_url(src: str) -> str:
    if not src:
        return ""
    if src.startswith("http"):
        return src
    return API_HOST + src if src.startswith("/") else f"{API_HOST}/{src}"


def _norm_track(t: dict, release: dict | None = None) -> dict:
    """One shape for both GraphQL `getFullTrack` rows and playlist rows.

    Field names follow the selections above (verified against zvuk-dl-rs'
    gql.rs and zvuk-music's getPlaylistTracks.graphql), not against a live
    response — TODO(verify-live): confirm once a token exists.
    """
    if not isinstance(t, dict):
        return {}
    rel = release if isinstance(release, dict) and release else (
        t.get("release") if isinstance(t.get("release"), dict) else {})
    names = t.get("artistNames") or []
    if not names:
        names = [(a.get("title") or a.get("name") or "")
                 for a in (t.get("artists") or []) if isinstance(a, dict)]
    artist = ", ".join(str(n) for n in names if n).strip(", ")
    if not artist:
        artist = ", ".join(str(n) for n in (t.get("artist_names") or []) if n)
    image = t.get("image") if isinstance(t.get("image"), dict) else {}
    rel_image = rel.get("image") if isinstance(rel.get("image"), dict) else {}
    cover = image.get("src") or rel_image.get("src") or ""
    has_flac = t.get("hasFlac")
    if has_flac is None:
        has_flac = t.get("has_flac")
    return {
        "id": str(t.get("id", "")),
        "title": t.get("title") or "",
        "artist": artist or str(t.get("artist") or ""),
        "album": t.get("releaseTitle") or t.get("release_title") or rel.get("title") or "",
        "albumartist": artist or str(t.get("artist") or ""),
        "track_no": t.get("position") if t.get("position") is not None else t.get("num"),
        "duration": t.get("duration"),
        "has_flac": bool(has_flac),
        "highest_quality": t.get("highestQuality") or t.get("highest_quality") or "",
        "cover": _abs_url(cover or ""),
        "year": str(rel.get("date") or t.get("date") or "")[:4],
    }


def resolve_tracks(client, kind, item_id):
    """Return the list of tracks behind a release/track/playlist URL."""
    if kind == "track":
        t = gql_tracks(client, [item_id]).get(str(item_id))
        return [_norm_track(t)] if t else []

    if kind == "release":
        # Release → its track ids comes from REST /api/tiny/releases; the track
        # fields themselves only exist in GraphQL (see gql_tracks).
        data = _json(client, "GET", f"{TINY}/releases", params={"ids": item_id})
        rels = _tiny_result(data).get("releases") or {}
        rel = rels.get(str(item_id)) if isinstance(rels, dict) else None
        if rel is None and isinstance(rels, list) and rels:
            rel = rels[0]
        if not isinstance(rel, dict):
            return []
        ids = [str(i) for i in (rel.get("track_ids") or rel.get("trackIds") or [])]
        rows = gql_tracks(client, ids)
        out = []
        for tid in ids:
            t = rows.get(tid)
            if t:
                out.append(_norm_track(t, {"title": rel.get("title"),
                                           "date": rel.get("date"),
                                           "image": rel.get("image") or {}}))
        return out

    if kind == "playlist":
        rows, offset, limit = [], 0, 50
        while offset < 2000:                      # hard cap: a runaway loop is worse
            res = _graphql(client, _GQL_PLAYLIST, "getPlaylistTracks",
                           {"id": str(item_id), "limit": limit, "offset": offset})
            page = res.get("playlistTracks") or res.get("playlist_tracks") or []
            rows.extend(page)
            if len(page) < limit:
                break
            offset += limit
        ids = [str(r.get("id")) for r in rows if isinstance(r, dict) and r.get("id")]
        full = gql_tracks(client, ids)
        out = []
        for n, tid in enumerate(ids, 1):
            t = _norm_track(full.get(tid) or next((r for r in rows if str(r.get("id")) == tid), None))
            if t.get("id"):
                if t.get("track_no") is None:
                    t["track_no"] = n
                out.append(t)
        return out

    return []


def stream_url(client, track_id, quality):
    """Return (direct_url, expire_ts) for one track — non-DRM Tiny endpoint."""
    data = _json(client, "GET", f"{TINY}/track/stream",
                 params={"id": track_id, "quality": quality})
    res = _tiny_result(data)
    url = res.get("stream") or data.get("stream") or ""
    return url, res.get("expire")


def effective_quality(track, requested) -> str:
    """What we can actually ask for: FLAC only if the track carries lossless.

    Zvuk answers a flac request for a lossy-only track with the lossy file, and
    the run would then claim a "flac" folder it never earned. `has_flac` is in
    the metadata, so we know BEFORE the request and say it out loud.
    """
    if requested != "flac" or track.get("has_flac") or not track.get("id"):
        return requested
    hq = (track.get("highest_quality") or "").lower()
    fallback = hq if hq in _EXT_FOR_QUALITY else _FALLBACK.get("flac", "")
    if not fallback or fallback == requested:
        return requested
    print(f"{MARK_SHORTFALL}: трек {track['id']}: lossless недоступен "
          f"(highest_quality={hq or 'нет данных'}) — беру {fallback}", flush=True)
    return fallback


def _sanitize(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", s or "").strip(" .")
    s = re.sub(r"\s{2,}", " ", s)
    return s[:160] or "track"


def _looks_like_mp4(path: Path) -> bool:
    """Zvuk sometimes ships FLAC inside an MP4 container; tags then break."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
        return len(head) >= 12 and head[4:8] == b"ftyp"
    except OSError:
        return False


def demux_to_flac(path: Path) -> bool:
    """Rewrap FLAC-in-MP4 into a bare FLAC file (ffmpeg, audio copy, no re-encode)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    fd, tmp = tempfile.mkstemp(suffix=".flac")
    os.close(fd)
    try:
        r = subprocess.run(
            [ffmpeg, "-loglevel", "error", "-y", "-i", str(path),
             "-vn", "-c:a", "copy", "-f", "flac", tmp],
            capture_output=True, timeout=300,
        )
        if r.returncode != 0 or os.path.getsize(tmp) == 0:
            print(f"[zvuk] ffmpeg не перепаковал {path.name}: "
                  f"{r.stderr.decode('utf-8', 'replace')[:160]}", flush=True)
            return False
        os.replace(tmp, path)
        return True
    except Exception as e:
        print(f"[zvuk] перепаковка FLAC не удалась: {type(e).__name__}: {e}", flush=True)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def _fetch_cover(client, url: str) -> bytes:
    if not url:
        return b""
    try:
        r = client.get(url, timeout=30)
        r.raise_for_status()
        data = r.content or b""
        return data if 1024 < len(data) < 20 * 1024 * 1024 else b""
    except Exception:
        return b""


def tag_file(path: Path, meta: dict, cover: bytes = b""):
    """Write tags (+ optional embedded cover). Best effort, never fatal."""
    try:
        import mutagen
        from mutagen.flac import FLAC as MFlac, Picture
        from mutagen.id3 import APIC
        from mutagen.mp3 import MP3 as MMp3

        if path.suffix.lower() == ".flac":
            audio = MFlac(str(path))
            audio["title"] = meta.get("title", "")
            audio["artist"] = meta.get("artist", "")
            audio["album"] = meta.get("album", "")
            audio["albumartist"] = meta.get("albumartist") or meta.get("artist", "")
            if meta.get("track_no") is not None:
                audio["tracknumber"] = str(meta["track_no"])
            if meta.get("year"):
                audio["date"] = str(meta["year"])
            if cover:
                pic = Picture()
                pic.type = 3
                pic.mime = "image/jpeg" if cover[:3] == b"\xff\xd8\xff" else "image/png"
                pic.data = cover
                audio.add_picture(pic)
            audio.save()
            return
        audio = mutagen.File(str(path), easy=True)
        if audio is None:
            return
        tags = {
            "title": meta.get("title", ""),
            "artist": meta.get("artist", ""),
            "album": meta.get("album", ""),
            "albumartist": meta.get("albumartist") or meta.get("artist", ""),
        }
        if meta.get("track_no") is not None:
            tags["tracknumber"] = str(meta["track_no"])
        if meta.get("year"):
            tags["date"] = str(meta["year"])
        if audio.tags is None:
            audio.add_tags()
        for k, v in tags.items():
            if v:
                audio[k] = [str(v)]
        audio.save()
        if cover:
            try:
                id3 = MMp3(str(path)).tags
            except Exception:
                id3 = None
            if id3 is not None:
                id3.add(APIC(3, "image/jpeg" if cover[:3] == b"\xff\xd8\xff" else "image/png",
                             3, "", cover))
                id3.save(str(path))
    except Exception as e:
        print(f"[zvuk] теги не записаны в {path.name}: {type(e).__name__}: {e}", flush=True)


def download(client, url, dest) -> int:
    """Stream ``url`` to ``dest``; return bytes written."""
    tmp = dest.with_suffix(dest.suffix + ".part")
    got = 0
    with client.stream("GET", url, timeout=120, follow_redirects=True) as r:
        # 401/403 here is the token expiring mid-run, not a dead link.
        if r.status_code in (401, 403):
            raise AuthError(f"HTTP {r.status_code} на поток — токен просрочен")
        r.raise_for_status()
        with open(tmp, "wb") as fh:
            for chunk in r.iter_bytes(65536):
                fh.write(chunk)
                got += len(chunk)
    if got:
        tmp.replace(dest)
    else:
        tmp.unlink(missing_ok=True)
    return got


def main() -> int:
    ap = argparse.ArgumentParser(description="Sber Zvuk downloader")
    ap.add_argument("-u", "--url", required=True)
    ap.add_argument("--quality", default="flac")
    ap.add_argument("--dir", default="downloads")
    ap.add_argument("--no-cover", action="store_true", help="skip cover download/embed")
    args = ap.parse_args()

    token = (os.environ.get("ZVUK_TOKEN") or "").strip()
    if not token:
        print(f"{MARK_NO_TOKEN}: Zvuk needs a token: set zvuk-token in Settings", flush=True)
        return 2

    parsed = parse_item(args.url)
    if not parsed:
        print(f"ERROR: not a Zvuk release/track/playlist URL: {args.url}", flush=True)
        return 1
    kind, item_id = parsed

    requested = args.quality if args.quality in _EXT_FOR_QUALITY else "flac"
    # --dir arrives ALREADY resolved to <save-path>/zvuk/<quality> by the runner
    # (service_config.get_save_path, shadowed into the engine's config view).
    # Appending "zvuk/<quality>" here was the skeleton's bug: it buried files in
    # downloads/zvuk/FLAC/zvuk/flac, which the runner's rglob scan still found
    # but no human would.
    out_root = Path(args.dir)

    import httpx
    delivered: list[str] = []
    ok = 0
    with httpx.Client(headers=_headers(token), follow_redirects=True) as client:
        try:
            tracks = resolve_tracks(client, kind, item_id)
        except AuthError as e:
            print(f"{MARK_AUTH}: {e}", flush=True)
            return 3
        except BotWall as e:
            print(f"{MARK_BOT}: {e}", flush=True)
            return 4
        except Exception as e:
            print(f"ERROR: metadata fetch failed: {type(e).__name__}: {e}", flush=True)
            return 1

        total = len(tracks)
        if total == 0:
            print("ERROR: no tracks resolved for this link", flush=True)
            return 1

        for i, tr in enumerate(tracks, 1):
            tid = tr.get("id")
            label = f"{tr.get('artist', '?')} — {tr.get('title', '?')}"
            print(f"[{i}/{total}] {label}", flush=True)
            if not tid:
                print(f"[{i}/{total}] ERROR: no track id", flush=True)
                continue
            try:
                q = effective_quality(tr, requested)
                surl, _expire = stream_url(client, tid, q)
                if not surl:
                    raise RuntimeError("empty stream URL")
                ext = _EXT_FOR_QUALITY.get(q, "mp3")
                folder = out_root / _sanitize(
                    f"{tr.get('artist') or tr.get('albumartist') or 'Zvuk'} - {tr.get('album') or 'Singles'}")
                folder.mkdir(parents=True, exist_ok=True)
                no = tr.get("track_no")
                no = f"{int(no):02}" if isinstance(no, (int, float)) or str(no or "").isdigit() else f"{i:02}"
                dest = folder / f"{no} - {_sanitize(tr.get('title') or label)}.{ext}"
                nbytes = download(client, surl, dest)
                if nbytes <= 0:
                    raise RuntimeError("empty file")
                if ext == "flac" and _looks_like_mp4(dest):
                    if not demux_to_flac(dest):
                        print(f"[{i}/{total}] WARN: FLAC лежит в MP4-контейнере, "
                              f"перепаковка не удалась — файл мог быть нечитаем", flush=True)
                cover = b"" if args.no_cover else _fetch_cover(client, tr.get("cover", ""))
                tag_file(dest, tr, cover)
                delivered.append(q)
                print(f"[{i}/{total}] saved {dest.resolve()}", flush=True)
                ok += 1
            except AuthError as e:
                print(f"{MARK_AUTH}: {e}", flush=True)
                return 3
            except BotWall as e:
                print(f"{MARK_BOT}: {e}", flush=True)
                return 4
            except Exception as e:
                print(f"[{i}/{total}] ERROR: {type(e).__name__}: {e}", flush=True)

    if delivered:
        # ХУДШИЙ из доставленных уровень + разбивка по числу треков. Мода по
        # большинству скрыла бы единичный lossy: 29 FLAC и 1 MP3 выглядели бы как
        # «FLAC-прогон», хотя lossless заказан и обещан на весь альбом.
        worst = min(delivered, key=lambda q: _RANK.get(q, 0))
        tally = ", ".join(f"{q}={n}" for q, n in sorted(Counter(delivered).items()))
        print(f"{MARK_ACTUAL} {worst} ({tally})", flush=True)
    print(f"[zvuk] done: {ok}/{total} saved", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
