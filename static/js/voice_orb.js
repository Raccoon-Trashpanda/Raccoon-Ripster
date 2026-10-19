/* Ripster Voice Orb — живое разноцветное облако для голосового оверлея (vision 19.10.2026).
 *
 * Canvas поверх затемнения: текучие градиенты в духе PS3 XMB, три состояния —
 *   listening (холодные цвета, дыхательная пульсация + уровень микрофона),
 *   thinking  (вращение и сжатие, переливание оттенков),
 *   speaking  (тёплые цвета, колебания в такт озвучке).
 * requestAnimationFrame крутится ТОЛЬКО пока облако видимо: show() запускает
 * цикл, hide() плавно растворяет (opacity+scale) и гасит RAF — не жечь CPU
 * закрытому слою. Модуль не лезет в сеть и в пайплайн голоса: только рисует.
 */
(function () {
  'use strict';

  var BLOBS = 6;
  var HIDE_MS = 480;            // длительность растворения, должна совпадать с CSS-transition
  var _canvas = null, _ctx = null, _parent = null;
  var _raf = 0, _t0 = 0, _shown = false, _gen = 0;
  var _state = 'listening';
  var _level = 0, _levelSmooth = 0;   // RMS микрофона 0..1
  var _dpr = 1;

  var PALETTES = {
    listening: [195, 220, 245, 180, 210, 235],   // голубой/циан/индиго
    thinking:  [160, 200, 260, 290, 180, 220],   // холодное, но переливается быстрее
    speaking:  [18, 34, 340, 45, 10, 55]         // янтарь/коралл/розовое золото
  };

  function stateSpeed() {       // темп движения: покой → раздумье → речь
    return _state === 'thinking' ? 2.6 : (_state === 'speaking' ? 1.5 : 1.0);
  }

  function resize() {
    if (!_canvas) return;
    var w = _canvas.clientWidth || 360, h = _canvas.clientHeight || 360;
    _dpr = Math.min(window.devicePixelRatio || 1, 2);
    _canvas.width = Math.round(w * _dpr);
    _canvas.height = Math.round(h * _dpr);
  }

  function draw(now) {
    if (!_shown) { _raf = 0; return; }
    var t = (now - _t0) / 1000, sp = stateSpeed();
    var w = _canvas.width, h = _canvas.height, cx = w / 2, cy = h / 2;
    var base = Math.min(w, h) * 0.30;
    _levelSmooth += (_level - _levelSmooth) * 0.18;
    var amp = 1 + _levelSmooth * 0.55 +
              (_state === 'speaking' ? 0.18 * Math.sin(t * 9.5) + 0.10 * Math.sin(t * 14.3) : 0) +
              (_state === 'listening' ? 0.10 * Math.sin(t * 2.2) : 0);

    _ctx.clearRect(0, 0, w, h);
    _ctx.globalCompositeOperation = 'lighter';

    var pal = PALETTES[_state] || PALETTES.listening;
    var spin = _state === 'thinking' ? t * 1.9 : t * 0.35;
    // сжатие в think: орбита стягивается к центру
    var pinch = _state === 'thinking' ? 0.55 + 0.45 * Math.abs(Math.sin(t * 1.7)) : 1;

    for (var i = 0; i < BLOBS; i++) {
      var a = spin + i * (Math.PI * 2 / BLOBS) + Math.sin(t * sp * (0.6 + i * 0.13)) * 0.9;
      var dist = base * (0.34 + 0.22 * Math.sin(t * sp * (0.7 + i * 0.21) + i)) * pinch;
      var r = base * (0.62 + 0.26 * Math.sin(t * sp * (0.9 + i * 0.17) + i * 2.1)) * amp;
      var x = cx + Math.cos(a) * dist;
      var y = cy + Math.sin(a * 0.8 + i) * dist * 0.85;
      var hue = pal[i % pal.length] + (_state === 'thinking' ? t * 60 : Math.sin(t * 0.4 + i) * 14);
      var g = _ctx.createRadialGradient(x, y, 0, x, y, r);
      g.addColorStop(0, 'hsla(' + hue + ',90%,66%,0.46)');
      g.addColorStop(0.55, 'hsla(' + (hue + 25) + ',85%,55%,0.20)');
      g.addColorStop(1, 'hsla(' + (hue + 45) + ',80%,50%,0)');
      _ctx.fillStyle = g;
      _ctx.beginPath();
      _ctx.arc(x, y, r, 0, Math.PI * 2);
      _ctx.fill();
    }

    // ядро: мягкое свечение в центре, дышит
    var cr = base * (0.55 + 0.08 * Math.sin(t * 2.2)) * amp;
    var core = _ctx.createRadialGradient(cx, cy, 0, cx, cy, cr);
    var ch = (_state === 'speaking' ? 38 : 210) + Math.sin(t * 0.5) * 18;
    core.addColorStop(0, 'hsla(' + ch + ',95%,78%,0.55)');
    core.addColorStop(1, 'hsla(' + ch + ',90%,60%,0)');
    _ctx.fillStyle = core;
    _ctx.beginPath();
    _ctx.arc(cx, cy, cr, 0, Math.PI * 2);
    _ctx.fill();

    _ctx.globalCompositeOperation = 'source-over';
    _raf = requestAnimationFrame(draw);
  }

  var CSS = [
    '.rip-orb{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%) scale(1);',
    'width:min(56vmin,420px);height:min(56vmin,420px);pointer-events:none;',
    'transition:opacity ' + (HIDE_MS / 1000) + 's ease, transform ' + (HIDE_MS / 1000) + 's ease;}',
    '.rip-orb.rip-orb-out{opacity:0;transform:translate(-50%,-50%) scale(0.78);}'
  ].join('');

  function ensureCanvas(parent) {
    if (!_canvas) {
      var s = document.createElement('style');
      s.textContent = CSS;
      document.head.appendChild(s);
      _canvas = document.createElement('canvas');
      _canvas.id = 'rip-voice-orb';
      _canvas.className = 'rip-orb';
      _canvas.setAttribute('aria-hidden', 'true');
      _ctx = _canvas.getContext('2d');
    }
    if (parent && parent !== _parent) { parent.appendChild(_canvas); _parent = parent; }
    resize();
    return _canvas;
  }

  var Orb = {
    /* parent — элемент оверлея; canvas переезжает в него и показывается. */
    show: function (parent) {
      _gen++;
      ensureCanvas(parent || _parent || document.body);
      _canvas.classList.remove('rip-orb-out');
      _canvas.style.display = 'block';
      _shown = true;
      _t0 = performance.now();
      if (!_raf) _raf = requestAnimationFrame(draw);
    },
    setState: function (s) { if (PALETTES[s]) _state = s; },
    getState: function () { return _state; },
    /* RMS микрофона 0..1 — облако реагирует на громкость речи. */
    level: function (v) { _level = Math.max(0, Math.min(1, v || 0)); },
    /* Растворение: fade+scale, потом RAF гарантированно остановлен. cb — по факту. */
    hide: function (cb) {
      if (!_canvas || !_shown) { if (cb) cb(); return; }
      _shown = false;
      var gen = _gen;
      _canvas.classList.add('rip-orb-out');
      setTimeout(function () {
        if (gen !== _gen) return;    // за время растворения облако снова показали — не тушим новый цикл
        if (_raf) { cancelAnimationFrame(_raf); _raf = 0; }
        if (_canvas) { _canvas.style.display = 'none'; _ctx.clearRect(0, 0, _canvas.width, _canvas.height); }
        if (cb) cb();
      }, HIDE_MS + 60);
    },
    running: function () { return !!_raf && _shown; }
  };

  if (typeof window !== 'undefined') window.RipVoiceOrb = Orb;
})();
