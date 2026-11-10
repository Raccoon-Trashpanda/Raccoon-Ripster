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
    query_variants(text) -> list[str]  # фонетические написания для поиска
    async execute(intent, base_url, config, cookie="") -> Reply
"""
from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher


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
    "youtube": {"hires": "aac_128", "lossless": "aac_128", "mp3_320": "aac_128", "mp3_128": "aac_128", "aac": "aac_128"},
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
    (r"(текст\s+песн\w*|текст\s+трек\w*|покажи\s+текст|лирик\w*|lyrics"
     r"|слова\s+песн\w*|слова\s+трек\w*)", "lyrics"),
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
# Служебные слова команды зачитывания текста: вне них /api/lyrics ищет песню
# по фразе «покажи текст …» и не находит ничего.
_LYRICS_STRIP = re.compile(
    r"(покажи\s+текст|текст\s+песн\w*|текст\s+трек\w*|текст"
    r"|лирик\w*|слова\s+песн\w*|слова\s+трек\w*|слова|песн\w*|lyrics|song)", re.I)

_TRACK_FACTS_STRIP = re.compile(
    r"(расскажи\s+(о|про)|что\s+(это\s+)?за\s+(песн\w*|трек\w*|альбом\w*|композиц\w*)"
    r"|кто\s+(по[её]т|исполня\w*|автор|написал|спел)|из\s+какого\s+альбом\w*"
    r"|сколько\s+(длит\w*|ид[её]т)|что\s+за\s+вещь|пожалуйста"
    r"|tell\s+me\s+about|what\s+(song|track|album)\s+is|who\s+(sings|performs))", re.I)


# ── Английские названия, услышанные русским ASR ───────────────────────────────
#
# Распознаватель стоит на ru-RU: «above & beyond» приходит как «эбав энд бийонд»,
# «anjunadeep» — как «анджунадип». Кириллическим запросом латинский каталог
# (apple/spotify/qobuz) ничего не находит, хотя человек назвал всё правильно.
# Поэтому перед поиском строим короткий набор фонетических вариантов фразы и
# берём тот, по которому каталог отвечает лучше всех. Русский путь не тронут:
# исходный запрос идёт первым, варианты долетают только когда по нему пусто или
# совпадение слабое, а принимаются лишь когда они ЯВНО лучше исходного.
#
# Таблицы — не ГОСТ: это обратная запись того, как английский звук слышится по-
# русски. Первый вариант звука — самый частый, остальные — отдельные догадки
# («дип» это и dip, и deep). Догадок много, поэтому перебор ограничен бюджетом
# запросов, а решение о выборе берёт похожесть выдачи каталога.

# Кластер кириллицы → варианты латиницы, от самого частого к более редкому.
_EN_SOUNDS: dict[str, tuple[str, ...]] = {
    "щ": ("shch", "sh"), "ч": ("ch", "tch"), "ш": ("sh", "ch", "s"),
    "дж": ("j", "dj", "dg"), "ц": ("ts", "z", "c"), "кс": ("ks", "x"),
    "х": ("h", "kh", "ch"), "э": ("e", "a"), "а": ("a", "o", "e"),
    "о": ("o", "ou", "u"), "у": ("u", "oo", "y"), "е": ("e", "ye", "ie"),
    "и": ("i", "ee", "y", "e"), "ы": ("i", "y"), "я": ("ya", "a"),
    "ю": ("yu", "u"), "ё": ("yo", "o"), "й": ("y", "j"),
    "в": ("v", "w"), "ф": ("f", "ph"), "г": ("g", "gh"), "к": ("k", "c"),
    "т": ("t", "th"), "с": ("s", "c"), "з": ("z", "s"), "д": ("d",),
    "б": ("b",), "п": ("p",), "н": ("n",), "м": ("m",), "л": ("l",), "р": ("r",),
    "ъ": ("",), "ь": ("",),
}

# Стоимость каждого следующего варианта звука. Линейная: иначе редкое, но
# вероятное написание («ee» в deep) уходит за горизонт перебора.
_RANK_COST = 0.4

# Частые английские слова в названиях и их русское написание на слух. Словарь
# общий, а не список жалоб: эти слова русский ASR регулярно пишет кириллицей, и
# фонетикой их написание не угадывается — «бийонд» это beyond, а не beiond.
# Незнакомые имена идут через общий фонетический перебор.
_EN_WORDS: dict[str, tuple[str, ...]] = {
    # служебные слова: их в запросе больше всего
    "and": ("энд", "енд"), "энд": ("and",), "енд": ("and",),
    "the": ("зе", "зэ"), "зе": ("the",), "зэ": ("the",),
    "to": ("ту",), "ту": ("to", "too"), "for": ("фор", "фар"),
    "фор": ("for", "four"), "of": ("оф",), "оф": ("of", "off"),
    "with": ("уиз", "виз"), "уиз": ("with",), "виз": ("with", "wish"),
    "in": ("ин",), "on": ("он",), "at": ("эт", "ат"), "my": ("май",),
    "your": ("ёр", "йор"), "not": ("нот",), "but": ("бат", "бут"),
    "all": ("ол", "олл"), "you": ("ю", "у"), "it": ("ит",), "is": ("из",),
    "as": ("ас",), "so": ("со",), "i": ("ай",), "ай": ("i", "eye"),
    # числа и короткие уточнения
    "one": ("уан", "ван"), "уан": ("one", "wan"), "two": ("ту",),
    "five": ("файв",), "seven": ("севен",), "eight": ("эйт",),
    # глаголы и состояния, часто слышимые как «эи/ей»
    "get": ("гет", "гот"), "got": ("гот", "гат"), "let": ("лет",),
    "set": ("сет", "сит"), "make": ("мейк", "кек"), "take": ("тейк", "так"),
    "time": ("тайм", "тим"), "тайм": ("time",), "find": ("файнд", "винд"),
    "mind": ("майнд", "менд"), "stay": ("стей",), "play": ("плей", "плэй"),
    "wait": ("уэйт", "вейт"), "save": ("сейв",), "wave": ("вейв", "уэйв"),
    "love": ("лав", "ляв"), "лав": ("love", "live", "leave"),
    "live": ("лайв", "лив"), "лайв": ("live", "love"),
    "die": ("дай", "ди"), "дай": ("die", "day", "dye"),
    "day": ("дей", "дай"), "дей": ("day", "daye"),
    "say": ("сэй", "сей"), "way": ("уэй", "вей"), "уэй": ("way", "weigh"),
    "feel": ("фил", "филл"), "real": ("рили", "риал"), "need": ("нид", "нийд"),
    "great": ("грейт", "грит"), "straight": ("стрейт", "стрит"),
    "late": ("лейт", "лит"), "state": ("стейт", "стит"),
    "fate": ("фэйт", "фат"), "faith": ("фэйт", "фит"),
    "hate": ("хейт", "хэт"), "gate": ("гейт", "гат"),
    "mate": ("мейт", "мэт"), "date": ("дейт", "дат"),
    # существительные, которые слышатся гласными, которых в написании нет
    "above": ("эбав", "абав", "эбаув", "абов", "эбау"),
    "beyond": ("бийонд", "беьонд", "бионд", "байонд", "баьонд", "бейонд"),
    "under": ("андер", "анзер"), "after": ("афтер", "афтар"),
    "before": ("бефор", "бифор"), "never": ("невэр", "невер"),
    "forever": ("форэвер", "форевер", "форэвэр"), "again": ("эген", "аген"),
    "away": ("эвей", "авей", "эуэй"), "over": ("оувэр", "овер"),
    "deep": ("дип", "дипп"), "дип": ("deep", "dip"),
    "dark": ("дарк", "дэрк"), "light": ("лайт", "лит"),
    "лайт": ("light", "lite"), "night": ("найт", "нит"),
    "найт": ("night", "knight"), "fight": ("файт", "фит"),
    "sight": ("сайт", "сйт"), "white": ("уайт", "вайт"),
    "black": ("блэк", "блак", "бляк"), "blue": ("блю", "блу"),
    "red": ("ред", "рид"), "gold": ("голд", "голд"), "cold": ("колд", "кауд"),
    "young": ("янг", "йанг"), "back": ("бэк", "бак"), "бэк": ("back",),
    "world": ("ворлд", "урлд"), "hand": ("хэнд", "ханд"),
    "heart": ("харт", "арт"), "soul": ("соул", "сол"), "body": ("бади", "боди"),
    "head": ("хед", "хид"), "sky": ("скей", "ски"), "high": ("хай", "хей"),
    "star": ("стар", "стор"), "sun": ("сан", "сон"), "moon": ("мун", "маун"),
    "sea": ("си", "сий"), "air": ("эр", "аир"), "fire": ("файр", "фар"),
    "rain": ("рейн", "ран"), "snow": ("сноу", "сно"), "wind": ("винд", "ванд"),
    "dust": ("даст", "дест"), "dream": ("дрим", "дрийм"),
    "дрим": ("dream",), "steam": ("стим", "стить"),
    "life": ("лайф", "лиф"), "death": ("дет", "дес", "дес"),
    "dead": ("дэд", "дед"), "дед": ("dead", "ded"),
    "baby": ("бейби", "беби"), "boy": ("бой", "баой"), "girl": ("гёрл", "герл"),
    "man": ("мэн", "мен"), "men": ("мен", "мин"), "hero": ("геро", "хиуро"),
    "zombie": ("зомби", "зомби"), "sorry": ("зори", "сори"),
    "money": ("мани", "моней"), "hello": ("хелло", "хело"),
    "goodbye": ("гудбай", "гудбае"), "please": ("плиз", "плиз"),
    "bad": ("бэд", "бед"), "good": ("гуд", "гат"), "true": ("тру", "тру"),
    "slow": ("слоу", "сло"), "show": ("шоу", "шо"), "go": ("го", "гу"),
    "come": ("кам", "каам"), "run": ("ран", "рон"),
    # музыкальный обиход
    "music": ("мьюзик", "мьюз", "ьюзик"), "мьюзик": ("music",),
    "sound": ("саунд", "сонд"), "саунд": ("sound",),
    "song": ("сонг", "снг"), "house": ("хаус", "гавс"), "хаус": ("house",),
    "trance": ("транс",), "техно": ("techno",), "techno": ("техно",),
    "mix": ("микс", "микс"), "микс": ("mix",),
    "remix": ("римикс", "ремикс"), "club": ("клаб", "клба"),
    "radio": ("радио", "рэйдио"), "session": ("сешен", "сесион"),
    "volume": ("волюм", "вольюм"), "anthem": ("антем", "антхем"),
    "original": ("ориджинал", "ориджиналь"), "extended": ("екстендед", "икстендед"),
    "remastered": ("ремастерд", "римейстерд"), "edit": ("эдит", "идит"),
    "feat": ("фит", "фит"), "фит": ("feat", "fit"), "ft": ("ft",),
    "dj": ("диджей",), "диджей": ("dj", "deejay"), "vs": ("вс", "версус"),
    "ep": ("еп", "ипис"), "album": ("альбом",), "track": ("трек",),
    "sunrise": ("санрайз", "санраиз"), "sunset": ("сансет", "сансит"),
    "solstice": ("солстис", "солстайс"), "eclipse": ("иклипс", "иклипс"),
    "hours": ("ауэрс", "аврс"), "space": ("спейс", "спас"),
}

# Те же соответствия в обратную сторону: каталоги zvuk/yandex хранят названия и
# кириллицей, и латиницей, поэтому импортное имя там ищут по-русски, а русское
# артист-имя в латинском каталоге — по-английски.
_RU_SOUNDS: tuple[tuple[str, str], ...] = (
    ("shch", "щ"), ("tch", "ч"), ("sch", "щ"), ("kh", "х"), ("ph", "ф"),
    ("gh", "г"), ("th", "т"), ("ch", "ч"), ("sh", "ш"), ("ck", "к"),
    ("sc", "ск"), ("ss", "сс"), ("ts", "ц"), ("tz", "ц"), ("dg", "дж"),
    ("dj", "дж"), ("j", "дж"), ("x", "кс"), ("qu", "кв"), ("ee", "и"),
    ("ou", "у"), ("c", "к"), ("w", "в"), ("v", "в"), ("b", "б"), ("g", "г"),
    ("d", "д"), ("z", "з"), ("n", "н"), ("m", "м"), ("l", "л"), ("r", "р"),
    ("p", "п"), ("t", "т"), ("s", "с"), ("f", "ф"), ("h", "х"), ("q", "к"),
    ("k", "к"), ("y", "и"), ("e", "е"), ("a", "а"), ("o", "о"), ("i", "и"),
    ("u", "у"),
)
_RU_MAP = dict(_RU_SOUNDS)

def _has_cyr(text: str) -> bool:
    return bool(re.search("[\u0410-\u044f]", text))


# Единичные имена, которые фонетикой не восстанавливаются: написание «deadmau5»
# из «дэдмоуса» не вывести, какой бы перебор ни строили. Это посеваемый список,
# он растёт из реальных жалоб; всё, чего в нём нет, идёт через общий перебор.
_EN_ALIASES: dict[str, tuple[str, ...]] = {
    "анджунадип": ("anjunadeep",), "анджубийтс": ("anjunabeats",),
    "дэдмоус": ("deadmau5",), "дэдмоуз": ("deadmau5",),
    "дэтмоус": ("deadmau5",), "солумун": ("solomun",), "солум": ("solomun",),
    "авичи": ("avicii",), "гетта": ("guetta",), "каскейд": ("kaskade",),
    "порис": ("paris",), "мумий": ("mumiy",), "тролль": ("troll",),
}
for _ru, _engs in _EN_ALIASES.items():          # посев важнее разворота
    _cur = [x for x in _EN_WORDS.get(_ru, ()) if x not in _engs]
    _EN_WORDS[_ru] = tuple(list(_engs) + _cur)

# Разворот словаря: запись «above → эбав» работает и в обратную сторону, иначе
# каждую фразу приходилось бы переписывать дважды.
for _eng, _renders in list(_EN_WORDS.items()):
    if _has_cyr(_eng):
        continue
    for _ru in _renders:
        if _has_cyr(_ru) and _eng not in _EN_WORDS.get(_ru, ()):
            _EN_WORDS[_ru] = (_eng,) + tuple(_EN_WORDS.get(_ru, ()))



def _normalize_name(s: str) -> str:
    """Вид имени, устойчивый к регистру, диакритике и амперсанду: «Beyoncé & The»
    → «beyonce and the». По нему же сравниваем выдачу каталога с запросом."""
    t = str(s or "").casefold()
    t = "".join(ch for ch in unicodedata.normalize("NFKD", t)
                if not unicodedata.combining(ch))
    t = t.replace("&", " and ")
    t = re.sub(r"[’'`´ʼ]", "", t)
    t = re.sub(r"[^\w\s\-]", " ", t, flags=re.UNICODE)
    return " ".join(t.replace("_", " ").split())


def _syllables(token: str) -> list[str]:
    """Разбор токена на кластеры: сначала диграф, иначе буква."""
    out: list[str] = []
    i = 0
    while i < len(token):
        for size in (3, 2):
            cl = token[i:i + size]
            if len(cl) == size and cl in _EN_SOUNDS:
                out.append(cl)
                i += size
                break
        else:
            out.append(token[i])
            i += 1
    return out


def _en_forms(token: str, limit: int) -> list[str]:
    """Кириллический токен → несколько написаний латиницей, от вероятных к менее.

    Перебор постатейный (beam) и срезанный: держим 40 недорогих начал, а на
    выход берём `limit` НАИБОЛЕЕ РАЗНЫХ строк — иначе все варианты отличались
    бы одной буквой и проверяли одну и ту же догадку дважды."""
    cl = _syllables(token)
    if not cl:
        return []
    if not any(c in _EN_SOUNDS for c in cl):
        return [token]
    opts = [_EN_SOUNDS.get(c) or (c,) for c in cl]
    beams: dict[str, float] = {"": 0.0}
    for o in opts:
        nxt: dict[str, float] = {}
        for text, cost in beams.items():
            for rank, alt in enumerate(o):
                key = text + alt
                val = cost + rank * _RANK_COST
                if val < nxt.get(key, 1e9):
                    nxt[key] = val
        beams = dict(sorted(nxt.items(), key=lambda kv: kv[1])[:40])
    pool = sorted(beams.items(), key=lambda kv: kv[1])
    out: list[str] = []
    while pool and len(out) < limit:
        pick = min(pool, key=lambda kv: kv[1] + 1.5 * max(
            [SequenceMatcher(None, kv[0], o).ratio() for o in out] or [0.0]))
        out.append(pick[0])
        pool.remove(pick)
    return [t for t in out if t]


def _ru_forms(token: str) -> list[str]:
    """Латиница → кириллица: одно наведение, без перебора (развилки здесь редки)."""
    low = token.casefold()
    out: list[str] = []
    i = 0
    while i < len(low):
        for size in (4, 3, 2, 1):
            chunk = low[i:i + size]
            if len(chunk) == size and chunk in _RU_MAP:
                out.append(_RU_MAP[chunk])
                i += size
                break
        else:
            out.append(low[i])
            i += 1
    text = "".join(out)
    return [text] if text and _has_cyr(text) else []


def _word_forms(token: str, limit: int) -> list[str]:
    """Написания одного слова: словарь частых названий, затем фонетика.

    Смешанное слово («dj-кобуз») разбираем по частям: кириллическую часть
    транслитерируем, латиническую оставляем как есть — имя не превращается в кашу."""
    key = token.casefold()
    out: list[str] = []

    def add(v):
        v = str(v or "").strip()
        if v and v not in out:
            out.append(v)

    for v in _EN_WORDS.get(key, ()):
        add(v)
    if _has_cyr(key):
        for v in _en_forms(key, limit):
            add(v)
        if re.search(r"[a-z]", key):
            parts = re.findall(r"[a-z]+|[\u0410-\u044f]+", key)
            add("".join((_en_forms(p, 1) or [p])[0] if _has_cyr(p) else p
                        for p in parts))
    else:
        for v in _ru_forms(key):
            add(v)
    if not out:
        add(key)
    return out[:limit]


def query_variants(query: str, budget: int = 5) -> list[str]:
    """Запросы к каталогу помимо исходного, в порядке разумности.

    Сначала общий сдвиг (каждое слово — его следующий вариант), затем по одному
    слову за раз: так фраза из трёх слов не перебирается декартовым произведением,
    а число сетевых вызовов ограничено бюджетом. Летят они параллельно, поэтому
    время отклика остаётся временем одного поиска."""
    q = " ".join(str(query or "").split())
    if not q:
        return []
    tokens = q.split()
    forms = [_word_forms(t, budget) for t in tokens]
    if all(f[:1] == [tok] for f, tok in zip(forms, tokens)):
        return []

    def combo(levels: dict[int, int]) -> str:
        return " ".join(f[min(levels.get(i, 0), len(f) - 1)]
                        for i, f in enumerate(forms))

    out: list[str] = []

    def add(cand: str):
        if cand and cand.casefold() != q.casefold() and cand not in out:
            out.append(cand)

    depth = max(len(f) for f in forms) - 1
    add(combo({}))                          # самое вероятное написание каждого слова
    for level in range(1, depth + 1):        # все слова сдвинуты разом
        add(combo({i: level for i in range(len(forms))}))
    for k in range(1, depth + 1):            # по одному слову за раз
        for i, f in enumerate(forms):
            if len(f) > k:
                add(combo({i: k}))
    return out[:budget]


def accepted_score(tokens: int) -> float:
    """Порог похожести, ниже которой запрос стоит переписать фонетикой.

    Одно слово требует почти точного совпадения: иначе «баста» могла бы
    «найтись» как «basta» в чужом релизе."""
    return 0.6 if tokens <= 1 else 0.5


def _match_score(query: str, item: dict) -> float:
    """Похожесть результата каталога на запрос: доля слов запроса, угаданных в
    «артист + название + альбом». 1.0 = все слова на месте.

    Сравнение терпимое: фонетика точного написания не даёт, поэтому кроме
    точного совпадения принимаем вхождение («dyp» внутри «deep») и близость по
    буквам — но только на словах длиной от четырёх букв, на коротких похожие
    слова рождают ложные срабатывания."""
    # одна буква ничего не идентифицирует («е» из нестынутого служебного слова),
    # она лишь размазала бы похожеть по остальным словам
    toks = [t for t in _normalize_name(query).split() if len(t) > 1]
    if not toks:
        return 0.0
    hay = _normalize_name(" ".join(
        str(item.get(k) or "") for k in
        ("artist", "artist_name", "title", "name", "album", "album_name")))
    if not hay:
        return 0.0
    words = hay.split()
    score = 0.0
    for tok in toks:
        best = 0.0
        for word in words:
            if tok == word:
                best = 1.0
                break
            if len(tok) < 4 or len(word) < 4:
                continue
            if tok in word or word in tok:
                best = max(best, 0.9)
                continue
            ratio = SequenceMatcher(None, tok, word).ratio()
            if ratio >= 0.8:
                best = max(best, ratio - 0.05)
            elif ratio >= 0.66:
                best = max(best, 0.6)
        score += best
    return score / len(toks)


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
    # «крайний/последний/свежий/новый» = «самый новый»: для поиска это шум, а
    # имя артиста/лейбла важнее (жалоба 19.10.2026 — «крайний микс Anjunadeep»
    # не находился, «микс/эпизод/выпуск/подкаст» тоже шум вокруг имени).
    t = re.sub(r"\b(плейлистом|альбомом|треком|песню|песней|мне|пожалуйста"
               r"|свеж\w*|крайн\w*|последн\w*|новейш\w*|нов(ый|ая|ое|ую|еньк\w*)"
               r"|микс|mix|сет|set|подкаст|podcast|эпизод\w*|выпуск\w*)\b",
               " ", t, flags=re.I)
    for rx in kill:
        t = re.sub(rx + r"\b", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" ,.-—:")
    return t


# Короткий разговор. «Привет» раньше падал в «Не понял команду. Скажи, например:
# скачай альбом…» (владелец, 10.11.2026: «не может понять даже команду привет»).
# Приветствие в НАЧАЛЕ команды («привет, включи Burial») срезается, и команда
# разбирается как обычно; одно приветствие без команды — ответ голосом.
_GREET = re.compile(
    r"^\s*(?:привет\w*|приве|здравствуй\w*|здрасьте|здорово|хай|хеллоу|салют|ку"
    r"|добр(?:ый|ое|ого)\s+(?:день|утро|утра|вечер|вечера|ночи)"
    r"|hello|hi|hey|good\s+(?:morning|evening|afternoon))\b[\s,!.]*", re.I)
_SMALLTALK: list[tuple[str, str]] = [
    (r"^\s*(?:спасибо|спс|благодарю|thanks|thank\s+you)\b", "thanks"),
    (r"^\s*(?:как\s+(?:дела|ты|жизнь|поживаешь)|how\s+are\s+you)\b", "how_are_you"),
    (r"^\s*(?:кто\s+ты|что\s+ты\s+(?:умеешь|можешь)|что\s+умеешь|что\s+можешь"
     r"|помощь|помоги|help|what\s+can\s+you\s+do)\b", "help"),
]


_SMALLTALK_SAY = {
    "greet": "Привет! Я Рипстер. Скажи, что включить или скачать.",
    "thanks": "Пожалуйста!",
    "how_are_you": "Всё отлично, качаю музыку. Что включить?",
    "help": ("Я умею включать и скачивать музыку, искать релизы, показывать текст "
             "песни и управлять очередью. Например: «включи Burial» или "
             "«скачай альбом Moderat в FLAC»."),
}


def _parse_one(fragment: str) -> Intent:
    raw = fragment.strip()
    text = _WAKE.sub("", raw)
    m = _GREET.match(text)
    if m:
        rest = text[m.end():].strip(" ,!.?")
        if not rest:
            return Intent(action="smalltalk", query="greet", raw=raw)
        text = rest                       # «привет, включи …» → разбираем команду
    low = text.lower()
    for rx, kind in _SMALLTALK:
        if re.search(rx, low) and len(low.split()) <= 5:
            return Intent(action="smalltalk", query=kind, raw=raw)

    # 1) команды управления (без поиска)
    for rx, action in _CONTROL_PATTERNS:
        if re.search(rx, low):
            it = Intent(action=action, raw=raw)
            if action == "lyrics":
                # Служебные слова вырезаем ИЗ ФРАЗЫ КАК СКАЗАНО, до _strip_entities:
                # иначе он съедает «трек» из «трека» и от «текст трека Мяу» остаётся
                # осколок «а» (группа «текст трек…» в _LYRICS_STRIP тогда не находит
                # ничего и название уезжает в поиск с мусором).
                cut = _LYRICS_STRIP.sub(" ", text)
                cut = _strip_entities(cut)
                cut = re.sub(r"\s+", " ", cut).strip(" ,.-—:?")
                # «текст» может быть частью названия — если после вычёркивания
                # ничего не осталось, оставляем как сказано
                it.query = cut if cut else _strip_entities(text)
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

async def _search_variants(c, query: str, service: str, mt: str, limit: int):
    """Один запрос к каталогу, возвращает (результаты, похожесть лучшего)."""
    try:
        r = await c.get("/api/search", params={"q": query, "service": service,
                                                "type": mt, "limit": limit})
    except Exception:  # noqa: BLE001 — вариант мог не найтись, это не авария
        return [], 0.0
    results = ((r.json() or {}).get("results") or []) if r.status_code < 400 else []
    if not results:
        return [], 0.0
    return results, max(_match_score(query, it) for it in results[:limit])


async def _find_release(c, query: str, service: str, mt: str, limit: int = 5):
    """Лучший релиз по запросу с учётом русско-латинской фонетики.

    Основной запрос идёт всегда первым; варианты (транслитерация кириллицы,
    «&»→and, обратная транслитерация латиницы) долетают ТОЛЬКО если по основному
    ничего нет или совпадение слабое — русский путь не получает лишних вызовов,
    когда каталог и так ответил в точку. Возвращает (лучший, похожесть)."""
    results, score = await _search_variants(c, query, service, mt, limit)
    if results and score >= accepted_score(len(query.split())):
        return max(results, key=lambda it: _match_score(query, it)), score
    variants = [v for v in query_variants(query) if v.casefold() != query.casefold()]
    if not variants:
        return (max(results, key=lambda it: _match_score(query, it)), score) if results else ({}, score)
    floor = accepted_score(len(query.split()))
    got_raw = await asyncio.gather(*(_search_variants(c, v, service, mt, limit)
                                     for v in variants))
    # догадку берём только если она ЯВНО лучше исходного запроса и дотягивает до
    # порога похожести: иначе промах транслитерации («basty» вместо «басты»)
    # вытащил бы чужой релиз вместо честного «не нашёл»
    best_text, best_items, best_score = query, results, score
    for text, (items, sc) in zip(variants, got_raw):
        if items and sc > best_score and sc >= floor:
            best_text, best_items, best_score = text, items, sc
    if not best_items:
        return ({}, score)
    return max(best_items, key=lambda it: _match_score(best_text, it)), best_score


async def _lyrics_best(c, query: str):
    """Текст песни: сначала по исходной строке, при промахе — по фонетике.

    /api/lyrics сам ищет по названию и он не быстрый, поэтому варианты идут
    последовательно и их мало: остановка на первом непустом ответе."""
    for text in [query] + query_variants(query, budget=2):
        try:
            r = await c.get("/api/lyrics", params={"track": text})
        except Exception:  # noqa: BLE001
            continue
        if r.status_code >= 400:
            continue
        data = r.json() or {}
        body = _plain_lyrics(data)
        if body:
            return body, data
    return "", {}


async def execute(intent: Intent, base_url: str = "http://127.0.0.1:7799",
                  config: dict | None = None, cookie: str = "") -> Reply:
    """Выполнить команду через REST Ripster. Возвращает Reply с речью (RU)."""
    import httpx

    headers = {"Cookie": cookie} if cookie else {}
    a = intent.action

    if a == "smalltalk":
        return Reply(True, _SMALLTALK_SAY.get(intent.query, _SMALLTALK_SAY["greet"]),
                     {"smalltalk": intent.query})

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

            # ВАЖНО: голый «play» (тумблер) — только когда НЕЧЕГО искать.
            # «включи дафт панк» = play С query → проваливается ниже в каталог
            # (поиск + воспроизведение), иначе раньше возвращался голый тумблер
            # «Включаю.» и в пустом плеере ничего не играло (жалоба 19.10.2026).
            if a == "next" or a == "prev" or (a == "play" and not intent.query):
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
                top, _score = await _find_release(c, intent.query, svc, mt, 5)
                if not top:
                    return Reply(False, f"Ничего не нашёл по запросу «{intent.query}» в {svc}.")
                title = top.get("title") or top.get("name") or intent.query
                artist = top.get("artist") or top.get("artist_name") or ""
                who = f"{artist} — {title}" if artist else title

                if a == "search":
                    return Reply(True, f"Нашёл: {who}. Скачать?", {"result": top, "service": svc})

                url = top.get("url") or top.get("link") or ""
                if not url:
                    return Reply(False, f"Нашёл «{who}», но без ссылки.")

                # «включи X» = воспроизвести в плеере страницы, НЕ ставить на
                # скачивание. Клиент (voice_ui.js) вызовет playRelease(...) —
                # тот же путь, что ▶ в поиске (expand релиза + старт превью).
                if a == "play":
                    cover = (top.get("cover") or top.get("artwork")
                             or top.get("image") or top.get("cover_url") or "")
                    return Reply(True, f"Включаю: {who}.",
                                 {"player_action": "play_release", "service": svc,
                                  "url": url, "title": title, "artist": artist,
                                  "cover": cover})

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
                    top, _sc = await _find_release(c, intent.query, svc, mt, 1)
                    if top:
                        found.append(svc)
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
                text_ly, data = await _lyrics_best(c, intent.query)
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
                top, _sc = await _find_release(c, intent.query, svc, mt, 1)
                if not top:
                    return Reply(False, f"«{intent.query}» не нашёл в {svc}.")
                return _facts_reply(top, intent.query)

            return Reply(False, "Не понял команду. Скажи, например: «скачай альбом … в FLAC».")
    except Exception as e:
        return Reply(False, f"Ошибка связи с Ripster: {type(e).__name__}.", {"error": str(e)[:200]})
