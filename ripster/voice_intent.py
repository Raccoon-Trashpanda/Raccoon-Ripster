"""Голосовой intent-роутер Ripster: речь (текст) → намерение → действие по REST.

«Самая суть» голосового помощника (роадмап project_voice_ai_control_2026-09-14):
STT уже есть (GigaAM/faster-whisper, tools/transcribe_voice.py), облачный ASR/TTS
подключается отдельным опциональным слоем. А вот СЛОЙ, который превращает фразу в
действие Ripster, — ядро, и никакого облачного ключа он не требует: Ripster уже
имеет чистый REST (/api/search, /api/queue/add, /api/queue/pause|start|clear|stop,
/api/queue, /api/lyrics), так что «включи X», «скачай альбом Y в FLAC», «пауза»,
«очисти очередь» — это маппинг фразы на уже существующие эндпоинты.

Модуль ДЕТЕРМИНИРОВАННЫЙ (правила + извлечение сущностей), работает офлайн и
тестируется без сети. LLM тут не обязателен — его можно подключить позже как
второй, уточняющий парсер; базовый разбор команд он не должен ломать.

Голосовые ответы — по-русски: это инструмент владельца (см. docs/
VOICE_INPUT_DESIGN_2026-09-24.md — «сообщения на русском, продуктовый i18n не
касается»), а не пользовательский UI.

Публичный API:
    parse(text) -> list[Intent]      # фраза → одна или несколько команд
    async execute(intent, base_url, config, cookie="") -> Reply
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


# ── Канонические словари (RU + EN) ────────────────────────────────────────────

# Канон качества → id качества конкретного сервиса. Канон — то, что СКАЗАЛ человек
# ("флак"/"без потерь" = lossless), конкретный id зависит от сервиса (Apple=alac,
# Qobuz/Deezer/Tidal=flac, hires у Qobuz=27). Маппинг — в _service_quality().
_QUALITY_WORDS: list[tuple[str, str]] = [
    (r"hi-?res|хай-?рез|24[\s-]?бит|студий", "hires"),
    (r"flac|флак|lossless|без\s*потер|loss?less|беспотер", "lossless"),
    (r"mp3\s*320|мп3\s*320|320", "mp3_320"),
    (r"mp3\s*128|мп3\s*128|128", "mp3_128"),
    (r"aac|ааc|256", "aac"),
]

_SERVICE_WORDS: list[tuple[str, str]] = [
    (r"apple|эпл|эппл|эйпл|айтюнс", "apple"),
    (r"qobuz|кобуз|кубуз", "qobuz"),
    (r"deezer|дизер|дизэр", "deezer"),
    (r"tidal|тайдал|тидал", "tidal"),
    (r"spotify|спотифай|спотик", "spotify"),
    (r"youtube|ютуб|ютьюб", "youtube"),
    (r"zvuk|звук|сберзвук|сбер\s*звук", "zvuk"),
    (r"soundcloud|саундклауд|саунд\s*клауд|ск\b", "soundcloud"),
    (r"yandex|яндекс", "yandex"),
    (r"beatport|битпорт", "beatport"),
]

_TYPE_WORDS: list[tuple[str, str]] = [
    (r"плейлист|playlist|подборк", "playlist"),
    (r"альбом|album|пластинк|релиз", "album"),
    (r"трек|track|песн|композиц|song", "track"),
    (r"артист|исполнител|artist|группу?|певиц|певц", "artist"),
]

# id качества по сервису для каждого канона. "" = оставить дефолт сервиса.
_SERVICE_QUALITY: dict[str, dict[str, str]] = {
    "apple":   {"hires": "alac", "lossless": "alac", "mp3_320": "aac", "mp3_128": "aac", "aac": "aac"},
    "qobuz":   {"hires": "27", "lossless": "6", "mp3_320": "5", "mp3_128": "5", "aac": "5"},
    "deezer":  {"hires": "flac", "lossless": "flac", "mp3_320": "mp3_320", "mp3_128": "mp3_128", "aac": "mp3_320"},
    "tidal":   {"hires": "hires", "lossless": "lossless", "mp3_320": "high", "mp3_128": "low", "aac": "high"},
    "spotify": {"hires": "", "lossless": "", "mp3_320": "", "mp3_128": "", "aac": ""},
    "youtube": {"hires": "aac_256", "lossless": "aac_256", "mp3_320": "aac_256", "mp3_128": "aac_256", "aac": "aac_256"},
    "zvuk":    {"hires": "flac", "lossless": "flac", "mp3_320": "mp3_320", "mp3_128": "mp3_128", "aac": "mp3_320"},
    "yandex":  {"hires": "flac", "lossless": "flac", "mp3_320": "aac_192", "mp3_128": "aac_64", "aac": "aac_192"},
}

# Служебные интенты управления очередью/плеером — слова-триггеры → интент.
# Порядок важен: более специфичные выше.
_CONTROL_PATTERNS: list[tuple[str, str]] = [
    # «стоп/очистка загрузок» проверяем РАНЬШЕ «паузы», иначе «останови загрузку»
    # матчится как пауза. Основы-стебли закрываем \w*, чтобы ловить словоформы
    # («продолж-и», «следующ-ий») — иначе завершающий \b не даёт границы.
    (r"(останови\w*\s+загрузк|стоп\s+загруз|stop\s+queue|отмени\s+вс[её])", "stop_queue"),
    (r"(очист\w*|clear|сотри\s+очеред|убери\s+вс[её]\s+из\s+очеред)", "clear_queue"),
    (r"(что\s+в\s+очеред|статус|покажи\s+очеред|сколько\s+в\s+очеред|queue\s+status)", "status"),
    (r"(текст\s+песни|покажи\s+текст|лирик\w*|lyrics|слова\s+песни)", "lyrics"),
    (r"\b(следующ\w*|next|переключи\s+вперёд|дальше\s+трек)\b", "next"),
    (r"\b(предыдущ\w*|назад\s+трек|previous|prev)\b", "prev"),
    (r"\b(продолж\w*|возобнов\w*|resume|дальше\s+играй|снова\s+играй)\b", "resume"),
    (r"\b(пауз\w*|останови\w*|pause|приостанов\w*)\b", "pause"),
]

_DOWNLOAD_TRIGGERS = re.compile(
    r"\b(скачай|скача(ть|ю)|загрузи|download|добавь|поставь\s+в\s+очеред|сохрани)\b", re.I)
_PLAY_TRIGGERS = re.compile(
    r"\b(включи|воспроизведи|поставь(?!\s+в\s+очеред)|сыграй|играй|play|запусти)\b", re.I)
_SEARCH_TRIGGERS = re.compile(
    r"\b(найди|поищи|поиск|search|найти|покажи\s+альбом|есть\s+ли)\b", re.I)

# Разбиение фразы на несколько команд: «…, потом …», «… затем …», «… и ещё …».
_CHAIN = re.compile(r"\s*(?:,?\s*(?:потом|затем|после\s+этого|а\s+также|и\s+ещё|и\s+еще|then)\s+)\s*", re.I)

_WAKE = re.compile(r"^\s*(?:ripster|рипстер|рипстр|ripstr)[\s,:-]*", re.I)

# Таймер: «поставь таймер на 5 минут», «таймер 10 мин», «set timer for 30 sec».
# Проверяется РАНЬШЕ play-триггеров («поставь» иначе = play).
_TIMER = re.compile(r"\b(таймер|будильник|timer|напомни\s+через)\b", re.I)
_NUM_WORDS = {"один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
              "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
              "десять": 10, "пятнадцать": 15, "двадцать": 20, "тридцать": 30, "сорок": 40}

# Инфо о релизе: «когда вышел», «в каких сервисах есть», «где есть», «в каком году».
_RELEASE_INFO = re.compile(
    r"(когда\s+(выш\w*|релиз\w*|появ\w*)|в\s+каких\s+сервис\w*|на\s+каких\s+сервис\w*"
    r"|где\s+(есть|доступн\w*|найти|качать|скачать)|в\s+каком\s+году|дата\s+(выхода|релиза)"
    r"|which\s+service\w*|when\s+(was|did)\b|releas(e|ed)\s+date)", re.I)

# Факты о треке: «расскажи о…», «что за песня…», «кто поёт…», «из какого альбома…».
# Проверяется ПОСЛЕ release_info (там точнее про дату/сервисы) и раньше поиска.
_TRACK_FACTS = re.compile(
    r"(расскажи\s+(о|про)|что\s+(это\s+)?за\s+(песн\w*|трек\w*|альбом\w*|композиц\w*)"
    r"|кто\s+(по[её]т|исполня\w*|автор|написал|спел)|из\s+какого\s+альбом\w*"
    r"|сколько\s+(длит\w*|ид[её]т)|что\s+за\s+вещь"
    r"|tell\s+me\s+about|what\s+(song|track|album)|who\s+(sings|performs))", re.I)
# Фразы, которые вырезаем из запроса фактов, чтобы остался чистый артист/трек.
_TRACK_FACTS_STRIP = re.compile(
    r"(расскажи\s+(о|про)|что\s+(это\s+)?за\s+(песн\w*|трек\w*|альбом\w*|композиц\w*)"
    r"|кто\s+(по[её]т|исполня\w*|автор|написал|спел)|из\s+какого\s+альбом\w*"
    r"|сколько\s+(длит\w*|ид[её]т)|что\s+за\s+вещь|пожалуйста"
    r"|tell\s+me\s+about|what\s+(song|track|album)\s+is|who\s+(sings|performs))", re.I)


def _parse_duration(low: str) -> int:
    """Длительность из фразы в секундах. «полчаса»=1800, «час»=3600, «5 минут»=300."""
    secs = 0
    if "полчаса" in low:
        secs += 1800
    for val, unit in re.findall(
            r"(\d+)\s*(час\w*|hour|ч\b|минут\w*|мин\b|minute|min\b|m\b|секунд\w*|сек\b|second|sec\b|s\b)",
            low, re.I):
        n = int(val)
        u = unit.lower()
        if u.startswith(("час", "hour", "ч", "h")):
            secs += n * 3600
        elif u.startswith(("сек", "sec", "s")):
            secs += n
        else:
            secs += n * 60
    for word, n in _NUM_WORDS.items():
        m = re.search(word + r"\s*(час\w*|минут\w*|мин\b|секунд\w*|сек\b)", low)
        if m:
            u = m.group(1)
            secs += n * (3600 if u.startswith("час") else 1 if u.startswith("сек") else 60)
    if secs == 0 and re.search(r"\bчас\b", low):
        secs = 3600
    return secs


@dataclass
class Intent:
    action: str = "unknown"          # download|play|search|pause|resume|next|prev|
                                     # clear_queue|stop_queue|status|lyrics|
                                     # timer|release_info|track_facts|unknown
    query: str = ""                  # что искать (артист/альбом/трек)
    media_type: str = "album"        # album|track|playlist|artist
    quality: str = ""                # канон: hires|lossless|mp3_320|mp3_128|aac|""
    service: str = ""                # apple|qobuz|…|"" (дефолт)
    seconds: int = 0                 # для timer: длительность в секундах
    raw: str = ""                    # исходный фрагмент


@dataclass
class Reply:
    ok: bool
    speech: str                      # что сказать голосом (RU)
    data: dict = field(default_factory=dict)


# ── Парсинг ───────────────────────────────────────────────────────────────────

def _first(patterns: list[tuple[str, str]], text: str) -> str:
    for rx, val in patterns:
        if re.search(rx, text, re.I):
            return val
    return ""


def _strip_entities(text: str) -> str:
    """Убрать из текста служебные слова, чтобы остался чистый поисковый запрос."""
    t = text
    # сервис/качество/тип/триггеры-глаголы — вырезаем вместе с предлогами «в», «на»
    kill = [r"\bв\s+(?:формате\s+)?", r"\bна\s+"]
    for rx, _ in (_QUALITY_WORDS + _SERVICE_WORDS):
        t = re.sub(rx, " ", t, flags=re.I)
    for rx, _ in _TYPE_WORDS:
        t = re.sub(rx, " ", t, flags=re.I)
    for rx in (_DOWNLOAD_TRIGGERS, _PLAY_TRIGGERS, _SEARCH_TRIGGERS):
        t = rx.sub(" ", t)
    t = re.sub(r"\b(плейлистом|альбомом|треком|песню|песней|мне|пожалуйста|свеж(ий|ую|ее)|новый|новую)\b",
               " ", t, flags=re.I)
    for rx in kill:
        t = re.sub(rx + r"\b", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" ,.-—:")
    return t


def _parse_one(fragment: str) -> Intent:
    raw = fragment.strip()
    text = _WAKE.sub("", raw)
    low = text.lower()

    # 1) команды управления (без поиска)
    for rx, action in _CONTROL_PATTERNS:
        if re.search(rx, low):
            it = Intent(action=action, raw=raw)
            if action == "lyrics":
                it.query = _strip_entities(text)
            return it

    # 1.5) таймер — РАНЬШЕ play («поставь таймер» не должно уйти в play)
    if _TIMER.search(low):
        return Intent(action="timer", raw=raw, seconds=_parse_duration(low))

    # 1.6) инфо о релизе («когда вышел», «в каких сервисах») — раньше search
    if _RELEASE_INFO.search(low):
        q = _strip_entities(text)
        q = re.sub(r"(когда\s+(выш\w*|релиз\w*|появ\w*)|в\s+каких\s+сервис\w*"
                   r"|на\s+каких\s+сервис\w*|где\s+(есть|доступн\w*|найти|качать|скачать)"
                   r"|в\s+каком\s+году|дата\s+(выхода|релиза)|which\s+service\w*"
                   r"|when\s+(was|did)\b|releas(e|ed)\s+date)", " ", q, flags=re.I)
        q = re.sub(r"\s+", " ", q).strip(" ,.-—:")
        return Intent(action="release_info", raw=raw, query=q,
                      media_type=_first(_TYPE_WORDS, low) or "album",
                      service=_first(_SERVICE_WORDS, low))

    # 1.7) факты о треке («расскажи о…», «кто поёт…») — раньше search
    if _TRACK_FACTS.search(low):
        q = _TRACK_FACTS_STRIP.sub(" ", _strip_entities(text))
        q = re.sub(r"\s+", " ", q).strip(" ,.-—:?")
        return Intent(action="track_facts", raw=raw, query=q,
                      media_type=_first(_TYPE_WORDS, low) or "track",
                      service=_first(_SERVICE_WORDS, low))

    # 2) download / play / search
    if _DOWNLOAD_TRIGGERS.search(low):
        action = "download"
    elif _PLAY_TRIGGERS.search(low):
        action = "play"
    elif _SEARCH_TRIGGERS.search(low):
        action = "search"
    else:
        # нет явного глагола, но есть сущности → трактуем как поиск
        if _first(_SERVICE_WORDS, low) or _first(_TYPE_WORDS, low) or _first(_QUALITY_WORDS, low):
            action = "search"
        else:
            return Intent(action="unknown", raw=raw, query=text)

    return Intent(
        action=action,
        query=_strip_entities(text),
        media_type=_first(_TYPE_WORDS, low) or "album",
        quality=_first(_QUALITY_WORDS, low),
        service=_first(_SERVICE_WORDS, low),
        raw=raw,
    )


def parse(text: str) -> list[Intent]:
    """Фраза → список команд (поддержка «…, потом …»). Пустой ввод → []."""
    text = (text or "").strip()
    if not text:
        return []
    # снять wake-word один раз в начале, потом бить на цепочку
    text = _WAKE.sub("", text, count=1)
    frags = [f for f in _CHAIN.split(text) if f and f.strip()]
    return [_parse_one(f) for f in frags] or [_parse_one(text)]


# ── Маппинг канона качества на сервис ─────────────────────────────────────────

def _service_quality(service: str, canon: str, config: dict | None = None) -> str:
    """Канон качества ('lossless'…) → id качества сервиса. '' = дефолт сервиса."""
    if not canon:
        return ""
    return _SERVICE_QUALITY.get(service, {}).get(canon, "")


def _default_service(config: dict | None) -> str:
    cfg = config or {}
    return (cfg.get("default-search-service") or cfg.get("default-service") or "apple")


# ── Хелперы ответов ───────────────────────────────────────────────────────────

def _plain_lyrics(data: dict) -> str:
    """Голый текст для зачитки из ответа /api/lyrics ({synced, plain, source}).

    Берём plain; если его нет, а есть пословный/построчный synced — собираем
    строки из него (line|text|слова), чтобы было что произнести."""
    if not isinstance(data, dict):
        return ""
    plain = str(data.get("plain") or "").strip()
    if plain:
        return plain
    synced = data.get("synced")
    if isinstance(synced, list):
        lines = []
        for seg in synced:
            if isinstance(seg, dict):
                lines.append(str(seg.get("line") or seg.get("text") or "").strip())
            elif isinstance(seg, str):
                lines.append(seg.strip())
        return "\n".join(ln for ln in lines if ln).strip()
    return ""


def _facts_reply(top: dict, query: str) -> Reply:
    """Короткая справка о треке/альбоме из результата /api/search."""
    title = top.get("title") or top.get("name") or query
    artist = top.get("artist") or top.get("artist_name") or ""
    album = top.get("album") or top.get("album_name") or ""
    year = str(top.get("year") or "")[:4]
    if not year:
        date = str(top.get("release_date") or top.get("date") or "")
        m = re.search(r"\b(19|20)\d{2}\b", date)
        year = m.group(0) if m else ""
    dur = top.get("duration") or top.get("length") or 0
    parts = [f"«{title}»" + (f" — {artist}" if artist else "")]
    if album and album != title:
        parts.append(f"из альбома «{album}»")
    if year:
        parts.append(f"{year} год")
    try:
        d = int(dur)
        if d > 0:
            parts.append(f"{d // 60}:{d % 60:02d}")
    except (TypeError, ValueError):
        pass
    return Reply(True, ", ".join(parts) + ".",
                 {"title": title, "artist": artist, "album": album,
                  "year": year, "duration": dur})


# ── Исполнение поверх REST ────────────────────────────────────────────────────

async def execute(intent: Intent, base_url: str = "http://127.0.0.1:7799",
                  config: dict | None = None, cookie: str = "") -> Reply:
    """Выполнить команду через REST Ripster. Возвращает Reply с речью (RU)."""
    import httpx

    headers = {"Cookie": cookie} if cookie else {}
    a = intent.action

    # Таймер отсчитывает КЛИЕНТ (у сервера нет пуша на устройство) — честно
    # отдаём длительность, страница/часы сами заведут отсчёт и оповестят.
    if a == "timer":
        if not intent.seconds:
            return Reply(False, "На сколько ставить таймер? Например: «таймер на 5 минут».")
        mm, ss = divmod(intent.seconds, 60)
        human = (f"{mm} мин" + (f" {ss} сек" if ss else "")) if mm else f"{ss} сек"
        return Reply(True, f"Таймер на {human} поставлен.",
                     {"seconds": intent.seconds, "client_timer": True})

    # Управление очередью — простые POST-ы без тела (или с минимальным).
    _ctrl = {"pause": "/api/queue/pause", "resume": "/api/queue/start",
             "clear_queue": "/api/queue/clear", "stop_queue": "/api/queue/stop"}
    _ctrl_say = {"pause": "Пауза.", "resume": "Продолжаю.",
                 "clear_queue": "Очередь очищена.", "stop_queue": "Загрузки остановлены."}

    try:
        async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=20) as c:
            if a in _ctrl:
                r = await c.post(_ctrl[a], json={})
                ok = r.status_code < 400
                return Reply(ok, _ctrl_say[a] if ok else "Не удалось выполнить команду.")

            if a == "status":
                r = await c.get("/api/queue")
                q = (r.json() or {}) if r.status_code < 400 else {}
                items = q.get("queue") or q.get("tasks") or q if isinstance(q, list) else (q.get("queue") or [])
                n = len(items) if isinstance(items, list) else 0
                return Reply(True, f"В очереди {n} задач." if n else "Очередь пуста.",
                             {"count": n})

            if a in ("next", "prev", "play"):
                # Плеер живёт во фронтенде: сервер не трогает его напрямую, а
                # возвращает ДЕЙСТВИЕ — страница (voice_ui.js) выполнит его на
                # своём плеере. Так голос управляет воспроизведением без WS-моста.
                _psay = {"next": "Следующий трек.", "prev": "Предыдущий трек.",
                         "play": "Включаю."}
                return Reply(True, _psay.get(a, "Готово."), {"player_action": a})

            # search / download / play(каталожное «включи альбом X»)
            if a in ("search", "download", "play"):
                if not intent.query:
                    return Reply(False, "Не расслышал, что искать.")
                svc = intent.service or _default_service(config)
                mt = intent.media_type if intent.media_type in ("album", "track", "playlist", "artist") else "album"
                r = await c.get("/api/search", params={"q": intent.query, "service": svc,
                                                        "type": mt, "limit": 5})
                results = (r.json() or {}).get("results") or [] if r.status_code < 400 else []
                if not results:
                    return Reply(False, f"Ничего не нашёл по запросу «{intent.query}» в {svc}.")
                top = results[0]
                title = top.get("title") or top.get("name") or intent.query
                artist = top.get("artist") or top.get("artist_name") or ""
                who = f"{artist} — {title}" if artist else title

                if a == "search":
                    return Reply(True, f"Нашёл: {who}. Скачать?", {"result": top, "service": svc})

                url = top.get("url") or top.get("link") or ""
                if not url:
                    return Reply(False, f"Нашёл «{who}», но без ссылки на скачивание.")
                q_id = _service_quality(svc, intent.quality, config)
                body = {"url": url}
                if q_id:
                    body["quality"] = q_id
                rr = await c.post("/api/queue/add", json=body)
                if rr.status_code < 400:
                    qsay = f" в {intent.quality}" if intent.quality else ""
                    return Reply(True, f"Добавил в очередь: {who}{qsay}.", {"url": url, "quality": q_id})
                return Reply(False, f"Не удалось поставить в очередь «{who}».",
                             {"status": rr.status_code})

            if a == "release_info":
                if not intent.query:
                    return Reply(False, "О каком релизе спросить?")
                svcs = ([intent.service] if intent.service
                        else ["apple", "qobuz", "deezer", "tidal", "yandex"])
                mt = intent.media_type if intent.media_type in (
                    "album", "track", "playlist", "artist") else "album"
                found: list[str] = []
                date = ""
                for svc in svcs:
                    try:
                        r = await c.get("/api/search", params={
                            "q": intent.query, "service": svc, "type": mt, "limit": 1})
                        res = (r.json() or {}).get("results") or [] if r.status_code < 400 else []
                    except Exception:
                        res = []
                    if res:
                        found.append(svc)
                        top = res[0]
                        date = date or str(top.get("release_date") or top.get("date")
                                           or top.get("year") or "")
                if not found:
                    return Reply(False, f"«{intent.query}» не нашёл ни в одном сервисе.")
                where = ", ".join(found)
                when = f" Релиз: {date}." if date else ""
                return Reply(True, f"«{intent.query}» есть в: {where}.{when}",
                             {"services": found, "date": date})

            if a == "lyrics":
                if not intent.query:
                    return Reply(False, "Какую песню зачитать? Назови артиста и название.")
                r = await c.get("/api/lyrics", params={"track": intent.query})
                data = (r.json() or {}) if r.status_code < 400 else {}
                text_ly = _plain_lyrics(data)
                if not text_ly:
                    return Reply(False, f"Текста для «{intent.query}» не нашёл.")
                return Reply(True, text_ly,
                             {"lyrics": text_ly, "synced": data.get("synced"),
                              "source": data.get("source", "")})

            if a == "track_facts":
                if not intent.query:
                    return Reply(False, "О какой песне рассказать?")
                svc = intent.service or _default_service(config)
                mt = intent.media_type if intent.media_type in (
                    "album", "track", "playlist", "artist") else "track"
                r = await c.get("/api/search", params={
                    "q": intent.query, "service": svc, "type": mt, "limit": 1})
                res = (r.json() or {}).get("results") or [] if r.status_code < 400 else []
                if not res:
                    return Reply(False, f"«{intent.query}» не нашёл в {svc}.")
                return _facts_reply(res[0], intent.query)

            return Reply(False, "Не понял команду. Скажи, например: «скачай альбом … в FLAC».")
    except Exception as e:
        return Reply(False, f"Ошибка связи с Ripster: {type(e).__name__}.", {"error": str(e)[:200]})
