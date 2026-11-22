"""
Error/retry classification for the task runner — pure, stateless predicates.

Extracted from runner.py (2026-10-24 refactor), ZERO behaviour change: the regexes,
retry caps and the partial-reason classifier that decide whether a failure is worth
retrying, how patiently, and what canonical reason token a short release gets. Each
rule's comment records the incident that justified it — kept verbatim. runner.py
re-imports every name here, so `ripster.runner.X` keeps resolving.
"""
from __future__ import annotations

import re as _re


# Errors that are not worth retrying (auth, subscription, missing binary, etc.)
_RE_NO_RETRY = _re.compile(
    # Поломка ОКРУЖЕНИЯ, а не сети. 22.08.2026: у человека после переустановки
    # зависимостей `import pywidevine` падал с `subcon should be a Construct
    # field`, и Ripster повторил это ТРИЖДЫ — 45 с, потом 120 с ожидания на
    # ошибку, которая детерминирована и от повтора измениться не может.
    # Повтор здесь не осторожность, а трата времени человека и маскировка
    # причины: в консоли три одинаковых трейсбека вместо одного диагноза.
    r'subcon should be a Construct field|ModuleNotFoundError|'
    r'ImportError:|No module named|DLL load failed|'
    r'auth.*fail|invalid.*token|token.*invalid|invalid.*arl|arl.*invalid|'
    r'unauthorized|not\s+logged|login\s+failed|AuthenticationError|'
    r'бесплатный\s+аккаунт|free\s+account|IneligibleError|subscription|'
    r'Не\s+найден\s+исполняемый|binary\s+not\s+found|No\s+such\s+file|'
    r'токен\s+недействителен|wrapper\s+not\s+responding|ORPHEUS_NOT_AUTHED|'
    r'-1002|KeyError.*AUDIO-SESSION|codec\s+not\s+found|cookies|'
    r'\bForbidden\b|запрос\s+отклонён|токен\s+истёк|'
    # Qobuz "0 tracks" is a permanent no-account / bad-link condition (downloads
    # need the user's own paid Qobuz login) — retrying it just spins the task for
    # ~28 min and the tile looks stuck. Fail fast with the clear message instead.
    r'Qobuz:\s*0\s+треков|'
    # Qobuz precise diagnostics (geo/licensing lock, wrong custom app_id/secret,
    # missing creds) are ALL permanent until the user changes something — retrying
    # just spins the tile. Match their distinctive wording from engines/qobuz.py.
    r'гео-?/?лицензионное\s+ограничение|app_id/secret\s+не\s+подошли|'
    r'не\s+заданы\s+данные\s+входа|'
    # Deezer ARL missing/expired (engines/deezer.py) — permanent until ARL updated.
    r'ARL\s+не\s+задан|'
    # SoundCloud engine not installed / no Node (engines/soundcloud.py) — permanent.
    r'движок\s+не\s+установлен|'
    # Apple: витрина не отдала по ссылке ни одного трека (engines/zhaarey.py).
    # Повтор шлёт ТОТ ЖЕ пустой запрос — три прогона вместо одной честной строки.
    r'в\s+каталоге\s+ничего\s+нет|'
    # Beatport territory restriction is permanent for this account/region.
    # Гео-формулировки остальных витрин — тоже постоянные для этой учётки:
    # Tidal/Deezer «not available in your region/country», Qobuz «not streamable
    # in your territory», русский вердикт Deezer «закрыт для страны аккаунта».
    # 24.09.2026: без этих строк постоянный отказ молча крутили три автоповтора,
    # а фоллбэк заперт условием `_no_retry or _engine_aborted` — без совпадения
    # он не запускался вовсе.
    r'Territory\s+Restricted|недоступен\w*\s+в\s+регионе|region\s+locked|'
    r'not\s+available\s+in\s+your\s+(?:country|region)|'
    r'not\s+streamable\s+in\s+your\s+territory|'
    r'закрыт\w*\s+для\s+страны|'
    # Отказ по правам аккаунта (Beatport/Tidal: «You do not have permission»)
    # постоянен до смены учётки или тарифа. 09.08.2026 отсечка честно обрывала
    # прогон на 10-м отказе — но раннер повторял задачу ТРИЖДЫ, и вместо одной
    # понятной ошибки человек получал три подряд. Повтор нужен для случайных
    # сбоев, а не для «этому аккаунту сюда нельзя».
    #
    # ⚠️ Проверяется против `msg = result.error`, а НЕ против лога движка. Первая
    # редакция этой строки (09.08.2026, тот же день) ловила только `do not have
    # permission` (сырой ответ Beatport, остаётся в log_text) и `отказал в правах`
    # (текст abort_reason, уходит отдельной строкой в консоль) — до `msg` не
    # доходит ни одно: engines/orpheus_beatport.py:362 переводит 403 в «аккаунту
    # НЕ ХВАТАЕТ ПРАВ на скачивание». Детектор стоял в коде и не сработал бы ни
    # разу. Тот же класс, что и мёртвая отсечка враппера 08.08. Якорь — по строке,
    # которая реально попадает в проверку.
    r'do\s+not\s+have\s+permission|отказал\s+в\s+правах|не\s+хватает\s+прав|'
    # Apple: каталог не отдал альбом (нет в этом магазине). Ответ детерминированный
    # — 08.08.2026 он повторялся ТРИЖДЫ с паузами 15/45/120с, и гость три с
    # половиной минуты ждал ровно того же «нет». Повтор осмыслен для временных
    # отказов, а не для «в этом магазине такого релиза не существует».
    r'каталог\s+не\s+отдал\s+этот\s+релиз|Failed\s+to\s+(get\s+album\s+response|rip\s+album)|'
    # Мёртвая сессия Tidal. Повторять её бессмысленно ПО ОПРЕДЕЛЕНИЮ: пока человек
    # не переавторизуется, все три попытки дадут ровно то же. 15.08.2026 альбом на
    # 33 трека оборвался на 17-м, и задача ушла на три круга по 15/45/120 с.
    # Якорь — по строкам, которые реально попадают в `msg` (это `result.error`, а
    # не лог движка): их порождает `engines/tidal.py`.
    r'сесси\w*\s+(истекла|оборвалась|недействительн)|переавторизуйся|'
    # Тип ссылки, которого движок не умеет (Tidal video/mix → OrpheusDL печатает
    # «Unsupported URL» и выходит). Детерминировано по определению: пока ссылка та
    # же, все три попытки дадут ровно то же. 07.09.2026 ссылка на клип прокрутила
    # четыре захода за три минуты. Якорь — по строке, которая реально попадает в
    # `msg` (это `result.error`), её порождает `engines/tidal.py`.
    r'не\s+поддерживается\s+движком|Unsupported\s+URL|'
    # Spotify: вход исправен, но треки этой учётке не отдают (регион/лицензия).
    # 13.09.2026 караоке-альбом на 20 треков прошёл три авто-повтора по 15/45/120 с
    # — 12 минут и 240 строк ошибок ради того же «недоступно». Сообщение само
    # говорит «перелогин не поможет»; якорь — по строке `result.error` из
    # engines/orpheus_spotify.py.
    r'недоступно\s+для\s+этой\s+учётной\s+записи|'
    # JioSaavn: релиз по ссылке пуст (удалён/битая ссылка) — детерминировано;
    # якорь по строке result.error из engines/orpheus_jiosaavn.py. Гео-блок
    # JioSaavn ловится выше по «недоступен в регионе».
    r'JioSaavn:\s+релиз\s+не\s+найден|'
    # Deezer: релиза нет в запрошенном качестве (24.09.2026, «Nightplay» гостя:
    # deemix на каждый трек «no FLAC here»). Повтор того же качества — верный
    # повтор: лечит не кружение, а запасной путь (другая витрина → ступень
    # качества). Без этой строки задача крутила 15/45/120 с и упиралась в
    # терминал, где фоллбэк заперт условием `_no_retry or _engine_aborted` —
    # ровно то молчание, из-за которого гость получил ошибку.
    # Якорь — по фразе engines/deezer.py, реально попадающей в `msg`.
    # 02.10.2026 (задача 104): Beatport «Requested quality is not available» —
    # та же природа (качество/тариф), детерминированный отказ. Английская фраза
    # — сырой ответ API, может просочиться в msg через OrpheusDL Beatport.
    r'недоступен\w*\s+в\s+выбранном\s+качестве|'
    r'Requested quality is not available|'
    # «Контент удалён / ссылка фантомная» — это ПОЛОЖИТЕЛЬНО опознанный `gone`
    # из engines/errors.py (not found / 404 / removed / deleted / does not exist),
    # а не общий catch-all: релиза по ссылке больше нет, и три повтора по
    # 15/45/120 с дадут ровно то же «нет». 18.10.2026 так крутился Qobuz-фантом
    # (3/3 вхолостую). Якорь по стабильной фразе result.error. NB: катч-олл
    # orpheus_spotify «ни один трек не сохранён (релиз мог быть снят)» сюда НЕ
    # берём — он неоднозначен (rc=0, пусто), и повтор там осмыслен как последняя
    # попытка.
    r'ссылка\s+фантомная|контент\s+удалён\s+из\s+сервиса|'
    # Beatport: у аккаунта нет активной подписки. Английское `subscription` выше
    # русский вердикт движка не ловит — 14.10.2026 сводка насчитала два прогона
    # по 15/45/120 с ради того же «Продли подписку». Якорь по строке result.error.
    r'нет\s+активной\s+подписки|'
    # Бан САМОЙ учётки сервисом (Qobuz «Account is blocked», 15.11.2026). Повтор
    # на ТОЙ ЖЕ забанённой учётке даст ровно то же — три прогона по 15/45/120 с
    # впустую, а задача тем временем НЕ доходит до перебора пула (он живёт в
    # терминальной ветке). Помечаем no-retry, чтобы сразу уйти на следующую
    # учётку (reason `banned` в account_fallback.RETRY_WITH_NEXT_ACCOUNT). Якорь
    # по вердикту engines/qobuz.py, реально попадающему в result.error.
    r'account\s+is\s+blocked|бан\s+аккаунт',
    _re.I,
)
_MAX_AUTO_RETRIES = 3
_RETRY_BACKOFF    = [15, 45, 120]   # seconds before each retry attempt

# Transient public-wrapper conditions (wm.wol.moe overloaded / not-ready / no
# device for region / unreachable / 0 tracks). These are NOT real failures —
# the wrapper is just busy — so they get many more patient retries (capped at
# 120s spacing → no hammering), instead of giving up after 3. This is the fix
# for "downloads silently fail during a wrapper overload window" (and the guest
# 'directory error' that followed an empty download). A genuine no-lossless
# asset is matched by _RE_NO_RETRY-style messages and is NOT patient-retried.
_RE_PATIENT = _re.compile(
    # NOTE: do NOT match a bare "0 треков" here — that also matches Qobuz's
    # no-account failure, which is permanent and must NOT be patient-retried (it
    # spun the tile for ~28 min). The wrapper "0 треков" cases still match via
    # wm.wol.moe / "не вернул device" / ready=false below.
    r'wm\.wol\.moe|wrapper-manager unreachable|ready=false|не\s+ready|'
    r'не\s+вернул device|wrapper\s+не\s+ready|no\s+device',
    _re.I,
)
_MAX_PATIENT_RETRIES = 15   # ~28 min of patient retrying through an overload blip

# Public wrapper is DEAD/UNREACHABLE (not merely busy): wm.wol.moe not resolving/
# refusing/timing out its manager API. Retrying a server that is DOWN is pure waste
# — it just makes the tile "hang" for many minutes while the user keeps re-queuing
# the same release. Fail FAST (one honest retry) with a clear message that names the
# real cause (public server down → use local ALAC / try later), so the owner does
# NOT keep pulling the same Hi-Res release. Checked BEFORE _RE_DECRYPT_DOWN /
# _RE_PATIENT (all three can mention wm.wol.moe).
# 08.08.2026: этот список НЕ ловил самую частую форму отказа. Публичный враппер
# чаще всего не «недоступен», а отвечает штатно и говорит, что живых инстансов у
# него нет: `WrapperManagerException: no healthy and ready instances`. Ни одного
# ключа отсюда в такой строке нет, поэтому быстрый отказ не срабатывал ни разу —
# 08.08 в 18:25 один альбом молотил 24 минуты (76 треков × 8 попыток tenacity),
# дав 830 ERROR-строк и ноль файлов. Ловим и эту форму.
_RE_WRAPPER_DEAD = _re.compile(
    r'wrapper-manager unreachable|Wrapper-manager\s+недоступен|Deadline\s+Exceeded|'
    r'getaddrinfo|Name or service not known|Connection refused|'
    r'connection refused|Max retries exceeded|Failed to establish a new connection|'
    r'ConnectError|ConnectTimeout|11001|'
    r'WrapperManagerException|no healthy and ready',
    _re.I,
)
_MAX_DEAD_RETRIES = 1   # one quick re-check, then stop with clear guidance

# Decrypt gRPC CORE down on the public wrapper (decrypt_init AioRpcError /
# StatusCode.UNAVAILABLE / "DECRYPT STREAM DOWN"). Движок `amd` выпилена, но
# эти строки живые: публичный враппер отвечает штатно и пересылает текст своей
# серверной ошибки через `res.error = f"Публичный wrapper: {st['msg']}"`
# (engines/wrapper_lite.py), а healthcheck следит за "decrypt stream" именно
# на этом пути. Это НЕ «враппер занят» — декрипт-ядро перегружено/мертво и за
# полчаса молотья не healed (наблюдено: 15×120s = 35 мин, всё UNAVAILABLE).
# Несколько честных попыток — и стоп с ясной подсказкой (локальный docker-враппер
# / позже / не Hi-Res). Проверяется ДО _RE_PATIENT: строка декрипта содержит
# "wm.wol.moe", что иначе выдало бы 15 повторов (кросс-ревью 25.09, medium).
_RE_DECRYPT_DOWN = _re.compile(
    r'DECRYPT\s+STREAM\s+DOWN|AMD_WRAPPER_DECRYPT_ERROR|ошибку\s+декрипт|'
    r'decrypt_init|AioRpcError|decrypt.*UNAVAILABLE|внутренн.*ошибку\s+декрипт',
    _re.I,
)
_MAX_DECRYPT_RETRIES = 2   # ~3 min, then stop — decrypt core won't self-heal now

# Apple: «каталог не отдал альбом» — НЕ один диагноз, а целое семейство, и
# правило «не повторять» верно лишь для ОДНОГО его члена. Строка в _RE_NO_RETRY
# (`Failed to rip album`) добавлена 08.08.2026 по делу: релиза нет в этом
# магазине — ответ детерминированный, три повтора по 15/45/120 с дают то же
# «нет». Но шаблон ловит ВСЁ семейство, не глядя на причину в хвосте, а Apple
# дописывает туда и заведомо ВРЕМЕННЫЕ отказы:
#     Failed to rip album: error getting album response: 429 Too Many Requests
#     Failed to rip album: error getting album response: Get "https://amp-api…" dial tcp …
# Оба уходили в «постоянные»: ноль повторов, мгновенный отказ — и очередь тут же
# бралась за следующий трек, попадая в тот же лимит. 05.09.2026 15:01:34–15:02:00
# так сгорел ОДИН альбом, разложенный на треки: 13 задач за 26 секунд, все 429,
# ноль файлов. Повторов не было вовсе — не «мало», а ни одного, и пауз тоже, так
# что мы сами продлевали себе лимит. 04.09 20:50 тем же путём умер сетевой
# таймаут, и владельцу пришлось ставить альбом заново руками.
# Поэтому: временный хвост ВОЗВРАЩАЕТ право на обычный повтор с паузой. 404 и
# ответ без статуса («нет в этом магазине») остаются постоянными, как и были.
_RE_APPLE_CATALOG = _re.compile(r'(get|rip)\s+album(\s+response)?', _re.I)
_RE_APPLE_CATALOG_TRANSIENT = _re.compile(
    # \b429\b, а не голое 429: в сообщении лежит URL с id альбома/трека, и
    # подстрока «429» встречается внутри длинного числа.
    r'\b429\b|Too\s+Many\s+Requests|Service\s+Unavailable|Bad\s+Gateway|'
    r'Gateway\s+Time-?out|dial\s+tcp|i/o\s+timeout|Client\.Timeout|'
    r'context\s+deadline\s+exceeded|TLS\s+handshake|connection\s+reset|'
    r'unexpected\s+EOF|no\s+such\s+host',
    _re.I,
)


def _apple_catalog_transient(msg: str) -> bool:
    """Apple didn't hand over the album for a reason that CAN change by itself.

    Narrow on purpose: only lifts the no-retry verdict for the Apple catalog
    family, and only when the tail names a rate-limit or a network fault. A 404
    or a bare "error getting album response" stays permanent.
    """
    return bool(_RE_APPLE_CATALOG.search(msg)
                and _RE_APPLE_CATALOG_TRANSIENT.search(msg))


# ── Partial-download reason classifier (issue #5) ───────────────────────────────
# When a release comes back short, name WHY in one canonical token so the bot
# card / web history can show it ("3/5 — region-locked") instead of a vague
# "some tracks missing". Ordered most-specific → generic; first match wins.
_PARTIAL_REASON_PATTERNS = [
    # Сломано ОКРУЖЕНИЕ. Стоит ПЕРВЫМ намеренно: трейсбек про construct/pywidevine
    # не содержит ни одного слова из паттернов ниже и доезжал до финального
    # `return "region" if permanent else "postprocess"` — человеку сообщали
    # «сбой постобработки, повтори», хотя чинить надо pip. 22.08.2026.
    ("deps",       _re.compile(r"subcon should be a Construct field|"
                               r"ModuleNotFoundError|No module named|"
                               r"ImportError:|DLL load failed", _re.I)),
    ("decryption", _re.compile(r"Decryption is not available|AAC.*wrapper|"
                               r"-1002|AUDIO-SESSION-KEY", _re.I)),
    # Бан САМОЙ учётки сервисом (Qobuz «Account is blocked», 15.11.2026). Стоит
    # ДО entitlement/region/session намеренно: вердикт содержит слова «права» и
    # «регион» (в форме отрицания — «а не права на релиз и не регион»), и без
    # раннего якоря мог бы ложно уйти в entitlement/region. Это НЕ права на релиз
    # и НЕ гео: забанена учётка целиком, сосед по пулу ответит иначе → отдельный
    # токен, который account_fallback.RETRY_WITH_NEXT_ACCOUNT уводит на следующую
    # учётку. Раньше ни один паттерн не совпадал и отказ уходил в `postprocess`,
    # то есть перебор пула НЕ запускался вовсе (жалоба владельца 15.11).
    ("banned",     _re.compile(r"account\s+is\s+blocked|account.{0,3}blocked|"
                               r"account\s+(?:suspended|banned|disabled)|"
                               r"бан\s+аккаунт|аккаунт\w*\s+заблокир|"
                               r"учётк\w*\s+заблокирован", _re.I)),
    # Отказ ПО ПРАВАМ аккаунта — не гео-лок. Стоит ДО "region" намеренно:
    # 403-на-потоке Beatport («аккаунту не хватает прав») не совпадает ни с одним
    # паттерном ниже, доезжал до финального `return "region" if permanent else ...`
    # — и человек читал «недоступно в регионе» там, где регион ни при чём, и шёл
    # искать прокси, который прав не добавляет. 14.08.2026: два таких прогона.
    # «Учётка без подписки» — это тоже отказ ПО ПРАВАМ, и он самый выгодный для
    # перебора: у владельца три токена Qobuz, и платная подписка есть не у всех.
    # Раньше такая задача падала на первой же бесплатной учётке, ни разу не
    # спросив остальные.
    ("entitlement", _re.compile(r"не\s+хватает\s+прав|do\s+not\s+have\s+permission|"
                                r"отказал\s+в\s+правах|not\s+entitled|entitlement|"
                                r"бесплатн\w+\s+аккаунт|нужна\s+(своя\s+)?платная\s+подписка|"
                                r"нужна\s+подписка\s+Plus", _re.I)),
    # Сессия сервиса умерла ПОСРЕДИ релиза. Отдельный токен нужен потому, что без
    # него такой недобор доезжал до финального фоллбэка и получал `postprocess` —
    # «сбой постобработки, повтори, доберётся». Человеку говорили «повтори» там,
    # где без переавторизации повтор даст ровно то же. Близнец дефекта 14.08, где
    # отказ по правам показывался как гео-лок. Стоит ДО "region": строка про
    # сессию не содержит слова «регион», но зато `unauthorized` из сырого лога
    # ниже по списку совпало бы с чем угодно.
    # 04.09.2026: паттерн ловил ровно ОДНУ формулировку из шести. `session` завели
    # 21.08 специально, чтобы мёртвая учётка уводила задачу на следующую
    # (ripster/account_fallback.py), но выдавали его только Tidal-строки. Мёртвый
    # Deezer-ARL, мёртвый токен Qobuz, Yandex и Amazon доезжали до финального
    # `postprocess` — а `postprocess` не в таблице перебора, значит перебор не
    # начинался вообще, и пулы из 2 ARL и 3 токенов Qobuz лежали мёртвым грузом
    # ровно так же, как до правки 21.08. Слово «протух» по всем движкам
    # встречается ТОЛЬКО про учётные данные, поэтому берём его целиком.
    ("session",    _re.compile(r"сесси\w*\s+(истекла|оборвалась|недействительн)|"
                               r"переавторизуйся|TidalAuthError|TIDAL_NOT_AUTHED|"
                               r"token\s+has\s+expired|протух|"
                               r"токен\s+недействител\w*|неверный\s+ARL|"
                               r"ARL\s+не\s+задан",
                               _re.I)),
    # Русские вердикты движков (Deezer 19.09.2026: «закрыт для страны аккаунта … гео-блок»)
    # и фраза deemix «can't stream the track from your current country» раньше сюда не
    # попадали → причина уходила в no-flac/postprocess, и пул НЕ пробовал учётку из
    # другой страны. Только точные формулировки: голое «регион» встречается в логах
    # Apple про витрины и дало бы ложный region.
    # 16.11.2026: Qobuz-гео раньше сюда НЕ попадал и перебор учёток молчал.
    ("region",     _re.compile(r"not available in your country|region|"
                               r"unavailable in|geo|Territory\s+Restricted|"
                               r"from your current country|гео-?блок|"
                               r"not streamable|not\s+available\s+(?:to|for)\s+stream|"
                               r"territor|недоступн\w*\s+в\s+регионе|"
                               r"недоступн\w*\s+для\s+скачивания|недоступно\s+позиц|"
                               r"гео-?\s*/?\s*лиценз|"
                               r"закрыт\w*\s+для\s+страны", _re.I)),
    # 24.09.2026: «no-flac» рождался только из АНГЛИЙСКОЙ строки deemix, а до
    # классификатора доезжает `msg` — уже переводной вердикт движка
    # («трек недоступен в выбранном качестве», engines/deezer.py). Без русских
    # якорей причина уходила в `postprocess`: ни перебора учёток, ни запасного
    # пути — ровно молчание фоллбэка на «Nightplay».
    ("no-flac",    _re.compile(r"desired bitrate|no\s+FLAC|not.*available.*bitrate|"
                               r"недоступен\w*\s+в\s+выбранном\s+качестве|нет\s+FLAC",
                               _re.I)),
    ("removed",    _re.compile(r"Resource not found|no longer available|"
                               r"removed|gone|404", _re.I)),
    ("unavailable",_re.compile(r"Unavailable|Failed to dl", _re.I)),
]


def _classify_partial_reason(log_text: str, permanent: bool) -> str:
    """Return a short canonical reason token for a partial download.

    Tokens: deps | decryption | banned | entitlement | session | region | no-flac |
    removed | unavailable | postprocess.

    Four of them (entitlement, region, session, banned) also decide whether the task
    gets retried on the NEXT account of the same service — see
    ripster/account_fallback.RETRY_WITH_NEXT_ACCOUNT. A wording that fails to match
    here doesn't just show the wrong message: it silently disables the whole
    account pool for that failure.
    `permanent` is the runner's existing region/decryption signal — when nothing
    more specific matches we fall back to it so a known-permanent shortfall never
    reads as a transient post-processing glitch."""
    txt = log_text or ""
    for token, pat in _PARTIAL_REASON_PATTERNS:
        if pat.search(txt):
            return token
    return "region" if permanent else "postprocess"


def _disk_completeness(task: dict, fresh_files: list) -> bool:
    """True when the fresh files on disk cover the release's expected track count.

    Salvage paths find audio files after a non-zero exit. If the count matches
    the catalog (not the engine's inflated/deflated metadata), the release IS
    complete — a non-zero rc from post-processing (qobuz-retag, cover art) must
    NOT flag a bogus "partial". Comparison uses the same sources as the
    shortfall detector (trackCount / totalTracks / meta.tracks / "have N/M").
    Tracks the catalog marks streamable:false are excluded from the expected
    count when the engine reports them (Qobuz album/get).
    """
    n_files = len(fresh_files)
    if n_files == 0:
        return False
    meta = task.get("meta") or {}
    mt = meta.get("tracks")
    if isinstance(mt, list):
        mt = len(mt)
    if not mt and isinstance(task.get("tracks"), list):
        mt = len(task["tracks"])
    try:
        expected = int(meta.get("trackCount") or meta.get("totalTracks") or mt or 0)
    except (TypeError, ValueError):
        expected = 0
    log_text = "\n".join(task.get("log") or [])
    m_have = _re.search(r"\bhave\s+(\d+)\s*/\s*(\d+)\b", log_text)
    if m_have:
        expected = int(m_have.group(2))
    if expected <= 0:
        return False
    return n_files >= expected

