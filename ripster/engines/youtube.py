"""YouTube engine — микс/трек по ссылке YouTube, тем же способом, что и BBC.

Движок собирает команду `yt-dlp` и разбирает её вывод; скачивание идёт общим
очередным проводом (progress-карточка, ретрай, доставка), как у всех остальных
движков. Качество — лучший AAC, который YouTube правда отдаёт анонимно: формат
`bestaudio[ext=m4a]` = itag 140, замер 19.10.2026 — 127 999 бит/с, 44,1 кГц.
Обещать «~256» было нельзя: itag 141 (AAC 256) YouTube в выдачу форматов больше
не кладёт — замер 19.10.2026 по четырём живым роликам (обычный, музыкальные
клипы и часовой микс) плюс music.youtube.com: везде потолок 140. 256 кбит/с у
сервиса остался только в DRM-ветке YouTube Music Premium (`audio-stereo-256`),
она не отдаётся без куков платного аккаунта и без дешифровки Widevine, поэтому
гостю недоступна вовсе. Перекодировки здесь нет намеренно: YouTube-поток lossy
сам по себе, и второе lossy-поколение только портит звук и тройит объём.

Треклист микса берётся из описания видео (тайм-коды) — тем же разборчиком,
 которым пользуется SoundCloud-вкладка (``ripster.routes.soundcloud.
 _parse_sc_tracklist``), чтобы два сервиса не разъезжались в форматах. Список
 кладётся туда же, куда его кладёт BBC: в трек-комментарий файла и в соседний
 `.cue`. Тайм-кодов нет — файл остаётся одним треком, это нормальный случай.

Маршрутизацией YT-ссылок на этот движок (хосты, тир качества, выбор движка)
занимается ``ripster.service_layer`` — здесь её нет. Провод очереди
(``ripster/runner.py``) общие стадии пост-обработки не меняет: движок сам
пишет теги/комментарий/.cue, сам отдаёт папку и список файлов в манифест.

Плейлист или микс-лист по ссылке — ОДНА задача на весь список (как альбом у
deemix): `--no-playlist` не мешает распаковке ссылки вида `/playlist?list=…`,
выпуски нумеруются и складываются в одну папку, потому что доставка описывает
задачу ОДНОЙ папкой с плоским списком имён. Ссылка на видео при плейлисте
(`watch?v=…&list=…`) остаётся одиночным роликом: `--no-playlist` тут ровно для
этого.
"""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .base import EngineBase, EngineResult, Event, EventKind, LineLevel, _strip_ansi
from .registry import register
from ripster.py_runtime import app_python

# Лучший AAC m4a; голый bestaudio — на случай, если у видео нет m4a-ветки вообще
# (тогда это будет opus/ogg, и движок честно отдаст что есть, а не упадёт).
FORMAT = "bestaudio[ext=m4a]/bestaudio"

_RE_PCT     = re.compile(r'\[download\]\s+(\d{1,3}(?:\.\d+)?)%')
_RE_DEST    = re.compile(r'\[download\]\s+Destination:\s+(.+)$', re.M)
_RE_ALREADY = re.compile(r'\[download\]\s+(.+?)\s+has already been downloaded', re.M)
_RE_ERROR   = re.compile(r'^ERROR:\s*(.+)', re.M)

# Тайм-коды в описаниях пишут и «1:02:33 Artist - Title», и «0:00 - Title».
# Последний вариант для разборчика SoundCloud — тело «- Artist - Title»:
# ведущий разделитель снимаем, иначе в артиста липнет прочерк.
_RE_LEAD_SEP = re.compile(r'^[-–—·|•\s]+')

_AUDIO = (".m4a", ".mp3", ".opus", ".ogg", ".webm", ".m4b")


def is_playlist_link(url: str) -> bool:
    """Ссылка ТОЛЬКО на плейлист/микс-список (`/playlist?list=…`), а не на видео.

    `watch?v=…&list=…` — это видео: yt-dlp с `--no-playlist` качает один ролик,
    и человек, кинувший ссылку на трек из микса, получает именно его.
    """
    try:
        p = urlparse(url or "")
        return (p.path or "").lower().startswith("/playlist") and bool(
            (parse_qs(p.query).get("list") or [""])[0])
    except Exception:
        return False


def _common_parent(paths: list[Path]) -> "Path | None":
    """Ближайшая общая папка для набора файлов (плейлист ложится в несколько
    подпапок `Канал - Название`, а манифест умеет ОДну папку со списком имён)."""
    if not paths:
        return None
    groups = zip(*(list(p.parents)[::-1] for p in paths))
    shared: list = []
    for level in groups:
        if len({str(x) for x in level}) != 1:
            break
        shared.append(level[0])
    return shared[-1] if shared else None


def _is_full(line: str) -> bool:
    """Стадия 100% в строке `[download] 100% of 12.3MiB in ...`."""
    m = _RE_PCT.search(line)
    return bool(m) and float(m.group(1)) >= 100


def _secs(timestamp: str) -> int:
    parts = [int(x) for x in (timestamp or "").split(":") if x.isdigit()]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return 0


def _year(info: dict) -> str:
    """Год релиза/загрузки из `.info.json`.

    Два поля одной формы не имеют: `release_timestamp` — ЭПОХА в секундах
    (у премьеры 19.10.2026 это 1792425607), `upload_date` — строка YYYYMMDD.
    Взять у эпохи первые четыре цифры — значит написать «1792».
    """
    epoch = info.get("release_timestamp")
    if isinstance(epoch, (int, float)) and epoch > 0:
        return str(datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).year)
    up = str(info.get("upload_date") or "")
    return up[:4] if len(up) == 8 and up.isdigit() else ""


def parse_tracklist(description: str) -> list[dict]:
    """Тайм-коды из описания видео → [{timestamp, start, artist, title}].

    Разбор отдаёт разборчику SoundCloud-вкладки (он умеет и «01. Artist - Title»,
    и «1:23 Artist - Title», и отбрасывает «Follow me»/ссылки). Строки без
    тайм-кода в треклисте микса бесполезны — их выкидываем. Пустой список —
    нормальный ответ: значит, это не микс, а один трек.
    """
    from ripster.routes.soundcloud import _parse_sc_tracklist
    out: list[dict] = []
    for row in _parse_sc_tracklist(description or ""):
        ts = (row.get("timestamp") or "").strip()
        if not ts:
            continue
        artist = _RE_LEAD_SEP.sub("", row.get("artist") or "", count=1).strip()
        title  = _RE_LEAD_SEP.sub("", row.get("title") or "", count=1).strip()
        if not title:
            continue
        out.append({"timestamp": ts, "start": _secs(ts), "artist": artist, "title": title})
    return out


def _tracklist_text(tracks: list[dict]) -> str:
    """Человеческий вид: «NN [MM:SS] Артист - Название» — как в mixpack."""
    from ripster import mixpack
    return mixpack.format_tracklist(tracks)


def _build_cue(title: str, artist: str, tracks: list[dict], audio_name: str) -> str:
    """CUE-лист для плеера: тот же формат, что пишет BBC-вкладка, но с реальным
    именем файла и без BBC-паспорта."""
    lines = [f'TITLE "{title}"', f'PERFORMER "{artist}"', f'FILE "{audio_name}" M4A']
    for i, t in enumerate(tracks, 1):
        s = int(t.get("start") or 0)
        lines += [
            f"  TRACK {i:02d} AUDIO",
            f'    TITLE "{t.get("title", "")}"',
            f'    PERFORMER "{t.get("artist") or artist}"',
            f"    INDEX 01 {s // 60:02d}:{s % 60:02d}:00",
        ]
    return "\n".join(lines) + "\n"


def _write_comment(path: Path, text: str) -> bool:
    """Комментарий-треклист в mutagen: у MP4-ветки `tagger.clear_and_write` поля
    `comment` нет (©cmt там не пишется), поэтому атом проставляем сами."""
    if not text:
        return False
    ext = path.suffix.lower()
    try:
        if ext in (".m4a", ".mp4", ".m4b"):
            from mutagen.mp4 import MP4
            a = MP4(path)
            if a.tags is None:
                a.add_tags()
            a.tags["©cmt"] = [text]
        elif ext == ".mp3":
            from mutagen.id3 import ID3, COMM
            a = ID3(path)
            a.add(COMM(encoding=3, lang="eng", desc="", text=[text]))
        elif ext in (".ogg", ".opus"):
            if ext == ".opus":
                from mutagen.oggopus import OggOpus as Cls
            else:
                from mutagen.oggvorbis import OggVorbis as Cls
            a = Cls(str(path))
            a["COMMENT"] = [text]
        else:
            return False
        a.save()
        return True
    except Exception as e:
        print(f"[youtube] comment {path.name}: {e}", flush=True)
        return False


def _measured_quality(path: Path) -> str:
    """Класс качества по ЗАМЕРУ файла, а не по запрошенному тиру.

    Папка, история и карточка читают `quality_actual`; если отдавать в него имя
    тира, сервис врёт при любом изменении выдачи (25.09 так и было: «AAC 256»
    крыла 160). Здесь потолок — 128 (itag 140); ступени выше на случай, если
    YouTube вернёт 141 обратно. "" — измерить нечем (нет ffprobe) либо кодек не
    AAC: угадывать не будем, остаётся имя тира.
    """
    from ripster.integrity_verify import probe_codec
    info = probe_codec(path) or {}
    if str(info.get("codec") or "").lower() != "aac":
        return ""
    try:
        kbps = round(int(float(info.get("bit_rate") or 0)) / 1000)
    except (TypeError, ValueError):
        return ""
    if kbps >= 240: return "aac_256"
    if kbps >= 140: return "aac_160"
    if kbps >= 112: return "aac_128"
    return ""


def _read_info(path: Path) -> dict:
    """yt-dlp `.info.json` рядом с файлом: описание, канал, превью, дата."""
    for cand in (path.with_suffix(path.suffix + ".info.json"),
                 path.with_name(path.stem + ".info.json")):
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8", errors="replace")) or {}
            except Exception:
                return {}
    return {}


def is_installed() -> bool:
    """Есть ли yt-dlp в рабочем питоне движков (ставится из requirements.txt)."""
    import subprocess
    py = app_python()
    return subprocess.run([py, "-c", "import yt_dlp"], capture_output=True).returncode == 0


@register
class YouTubeEngine(EngineBase):
    name = "youtube"

    _QUALITIES = [
        {
            "id": "aac_128", "label": "AAC 128", "engine": "youtube",
            "sub": "Лучшее, что YouTube отдаёт без аккаунта: замер 128 кбит/с, " \
                   "44,1 кГц. 256 кбит/с — только в DRM-ветке Music Premium, " \
                   "анонимно она не скачивается.",
            "sub_key": "qual.youtube.aac_128.sub",
            "badge": "LOSSY", "color": "#ff0000", "bitrate": "128 kbps",
            "ext": "m4a", "req": "none",
        },
    ]

    def __init__(self):
        # build_cmd знает только корень папки; точную подпапку даёт сам yt-dlp
        # (в имени шаблон), поэтому её читаем из лога.
        self._save_root: str = ""
        self._url: str = ""
        self._playlist: bool = False

    def qualities(self) -> list[dict]:
        return self._QUALITIES

    def build_cmd(self, url: str, quality: str, config: dict) -> list[str]:
        save_path = (config.get("youtube-save-path") or config.get("save-path")
                     or "downloads")
        root = Path(save_path) / "YouTube"
        root.mkdir(parents=True, exist_ok=True)
        self._save_root = str(root)
        self._url = url
        self._playlist = is_playlist_link(url)

        # Тем же интерпретатором и `-m yt_dlp`: console-script shim
        # (Scripts\yt-dlp.exe) под изолированным embeddable-питоном молча
        # выходит с кодом 1 — правило снято с engines/bbc.py:51.
        # Шаблон имени: одиночный микс живёт в своей папке «Канал - Название»;
        # плейлист — в ОДНОЙ папке по названию списка, нумерованными треками
        # (`%(playlist_title,channel)s` — канал подставляется, если у списка
        # названия нет). Иначе выпуски разъезжаются по соседним «Канал -
        # Название», а доставка (`_dm.record`) описывает одну папку с плоским
        # списком имён: часть релиза не доехала бы до человека.
        if self._playlist:
            out_tpl = str(root / "%(playlist_title,channel)s"
                          / "%(playlist_index)02d - %(title)s.%(ext)s")
        else:
            out_tpl = str(root / "%(channel)s - %(title)s" / "%(title)s.%(ext)s")
        cmd = [
            app_python(), "-m", "yt_dlp",
            "--newline",
            "--no-playlist",
            "-f", FORMAT,
            # YouTube анти-бот перемежающийся: даём yt-dlp НЕСКОЛЬКО клиентов —
            # он сам переключится без cookies при «sign in to confirm you're not a
            # bot». Замер 02.11.2026 на живом ролике: cookieless проходят default
            # (лучшие форматы, itag 140 m4a 128k) + android (запас); ios/web_safari/
            # mweb вернули пусто. Селектор -f берёт лучший формат по ВСЕМ клиентам,
            # так что запасной клиент не роняет качество.
            "--extractor-args", "youtube:player_client=default,android",
            "--embed-metadata",
            "--write-info-json",
            "--no-write-playlist-metafiles",
            "-o", out_tpl,
        ]
        # YouTube анти-бот («Sign in to confirm you're not a bot») лечится только
        # cookies залогиненного браузера. Передаём --cookies, если задан реальный
        # файл (>200 байт: пустой Netscape-заголовок ~135 байт — это НЕ cookies).
        ck = str(config.get("youtube-cookies-path") or "").strip()
        if ck:
            try:
                if Path(ck).is_file() and Path(ck).stat().st_size > 200:
                    cmd += ["--cookies", ck]
            except Exception:
                pass
        if config.get("proxy"):
            cmd += ["--proxy", str(config["proxy"])]
        cmd.append(url)
        return cmd

    def iter_events(self, line: str, *, progress: tuple[int, int]):
        clean = _strip_ansi(line)
        level = LineLevel(self.classify_line(clean))
        yield Event(kind=EventKind.LINE, message=clean, level=level)

        if clean.startswith("[download] Destination:"):
            yield Event(kind=EventKind.TRACK_START, message=clean, level=LineLevel.INFO,
                        track=Path(clean.split("Destination:", 1)[1].strip()).name)
        elif "has already been downloaded" in clean or _is_full(clean):
            yield Event(kind=EventKind.TRACK_DONE, message=clean, level=LineLevel.SUCCESS)
        elif clean.startswith("ERROR:"):
            yield Event(kind=EventKind.TRACK_ERROR, message=clean, level=LineLevel.ERROR)

        new_cur, new_tot = self.parse_progress(clean, *progress)
        if (new_cur, new_tot) != progress:
            yield Event(kind=EventKind.PROGRESS, current=new_cur, total=new_tot)

    def classify_line(self, line: str) -> str:
        if line.startswith("ERROR:"):            return "error"
        if "has already been downloaded" in line: return "success"
        if _is_full(line):                        return "success"
        return "stdout"

    def parse_progress(self, line: str, current: int, total: int) -> tuple[int, int]:
        m = _RE_PCT.search(line)
        if m:
            return int(float(m.group(1))), 100
        return current, total

    def _targets_from_log(self, log_text: str) -> list[Path]:
        """Файлы, о которых вывод говорит «легли»: Destination / already downloaded.
        Промежуточные `.part`, `.webm` до конвертации и `.info.json` сюда не входят."""
        names = [m.group(1).strip() for m in _RE_DEST.finditer(log_text or "")]
        names += [m.group(1).strip() for m in _RE_ALREADY.finditer(log_text or "")]
        out: list[Path] = []
        for n in names:
            p = Path(n)
            if p.suffix.lower() in _AUDIO and p.is_file() and p not in out:
                out.append(p)
        return out

    def extract_save_dir(self, log_text: str) -> "str | None":
        """Папка, куда реально лёг файл — из `[download] Destination:` лога.
        Один микс → своя папка; выпуски, разъехавшиеся по подпапкам, → общая
        (иначе манифест описал бы последний выпуск, а соседние не доехали бы до
        человека). Строки нет (прогон оборвался) — возвращаем корень YouTube."""
        targets = self._targets_from_log(log_text)
        if not targets:
            return self._save_root or None
        dirs = {p.parent for p in targets}
        if len(dirs) == 1:
            return str(targets[-1].parent)
        common = _common_parent(targets)
        if common is None:
            return self._save_root or str(targets[-1].parent)
        # Общая папка ВЫШЕ нашего корня (движок ушёл в чужое место) — не
        # распространяем манифест на диск целиком: остаёмся в своём корне.
        if str(self._save_root).lower().startswith(str(common).lower()):
            return self._save_root or str(targets[-1].parent)
        return str(common)

    def extract_save_files(self, log_text: str) -> "list[str] | None":
        """Имена файлов ЭТОЙ задачи (не глоб папки): два прогона могут сесть в
        один корень, а слепой глоб притащил бы чужие файлы (issue #19)."""
        return [p.name for p in self._targets_from_log(log_text)] or None

    def _tag(self, path: Path) -> dict:
        """Теги + обложка + треклист одного скачанного файла.

        Метаданные берём из `.info.json` (он рядом с файлом): канал → артист,
        заголовок → название, превью → обложка. Пометка «mix» — в жанре и в
        комментарии, где лежит и сам треклист.
        """
        from ripster.tagger import clear_and_write

        info = _read_info(path)
        artist = (info.get("channel") or info.get("uploader") or "").strip()
        title  = (info.get("title") or "").strip() or path.stem
        tracks = parse_tracklist(info.get("description") or "")

        # Выпуск плейлиста — нормальный трек: альбомом ему служит название
        # списка, а не собственный заголовок, и пометка «Mix» была бы ложью.
        # Одинокий микс (длинный видео-сет) наоборот: один файл = один микс.
        pl_name  = ((info.get("playlist") or artist).strip()
                    if self._playlist else "")
        pl_index = int(info.get("playlist_index") or 0) if self._playlist else 0
        pl_total = int(info.get("n_entries") or 0) if self._playlist else 0

        comment_lines = [self._url] if self._url else []
        if tracks:
            comment_lines.append(_tracklist_text(tracks))
        year = _year(info)

        ok = clear_and_write(path, {
            "title": title,
            "artist": artist,
            "albumartist": artist,
            "album": pl_name or title,
            "genre": "" if pl_name else "Mix",
            "year": year,
            "track": str(pl_index) if pl_index else "",
            "tracktotal": str(pl_total) if pl_total else "",
        })
        _write_comment(path, "\n\n".join(comment_lines))

        if tracks:
            (path.with_suffix(".cue")).write_text(
                _build_cue(title, artist, tracks, path.name), encoding="utf-8")

        thumb = info.get("thumbnail") or ""
        if thumb:
            # Обложку yt-dlp в m4a не пишет (--embed-thumbnail требует ffmpeg),
            # а общая пост-обработка очереди достаёт её ИЗ тегов.
            from ripster.metadata.bbc import attach_artwork
            attach_artwork(path.parent, thumb)

        return {"tagged": bool(ok), "tracks": len(tracks)}

    def is_finished(self, log_text: str, rc: int = -1) -> EngineResult:
        log_text = log_text or ""
        landed = self._targets_from_log(log_text)
        errors = _RE_ERROR.findall(log_text)

        if not landed:
            low = log_text.lower()
            if "no module named yt_dlp" in low or "no module named 'yt_dlp'" in low:
                return EngineResult(
                    success=False, tracks_err=1,
                    error="YouTube: yt-dlp not installed in the engine interpreter "
                          "(`pip install -r requirements.txt`).")
            if "ffmpeg" in low and rc != 0:
                return EngineResult(
                    success=False, tracks_err=1,
                    error="YouTube: ffmpeg is missing or failed — the audio stream "
                          "could not be written. Install ffmpeg and retry.")
            if errors:
                last = errors[-1]
                # «HTTP Error 403: Forbidden» на 0% — это не «ролик закрыт», а
                # устаревший yt-dlp: YouTube перестаёт отдавать ссылку на поток
                # старым сборкам. Замер 19.10.2026 на живом миксе: 2026.3.17,
                # 2026.6.9 и 2026.7.4 — 403; 2026.8.19 — качает. Пакет лежит в
                # `_PINNED_PKGS` админки, «обновить всё» его не касается, поэтому
                # он протухает молча — без подсказки человек видит «ошибка».
                low_last = last.lower()
                if "sign in to confirm" in low_last or "not a bot" in low_last:
                    last += " — YouTube требует cookies (анти-бот). Задайте " \
                            "youtube-cookies-path (экспорт cookies.txt из браузера " \
                            "с активным входом в YouTube)."
                elif "403" in last:
                    last += " — yt-dlp почти наверняка устарел: обновите сборку " \
                            "(пин и замер — в VERSIONS.md)"
                return EngineResult(success=False, tracks_err=1,
                                    error=f"YouTube: {last[:300]}")
            return EngineResult(
                success=False, tracks_err=1,
                error="YouTube: nothing landed — check the link (private, age- or "
                      "region-restricted, or the video is gone).")

        tagged = sum(1 for p in landed if self._tag(p).get("tagged"))
        if rc != 0 and not tagged:
            return EngineResult(success=False, tracks_ok=len(landed), tracks_err=1,
                                error="YouTube: yt-dlp exited non-zero and no file "
                                      "could be tagged — check the ERROR line.")
        ext = landed[-1].suffix.lower()
        return EngineResult(
            success=True, tracks_ok=len(landed),
            # Метку берём из файла: m4a от этого FORMAT — itag 140 (128 кбит/с),
            # но утверждать это по имени тира нельзя, когда YouTube изменит выдачу.
            quality_actual=_measured_quality(landed[-1]) if ext in (".m4a", ".mp4", ".m4b") else "")
