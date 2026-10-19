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
    var css = document.createElement('style');
    css.textContent = [
      '#rip-voice-btn{position:fixed;right:18px;bottom:18px;z-index:9000;',
      'width:56px;height:56px;border-radius:50%;border:none;cursor:pointer;',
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
      '#rip-voice-pop{position:fixed;right:18px;bottom:84px;z-index:9000;max-width:320px;',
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
      'body.guest-mode #rip-voice-pop{bottom:calc(env(safe-area-inset-bottom, 0px) + 190px);}}'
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
    var pop = document.getElementById('rip-voice-pop');
    if (!pop) return;
    pop.textContent = msg;
    pop.classList.add('show');
    if (say._t) clearTimeout(say._t);
    if (hold !== true) say._t = setTimeout(function () { pop.classList.remove('show'); }, 4200);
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
    var stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      say(tr('voice.no_mic'));
      return;
    }
    var AC = window.AudioContext || window.webkitAudioContext;
    var ctx = new AC();
    var src = ctx.createMediaStreamSource(stream);
    var proc = ctx.createScriptProcessor(4096, 1, 1);
    var chunks = [];
    proc.onaudioprocess = function (ev) {
      chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
    };
    src.connect(proc);
    proc.connect(ctx.destination);
    _rec = { stream: stream, ctx: ctx, src: src, proc: proc, chunks: chunks, rate: ctx.sampleRate };
    setRec(true);
    say(tr('voice.listening'), true);
    _rec.timer = setTimeout(function () { stopRec(); }, MAX_MS);
  }

  async function stopRec() {
    if (!_rec) return;
    var r = _rec; _rec = null;
    if (r.timer) clearTimeout(r.timer);
    setRec(false);
    try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
    try { r.stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    try { await r.ctx.close(); } catch (e) {}
    var pcm = floatTo16kPCM(r.chunks, r.rate);
    if (pcm.length < TARGET_RATE / 2) {      // меньше ~0.5с — наверняка ничего
      say(tr('voice.nothing'));
      return;
    }
    await pipeline(b64(pcm));
  }

  // ── ASR → команда → TTS ──────────────────────────────────────────────────────
  async function pipeline(audioB64) {
    _busy = true;
    try {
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
          var pa = reps[i] && reps[i].data && reps[i].data.player_action;
          if (pa === 'next' && typeof previewNext === 'function') previewNext();
          else if (pa === 'prev' && typeof previewPrev === 'function') previewPrev();
          else if (pa === 'play' && typeof previewToggle === 'function') previewToggle();
        }
      } catch (e) {}
      if (speech) {
        say('💬 ' + speech, true);
        await speak(speech);
        // авто-скрытие после озвучки — окно не должно висеть (жалоба 19.10.2026)
        if (say._t) clearTimeout(say._t);
        say._t = setTimeout(function () {
          var p = document.getElementById('rip-voice-pop'); if (p) p.classList.remove('show');
        }, 2500);
      } else { say('🗣 ' + res.text); }
    } catch (e) {
      say(tr('voice.error'));
    } finally { _busy = false; }
  }

  async function speak(text) {
    try {
      var r = await fetch('/api/voice/speak', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: text, lang: lang() })
      });
      if (!r.ok) return;                 // premium/unavailable — молча, текст уже показан
      var ct = r.headers.get('content-type') || '';
      if (ct.indexOf('audio') !== 0) return;
      var blob = await r.blob();
      var url = URL.createObjectURL(blob);
      var a = new Audio(url);
      a.onended = function () { URL.revokeObjectURL(url); };
      await a.play().catch(function () { URL.revokeObjectURL(url); });
    } catch (e) {}
  }

  function onToggle() {
    if (_busy) return;
    if (_rec) { stopRec(); } else { startRec(); }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensureUI);
  } else { ensureUI(); }
})();
