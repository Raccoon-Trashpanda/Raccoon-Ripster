"""Голосовое управление Ripster: текст команды → действие по REST, плюс
серверные ASR/TTS (речь↔текст) через облачный слой `_voice/`.

Install: voice.install(app, ctx)

Endpoints
    POST /api/voice/command   { text, execute?: bool }
        text    — распознанная речь (STT: GigaAM/faster-whisper, см.
                  tools/transcribe_voice.py; облачный слой — ниже).
        execute — true (по умолчанию) выполнить; false — только разобрать
                  (сухой прогон, ничего не делает).
      → { ok, speech, replies[], intents[] }

    POST /api/voice/listen    { audio_b64, lang?, device_uuid? }
        audio_b64 — PCM16/16кГц моно в base64 (клиент шлёт только звук).
      → { ok, text }                         ASR на сервере владельца.

    POST /api/voice/speak     { text, voice?, lang?, fmt? }
      → бинарный звук (audio/ogg|mpeg|…)      TTS на сервере владельца.

    POST /api/voice/token     { device_uuid?, ttl? }
      → { ok, token, expires_at, ttl, credential_id }   эфемерный токен голоса.
        Клиент, у которого нет токена, получает голосовые эндпоинты по обычному
        гейту; токен — это то, чем клиент может МАХАТЬСЯ, и в нём нет рабочего
        ключа. Выдачу ведёт ripster/voice_keyvault.py; ключ и алгоритм минта —
        только в `_voice/`.

ПРИНЦИП (владелец 19.10): голос присутствует в КАЖДОМ продукте, но МЁРТВ без
премиума — `/listen` и `/speak` активны только когда активен премиум-ключ
(`flex_client.is_active()`) ИЛИ владелец включил `voice-assistant-enabled` для
локального теста. Облачный ASR/TTS-слой лежит ВНЕ git, только локально в
`_voice/` (отдельный каталог, не отслеживается); этот роут — обобщённый, без
каких-либо секретов, грузит слой по пути, если он есть. Где слоя нет (любая
отгружаемая сборка) — голос инертен сам собой, следов не остаётся. Расчёт идёт
на сервере: клиент шлёт аудио/текст и получает результат — извлекать из клиента
нечего. С 19.10 это закреплено эндпоинтом `/api/voice/token`: клиент машется
короткоживущим эфемерным токеном (`ripster/voice_keyvault.py`), рабочий ключ
голосового провайдера остаётся в `_voice/` на сервере и наружу не ездит никогда.

Исполнение команд идёт поверх СОБСТВЕННОГО REST Ripster (этот же сервер): кука
владельца пробрасывается из входящего запроса, чтобы self-вызовы были
авторизованы. Разбор фразы — в ripster/voice_intent.py (детерминированный,
покрыт tests/test_voice_intent.py). Ответы — по-русски (инструмент владельца).
"""
from __future__ import annotations

import base64
import importlib.util
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import Response

from ripster import voice_intent as _vi
from ripster import voice_keyvault as _vk

router = APIRouter()

_s: dict = {}

# Кэш загрузки секретного слоя: загружаем один раз, запоминаем результат
# (модуль ИЛИ None). None = слоя на диске нет → голос инертен, это норма.
_RUNTIME: dict = {"loaded": False, "mod": None}

# Формат звука TTS → MIME ответа для клиента.
_TTS_MIME = {"audio/opus": "audio/ogg", "audio/ogg": "audio/ogg",
             "audio/mpeg": "audio/mpeg", "audio/mp3": "audio/mpeg",
             "audio/wav": "audio/wav", "audio/x-wav": "audio/wav"}

_WAV_RATE = 24000   # речь: 24 кГц моно 16 бит — ~48 КБ/с, разборчиво


def _pcm_to_wav(pcm: bytes, rate: int, channels: int = 1, bits: int = 16) -> bytes:
    """Сырой PCM s16le → WAV (RIFF): единственный формат, который играет любой браузер."""
    import struct
    if len(pcm) % 2:
        pcm = pcm[:-1]
    block = channels * bits // 8
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * block, block, bits)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)


def install(app, ctx) -> None:
    _s.update({"config": getattr(ctx, "config", None) or {},
               "base_dir": str(getattr(ctx, "base_dir", "") or ".")})
    app.include_router(router)


def _voice_layer():
    """Лениво подгрузить облачный голосовой слой из `_voice/`, если он на диске.

    Возвращает модуль или None. Грузим по явному пути (spec_from_file_location),
    а не import — чтобы слой не требовал присутствия в sys.path и в любой
    отгружаемой сборке просто отсутствовал без следов.
    """
    if _RUNTIME["loaded"]:
        return _RUNTIME["mod"]
    _RUNTIME["loaded"] = True
    mod = None
    try:
        vdir = Path(_s.get("base_dir") or ".") / "_voice"
        if vdir.is_dir():
            # Ищем слой ПО ВОЗМОЖНОСТЯМ, а не по имени файла: берём первый модуль
            # из _voice/, который умеет и recognize_stream, и synthesize. Так в
            # отслеживаемом коде нет имени провайдера — только нейтральный каталог.
            for path in sorted(vdir.glob("*.py")):
                if path.name.startswith(("test_", "_")):
                    continue
                try:
                    spec = importlib.util.spec_from_file_location(
                        "_rip_voice_" + path.stem, str(path))
                    if not (spec and spec.loader):
                        continue
                    m = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(m)
                except Exception:  # noqa: BLE001 — один битый файл не валит поиск
                    continue
                if hasattr(m, "recognize_stream") and hasattr(m, "synthesize"):
                    mod = m
                    break
    except Exception as e:  # noqa: BLE001 — слой опционален, падать нельзя
        print(f"[voice] layer load failed: {type(e).__name__}", flush=True)
        mod = None
    _RUNTIME["mod"] = mod
    return mod


def _voice_enabled(cfg: dict) -> bool:
    """Премиум-гейт облачного голоса. Мёртв по умолчанию.

    Активен, если активен премиум-ключ (flex) ИЛИ владелец явно включил
    `voice-assistant-enabled` (путь локального теста на своих ПК).
    """
    if str(cfg.get("voice-assistant-enabled") or "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    try:
        from ripster import flex_client
        return bool(flex_client.is_active())
    except Exception:  # noqa: BLE001
        return False


def _flex_active() -> bool:
    try:
        from ripster import flex_client
        return bool(flex_client.is_active())
    except Exception:  # noqa: BLE001
        return False


def _is_loopback(request: Request) -> bool:
    """Запрос пришёл с этой же машины (локальный браузер клиента)."""
    host = (getattr(getattr(request, "client", None), "host", "") or "").strip()
    # За прокси доверять нельзя — если есть X-Forwarded-For, это НЕ локальный вызов.
    if request.headers.get("x-forwarded-for"):
        return False
    return host in ("127.0.0.1", "::1", "localhost")


def _ephemeral_device(request: Request) -> str:
    """device_uuid, которому выдан эфемерный токен из Authorization, иначе ''.

    Проверка — на сервере (`voice_keyvault` → слой `_voice/`); подпись токена и
    рабочий ключ клиенту не отдаются никогда, здесь только «узнали — запомнили,
    за кого счётчик»."""
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and _vk.available(_s.get("base_dir") or "."):
        try:
            res = _vk.verify_token(auth[7:].strip(), "",
                                   base_dir=_s.get("base_dir") or ".")
            if res.get("ok"):
                return str(res.get("device") or "")
        except Exception:  # noqa: BLE001 — чужая подпись не привилегия, а отказ
            return ""
    return ""


def _caller_authorized(request: Request) -> bool:
    """Кто вправе звать голос на ЭТОМ сервере.

    Локальный браузер (loopback) — свой же интерфейс; владелец — по сессии;
    премиум-устройство — по flex device-токену ИЛИ по эфемерному токену, выданному
    `/api/voice/token` (в нём нет рабочего ключа, и живёт он минуты). Так публичный
    сервер владельца не даёт чужому задёргать голосовой движок, а локальный UX на
    любом ПК работает без токена в браузере."""
    if _is_loopback(request):
        return True
    try:
        from ripster import auth as _auth
        if _auth.is_owner_request(request):
            return True
    except Exception:  # noqa: BLE001
        pass
    if _ephemeral_device(request):
        return True
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        try:
            from ripster import flex_store
            if flex_store.authenticate(auth[7:].strip()):
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def _owner_request(request: Request) -> bool:
    """Владелец этого сервера — локальный браузер ИЛИ его сессия. Голос это его
    инструмент, поэтому премиум-гейт его НЕ касается (баг 19.10: владелец через
    туннель получал «нужен премиум» на собственном сервере)."""
    if _is_loopback(request):
        return True
    try:
        from ripster import auth as _auth
        return bool(_auth.is_owner_request(request))
    except Exception:  # noqa: BLE001
        return False


def _caller_device(request: Request) -> str:
    """ID премиум-устройства звонящего (flex) или '' для владельца/локального.
    Нужен для поюзерного отключения голоса."""
    if _is_loopback(request):
        return ""
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        dev = _ephemeral_device(request)          # эфемерный токен тоже считает device
        if dev:
            return dev
        try:
            from ripster import flex_store
            return str(flex_store.authenticate(auth[7:].strip()) or "")
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _disabled_devices(cfg: dict) -> set:
    """Устройства, которым владелец выключил голос (voice-disabled-devices).
    Принимаем и список, и строку через запятую/пробел."""
    raw = cfg.get("voice-disabled-devices") or []
    if isinstance(raw, str):
        raw = raw.replace(",", " ").split()
    return {str(x).strip() for x in raw if str(x).strip()}


def _voice_allowed(request: Request, cfg: dict) -> bool:
    """Можно ли этому звонящему пользоваться голосом НА ЭТОМ сервере.

    Владельца гейт не касается (его инструмент). Для остальных: мастер-стоп
    `voice-globally-disabled` выключает голос всем разом; устройство из
    `voice-disabled-devices` выключается точечно; иначе — обычный премиум-гейт.
    """
    if _owner_request(request):
        return True
    if str(cfg.get("voice-globally-disabled") or "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    dev = _caller_device(request)
    if dev and dev in _disabled_devices(cfg):
        return False
    return _voice_enabled(cfg)


def _intent_dict(it: "_vi.Intent") -> dict:
    return {"action": it.action, "query": it.query, "quality": it.quality,
            "service": it.service, "media_type": it.media_type}


@router.post("/api/voice/command")
async def voice_command(body: dict, request: Request):
    text = (body.get("text") or "").strip()
    if not text:
        return {"ok": False, "speech": "Пустая команда.", "replies": [], "intents": []}

    intents = _vi.parse(text)
    if not intents:
        return {"ok": False, "speech": "Не понял команду.", "replies": [], "intents": []}

    execute = bool(body.get("execute", True))
    base = str(request.base_url).rstrip("/")
    cookie = request.headers.get("cookie", "")
    cfg = _s.get("config") or {}

    replies = []
    for it in intents:
        if execute:
            rep = await _vi.execute(it, base_url=base, config=cfg, cookie=cookie)
            replies.append({"action": it.action, "ok": rep.ok,
                            "speech": rep.speech, "data": rep.data})
        else:
            replies.append({"action": it.action, **_intent_dict(it)})

    speech = " ".join(r["speech"] for r in replies if r.get("speech")) \
        if execute else "Разобрано команд: %d." % len(intents)
    ok = all(r.get("ok", True) for r in replies)
    return {"ok": ok, "speech": speech, "replies": replies,
            "intents": [_intent_dict(i) for i in intents]}


@router.post("/api/voice/listen")
async def voice_listen(body: dict, request: Request):
    """ASR: звук клиента → текст. Премиум-гейт + локальный слой `_voice/` ИЛИ
    релей на сервер владельца (премиум-ПК без слоя — секрет остаётся у владельца)."""
    cfg = _s.get("config") or {}
    if not _caller_authorized(request):
        return {"ok": False, "forbidden": True, "speech": "Нет доступа к голосу."}
    if not _voice_allowed(request, cfg):
        # Инертно, не ошибка: фича есть везде, но без премиума молчит.
        return {"ok": False, "premium_required": True,
                "speech": "Голосовой помощник доступен в премиуме."}

    raw = body.get("audio_b64") or ""
    try:
        pcm = base64.b64decode(raw, validate=False) if raw else b""
    except Exception:  # noqa: BLE001
        pcm = b""
    if not pcm:
        return {"ok": False, "speech": "Пустой звук."}

    lang = str(body.get("lang") or "ru-RU")
    dev = body.get("device_uuid") or None

    sk = _voice_layer()
    if sk is None:
        # Слоя нет, но премиум активен → релей на сервер владельца (у него слой).
        if _flex_active():
            try:
                from ripster import flex_client
                r = await flex_client.voice_relay(
                    "/api/voice/listen",
                    {"audio_b64": raw, "lang": lang, "device_uuid": dev})
                return r if isinstance(r, dict) else {"ok": False, "speech": "Сбой голоса."}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "speech": "Голосовой сервер недоступен.",
                        "error": type(e).__name__}
        return {"ok": False, "unavailable": True,
                "speech": "Голосовой слой недоступен на этом устройстве."}

    async def _chunks():
        # Отдаём звук кадрами по ~32 КБ — шлюз ждёт поток, не один блок.
        step = 32768
        for i in range(0, len(pcm), step):
            yield pcm[i:i + step]

    try:
        text = await sk.recognize_stream(_chunks(), config=cfg, lang=lang,
                                         device_uuid=dev)
    except Exception as e:  # noqa: BLE001 — честно наверх, не глотаем тихо
        return {"ok": False, "speech": "Не удалось распознать речь.",
                "error": type(e).__name__}
    return {"ok": bool(text), "text": text or "",
            "speech": text or "Ничего не распознал."}


@router.post("/api/voice/speak")
async def voice_speak(body: dict, request: Request):
    """TTS: текст → звук (bytes). Премиум-гейт + локальный слой `_voice/` ИЛИ
    релей на сервер владельца (премиум-ПК без слоя)."""
    cfg = _s.get("config") or {}
    if not _caller_authorized(request):
        return Response(status_code=403, media_type="application/json",
                        content=b'{"ok":false,"forbidden":true}')
    if not _voice_allowed(request, cfg):
        return Response(status_code=402, media_type="application/json",
                        content=b'{"ok":false,"premium_required":true}')

    text = (body.get("text") or "").strip()
    if not text:
        return Response(status_code=400, media_type="application/json",
                        content=b'{"ok":false,"error":"empty_text"}')

    lang = str(body.get("lang") or "ru-RU")
    fmt = str(body.get("fmt") or "audio/opus")
    # Голос: выбор клиента, иначе дефолт владельца (voice-default), иначе — слой
    # подставит свой. Имя голоса — дружелюбное (female/male/en…), маппинг в _voice/.
    voice = str(body.get("voice") or "").strip() or str(cfg.get("voice-default") or "").strip()

    sk = _voice_layer()
    if sk is None:
        # Слоя нет, но премиум активен → релей TTS на сервер владельца.
        if _flex_active():
            try:
                from ripster import flex_client
                payload = {"text": text, "lang": lang, "fmt": fmt}
                if voice:
                    payload["voice"] = voice
                audio, ctype = await flex_client.voice_relay(
                    "/api/voice/speak", payload, want_bytes=True)
                if not audio:
                    return Response(status_code=502, media_type="application/json",
                                    content=b'{"ok":false,"error":"empty_audio"}')
                return Response(content=bytes(audio), media_type=ctype)
            except Exception as e:  # noqa: BLE001
                return Response(status_code=502, media_type="application/json",
                                content=('{"ok":false,"error":"%s"}' % type(e).__name__).encode())
        return Response(status_code=503, media_type="application/json",
                        content=b'{"ok":false,"unavailable":true}')

    # WAV просит браузер, который не играет Ogg Opus (Safari на iPhone): синтез
    # отдаёт только ogg/сырой PCM, поэтому берём PCM и оборачиваем заголовком
    # RIFF здесь. Раньше «audio/mpeg»/«audio/wav» молча приходили тем же ogg с
    # чужим content-type, и iPhone не говорил вовсе (10.11.2026).
    want_wav = fmt in ("audio/wav", "audio/x-wav")
    layer_fmt = f"audio/x-pcm;bit=16;rate={_WAV_RATE}" if want_wav else fmt

    # Голос не хардкодим: если клиент не указал — пусть слой подставит свой
    # дефолт сам (имя голоса — деталь провайдера, в отслеживаемом коде её нет).
    kw = {"config": cfg, "lang": lang, "fmt": layer_fmt}
    if voice:
        kw["voice"] = voice
    try:
        audio = await sk.synthesize(text, **kw)
    except Exception as e:  # noqa: BLE001
        return Response(status_code=502, media_type="application/json",
                        content=('{"ok":false,"error":"%s"}' % type(e).__name__).encode())
    if not audio:
        return Response(status_code=502, media_type="application/json",
                        content=b'{"ok":false,"error":"empty_audio"}')
    if want_wav:
        return Response(content=_pcm_to_wav(bytes(audio), _WAV_RATE), media_type="audio/wav")
    return Response(content=bytes(audio), media_type=_TTS_MIME.get(fmt, "audio/ogg"))


@router.post("/api/voice/token")
async def voice_token(body: dict, request: Request):
    """Выдать клиенту ЭФЕМЕРНЫЙ токен голоса вместо рабочего ключа — навсегда.

    Здесь нет и не может быть намёка на ключ: тело ответа собирается из того, что
    вернул слой (`token`, срок, id ключа). Ключи и алгоритм минта живут в `_voice/`
    на сервере владельца; в отгружаемой сборке слоя нет → честный отказ с причиной,
    а не тихий фолбэк «держи ключ».

    Честно про релей: премиум-ПК без своего слоя получает токен со СЕРВЕРА
    владельца, а проверяет подписи каждый сервер своим secret'ом — этот токен
    работает там, где минтился. На своём ПК клиент проходит по device-токену, как
    и до `/token`; замена relay-клиенту своих токенов — отдельная задача (клиент
    здесь не трогаем).
    """
    cfg = _s.get("config") or {}
    if not _caller_authorized(request):
        return {"ok": False, "forbidden": True, "speech": "Нет доступа к голосу."}
    if not _voice_allowed(request, cfg):
        return {"ok": False, "premium_required": True,
                "speech": "Голосовой помощник доступен в премиуме."}

    device = str(body.get("device_uuid") or "").strip() or _caller_device(request)
    ttl = body.get("ttl")
    base = _s.get("base_dir") or "."
    try:
        out = _vk.issue_token(device, base_dir=base,
                              ttl=None if ttl is None else int(ttl))
    except ValueError:
        return {"ok": False, "error": "bad_ttl",
                "speech": "Некорректное время жизни токена."}
    except _vk.VoiceKeyvaultError as e:
        # Слоя нет, но премиум активен → минтим на сервере владельца (у него ключ).
        if e.reason == "no_layer" and _flex_active():
            try:
                from ripster import flex_client
                payload = {"device_uuid": device}
                if ttl is not None:
                    payload["ttl"] = ttl
                r = await flex_client.voice_relay("/api/voice/token", payload)
                return r if isinstance(r, dict) else {"ok": False,
                                                      "speech": "Сервер не выдал токен."}
            except Exception as ex:  # noqa: BLE001
                return {"ok": False, "error": type(ex).__name__,
                        "speech": "Голосовой сервер недоступен."}
        return {"ok": False, "unavailable": True, "reason": e.reason,
                "speech": e.speech}
    return {"ok": True, **out}
