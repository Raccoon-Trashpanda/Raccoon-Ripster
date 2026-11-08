"""glomatico/gamdl engine."""
from __future__ import annotations
import re
import subprocess
import sys
from pathlib import Path
from .base import EngineBase, EngineResult
from .registry import register
from ripster.py_runtime import app_python

# Windows: never pop a console window for the short `gamdl --help` probe. Without
# this the flag-detection probe flashes a black gamdl/python console on the
# owner's desktop (the "3-4 black windows" testers report). 0 on non-Windows.
_CNW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_QUALITIES = [
    {"id":"alac",        "codec":"alac",        "label":"ALAC",      "sub":"Apple Lossless",         "badge":"LOSSLESS","color":"#c084a0","bitrate":"≤1411 kbps",    "ext":"m4a","req":"cookies"},
    {"id":"atmos",       "codec":"ec3",         "label":"Atmos EC-3","sub":"Dolby Atmos EC-3",       "badge":"SPATIAL", "color":"#9090c8","bitrate":"2448–2768 kbps","ext":"m4a","req":"cookies"},
    {"id":"aac",         "codec":"aac",         "label":"AAC 256",   "sub":"audio-stereo 256 kbps",  "badge":"LOSSY",   "color":"#EF9F27","bitrate":"256 kbps",      "ext":"m4a","req":"cookies"},
    {"id":"aac-legacy",  "codec":"aac-legacy",  "label":"AAC Legacy","sub":"legacy AAC",             "badge":"LOSSY",   "color":"#EF9F27","bitrate":"~256 kbps",     "ext":"m4a","req":"cookies"},
    {"id":"aac-binaural","codec":"aac-binaural","label":"Binaural",  "sub":"audio-stereo-binaural",  "badge":"3D",      "color":"#9090c8","bitrate":"~256 kbps",     "ext":"m4a","req":"cookies"},
    {"id":"aac-downmix", "codec":"aac-downmix", "label":"Downmix",   "sub":"audio-stereo-downmix",   "badge":"STEREO",  "color":"#6a6a8a","bitrate":"~256 kbps",     "ext":"m4a","req":"cookies"},
    {"id":"mv",          "codec":"mv",          "label":"MV 4K",     "sub":"music video up to 4K",   "badge":"4K",      "color":"#c084a0","bitrate":"up to 4K",      "ext":"mp4","req":"cookies"},
    {"id":"ask",         "codec":"ask",         "label":"Auto",      "sub":"gamdl picks best codec", "badge":"AUTO",    "color":"#3ecfaa","bitrate":"best avail.",   "ext":"m4a","req":"cookies"},
]

_RE_FINISH      = re.compile(r"Finished with (\d+) error", re.I)
_RE_SKIP        = re.compile(r"Skipping .+: (?:API Error|Requested format)")
_RE_API1002     = re.compile(r'"status":-1002')
_RE_DRM_KEYERR  = re.compile(r"KeyError.*AUDIO-SESSION-KEY-IDS", re.I)
# gamdl печатает это, когда cookies.txt протух или экспортирован из вышедшей
# сессии. Ошибка ПОСТОЯННАЯ: сама собой не пройдёт. Раньше она не попадала в
# текст ошибки вообще — наружу шло «unexpected finish», из которого не следует
# ничего, и раннер честно тратил три повтора по 15/45/120с на заведомо мёртвую
# попытку (31.07.2026, «Youth - Single»). Слово «cookies» в сообщении важно:
# по нему _RE_NO_RETRY в runner.py выключает повторы.
_RE_NO_SUB      = re.compile(r"No active Apple Music subscription", re.I)

# yt-dlp segment noise
_RE_NOISY  = re.compile(
    r'^\[(?:download|ExtractAudio|Merger|MoveFiles|mp4decrypt|FixupM4a|FixupM3u8|hlsnative)\]'
    r'|\bDownloading\s+(?:fragment|segment)\b',
    re.I,
)
_RE_DL_PCT = re.compile(r'\[download\]\s+(\d+(?:\.\d+)?)\s*%')

# Module-level flag cache — populated once per process from `gamdl --help`.
_FLAG_CACHE: set[str] | None = None


def _venv_gamdl() -> list[str]:
    """argv PREFIX that runs gamdl on the SAME interpreter (sys.executable) — NOT
    the gamdl.exe console-script shim, which does NOT execute under the isolated
    embeddable Python (exits 1 with ZERO output). gamdl ships __main__, so
    `python -m gamdl` is correct in a venv AND in the bundle. Callers splat:
    `[*_venv_gamdl(), ...]`."""
    return [app_python(), "-m", "gamdl"]


def _get_flags() -> set[str]:
    global _FLAG_CACHE
    if _FLAG_CACHE is not None:
        return _FLAG_CACHE
    try:
        r = subprocess.run([*_venv_gamdl(), "--help"], capture_output=True, text=True,
                           timeout=10, creationflags=_CNW)
        _FLAG_CACHE = set(re.findall(r"--([a-z][a-z0-9-]+)", r.stdout + r.stderr))
    except Exception:
        _FLAG_CACHE = set()
    return _FLAG_CACHE


def _flag(name: str, *args) -> list[str]:
    """Return [--name, *args] only if the flag exists in this gamdl version."""
    known = _get_flags()
    if not known or name in known:
        return [f"--{name}"] + [str(a) for a in args]
    return []


def _ensure_mv_audio_fallback() -> None:
    """Запасной аудиопоток клипа обязан стоять в gamdl ДО первой MV-задачи.

    Без него старый клип без `audio-stereo-256` даёт пустой ключ и падает
    «invalid argument for --key» (см. ripster/gamdl_mv_patch.py). Сбой сам
    себя не чинит молча: вердикт печатается в лог задачи одной строкой.
    """
    try:
        from ripster import gamdl_mv_patch
        v = gamdl_mv_patch.ensure()
    except Exception as e:                                    # noqa: BLE001
        print(f"[gamdl] проба аудио-запаса MV не удалась: {type(e).__name__}",
              flush=True)
        return
    if v.get("verdict") not in ("patched", "already"):
        print(f"[gamdl] аудио-запас MV не применён ({v.get('verdict')}) — "
              "клипы без audio-stereo-256 могут упасть «invalid argument "
              "for --key»", flush=True)


def _cookies_have_mut(path: str) -> bool:
    """True только если cookies.txt РЕАЛЬНО содержит непустой media-user-token
    для домена .music.apple.com — ровно то, что требует gamdl
    (create_from_netscape_cookies, api/apple_music.py). Существования файла мало:
    заглушечный cookies.txt (есть, но без токена) раньше считался «пригодным»,
    движок предпочитал его wrapper'у и падал «media-user-token not found» на
    видео/AAC. Это же уважает модель учёток: у гостя со СВОИМ токеном он тут
    есть → качаем его токеном; нет → уходим на наш wrapper (премиум-путь)."""
    try:
        p = Path(path)
        if not p.is_file():
            return False
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("#") or not ln.strip():
                continue
            parts = ln.split("\t")
            if (len(parts) >= 7 and parts[5] == "media-user-token"
                    and parts[6].strip() and ".music.apple.com" in parts[0]):
                return True
    except Exception:
        pass
    return False


@register
class GamdlEngine(EngineBase):
    name = "gamdl"
    # Путь к файлу куки, запомненный последним build_cmd. Значение по умолчанию
    # нужно на случай, когда is_finished зовут без сборки команды.
    _cookies_path = "cookies.txt"

    def qualities(self) -> list[dict]:
        return [{**q, "engine": self.name} for q in _QUALITIES]

    def build_cmd(self, url: str, quality: str, config: dict) -> list[str]:
        exe = _venv_gamdl()
        base_dir = Path(sys.argv[0]).parent if sys.argv else Path(".")

        cmd = list(exe)

        # Auth: wrapper mode or cookies.
        # Video (mv) and AAC decrypt fine with gamdl's bundled L3 CDM + cookies —
        # NO wrapper needed — and the wrapper is frequently down. So for those
        # cookies-friendly qualities we always prefer cookies when a cookies file
        # is present, regardless of the wrapper toggle. ALAC/Atmos lossless still
        # need the wrapper (L3 can't fetch those keys) — but the smart Apple router
        # sends those to the AMD engine anyway, so gamdl effectively always uses
        # cookies here. See ripster/apple_router.py.
        is_mv = quality == "mv"
        if is_mv:
            _ensure_mv_audio_fallback()
        # Binaural и downmix — тот же lossy AAC 256 (в каталоге выше они помечены
        # "req":"cookies"), ключи к ним берёт L3 по кукам. Держать их на
        # публичном wrapper-сервере, который «часто лежит», значит терять задачи
        # не по вине Apple.
        _COOKIES_OK = {"mv", "aac", "aac-legacy", "aac-binaural", "aac-downmix", "ask"}
        cookies = (config.get("gamdl-cookies-path") or "").strip() or str(base_dir / "cookies.txt")
        # Запоминаем на движке: `is_finished` конфига не получает, а объяснить
        # отказ без пути к файлу куки нельзя (см. `_no_sub_reason`).
        self._cookies_path = cookies
        # «Пригодны» cookies, только если в них ЕСТЬ media-user-token (не просто
        # файл на месте): пустой/заглушечный cookies.txt не должен уводить видео
        # с живого wrapper'а в заведомый отказ (см. _cookies_have_mut).
        cookies_friendly = quality in _COOKIES_OK and _cookies_have_mut(cookies)
        use_wrapper = bool(config.get("gamdl-use-wrapper")) and not cookies_friendly
        if use_wrapper:
            cmd += _flag("use-wrapper")
            cmd += _flag("wrapper-account-url", config.get("gamdl-wrapper-account-url", "http://127.0.0.1:30020"))
            cmd += _flag("wrapper-decrypt-ip",  config.get("decrypt-port", "127.0.0.1:10020"))
            cmd += _flag("wrapper-m3u8-ip",     config.get("m3u8-port",    "127.0.0.1:20020"))
        else:
            cmd += ["--cookies-path", cookies]

        # Output path
        cmd += ["--output-path", config.get("save-path", "./downloads")]

        # Codec priority
        codec_map = {
            "alac": "alac", "atmos": "ec3", "aac": "aac",
            "aac-legacy": "aac-legacy", "aac-binaural": "aac-binaural",
            "aac-downmix": "aac-downmix",
        }
        codec = codec_map.get(quality)
        if codec:
            cmd += _flag("song-codec-priority", codec)

        # Download mode
        dl_mode = config.get("gamdl-download-mode", "ytdlp")
        cmd += _flag("download-mode", dl_mode)
        if dl_mode == "nm3u8dlre":
            cmd += _flag("nm3u8dlre-path", config.get("gamdl-nm3u8dlre-path", "N_m3u8DL-RE"))

        # Cover
        if config.get("save-cover-to-folder"):
            cmd += _flag("save-cover")
        # Embedded cover pinned to 1000 px across services by request (was 1200).
        cmd += _flag("cover-size",   str(config.get("gamdl-cover-size", 1000)))
        cmd += _flag("cover-format", config.get("gamdl-cover-format", "jpg"))

        # Lyrics
        if config.get("gamdl-no-synced-lyrics"):
            cmd += _flag("no-synced-lyrics")
        elif config.get("gamdl-lyrics-only"):
            cmd += _flag("synced-lyrics-only")
        else:
            cmd += _flag("synced-lyrics-format", config.get("gamdl-synced-lyrics-format", "lrc"))

        # File templates
        cmd += _flag("album-folder-template",     config.get("gamdl-album-template", "{album_artist}/{album}"))
        cmd += _flag("single-disc-file-template", config.get("gamdl-file-template", "{track:02d} {title}"))

        # MV options
        if is_mv:
            cmd += _flag("music-video-remux-mode", config.get("gamdl-mv-remux-mode", "ffmpeg"))
            cmd += _flag("music-video-resolution", config.get("gamdl-mv-resolution", "1080p"))
            # Пустой gamdl-ffmpeg-path (в config.yaml '') раньше уезжал в gamdl как
            # пустая строка → None в команде nm3u8dlre → TypeError list2cmdline и
            # «1 ошибка» на КАЖДОМ клипе. ffmpeg есть в PATH — падаем на него.
            cmd += _flag("ffmpeg-path",            config.get("gamdl-ffmpeg-path") or "ffmpeg")

        # Boolean flags
        if config.get("gamdl-overwrite"):          cmd += _flag("overwrite")
        if config.get("gamdl-save-playlist"):      cmd += _flag("save-playlist")
        if config.get("gamdl-use-album-date"):     cmd += _flag("use-album-date")
        if config.get("gamdl-fetch-extra-tags"):   cmd += _flag("fetch-extra-tags")
        if config.get("gamdl-artist-auto-select"): cmd += _flag("artist-auto-select", "all")

        excl = config.get("gamdl-exclude-tags", "")
        if excl:
            cmd += _flag("exclude-tags", excl)
        trunc = config.get("gamdl-truncate", 100)
        if trunc:
            cmd += _flag("truncate", str(trunc))

        lang = config.get("language", "en-US")
        if lang:
            cmd += _flag("language", lang)

        # Tool paths
        _mp4d_local = str(base_dir / "tools" / ("mp4decrypt.exe" if sys.platform == "win32" else "mp4decrypt"))
        mp4d = config.get("mp4decrypt-path") or _mp4d_local
        cmd += _flag("mp4decrypt-path", mp4d)
        cmd += _flag("mp4box-path", config.get("mp4box-path", "MP4Box"))

        cmd += _flag("no-config-file")
        cmd.append(url)
        return cmd

    def iter_events(self, line: str, *, progress: tuple[int, int]):
        from .base import Event, EventKind, LineLevel, _strip_ansi
        clean = _strip_ansi(line)
        # Suppress yt-dlp segment noise, but still forward % to progress bar
        if _RE_NOISY.search(clean):
            m = _RE_DL_PCT.search(clean)
            if m:
                yield Event(kind=EventKind.PROGRESS, current=int(float(m.group(1))), total=100)
            return
        yield from super().iter_events(clean, progress=progress)

    def classify_line(self, line: str) -> str:
        l = line.lower()
        if re.search(r"\berror\b|exception|traceback", l):   return "error"
        if re.search(r"\bwarning\b|skipping|unavailable", l): return "warn"
        if "finished" in l or "saving" in l:                  return "success"
        return "stdout"

    def parse_progress(self, line: str, current: int, total: int) -> tuple[int, int]:
        m = re.search(r"\[Track\s+(\d+)/(\d+)\]", line)
        if m:
            return int(m.group(1)), int(m.group(2))
        return current, total

    def _no_sub_reason(self, cookies_path: str) -> str:
        """Почему Apple не увидела подписку — спросив, а не предположив.

        Состояния два, и совет у них разный: протухшую СЕССИЮ лечит повторный
        экспорт куки, а кончившуюся ПОДПИСКУ — нет, там нужен другой аккаунт.
        Раньше отсюда всегда шло «протухли cookies, экспортируй заново», и
        04.09.2026 владелец получил именно этот совет, когда сессия отвечала 200,
        а мертва была подписка (storefront gb): выполнить совет означало
        потратить время и получить тот же отказ.

        Проверка живёт в `ripster/apple_cookies.py` — там же, откуда её берёт
        сторож здоровья, чтобы отчёт и сообщение не расходились во мнениях.
        Не удалось спросить — говорим оба варианта вместо того, чтобы выбрать
        наугад.
        """
        try:
            from ripster import apple_cookies as _ac
            v = _ac.verdict(cookies_path)
        except Exception:                       # noqa: BLE001
            v = {"state": "unknown"}
        st = v.get("state")
        if st == "no_subscription":
            return ("gamdl: у аккаунта из cookies.txt НЕТ активной подписки "
                    f"(storefront {v.get('storefront') or '?'}). Сессия при этом жива — "
                    "повторный экспорт ТЕХ ЖЕ куки не поможет. Нужны куки аккаунта с "
                    "подпиской либо продлить текущий. На загрузки через wrapper "
                    "(zhaarey) это не влияет.")
        if st == "expired":
            return ("gamdl: сессия в cookies.txt протухла — экспортируй файл заново "
                    "из браузера с активной подпиской: Settings → gamdl → Cookies.")
        if st == "no_token":
            return ("gamdl: в cookies.txt нет media-user-token — экспортируй заново "
                    "из ЗАЛОГИНЕННОГО music.apple.com.")
        if st == "no_file":
            return "gamdl: файл cookies.txt не найден — задай его в Settings → gamdl."
        return ("gamdl: Apple не видит подписку. Проверить причину не удалось "
                "(нет действующего dev_token или сети), поэтому два варианта: "
                "либо протухла сессия в cookies.txt — тогда экспортируй файл заново, "
                "либо на этом аккаунте кончилась подписка — тогда экспорт не поможет.")

    def is_finished(self, log_text: str, rc: int = -1) -> EngineResult:
        if _RE_NO_SUB.search(log_text):
            return EngineResult(False, error=self._no_sub_reason(self._cookies_path))
        if _RE_DRM_KEYERR.search(log_text):
            return EngineResult(False, error="ALAC без wrapper не работает в gamdl 3.x — включи wrapper в Settings → gamdl или переключись на zhaarey")
        m = _RE_FINISH.search(log_text)
        if m:
            errs = int(m.group(1))
            if _RE_API1002.search(log_text):
                return EngineResult(False, error="-1002: ALAC требует wrapper — включи gamdl-use-wrapper или используй zhaarey")
            if errs:
                return EngineResult(False, tracks_err=errs, error=f"{errs} треков не удалось скачать")
            return EngineResult(True, tracks_err=0)
        return EngineResult(False, error="unexpected finish")
