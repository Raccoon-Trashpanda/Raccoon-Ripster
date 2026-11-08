"""deemix с поддержкой Deezer Hi-Res (FLAC_24). Запускается как скрипт, без импорта ripster.

deemix 3.6.6 / deezer-py 1.3.6 код ``FLAC_24`` штатно не понимают. Пакет в site-packages не
правим (переустановка затрёт) — вместо этого в памяти подменяем две функции и отдаём управление
родному CLI deemix:

* ``getBitrateNumberFromText`` — понимает ``-b flac24`` (код 99);
* ``getPreferredBitrate`` — для кода 99 сначала пробует hi-res, иначе штатный путь с откатом на
  FLAC/320/128.

Теги, обложка, имена, прогресс и «Done» — родной deemix, поэтому раннер и доставка видят
привычный вывод. Строка ``[hires] …`` в stdout говорит, что именно получилось.
"""
from __future__ import annotations

import os
import sys

# Папка скрипта (ripster/engines) попадает в sys.path[0], а в ней лежит наш deezer.py —
# он затеняет настоящий пакет `deezer` (deezer-py), и deemix падает на импорте.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]

HIRES_CODE = 99


def _install() -> None:
    import deemix.utils as _u
    import deemix.downloader as _d
    from deezer import TrackFormats

    _orig_text = _u.getBitrateNumberFromText

    def _text(txt):
        if str(txt).lower() in ("flac24", "hires", "hi-res", "99"):
            return HIRES_CODE
        return _orig_text(txt)

    _u.getBitrateNumberFromText = _text

    _orig_pref = _d.getPreferredBitrate

    def _pref(dz, track, preferredBitrate, shouldFallback, feelingLucky, uuid=None, listener=None):
        if int(preferredBitrate) != HIRES_CODE:
            return _orig_pref(dz, track, preferredBitrate, shouldFallback, feelingLucky, uuid, listener)
        label = f"{getattr(track.mainArtist, 'name', '?')} - {track.title}"
        url = None
        try:
            track.checkAndRenewTrackToken(dz)
            url = dz.get_track_url(track.trackToken, "FLAC_24")
        except Exception as e:  # нет прав / гео / у трека нет hi-res — это не ошибка, едем дальше
            print(f"[hires] {label}: FLAC_24 недоступен ({type(e).__name__}), берём FLAC", flush=True)
        if url:
            track.urls["FLAC"] = url
            print(f"[hires] {label}: FLAC_24 (24 бит)", flush=True)
            return TrackFormats.FLAC
        if url is None and not track.urls.get("FLAC"):
            print(f"[hires] {label}: нет FLAC_24 у трека, берём FLAC", flush=True)
        return _orig_pref(dz, track, TrackFormats.FLAC, shouldFallback, feelingLucky, uuid, listener)

    _d.getPreferredBitrate = _pref


def main() -> None:
    _install()
    from deemix.__main__ import download
    sys.argv[0] = "deemix"
    download()


if __name__ == "__main__":
    main()
