"""Deezer metadata — public API, no auth required."""
from __future__ import annotations

import sys
from typing import Optional

import httpx


def _load_deezer_arl() -> str:
    try:
        from pathlib import Path
        import yaml
        base = Path(__file__).resolve().parents[2]
        for p in (base / "tokens" / "deezer.yaml", base / "config.yaml"):
            if not p.is_file():
                continue
            cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            arl = str(cfg.get("deezer-arl") or "").strip()
            if arl:
                return arl
            for a in (cfg.get("deezer-accounts") or []):
                if isinstance(a, dict) and a.get("enabled", True) is not False:
                    cand = str(a.get("arl") or a.get("deezer-arl") or "").strip()
                    if cand:
                        return cand
    except Exception:
        pass
    return ""


async def fetch_gw_deezer(tp: str, id_: str) -> Optional[dict]:
    """Fallback to authenticated gw-light.php for NZ/early releases or public API quota limits."""
    arl = _load_deezer_arl()
    if not arl or tp not in ("album", "track"):
        return None
    try:
        async with httpx.AsyncClient(timeout=10, cookies={"arl": arl}) as c:
            ud = await c.post(
                "https://www.deezer.com/ajax/gw-light.php",
                params={"method": "deezer.getUserData", "api_version": "1.0", "api_token": "null"},
            )
            tok = ((ud.json() or {}).get("results") or {}).get("checkForm") or ""
            if not tok:
                return None
            if tp == "album":
                r = await c.post(
                    "https://www.deezer.com/ajax/gw-light.php",
                    params={"method": "deezer.pageAlbum", "api_version": "1.0", "api_token": tok},
                    json={"alb_id": str(id_), "lang": "en", "tab": 0},
                )
                res = (r.json() or {}).get("results") or {}
                data = res.get("DATA") or {}
                if not data.get("ALB_ID"):
                    return None
                songs = (res.get("SONGS") or {}).get("data") or []
                pic = str(data.get("ALB_PICTURE") or "")
                cov_xl = f"https://e-cdns-images.dzcdn.net/images/cover/{pic}/1000x1000-000000-80-0-0.jpg" if pic else ""
                cov_big = f"https://e-cdns-images.dzcdn.net/images/cover/{pic}/500x500-000000-80-0-0.jpg" if pic else ""
                return {
                    "id": str(data.get("ALB_ID") or id_),
                    "title": data.get("ALB_TITLE") or "—",
                    "artist": {"name": data.get("ART_NAME") or "—"},
                    "release_date": str(data.get("DIGITAL_RELEASE_DATE") or data.get("PHYSICAL_RELEASE_DATE") or "")[:10],
                    "nb_tracks": int(data.get("NUMBER_TRACK") or len(songs) or 0),
                    "label": str(data.get("LABEL_NAME") or ""),
                    "upc": str(data.get("UPC") or ""),
                    "explicit_lyrics": bool((data.get("EXPLICIT_ALBUM_CONTENT") or {}).get("EXPLICIT_LYRICS_STATUS") == 1),
                    "cover_xl": cov_xl,
                    "cover_big": cov_big,
                    "duration": sum(int(s.get("DURATION") or 0) for s in songs),
                    "tracks": {
                        "data": [
                            {
                                "id": str(s.get("SNG_ID") or ""),
                                "title": s.get("SNG_TITLE") or "",
                                "duration": int(s.get("DURATION") or 0),
                                "artist": {"name": s.get("ART_NAME") or data.get("ART_NAME") or ""},
                                "track_position": int(s.get("TRACK_NUMBER") or 0) or None,
                                "disk_number": int(s.get("DISK_NUMBER") or 1),
                            }
                            for s in songs
                        ]
                    },
                }
            if tp == "track":
                r = await c.post(
                    "https://www.deezer.com/ajax/gw-light.php",
                    params={"method": "song.getListData", "api_version": "1.0", "api_token": tok},
                    json={"sng_ids": [str(id_)]},
                )
                items = ((r.json() or {}).get("results") or {}).get("data") or []
                if not items:
                    return None
                s = items[0]
                pic = str(s.get("ALB_PICTURE") or "")
                cov_xl = f"https://e-cdns-images.dzcdn.net/images/cover/{pic}/1000x1000-000000-80-0-0.jpg" if pic else ""
                return {
                    "id": str(s.get("SNG_ID") or id_),
                    "title": s.get("SNG_TITLE") or "—",
                    "artist": {"name": s.get("ART_NAME") or "—"},
                    "album": {"title": s.get("ALB_TITLE") or "—", "cover_xl": cov_xl, "cover_big": cov_xl},
                    "release_date": str(s.get("DIGITAL_RELEASE_DATE") or s.get("PHYSICAL_RELEASE_DATE") or "")[:10],
                    "track_position": s.get("TRACK_NUMBER"),
                    "disk_number": s.get("DISK_NUMBER"),
                    "isrc": str(s.get("ISRC") or ""),
                    "explicit_lyrics": bool(s.get("EXPLICIT_LYRICS")),
                    "duration": int(s.get("DURATION") or 0),
                }
    except Exception:
        return None
    return None


async def fetch_meta_deezer(url: str) -> Optional[dict]:
    """Fetch album/track/playlist/artist metadata from the public Deezer API.

    Normalises the result to the shared shape used by all metadata providers
    so the UI renderer doesn't need to know which service it came from.
    """
    import urllib.parse as up
    try:
        parsed = up.urlparse(url)
        parts  = [p for p in parsed.path.split("/") if p]

        tp, id_ = None, None
        for i, p in enumerate(parts):
            if p in ("album", "track", "playlist", "artist"):
                tp  = p
                id_ = parts[i + 1].split("?")[0] if i + 1 < len(parts) else None
                break
        if not tp or not id_:
            return None

        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"https://api.deezer.com/{tp}/{id_}")
            d = r.json() if r.status_code == 200 else {"error": True}
        if not isinstance(d, dict) or "error" in d:
            d = await fetch_gw_deezer(tp, id_)
            if not d:
                return None

        if tp == "album":
            tracks = []
            _avail_fields = []
            try:
                for t in (d.get("tracks", {}).get("data") or []):
                    tracks.append({
                        "title":    t.get("title", ""),
                        "duration": t.get("duration", 0),
                        "artist":   (t.get("artist") or {}).get("name", ""),
                    })
                    # available_products есть не во всех ответах Deezer; если
                    # есть — по нему видно, что треку уже можно отдаваться.
                    if "available_products" in t:
                        _avail_fields.append(t.get("available_products"))
            except Exception as e:
                print(f"[meta] deezer track parse failed: {e}", file=sys.stderr, flush=True)
            out = {
                "id":          str(d.get("id", id_)),
                "type":        "album",
                "title":       d.get("title", "—"),
                "artist":      (d.get("artist") or {}).get("name", "—"),
                "album":       d.get("title", "—"),
                "year":        (d.get("release_date") or "")[:4],
                "date":        d.get("release_date", ""),
                "genre":       ((d.get("genres") or {}).get("data") or [{}])[0].get("name", "—"),
                "trackCount":  d.get("nb_tracks", len(tracks)),
                "totalTracks": d.get("nb_tracks", len(tracks)),
                "label":       d.get("label", ""),
                "upc":         d.get("upc", ""),
                "explicit":    bool(d.get("explicit_lyrics")),
                "artworkUrl":  d.get("cover_xl") or d.get("cover_big") or d.get("cover", ""),
                "duration":    (d.get("duration", 0) or 0) * 1000,
                "tracks":      tracks,
                "service":     "deezer",
            }
            if _avail_fields:
                out["availableTracks"] = sum(1 for x in _avail_fields if x)
            return out

        if tp == "track":
            alb = d.get("album") or {}
            return {
                "id":          str(d.get("id", id_)),
                "type":        "song",
                "title":       d.get("title", "—"),
                "artist":      (d.get("artist") or {}).get("name", "—"),
                "album":       alb.get("title", "—"),
                "year":        (d.get("release_date") or "")[:4],
                "date":        d.get("release_date", ""),
                "trackNumber": d.get("track_position"),
                "discNumber":  d.get("disk_number"),
                "isrc":        d.get("isrc", ""),
                "explicit":    bool(d.get("explicit_lyrics")),
                "artworkUrl":  alb.get("cover_xl") or alb.get("cover_big", ""),
                "duration":    (d.get("duration", 0) or 0) * 1000,
                "trackCount":  1,
                "service":     "deezer",
            }

        if tp == "playlist":
            return {
                "id":          str(d.get("id", id_)),
                "type":        "playlist",
                "title":       d.get("title", "—"),
                "artist":      (d.get("creator") or {}).get("name", "—"),
                "album":       d.get("title", "—"),
                "year":        (d.get("creation_date") or "")[:4],
                "date":        d.get("creation_date", ""),
                "trackCount":  d.get("nb_tracks", 0),
                "totalTracks": d.get("nb_tracks", 0),
                "artworkUrl":  d.get("picture_xl") or d.get("picture_big") or d.get("picture", ""),
                "duration":    (d.get("duration", 0) or 0) * 1000,
                "service":     "deezer",
            }

        if tp == "artist":
            return {
                "id":         str(d.get("id", id_)),
                "type":       "artist",
                "title":      d.get("name", "—"),
                "artist":     d.get("name", "—"),
                "album":      "—",
                "artworkUrl": d.get("picture_xl") or d.get("picture_big") or d.get("picture", ""),
            }

    except Exception as e:
        print(f"[meta:deezer] {e}", flush=True)
    return None
