/* Ripster Voice — плавающая кнопка-микрофон голосового помощника.
 *
 * Поток: микрофон → PCM16/16кГц → POST /api/voice/listen (ASR на сервере) →
 * распознанный текст → POST /api/voice/command (исполнение по REST) → ответ →
 * POST /api/voice/speak (TTS) → воспроизведение. Секрет голосового движка живёт ТОЛЬКО
 * на сервере (у премиум-ПК — релеится на сервер владельца): клиент шлёт звук/текст
 * и получает результат, извлекать здесь нечего.
 *
 * Голос МЁРТВ без премиума: сервер отвечает premium_required/unavailable — кнопка
 * честно это показывает и не притворяется рабочей. Все строки — через i18n t()
 * (ключи voice.* в i18n.js, ru+en); литералов в этом файле нет.
 *
 * Сверху над всем этим — ПОЛНОЭКРАННЫЙ ОВЕРЛЕЙ (vision 19.10.2026): затенение +
 * живое облако voice_orb.js, реакции по состоянию пайплайна, тап = стоп/отмена,
 * по окончании — плавное растворение. И wake-word «енот» (RipVoiceWake): ЧЕСТНО —
 * непрерывный SpeechRecognition стабильно пашет в desktop Chrome/Edge; в iOS Safari
 * он ограничен/нестабилен и может не сработать вовсе, поэтому запасной вход —
 * тап по кнопке-микрофону — остаётся всегда. Непрерывное слушание включается
 * ТОЛЬКО тумблером «Слушать слово „енот“» (настройки голоса, по умолчанию выкл:
 * микрофон всегда слушающий без спроса — это неуважение к пользователю).
 */
(function () {
  'use strict';

  var TARGET_RATE = 16000;
  var MAX_MS = 15000;              // страховка: авто-стоп записи
  var _rec = null;                 // текущее состояние записи
  var _busy = false;

  function tr(key) {
    try { if (typeof t === 'function') { var s = t(key); if (s) return s; } }
    catch (e) {}
    return key;
  }

  function lang() {
    try {
      var l = (typeof LANG_CUR === 'string' && LANG_CUR) ||
              (window.S && S.lang) || document.documentElement.lang || 'ru';
      return (l.indexOf('en') === 0) ? 'en-US' : 'ru-RU';
    } catch (e) { return 'ru-RU'; }
  }

  // ── UI ─────────────────────────────────────────────────────────────────────
  function ensureUI() {
    if (document.getElementById('rip-voice-btn')) return;
    // Голос — инструмент ТОЛЬКО владельца (решение владельца 24.10): гостю кнопку
    // не создаём. guest-mode может проставиться позже (async session-info) — тогда
    // кнопку сносит guest_admin.js. Бэкенд voice/* тоже owner-only.
    if (document.body.classList.contains('guest-mode') || (window.S && window.S.guestMode)) return;
    var css = document.createElement('style');
    css.textContent = [
      '#rip-voice-btn{position:fixed;right:18px;bottom:18px;z-index:10200;',
      'width:56px;height:56px;border-radius:50%;border:none;cursor:pointer;',
      /* z был 9000 — НИЖЕ таб-бара(10100) и миниплеера, поэтому кнопка пряталась
         ЗА миниплеером, когда ассистент включал трек (жалоба 19.10). 10200 —
         выше баров, но ниже оверлея записи (100050). */
      'background:var(--accent,#6c8cff);color:#fff;box-shadow:0 4px 16px rgba(0,0,0,.35);',
      'display:flex;align-items:center;justify-content:center;font-size:24px;',
      'transition:transform .15s,background .2s;}',
      '#rip-voice-btn:hover{transform:scale(1.07);}',
      '#rip-voice-btn.rec{background:#e5484d;animation:ripVoicePulse 1.1s infinite;}',
      '@keyframes ripVoicePulse{0%{box-shadow:0 0 0 0 rgba(229,72,77,.6);}',
      '70%{box-shadow:0 0 0 14px rgba(229,72,77,0);}100%{box-shadow:0 0 0 0 rgba(229,72,77,0);}}',
      /* В покое пузырь НЕ видно вовсе: opacity:0 оставлял в слое пустую
         тёмную плашку над микрофоном (жалоба 19.10.2026). visibility
         гасит её полностью, .show возвращает с плавностью. */
      '#rip-voice-pop{position:fixed;right:18px;bottom:84px;z-index:10200;max-width:320px;',
      'background:var(--panel,#1b1d24);color:var(--text,#e8e8ea);border:1px solid var(--border,#333);',
      'border-radius:12px;padding:10px 13px;font-size:14px;line-height:1.35;',
      'box-shadow:0 6px 22px rgba(0,0,0,.4);opacity:0;visibility:hidden;transform:translateY(8px);',
      'transition:opacity .2s,transform .2s,visibility .2s;pointer-events:none;}',
      '#rip-voice-pop.show{opacity:1;visibility:visible;transform:translateY(0);}',
      /* На телефоне кнопка не должна ложиться на нижний таб-бар (56px) и на
         гостевую двойную панель (116px) — жалоба 19.10.2026 «уехала вниз». */
      '@media(max-width:699px),(pointer:coarse){',
      '#rip-voice-btn{bottom:calc(env(safe-area-inset-bottom, 0px) + 64px);}',
      '#rip-voice-pop{bottom:calc(env(safe-area-inset-bottom, 0px) + 130px);}',
      'body.guest-mode #rip-voice-btn{bottom:calc(env(safe-area-inset-bottom, 0px) + 124px);}',
      'body.guest-mode #rip-voice-pop{bottom:calc(env(safe-area-inset-bottom, 0px) + 190px);}',
      /* Когда играет трек, миниплеер (bottom:56, ~72px высотой) перекрывал кнопку.
         Поднимаем её НАД миниплеером — как #notif-stack (128/188px). fp-open не
         трогаем: там свой полноэкранный слой. */
      'body:has(#preview-player.visible):not(.fp-open) #rip-voice-btn{bottom:calc(env(safe-area-inset-bottom, 0px) + 128px);}',
      'body:has(#preview-player.visible):not(.fp-open) #rip-voice-pop{bottom:calc(env(safe-area-inset-bottom, 0px) + 194px);}',
      'body.guest-mode:has(#preview-player.visible):not(.fp-open) #rip-voice-btn{bottom:calc(env(safe-area-inset-bottom, 0px) + 188px);}',
      'body.guest-mode:has(#preview-player.visible):not(.fp-open) #rip-voice-pop{bottom:calc(env(safe-area-inset-bottom, 0px) + 254px);}}'
    ].join('');
    document.head.appendChild(css);

    var btn = document.createElement('button');
    btn.id = 'rip-voice-btn';
    btn.type = 'button';
    btn.title = tr('voice.tap_to_speak');
    btn.setAttribute('aria-label', btn.title);
    btn.textContent = '🎙';
    btn.addEventListener('click', onToggle);
    document.body.appendChild(btn);

    var pop = document.createElement('div');
    pop.id = 'rip-voice-pop';
    document.body.appendChild(pop);
  }

  function say(msg, hold) {
    // Пока оверлей открыт, текст живёт под облаком — отдельная плашка там не нужна.
    var ov = _ov && _ov.el;
    if (ov && ov.classList.contains('show')) {
      var st = document.getElementById('rip-voice-status');
      if (st) st.textContent = msg;
      return;
    }
    var pop = document.getElementById('rip-voice-pop');
    if (!pop) return;
    pop.textContent = msg;
    pop.classList.add('show');
    if (say._t) clearTimeout(say._t);
    if (hold !== true) say._t = setTimeout(function () { pop.classList.remove('show'); }, 4200);
  }

  // ── ОВЕРЛЕЙ ПОВЕРХ ВСЕГО ─────────────────────────────────────────────────────
  // z-index 100050: выше login-модалки (100000) и всего штатного UI (≤10500).
  // Слой НЕ трогает .app/.sidebar/.topbar/плеер — просто лежит над ними.
  var _ov = null;

  function ensureOverlay() {
    if (_ov) return _ov;
    var css = document.createElement('style');
    css.textContent = [
      '#rip-voice-overlay{position:fixed;inset:0;z-index:100050;',
      'background:rgba(5,7,13,.66);backdrop-filter:blur(2px);',
      'opacity:0;visibility:hidden;transition:opacity .3s ease,visibility .3s;}',
      '#rip-voice-overlay.show{opacity:1;visibility:visible;}',
      '#rip-voice-status{position:absolute;left:50%;top:72%;transform:translateX(-50%);',
      'max-width:min(84vw,560px);text-align:center;font-size:clamp(15px,2.4vmin,22px);',
      'line-height:1.4;color:#eef1f8;text-shadow:0 2px 14px rgba(0,0,0,.6);',
      'pointer-events:none;white-space:pre-wrap;}',
      '#rip-voice-stop-hint{position:absolute;left:50%;bottom:9%;transform:translateX(-50%);',
      'font-size:13px;color:rgba(238,241,248,.55);pointer-events:none;}'
    ].join('');
    document.head.appendChild(css);

    var el = document.createElement('div');
    el.id = 'rip-voice-overlay';
    var st = document.createElement('div');
    st.id = 'rip-voice-status';
    var hint = document.createElement('div');
    hint.id = 'rip-voice-stop-hint';
    hint.setAttribute('data-i18n', 'voice.tap_to_stop');
    el.appendChild(st);
    el.appendChild(hint);
    el.addEventListener('click', function () {
      // тап по затемнению во время записи = стоп; во время работы = отмена оверлея
      if (_rec) { stopRec(); }
      else if (_busy) { closeOverlay(); }
    });
    document.body.appendChild(el);
    _ov = { el: el };
    applyOverlayLang();
    return _ov;
  }

  function applyOverlayLang() {
    var h = document.getElementById('rip-voice-stop-hint');
    if (h) h.textContent = tr('voice.tap_to_stop');
  }

  function openOverlay(state) {
    ensureOverlay();
    _ov.gen = (_ov.gen || 0) + 1;
    if (_ov.closeT) { clearTimeout(_ov.closeT); _ov.closeT = null; }
    if (_ov.endT) { clearTimeout(_ov.endT); _ov.endT = null; }
    _ov.el.classList.add('show');
    if (window.RipVoiceOrb) window.RipVoiceOrb.show(_ov.el);
    setVoiceState(state || 'listening');
  }

  function closeOverlay() {
    if (!_ov || !_ov.el.classList.contains('show')) return;
    _ov.el.classList.remove('show');               // fade+scale растворение (CSS)
    if (window.RipVoiceOrb) window.RipVoiceOrb.hide();
    try { Wake.resume(); } catch (e) {}            // wake снова слушает, когда оверлей погас
    if (_ov.closeT) clearTimeout(_ov.closeT);
    var gen = _ov.gen || 0;
    _ov.closeT = setTimeout(function () {         // страховка от залипшего статуса
      if ((_ov.gen || 0) === gen) {
        var st = document.getElementById('rip-voice-status');
        if (st) st.textContent = '';
      }
    }, 600);
  }

  function setVoiceState(s) {
    if (window.RipVoiceOrb) window.RipVoiceOrb.setState(s);
    var st = document.getElementById('rip-voice-status');
    if (st && _ov && _ov.el.classList.contains('show')) {
      if (s === 'listening') st.textContent = tr('voice.listening');
      else if (s === 'thinking') st.textContent = tr('voice.recognizing');
      else if (s === 'speaking') st.textContent = tr('voice.speaking');
    }
  }

  function setRec(on) {
    var btn = document.getElementById('rip-voice-btn');
    if (btn) { btn.classList.toggle('rec', !!on); btn.textContent = on ? '⏹' : '🎙'; }
  }

  // ── запись и даунсэмпл ───────────────────────────────────────────────────────
  function floatTo16kPCM(chunks, srcRate) {
    var total = 0, i;
    for (i = 0; i < chunks.length; i++) total += chunks[i].length;
    var flat = new Float32Array(total), off = 0;
    for (i = 0; i < chunks.length; i++) { flat.set(chunks[i], off); off += chunks[i].length; }
    var ratio = srcRate / TARGET_RATE;
    var outLen = Math.floor(flat.length / ratio);
    var out = new Int16Array(outLen);
    for (i = 0; i < outLen; i++) {
      var s = flat[Math.floor(i * ratio)] || 0;
      s = Math.max(-1, Math.min(1, s));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
    }
    return new Uint8Array(out.buffer);
  }

  function b64(bytes) {
    var bin = '', CH = 0x8000;
    for (var i = 0; i < bytes.length; i += CH) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
    }
    return btoa(bin);
  }

  async function startRec() {
    // Микрофон в браузере доступен ТОЛЬКО в защищённом контексте (https или
    // 127.0.0.1/localhost). По http на LAN-IP (192.168.x.x:7799) объект
    // navigator.mediaDevices попросту отсутствует → раньше это падало в общий
    // «нет доступа к микрофону». Говорим честную причину (жалоба ПК 19.10.2026).
    if (!window.isSecureContext || !navigator.mediaDevices ||
        !navigator.mediaDevices.getUserMedia) {
      say(tr('voice.insecure'));
      return;
    }
    var stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      var nm = (e && e.name) || 'Error';
      var key = 'voice.no_mic';
      if (nm === 'NotAllowedError' || nm === 'SecurityError') key = 'voice.mic_denied';
      // NotFound = на этой машине НЕТ микрофона (частый случай при удалённом
      // доступе к экрану ПК — микрофон физически на телефоне, не на ПК).
      else if (nm === 'NotFoundError' || nm === 'DevicesNotFoundError' ||
               nm === 'OverconstrainedError') key = 'voice.mic_absent';
      // NotReadable/Abort = устройство есть, но ОС не отдаёт поток: микрофон
      // занят другим приложением (Voicemod/OBS/Steam) либо «эксклюзивный режим».
      else if (nm === 'NotReadableError' || nm === 'AbortError') key = 'voice.mic_busy';
      // Техническое имя ошибки показываем рядом — чтобы причина читалась сразу,
      // без гадания (диагностика жалобы ПК 19.10.2026).
      say(tr(key) + ' [' + nm + ']');
      return;
    }
    var AC = window.AudioContext || window.webkitAudioContext;
    var ctx = new AC();
    var src = ctx.createMediaStreamSource(stream);
    var proc = ctx.createScriptProcessor(4096, 1, 1);
    var chunks = [];
    // VAD-пороги: сам определяем конец речи, чтобы не тапать повторно (просьба
    // 19.10.2026). Ждём НАЧАЛА речи, затем ~1.1с тишины = конец фразы → авто-стоп.
    var VAD_SPEAK = 0.16, VAD_SILENCE = 0.09, VAD_HANG_MS = 1100;
    proc.onaudioprocess = function (ev) {
      var d = ev.inputBuffer.getChannelData(0);
      chunks.push(new Float32Array(d));
      var s = 0;
      for (var i = 0; i < d.length; i += 8) s += d[i] * d[i];
      var lvl = Math.min(1, Math.sqrt(s / (d.length / 8)) * 4);
      if (window.RipVoiceOrb) window.RipVoiceOrb.level(lvl);   // облако пульсирует
      if (!_rec) return;
      var nowm = (ctx.currentTime || 0) * 1000;
      if (lvl >= VAD_SPEAK) { _rec.spoke = true; _rec.silT = 0; }
      else if (_rec.spoke && lvl < VAD_SILENCE) {       // тишина ПОСЛЕ речи
        if (!_rec.silT) _rec.silT = nowm;
        else if (nowm - _rec.silT >= VAD_HANG_MS) { _rec.silT = 0; stopRec(); }
      }
    };
    src.connect(proc);
    proc.connect(ctx.destination);
    _rec = { stream: stream, ctx: ctx, src: src, proc: proc, chunks: chunks, rate: ctx.sampleRate };
    setRec(true);
    Wake.pause();                       // на время команды микрофон отдаём записи
    openOverlay('listening');
    _rec.timer = setTimeout(function () { stopRec(); }, MAX_MS);
  }

  async function stopRec() {
    if (!_rec) return;
    var r = _rec; _rec = null;
    if (r.timer) clearTimeout(r.timer);
    setRec(false);
    Wake.resume();
    if (window.RipVoiceOrb) window.RipVoiceOrb.level(0);
    try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
    try { r.stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    try { await r.ctx.close(); } catch (e) {}
    var pcm = floatTo16kPCM(r.chunks, r.rate);
    if (pcm.length < TARGET_RATE / 2) {      // меньше ~0.5с — наверняка ничего
      closeOverlay();
      say(tr('voice.nothing'));
      return;
    }
    await pipeline(b64(pcm));
  }

  function closeOverlaySoon(ms) {
    if (!_ov || !_ov.el.classList.contains('show')) return;
    if (_ov.endT) clearTimeout(_ov.endT);
    _ov.endT = setTimeout(function () {
      if (!_rec && !_busy) closeOverlay();   // новую сессию не перекрывать
    }, ms);
  }

  // ── ASR → команда → TTS ──────────────────────────────────────────────────────
  async function pipeline(audioB64) {
    _busy = true;
    var endHold = 1400;               // как долго облако держится после ответа
    try {
      setVoiceState('thinking');
      say(tr('voice.recognizing'), true);
      var res = await api('POST', '/api/voice/listen', { audio_b64: audioB64, lang: lang() });
      if (!res || res.ok !== true || !res.text) {
        if (res && res.premium_required) { say(tr('voice.premium')); return; }
        if (res && res.forbidden)        { say(tr('voice.unavailable')); return; }
        if (res && res.unavailable)      { say(tr('voice.unavailable')); return; }
        say((res && res.speech) || tr('voice.nothing'));
        return;
      }
      say('🗣 ' + res.text, true);
      var cmd = await api('POST', '/api/voice/command', { text: res.text, execute: true });
      var speech = (cmd && cmd.speech) || '';
      // Голос командует плеером: сервер вернул player_action в reply.data —
      // выполняем на странице-плеере (next/prev/play).
      try {
        var reps = (cmd && cmd.replies) || [];
        for (var i = 0; i < reps.length; i++) {
          var d = reps[i] && reps[i].data;
          var pa = d && d.player_action;
          if (pa === 'next' && typeof previewNext === 'function') previewNext();
          else if (pa === 'prev' && typeof previewPrev === 'function') previewPrev();
          else if (pa === 'play' && typeof previewToggle === 'function') previewToggle();
          // «включи X»: сервер нашёл релиз и отдал его — играем тем же путём,
          // что кнопка ▶ в поиске (expand + старт превью).
          else if (pa === 'play_release' && d && typeof playRelease === 'function')
            playRelease(d.service, d.url, d.title, d.artist, d.cover);
        }
      } catch (e) {}
      if (speech) {
        setVoiceState('speaking');
        say('💬 ' + speech, true);
        await speak(speech);
        endHold = 1600;
        // авто-скрытие после озвучки — окно не должно висеть (жалоба 19.10.2026)
        if (say._t) clearTimeout(say._t);
        say._t = setTimeout(function () {
          var p = document.getElementById('rip-voice-pop'); if (p) p.classList.remove('show');
        }, 2500);
      } else { say('🗣 ' + res.text); }
    } catch (e) {
      say(tr('voice.error'));
    } finally { _busy = false; closeOverlaySoon(endHold); }
  }

  // Ответ голосом на iPhone молчал по двум причинам (10.11.2026):
  //  1) формат — Ogg Opus Safari не играет; просим то, что браузер умеет (WAV
  //     играет любой, сервер оборачивает PCM сам);
  //  2) автоплей — iOS разрешает звук только элементу, который запустили ЖЕСТОМ.
  //     Ответ приходит после записи и сети, жест к тому времени «остыл», и
  //     new Audio().play() отклонялся молча. Поэтому один элемент «будим» тихим
  //     звуком прямо в тапе по микрофону (_ttsUnlock) и им же говорим потом.
  var _ttsEl = null;
  var _SILENT_WAV = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=';
  function _ttsAudio() { if (!_ttsEl) { _ttsEl = new Audio(); _ttsEl.preload = 'auto'; } return _ttsEl; }
  function _ttsUnlock() {
    try { var a = _ttsAudio(); a.src = _SILENT_WAV; var p = a.play(); if (p && p.catch) p.catch(function () {}); } catch (e) {}
  }
  function _ttsFmt() {
    try {
      var ok = _ttsAudio().canPlayType('audio/ogg; codecs="opus"');
      return ok ? 'audio/opus' : 'audio/wav';
    } catch (e) { return 'audio/wav'; }
  }

  async function speak(text) {
    try {
      var r = await fetch('/api/voice/speak', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: text, lang: lang(), fmt: _ttsFmt() })
      });
      if (!r.ok) return;                 // premium/unavailable — молча, текст уже показан
      var ct = r.headers.get('content-type') || '';
      if (ct.indexOf('audio') !== 0) return;
      var blob = await r.blob();
      var url = URL.createObjectURL(blob);
      var a = _ttsAudio();
      await new Promise(function (resolve) {
        var fin = false, guard = null;
        var done = function () {
          if (fin) return; fin = true; clearTimeout(guard);
          a.onended = a.onerror = null; URL.revokeObjectURL(url); resolve();
        };
        // Страховка: «ended» может не прийти (вкладку свернули, звук перехватили) —
        // без неё _busy остался бы true и микрофон перестал бы отвечать.
        guard = setTimeout(done, 30000);
        a.onended = done; a.onerror = done;
        a.src = url;
        var p = a.play();
        if (p && p.catch) p.catch(done);
      });
    } catch (e) {}
  }

  function onToggle() {
    if (_busy) return;
    _ttsUnlock();                        // жест пользователя: будим звук для ответа (iOS)
    if (_rec) { stopRec(); } else { startRec(); }
  }

  // ── WAKE-WORD «енот» ─────────────────────────────────────────────────────────
  // Непрерывный SpeechRecognition (continuous + interimResults): как только в
  // транскрипте появляется «енот», открываем оверлей и начинаем запись команды
  // обычным путём (startRec → тот же пайплайн).
  //
  // ЧЕСТНО О ПОКРЫТИИ (проверено документацией и поведением API):
  //  * desktop Chrome/Edge — работает стабильно, это основной сценарий;
  //  * iOS Safari — SpeechRecognition ограничен и нестабилен (рывает сессию,
  //    требует повторного start, не держит continuous долго): wake-word там
  //    может НЕ сработать. Запасной вход — тап по кнопке-микрофону — остался;
  //  * Firefox desktop API не поддерживает вовсе — тумблер честно скажет
  //    «недоступно в этом браузере».
  // Сессию на время записи/озвучки глушим (Wake.pause) — два слушателя из
  // одного микрофона конфликтуют. not-allowed (отказ в доступе к микрофону)
  // прекращает авто-перезапуск: браузер блокирует повторные старты до действия
  // пользователя, крутить RAF впустую бессмысленно.
  var Wake = (function () {
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    var _enabled = false, _rec2 = null, _wanted = false, _blocked = false, _lastHit = 0;

    function supported() { return !!SR; }

    function make() {
      var r = new SR();
      r.lang = 'ru-RU';               // слово русское; в en-распознавании «енот» крошится
      r.continuous = true;
      r.interimResults = true;
      r.maxAlternatives = 1;
      r.onresult = function (ev) {
        for (var i = ev.resultIndex; i < ev.results.length; i++) {
          var tx = (ev.results[i][0] && ev.results[i][0].transcript) || '';
          if (/ен[оо]т|ениот|ьнот|\by?enot\b/i.test(tx)) {
            var now = Date.now();
            if (now - _lastHit < 1500 || _rec || _busy) return;   // эхо/повтор игнор
            _lastHit = now;
            stopHear();
            var p;
            try { p = startRec(); } catch (e) { p = null; }
            // старт не дал (отказ микрофона/незащищённый контекст) — слушаем «енот» дальше,
            // иначе одна неудачная команда оглушает детектор до перезагрузки
            if (p && p.then) { p.then(function () { if (!_rec && !_busy) hear(); }, function () { hear(); }); }
            else hear();
            return;
          }
        }
      };
      r.onerror = function (ev) {
        if (ev && (ev.error === 'not-allowed' || ev.error === 'service-not-allowed')) {
          _blocked = true; stopHear();
          say(tr('voice.no_mic'));
        }
      };
      r.onend = function () {
        _rec2 = null;
        if (_wanted && !_blocked) { try { r.start(); } catch (e) {} }  // браузер сам рвёт длинные сессии
      };
      return r;
    }

    function hear() {
      if (!_enabled || _wanted || _blocked || !SR) return;
      if (document.hidden) return;                 // со скрытой страницей не мучаем микрофон
      if (_rec || _busy) return;
      if (_ov && _ov.el.classList.contains('show')) return;  // оверлей открыт — микрофон у записи
      _wanted = true;
      try { (_rec2 = make()).start(); }
      catch (e) { _wanted = false; }
    }

    function stopHear() {
      _wanted = false;
      if (_rec2) { try { _rec2.stop(); } catch (e) {} }   // onend не перезапустит: _wanted уже false
    }

    return {
      setEnabled: function (on) {
        _enabled = !!on;
        if (_enabled && !SR) { say(tr('voice.wake_unsupported')); return; }
        if (_enabled) { _blocked = false; hear(); } else stopHear();
      },
      onInit: function () {
        try {
          var c = (window.S && S.config) || {};
          if (c['voice-wakeword-enot'] === true || c['voice-wakeword-enot'] === 'true') Wake.setEnabled(true);
        } catch (e) {}
      },
      pause: stopHear,
      resume: hear,
      supported: supported
    };
  })();

  // Голос — только владельцу. guest-mode приходит асинхронно (после session-info),
  // уже ПОСЛЕ создания кнопки — поэтому следим за классом body и сносим кнопку/
  // оверлей ассистента, если стали гостем (+ глушим wake). Держим в своём файле,
  // чтобы не трогать guest_admin.js (занят другой задачей).
  function _killVoiceForGuest() {
    if (!(document.body.classList.contains('guest-mode') || (window.S && window.S.guestMode))) return;
    ['rip-voice-btn', 'rip-voice-pop', 'rip-voice-overlay',
     'rip-voice-orb-canvas', 'rip-voice-orb-aura'].forEach(function (id) {
      var el = document.getElementById(id); if (el) el.remove();
    });
    try { if (window.RipVoiceWake) window.RipVoiceWake.setEnabled(false); } catch (e) {}
  }
  try {
    new MutationObserver(_killVoiceForGuest).observe(
      document.body, { attributes: true, attributeFilter: ['class'] });
  } catch (e) {}
  _killVoiceForGuest();

  window.RipVoiceWake = Wake;
  window.RipVoiceOverlay = { open: openOverlay, close: closeOverlay };  // тесты и будущие точки входа

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensureUI);
  } else { ensureUI(); }
})();
