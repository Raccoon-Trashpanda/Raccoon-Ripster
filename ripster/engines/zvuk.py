"""Sber Zvuk engine — downloads zvuk.com URLs using your Zvuk account token.

The engine shells out to ``zvuk_run.py`` (same interpreter, ``-u``/``--quality``/
``--dir`` argv), which talks to the Zvuk HTTP API with httpx. The auth token is
passed to the child via ``child_env`` (env var ``ZVUK_TOKEN``), NOT in argv —
argv is visible in ``ps`` / the process inspector.

Config: ``zvuk-token`` (or legacy ``zvuk-auth-token``). The token is the `auth`
cookie of a logged-in zvuk.com session (Settings → Zvuk); without it every
metadata call answers 401, so ``zvuk_run.py`` prints the ``ZVUK_NO_TOKEN``
marker and exits non-zero. ``iter_events`` turns that line into an AUTH_ERROR
event and ``is_finished`` into a clear error — never a silent "success with
zero files".

API facts live in docs/ZVUK_ENGINE.md. Two of them shaped this class:
FLAC is a per-track property (GraphQL ``hasFlac``), so lossy delivery is known
before the request and reported as ``quality_shortfall`` like the Yandex engine
does; and zvuk.com answers its anti-bot wall with HTML on some paths, which is
reported as its own failure instead of "no tracks".
"""
from __future__ import annotations

import re
from pathlib import Path

from .base import EngineBase, EngineResult, Event, EventKind, LineLevel, _strip_ansi
from .registry import register
from ripster.py_runtime import app_python

_RUNNER = Path(__file__).with_name("zvuk_run.py")

# Marker prefixes emitted by zvuk_run.py — keep in sync with that file.
NO_TOKEN_MARKER = "ZVUK_NO_TOKEN"
AUTH_MARKER = "ZVUK_AUTH_ERROR"
BOT_MARKER = "ZVUK_BOT_WALL"
SHORTFALL_MARKER = "ZVUK_QUALITY_SHORTFALL"
ACTUAL_MARKER = "ZVUK_ACTUAL_QUALITY"
# Текст про отказ ДО старта процесса, и он обязан называть место, где токен
# правда задаётся: поля «Zvuk» в Настройках пока нет, поэтому обещать его —
# та же ложь, что и кнопка, которая ничего не меняет.
NO_TOKEN_MSG = ("Zvuk: токен не задан (zvuk-token в config.yaml) — "
                "движок ещё не включён в продукт")
AUTH_MSG = ("Zvuk: токен отвергнут (401) — zvuk-token недействителен или "
            "просрочен, возьми `auth` из браузера, где ты в аккаунте")

_QUALITIES = [
    {"id": "flac",    "label": "FLAC",    "sub": "Lossless CD quality", "badge": "LOSSLESS", "color": "#3ecfaa", "bitrate": "1411 kbps", "ext": "flac", "req": "premium"},
    {"id": "mp3_320", "label": "MP3 320", "sub": "High quality lossy",  "badge": "LOSSY",    "color": "#EF9F27", "bitrate": "320 kbps",  "ext": "mp3",  "req": "premium"},
    {"id": "mp3_128", "label": "MP3 128", "sub": "Standard quality",    "badge": "LOSSY",    "color": "#EF9F27", "bitrate": "128 kbps",  "ext": "mp3",  "req": "free"},
]

# our quality id → Zvuk stream `quality` parameter. Vocabulary confirmed by both
# reference clients (zvuk-dl-rs entities.rs Display, zvuk-music StreamQuality).
_QUALITY_MAP = {
    "flac":    "flac",
    "mp3_320": "high",
    "mp3_128": "mid",
}

# Canonical Zvuk web URLs: https://zvuk.com/release/<id> · /track/<id> ·
# /playlist/<id>. `sber-zvuk.com` is the legacy host and still resolves.
# Audiobooks (/abook/<id>) are NOT handled: their chapters come from a different
# GraphQL shape (getBooks) — see docs/ZVUK_ENGINE.md.
_RE_ITEM = re.compile(
    r"https?://(?:www\.|m\.)?(?:sber-)?zvuk\.com/(release|track|playlist)/(\d+)",
    re.I,
)

# Per-file success marker printed by the child after a file lands on disk.
_RE_SAVED = re.compile(r"^\[\d+\s*/\s*\d+\]\s+saved\s+", re.M)
# Per-track / per-release failure marker.
_RE_TRACK_FAIL = re.compile(r"\bERROR\b|\bfailed\b", re.I)


def parse_zvuk_id(url: str) -> tuple[str, str] | None:
    """Return ``("release"|"track"|"playlist", "<id>")`` from a Zvuk URL, or None.

    Exposed at module level so the loader and the unit tests share one parser.
    """
    m = _RE_ITEM.search(url or "")
    if not m:
        return None
    return m.group(1).lower(), m.group(2)


def _zvuk_token(config: dict) -> str:
    return (config.get("zvuk-token") or config.get("zvuk-auth-token") or "").strip()


def has_token(config: dict) -> bool:
    """Есть ли токен, которым вообще стоит начинать прогон.

    Раннер умеет отвечать на 401 сам (ZVUK_AUTH_ERROR), но ловить это после
    старта процесса смысла нет: pre-flight в runner отрезает задачу до того,
    как она займёт слот в очереди и создаст папку.
    """
    return bool(_zvuk_token(config))


@register
class ZvukEngine(EngineBase):
    name = "zvuk"

    # Запрошенное качество доходит до движка только в build_cmd — ни iter_events,
    # ни is_finished его не получают, поэтому память о заказе живёт на экземпляре.
    # Именно в __init__, а не классовыми дефолтами: реестр отдаёт cls() на каждую
    # задачу, но если вызывающий код когда-нибудь закэширует экземпляр, классовое
    # состояние перетекло бы между прогонами (флаг shortfall из задачи 1 увиделся
    # бы в задаче 2). build_cmd обнуляет оба поля — старт каждого прогона чист.
    def __init__(self):
        self._requested_quality = ""
        self._shortfall_warned = False

    def qualities(self) -> list[dict]:
        return [{**q, "engine": self.name} for q in _QUALITIES]

    def build_cmd(self, url: str, quality: str, config: dict) -> list[str]:
        out_path = config.get("zvuk-save-path") or config.get("save-path", "downloads")
        try:
            Path(out_path).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        q = _QUALITY_MAP.get((quality or "").lower(), "flac")
        # Память о том, что именно просили: без неё движок не может отличить
        # законный lossy-заказ от недобора, когда FLAC просили, а трек lossless
        # не имеет (Zvuk сам говорит hasFlac=false, и раннер берёт 320).
        self._requested_quality = q
        self._shortfall_warned = False
        # Interpreter chosen in one place (py_runtime.app_python), matching
        # deezer/zotify/yandex: it resolves to the project .venv, which is the
        # sys.executable under which the app (and the tests) actually run.
        return [
            app_python(), str(_RUNNER),
            "-u", url,
            "--quality", q,
            "--dir", str(out_path),
        ]

    def child_env(self, config: dict) -> dict[str, str]:
        """Pass the Zvuk token via env (not argv) — it is a secret."""
        token = _zvuk_token(config)
        return {"ZVUK_TOKEN": token} if token else {}

    def iter_events(self, line: str, *, progress: tuple[int, int]):
        clean = _strip_ansi(line)

        if NO_TOKEN_MARKER in clean:
            yield Event(kind=EventKind.AUTH_ERROR, message=NO_TOKEN_MSG,
                        level=LineLevel.ERROR)
            return

        if AUTH_MARKER in clean:
            # Named separately from the generic ERROR branch: a dead token must
            # read as "re-authorize me", not as "the link was bad".
            yield Event(kind=EventKind.AUTH_ERROR,
                        message=f"{AUTH_MSG} — {clean.split(': ', 1)[-1].strip()[:160]}",
                        level=LineLevel.ERROR)
            return

        if BOT_MARKER in clean:
            yield Event(kind=EventKind.LINE, level=LineLevel.ERROR,
                        message="Zvuk: анти-бот сервиса ответил HTML вместо JSON — "
                                "проход по API с этого адреса/UA заблокирован, данные "
                                "не получены (не путать с неверной ссылкой)")
            return

        if SHORTFALL_MARKER in clean:
            # Одно предупреждение на прогон, и сырая метка дальше не печатается:
            # на альбоме из 20 треков двадцать одинаковых строк вытеснили бы из
            # консоли всё остальное, а правда о подмене остаётся и в
            # ZVUK_ACTUAL_QUALITY, и в расширениях файлов.
            if not self._shortfall_warned:
                self._shortfall_warned = True
                first = clean.split(": ", 1)[-1].strip()[:120]
                yield Event(kind=EventKind.LINE, level=LineLevel.WARN,
                            message="Zvuk: lossless есть не на всех треках — часть "
                                    f"придёт MP3 320 вместо FLAC (первый: {first})")
            return

        # Order matters: "saved"/"ERROR" lines share the "[N/M] …" shape, so
        # they must be matched BEFORE the generic track-start branch, or every
        # completion line would be misread as a new track.
        m = re.match(r"\s*\[(\d+)\s*/\s*(\d+)\]\s+(.*)", clean)
        if m:
            cur, tot, rest = int(m.group(1)), int(m.group(2)), m.group(3).strip()
            if re.match(r"saved\b", rest, re.I):
                yield Event(kind=EventKind.TRACK_DONE, message=clean,
                            current=max(cur - 1, 0), total=tot, level=LineLevel.SUCCESS)
                return
            if re.match(r"ERROR\b|failed\b|WARN\b", rest, re.I):
                yield Event(kind=EventKind.TRACK_ERROR, message=clean,
                            current=max(cur - 1, 0), total=tot, level=LineLevel.ERROR)
                return
            yield Event(kind=EventKind.TRACK_START, message=clean,
                        current=max(cur - 1, 0), total=tot, track=rest,
                        level=LineLevel.INFO)
            if (cur - 1, tot) != progress:
                yield Event(kind=EventKind.PROGRESS, current=cur - 1, total=tot)
            return

        level = "error" if _RE_TRACK_FAIL.search(clean) else "stdout"
        yield Event(kind=EventKind.LINE, message=clean, level=LineLevel(level))

    _RE_ACTUAL = re.compile(rf"{ACTUAL_MARKER}\s+(\S+)", re.I)

    def is_finished(self, log_text: str, rc: int = -1) -> EngineResult:
        log_text = log_text or ""

        if NO_TOKEN_MARKER in log_text:
            return EngineResult(False, error=NO_TOKEN_MSG)

        if AUTH_MARKER in log_text:
            tail = next((l for l in log_text.splitlines() if AUTH_MARKER in l), "")
            return EngineResult(False, error=f"{AUTH_MSG} — "
                                             f"{tail.split(': ', 1)[-1].strip()[:160]}")

        if BOT_MARKER in log_text:
            return EngineResult(
                False, error="Zvuk: анти-бот сервиса закрыл API-запрос (HTML вместо "
                             "JSON) — файлы не скачаны")

        tracks_ok = len(_RE_SAVED.findall(log_text))

        # Что реально приехало: раннер-скелет знал hasFlac заранее, поэтому он
        # печатает ZVUK_QUALITY_SHORTFALL, когда сам упал на 320, и
        # ZVUK_ACTUAL_QUALITY с most-delivered tier в конце.
        m_act = self._RE_ACTUAL.search(log_text)
        actual = m_act.group(1).lower() if m_act else ""
        shortfall = bool(self._requested_quality == "flac" and tracks_ok
                         and (SHORTFALL_MARKER in log_text or
                              (actual and actual != "flac")))
        quality_actual = {"flac": "flac", "high": "mp3_320", "mid": "mp3_128"}.get(actual, "")

        if tracks_ok > 0:
            if rc not in (0, -1, None):
                # Saved some files but the child died — partial, tell the truth.
                fails = len(_RE_TRACK_FAIL.findall(log_text))
                return EngineResult(
                    False, tracks_ok=tracks_ok, tracks_err=fails or 1,
                    error=f"Zvuk: saved {tracks_ok} track(s) but the run ended early "
                          f"[rc={rc}] — check the log.",
                    quality_actual=quality_actual, quality_shortfall=shortfall,
                )
            return EngineResult(True, tracks_ok=tracks_ok, tracks_err=0,
                                quality_actual=quality_actual,
                                quality_shortfall=shortfall)

        if _RE_TRACK_FAIL.search(log_text):
            tail = next((l.strip() for l in reversed(log_text.splitlines())
                         if _RE_TRACK_FAIL.search(l)), "")
            return EngineResult(
                False,
                error="Zvuk: no track downloaded" + (f" — {tail[:200]}" if tail else ""))

        # Silent / empty run — most often a dead stream endpoint or an
        # unrecognised URL. Say what is missing instead of green-lighting it.
        return EngineResult(
            False,
            error="Zvuk: nothing was saved — check the link and that the token is valid "
                  "(no success marker in the log).",
        )
