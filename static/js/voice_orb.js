/* Ripster VoiceOrb — живая голосовая «туча» поверх рабочей зоны.
 * ---------------------------------------------------------------------------
 * ИДЕЯ (просьба владельца 19.10.2026): круглое облако частиц, которое СОБИРАЕТСЯ
 * из цветов элементов, реально видимых на экране сейчас, пульсирует от голоса и
 * РАСТВОРЯЕТСЯ обратно в те же точки — не ломая картинку позади.
 *
 * РЕНДЕР взят из прототипа Grok (WebGL point-sprites: сборка в сферу по
 * fib-распределению, curl-турбулентность, конверт амплитуды attack/release,
 * палитры состояний listening/thinking/speaking) и переработан.
 *
 * ГЛАВНОЕ ОТЛИЧИЕ от прототипа: источник частиц — НЕ html2canvas, а прямой
 * DOM-сэмплинг. Почему:
 *   • html2canvas тянется с CDN → у локального ПК-приложения офлайн он не
 *     загрузится и орб молча умрёт (а неработающая фича хуже отсутствующей);
 *   • кросс-доменные обложки Apple/Qobuz «пятнают» canvas → getImageData кидает
 *     SecurityError, обложки вышли бы чёрными.
 * DOM-сэмплинг офлайн-безопасен, без внешних зависимостей, и берёт цвет прямо из
 * позиций элементов — тот же визуальный смысл «туча из того, что на экране».
 *
 * API (ровно то, что уже зовёт voice_ui.js):
 *   window.RipVoiceOrb = { show(hostEl), hide(), setState(name), level(x) }
 */
(function () {
  "use strict";

  /* ── настройки чувствительности/вида ─────────────────────────────────────── */
  var AMP_ATTACK  = 0.5;    // быстрый подъём — «максимально отзывчивый» к голосу
  var AMP_RELEASE = 0.14;
  var AMP_GAIN    = 1.35;   // усиление входного уровня (voice_ui даёт 0..1)
  var BASE_R      = 0.16;   // радиус сферы (доля от min(ширина,высота))
  var AMP_R       = 0.12;
  var TURB_BASE   = 0.35;
  var TURB_AMP    = 1.9;
  var GLOW_BASE   = 0.78;   // «пожирнее» — плотнее свечение ядра (жалоба 20.10)
  var GLOW_AMP    = 1.55;
  var ROT_Z       = 0.14;   // медленное вращение сферы вокруг оси взгляда
  var ROT_TUMBLE  = 0.08;   // + лёгкий кувырок по другой оси — живее, разнообразнее

  var PALETTES = {
    listening: { a: [0.45, 0.75, 1.00], b: [0.25, 0.95, 0.90], speed: 1.00 },
    thinking:  { a: [0.72, 0.40, 1.00], b: [1.00, 0.62, 0.28], speed: 0.55 },
    speaking:  { a: [0.35, 1.00, 0.55], b: [0.85, 1.00, 0.40], speed: 1.25 }
  };

  /* ── WebGL-шейдеры (из прототипа Grok, без правок логики) ─────────────────── */
  var VS = [
    "attribute vec2 aOrigin; attribute vec3 aColor; attribute float aSeed;",
    "uniform vec2 uRes; uniform float uTime; uniform float uProgress;",
    "uniform float uAmp; uniform float uSpeed; uniform float uBaseR;",
    "uniform float uAmpR; uniform float uTurbBase; uniform float uTurbAmp;",
    "uniform float uPointScale; uniform float uRotZ; uniform float uTumble;",
    "varying vec3 vColor; varying float vAlpha; varying float vAmp;",
    "float hash(float n){ return fract(sin(n)*43758.5453123); }",
    "vec2 flow(vec2 p, float t){",
    "  float s = sin(p.y*3.1 + t*1.3)*cos(p.x*2.7 - t*0.9);",
    "  float c = cos(p.x*2.4 - t*1.1)*sin(p.y*3.4 + t*0.7);",
    "  return vec2(s, c);",
    "}",
    "void main(){",
    "  vec2 origin = aOrigin;",
    "  vec2 center = uRes * 0.5;",
    "  float rnd = aSeed;",
    "  float z = 1.0 - 2.0*fract(rnd*1.618);",
    "  float rxy = sqrt(max(0.0, 1.0 - z*z));",
    "  float th = rnd*6.2831853*7.0;",
    "  vec3 sph = vec3(cos(th)*rxy, sin(th)*rxy, z);",
    "  float rz = uTime*uRotZ*uSpeed;",
    "  float cz = cos(rz), sz = sin(rz);",
    "  sph.xy = mat2(cz, -sz, sz, cz)*sph.xy;",          // вращение вокруг оси взгляда
    "  float tz = uTime*uTumble;",
    "  float ct = cos(tz), st = sin(tz);",
    "  vec2 xz = mat2(ct, -st, st, ct)*vec2(sph.x, sph.z);",  // + кувырок — объёмнее, живее
    "  sph.x = xz.x; sph.z = xz.y;",
    "  float breath = 1.0 + 0.055*sin(uTime*1.7*uSpeed + rnd*6.28);",
    "  float radius = (uBaseR + uAmp*uAmpR)*min(uRes.x, uRes.y)*breath;",
    "  vec2 target = center + sph.xy*radius;",
    "  target += sph.xy*(sph.z*0.08*radius);",
    "  float turb = uTurbBase + uAmp*uTurbAmp;",
    "  vec2 f = flow((origin + target)*0.004 + rnd, uTime*uSpeed);",
    "  target += f*turb*(8.0 + 28.0*uAmp);",
    "  float p = clamp(uProgress, 0.0, 1.0);",
    "  float e = p*p*(3.0 - 2.0*p);",
    "  vec2 pos = mix(origin, target, e);",
    "  pos += normalize(pos - center + 0.001)*uAmp*uAmp*18.0*e;",
    "  vec2 clip = (pos/uRes)*2.0 - 1.0; clip.y = -clip.y;",
    "  gl_Position = vec4(clip, 0.0, 1.0);",
    "  float size = uPointScale*(1.0 + uAmp*1.6)*(0.75 + 0.5*(sph.z*0.5 + 0.5));",
    "  size *= 0.55 + 0.45*e;",
    "  gl_PointSize = max(1.0, size);",
    "  vColor = aColor; vAmp = uAmp;",
    "  vAlpha = e*(0.35 + 0.65*(0.5 + 0.5*sph.z));",
    "}"
  ].join("\n");

  var FS = [
    // highp, НЕ mediump: вершинный шейдер держит float по умолчанию в highp, и
    // общий uniform uTime (и varying-и) ДОЛЖЕН совпадать по точности в обоих
    // шейдерах — иначе линковка падает «Precisions of uniform 'uTime' differ…»
    // и орб не рисуется вовсе (ANGLE/мобилки строгие; 20.10.2026). highp для
    // времени ещё и правильнее: mediump «замерзает» на долго открытой странице.
    "precision highp float;",
    "uniform vec3 uTintA; uniform vec3 uTintB; uniform float uGlow; uniform float uTime;",
    "uniform float uLight;",   // 0 — тёмная страница (неон: формула прежняя), 1 — светлая бумага
    "varying vec3 vColor; varying float vAlpha; varying float vAmp;",
    "void main(){",
    "  vec2 uv = gl_PointCoord*2.0 - 1.0;",
    "  float d = dot(uv, uv);",
    "  if (d > 1.0) discard;",
    "  float core = exp(-d*(2.2 - vAmp*0.9));",
    "  float halo = exp(-d*0.9)*0.35;",
    "  float shimmer = 0.5 + 0.5*sin(uTime*3.0 + d*8.0 + vColor.r*12.0);",
    "  vec3 tint = mix(uTintA, uTintB, shimmer*0.65 + vAmp*0.2);",
    // Светлый интерфейс (26.10, white editorial): частицы берут цвета экрана, а там в основном
    // чернила, серый текст и белые кнопки. Тёмное, умноженное на палитру, остаётся тёмным —
    // туча выходила грязно-бирюзовой. Поэтому НА СВЕТЛОЙ странице «бесцветные» частицы (малая
    // насыщенность) берут цвет палитры состояния; цветные (обложки, акцент) остаются своими.
    // На тёмной странице uLight = 0 — ровно прежняя формула, неон не меняется.
    "  float mx = max(max(vColor.r, vColor.g), vColor.b);",
    "  float mn = min(min(vColor.r, vColor.g), vColor.b);",
    "  float dull = (1.0 - smoothstep(0.10, 0.30, mx - mn)) * uLight;",
    "  float luma = dot(vColor, vec3(0.2126, 0.7152, 0.0722));",
    "  vec3 dullCol = tint*(0.55 + 0.45*luma);",          // разница чернила/бумага остаётся фактурой
    "  vec3 src = mix(vColor, dullCol, dull*0.92);",
    "  vec3 col = mix(src, src*tint*1.35, 0.72*(1.0 - dull));",   // палитру не возводим в квадрат
    "  col += tint*(0.15 + vAmp*0.35)*core;",
    "  float alpha = (core + halo)*vAlpha*uGlow*(1.0 - 0.3*dull);",   // светлая туча — объёмом, не заливкой
    "  alpha = min(alpha, 1.0);",
    "  gl_FragColor = vec4(col*alpha, alpha);",
    "}"
  ].join("\n");

  /* ── состояние модуля ────────────────────────────────────────────────────── */
  var canvas = null, gl = null, prog = null, loc = null;
  var aura = null, auraStyle = null;
  var bufOrigin = null, bufColor = null, bufSeed = null;
  var particleCount = 0, visible = false, animating = false, raf = 0;
  var progress = 0, progressTarget = 0;
  var ampSmooth = 0, ampTarget = 0;
  var stateName = "listening";
  var tintA = PALETTES.listening.a.slice(), tintB = PALETTES.listening.b.slice();
  var tintATarget = tintA.slice(), tintBTarget = tintB.slice();
  var speed = 1, speedTarget = 1, t0 = 0;
  var failed = false;

  function isMobile() {
    return /Mobi|Android|iPhone|iPad/i.test(navigator.userAgent) ||
           Math.min(window.innerWidth, window.innerHeight) < 700;
  }
  function desiredCount() { return isMobile() ? 7000 : 14000; }   // «пожирнее» — плотнее туча

  function compile(type, src) {
    var s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
      console.error("[orb]", gl.getShaderInfoLog(s)); return null;
    }
    return s;
  }

  function initGL(host) {
    if (gl || failed) return !!gl;
    canvas = document.createElement("canvas");
    canvas.id = "rip-voice-orb-canvas";
    canvas.style.cssText =
      "position:absolute;inset:0;width:100%;height:100%;display:block;pointer-events:none;";
    // первым ребёнком хоста-оверлея: туча ПОЗАДИ текста статуса (он position:absolute
    // и идёт в DOM после канваса → рисуется поверх).
    if (host && host.insertBefore) host.insertBefore(canvas, host.firstChild);
    else document.body.appendChild(canvas);

    gl = canvas.getContext("webgl", {
      alpha: true, antialias: false, premultipliedAlpha: true, preserveDrawingBuffer: false
    });
    if (!gl) { failed = true; return false; }

    var vs = compile(gl.VERTEX_SHADER, VS), fs = compile(gl.FRAGMENT_SHADER, FS);
    if (!vs || !fs) { failed = true; return false; }
    prog = gl.createProgram();
    gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      console.error("[orb]", gl.getProgramInfoLog(prog)); failed = true; return false;
    }
    gl.useProgram(prog);
    loc = {
      aOrigin: gl.getAttribLocation(prog, "aOrigin"),
      aColor:  gl.getAttribLocation(prog, "aColor"),
      aSeed:   gl.getAttribLocation(prog, "aSeed"),
      uRes: u("uRes"), uTime: u("uTime"), uProgress: u("uProgress"), uAmp: u("uAmp"),
      uSpeed: u("uSpeed"), uBaseR: u("uBaseR"), uAmpR: u("uAmpR"),
      uTurbBase: u("uTurbBase"), uTurbAmp: u("uTurbAmp"), uPointScale: u("uPointScale"),
      uRotZ: u("uRotZ"), uTumble: u("uTumble"),
      uTintA: u("uTintA"), uTintB: u("uTintB"), uGlow: u("uGlow"), uLight: u("uLight")
    };
    bufOrigin = gl.createBuffer(); bufColor = gl.createBuffer(); bufSeed = gl.createBuffer();
    window.addEventListener("resize", resize);
    resize();
    return true;
    function u(n) { return gl.getUniformLocation(prog, n); }
  }

  function reparent(host) {
    if (canvas && host && host.insertBefore && canvas.parentNode !== host) {
      host.insertBefore(canvas, host.firstChild);
    }
  }

  // Аура-ореол: мягкое радиальное свечение ПОЗАДИ тучи (жалоба 20.10 «ауру бы
  // вокруг»). Это CSS-слой, не WebGL: дешевле и мягче, цвет берём из палитры
  // состояния, дышит отдельной анимацией. Вставляем первым ребёнком хоста —
  // позади канваса (он уже firstChild, аура встаёт перед ним = ниже по слою).
  function ensureAura(host) {
    if (!auraStyle) {
      auraStyle = document.createElement("style");
      auraStyle.textContent = [
        "#rip-voice-orb-aura{position:absolute;left:50%;top:50%;width:66vmin;height:66vmin;",
        "transform:translate(-50%,-50%);border-radius:50%;pointer-events:none;",
        "background:radial-gradient(circle, var(--orb-aura,rgba(90,170,255,.55)) 0%, rgba(0,0,0,0) 66%);",
        "filter:blur(24px);mix-blend-mode:screen;opacity:0;",
        "transition:opacity .5s ease, background .6s ease;",
        "animation:ripOrbAuraPulse 4.2s ease-in-out infinite;}",
        "#rip-voice-orb-aura.on{opacity:.9;}",
        "@keyframes ripOrbAuraPulse{0%,100%{transform:translate(-50%,-50%) scale(.88);}",
        "50%{transform:translate(-50%,-50%) scale(1.14);}}"
      ].join("");
      document.head.appendChild(auraStyle);
    }
    if (!aura) { aura = document.createElement("div"); aura.id = "rip-voice-orb-aura"; }
    if (host && host.insertBefore && aura.parentNode !== host) host.insertBefore(aura, host.firstChild);
  }

  function resize() {
    if (!gl) return;
    var dpr = Math.min(window.devicePixelRatio || 1, isMobile() ? 1.5 : 2);
    var w = window.innerWidth, h = window.innerHeight;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    canvas.style.width = w + "px";
    canvas.style.height = h + "px";
    gl.viewport(0, 0, canvas.width, canvas.height);
  }

  /* ── источник частиц: прямой DOM-сэмплинг экрана ─────────────────────────── */
  var _imgCache = new WeakMap();

  function parseRGB(str) {
    if (!str) return null;
    var m = str.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    var p = m[1].split(",").map(function (x) { return parseFloat(x); });
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }

  // маленькая палитра обложки: берём несколько цветов из уменьшённого снимка
  // картинки. Если картинка кросс-доменная и «пятнает» canvas — вернём null.
  function imgPalette(el) {
    if (_imgCache.has(el)) return _imgCache.get(el);
    var out = null;
    try {
      var iw = el.naturalWidth || el.width, ih = el.naturalHeight || el.height;
      if (iw && ih && el.complete) {
        var c = document.createElement("canvas");
        c.width = 6; c.height = 6;
        var cx = c.getContext("2d", { willReadFrequently: true });
        cx.drawImage(el, 0, 0, 6, 6);
        var d = cx.getImageData(0, 0, 6, 6).data;  // SecurityError если tainted
        out = [];
        for (var i = 0; i < d.length; i += 4) {
          if (d[i + 3] < 24) continue;
          out.push([d[i] / 255, d[i + 1] / 255, d[i + 2] / 255]);
        }
        if (!out.length) out = null;
      }
    } catch (e) { out = null; }   // tainted / не загружена
    _imgCache.set(el, out);
    return out;
  }

  // цвет элемента для заливки частиц: фон, иначе текст; альфа учитываем
  function solidColor(el) {
    var cs;
    try { cs = getComputedStyle(el); } catch (e) { return null; }
    var bg = parseRGB(cs.backgroundColor);
    if (bg && bg.a > 0.08) return [bg.r / 255, bg.g / 255, bg.b / 255];
    var bi = cs.backgroundImage || "";
    if (bi.indexOf("gradient") >= 0) {
      var gm = bi.match(/rgba?\([^)]+\)/);
      var gc = gm && parseRGB(gm[0]);
      if (gc) return [gc.r / 255, gc.g / 255, gc.b / 255];
    }
    var fg = parseRGB(cs.color);
    if (fg && fg.a > 0.35) return [fg.r / 255, fg.g / 255, fg.b / 255];
    return null;
  }

  // Насколько светлая страница под орбом: 0 — тёмная, 1 — белая бумага. Берём фон body,
  // если он прозрачный — фон html; оба прозрачные — браузер рисует белый холст.
  var pageLight = 0;
  function measurePageLight() {
    var bg = null;
    try {
      var b = parseRGB(getComputedStyle(document.body).backgroundColor);
      var h = parseRGB(getComputedStyle(document.documentElement).backgroundColor);
      bg = (b && b.a > 0.1) ? b : (h && h.a > 0.1) ? h : { r: 255, g: 255, b: 255, a: 1 };
    } catch (e) { return 0; }
    var lum = (0.2126 * bg.r + 0.7152 * bg.g + 0.0722 * bg.b) / 255;
    var t = Math.max(0, Math.min(1, (lum - 0.35) / 0.40));   // плавно между 0.35 и 0.75
    return t * t * (3 - 2 * t);
  }

  function vivid(c) {   // насыщенность+яркость → вес (приоритет живым цветам)
    var mx = Math.max(c[0], c[1], c[2]), mn = Math.min(c[0], c[1], c[2]);
    return (mx - mn) * 1.6 + mx * 0.4 + 0.05;
  }

  // собираем кандидатов (прямоугольник + цвета), видимых в окне сейчас
  function collect(targetCount) {
    var vw = window.innerWidth, vh = window.innerHeight;
    var regions = [];           // {x,y,w,h, colors:[[r,g,b]...], weight}
    var sel = "img, [class*=cover], [class*=art], [class*=card], [class*=tile]," +
              " button, a, [class*=chip], [class*=pill], [class*=badge], [class*=tag]," +
              " h1, h2, h3, [class*=title], [class*=track], [class*=release]";
    var nodes;
    try { nodes = document.querySelectorAll(sel); } catch (e) { nodes = []; }
    var seen = 0;
    for (var i = 0; i < nodes.length && seen < 900; i++) {
      var el = nodes[i];
      if (el.closest && el.closest("#rip-voice-overlay, #rip-voice-btn, #rip-voice-pop")) continue;
      var r;
      try { r = el.getBoundingClientRect(); } catch (e) { continue; }
      if (r.width < 10 || r.height < 10) continue;
      if (r.bottom <= 0 || r.top >= vh || r.right <= 0 || r.left >= vw) continue;
      var cs2;
      try { cs2 = getComputedStyle(el); } catch (e) { continue; }
      if (cs2.visibility === "hidden" || cs2.display === "none" || +cs2.opacity < 0.1) continue;
      var colors = null;
      if (el.tagName === "IMG") colors = imgPalette(el);
      if (!colors) {
        var sc = solidColor(el);
        if (!sc) continue;
        colors = [sc];
      }
      var x = Math.max(0, r.left), y = Math.max(0, r.top);
      var w = Math.min(vw, r.right) - x, h = Math.min(vh, r.bottom) - y;
      if (w < 6 || h < 6) continue;
      var area = w * h;
      var v = 0; for (var k = 0; k < colors.length; k++) v += vivid(colors[k]);
      v /= colors.length;
      regions.push({ x: x, y: y, w: w, h: h, colors: colors, weight: area * (0.3 + v) });
      seen++;
    }
    if (!regions.length) return null;

    var totW = 0; for (var a = 0; a < regions.length; a++) totW += regions[a].weight;
    var dpr = canvas.width / window.innerWidth;
    var n = Math.min(targetCount, 20000);
    var origins = new Float32Array(n * 2), colOut = new Float32Array(n * 3), seeds = new Float32Array(n);
    var idx = 0;
    for (var g = 0; g < regions.length && idx < n; g++) {
      var reg = regions[g];
      var share = Math.max(1, Math.round(n * (reg.weight / totW)));
      for (var s = 0; s < share && idx < n; s++) {
        var px = reg.x + Math.random() * reg.w;
        var py = reg.y + Math.random() * reg.h;
        var col = reg.colors[(Math.random() * reg.colors.length) | 0];
        origins[idx * 2] = px * dpr;
        origins[idx * 2 + 1] = py * dpr;
        colOut[idx * 3] = col[0]; colOut[idx * 3 + 1] = col[1]; colOut[idx * 3 + 2] = col[2];
        seeds[idx] = Math.random();
        idx++;
      }
    }
    return { origins: origins.subarray(0, idx * 2), colors: colOut.subarray(0, idx * 3),
             seeds: seeds.subarray(0, idx), n: idx };
  }

  // Гарантированный набор частиц, если DOM-сэмплинг дал мало или упал: рассыпаем
  // по экрану с живой палитрой, чтобы орб ВСЕГДА что-то показывал (жалоба «по
  // нажатию на микрофон вообще нет анимации» 19.10 — молчаливый выход недопустим).
  function _fallbackParticles(n) {
    n = Math.min(n, 12000);
    var dpr = canvas.width / window.innerWidth;
    var W = window.innerWidth, H = window.innerHeight;
    var pal = [[0.42, 0.62, 1.0], [0.55, 0.95, 0.9], [1.0, 0.42, 0.62],
               [0.72, 0.45, 1.0], [0.40, 1.0, 0.60]];
    var origins = new Float32Array(n * 2), colors = new Float32Array(n * 3), seeds = new Float32Array(n);
    for (var i = 0; i < n; i++) {
      origins[i * 2] = Math.random() * W * dpr;
      origins[i * 2 + 1] = Math.random() * H * dpr;
      var c = pal[(Math.random() * pal.length) | 0];
      colors[i * 3] = c[0]; colors[i * 3 + 1] = c[1]; colors[i * 3 + 2] = c[2];
      seeds[i] = Math.random();
    }
    return { origins: origins, colors: colors, seeds: seeds, n: n };
  }

  function upload(origins, colors, seeds, n) {
    particleCount = n;
    gl.bindBuffer(gl.ARRAY_BUFFER, bufOrigin); gl.bufferData(gl.ARRAY_BUFFER, origins, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, bufColor);  gl.bufferData(gl.ARRAY_BUFFER, colors, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, bufSeed);   gl.bufferData(gl.ARRAY_BUFFER, seeds, gl.STATIC_DRAW);
  }

  /* ── анимация ────────────────────────────────────────────────────────────── */
  function lerp(a, b, t) { return a + (b - a) * t; }
  function lerp3(o, a, b, t) { o[0] = lerp(a[0], b[0], t); o[1] = lerp(a[1], b[1], t); o[2] = lerp(a[2], b[2], t); }

  function frame(now) {
    if (!animating) return;
    raf = requestAnimationFrame(frame);
    var dt = Math.min(0.05, (now - t0) / 1000 || 0.016); t0 = now;
    var time = now * 0.001;

    var k = ampTarget > ampSmooth ? AMP_ATTACK : AMP_RELEASE;
    ampSmooth = lerp(ampSmooth, ampTarget, 1 - Math.exp(-k * 60 * dt));

    var pSpeed = progressTarget > progress ? 2.4 : 2.0;
    progress = lerp(progress, progressTarget, 1 - Math.exp(-pSpeed * dt));
    if (progressTarget === 0 && progress < 0.01) { progress = 0; finishHide(); return; }

    lerp3(tintA, tintA, tintATarget, 1 - Math.exp(-3.5 * dt));
    lerp3(tintB, tintB, tintBTarget, 1 - Math.exp(-3.5 * dt));
    speed = lerp(speed, speedTarget, 1 - Math.exp(-2.5 * dt));

    gl.useProgram(prog);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);

    gl.uniform2f(loc.uRes, canvas.width, canvas.height);
    gl.uniform1f(loc.uTime, time);
    gl.uniform1f(loc.uProgress, progress);
    gl.uniform1f(loc.uAmp, ampSmooth);
    gl.uniform1f(loc.uSpeed, speed);
    gl.uniform1f(loc.uBaseR, BASE_R);
    gl.uniform1f(loc.uAmpR, AMP_R);
    gl.uniform1f(loc.uTurbBase, TURB_BASE);
    gl.uniform1f(loc.uTurbAmp, TURB_AMP);
    var dpr = canvas.width / window.innerWidth;
    gl.uniform1f(loc.uPointScale, (isMobile() ? 3.9 : 3.3) * dpr);   // «пожирнее» — крупнее частицы
    gl.uniform1f(loc.uRotZ, ROT_Z);
    gl.uniform1f(loc.uTumble, ROT_TUMBLE);
    gl.uniform3fv(loc.uTintA, tintA);
    gl.uniform3fv(loc.uTintB, tintB);
    gl.uniform1f(loc.uGlow, GLOW_BASE + ampSmooth * GLOW_AMP);
    gl.uniform1f(loc.uLight, pageLight);

    bind(loc.aOrigin, bufOrigin, 2);
    bind(loc.aColor, bufColor, 3);
    bind(loc.aSeed, bufSeed, 1);
    gl.drawArrays(gl.POINTS, 0, particleCount);
  }
  function bind(attr, buf, size) {
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.enableVertexAttribArray(attr);
    gl.vertexAttribPointer(attr, size, gl.FLOAT, false, 0, 0);
  }

  function startLoop() { if (animating) return; animating = true; t0 = performance.now(); raf = requestAnimationFrame(frame); }
  function stopLoop() {
    animating = false;
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    if (gl) { gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); }
  }
  function finishHide() { visible = false; stopLoop(); if (aura) aura.classList.remove("on"); }

  function applyState(name) {
    var p = PALETTES[name] || PALETTES.listening;
    stateName = name;
    tintATarget = p.a.slice(); tintBTarget = p.b.slice(); speedTarget = p.speed;
    if (aura) {
      var c = p.a;
      aura.style.setProperty("--orb-aura",
        "rgba(" + ((c[0] * 255) | 0) + "," + ((c[1] * 255) | 0) + "," + ((c[2] * 255) | 0) + ",.6)");
    }
  }

  /* ── публичный API ───────────────────────────────────────────────────────── */
  window.RipVoiceOrb = {
    show: function (hostEl) {
      try {
        if (!initGL(hostEl)) return;     // нет WebGL — рендерить нечем
        reparent(hostEl);
        ensureAura(hostEl);
        if (aura) aura.classList.add("on");
        resize();
        pageLight = measurePageLight();   // тема могла смениться с прошлого показа
        var got = null;
        try { got = collect(desiredCount()); } catch (e) { console.error("[orb] collect", e); }
        if (!got || got.n < 64) got = _fallbackParticles(desiredCount());  // всегда что-то показываем
        upload(got.origins, got.colors, got.seeds, got.n);
        visible = true;
        progress = 0; progressTarget = 1; ampSmooth = 0;
        applyState(stateName);
        startLoop();
      } catch (e) { console.error("[orb] show", e); }
    },
    setState: function (name) { if (PALETTES[name]) applyState(name); },
    level: function (x) { ampTarget = Math.max(0, Math.min(1, (+x || 0) * AMP_GAIN)); },
    hide: function () {
      if (!visible) { stopLoop(); return; }
      progressTarget = 0;              // растворение обратно в исходные точки
      startLoop();
    },
    // Диагностика: window.RipVoiceOrb._probe() — видно, есть ли WebGL, сколько
    // частиц, крутится ли цикл. Помогает понять «нет анимации» без гадания.
    _probe: function () {
      return { hasGL: !!gl, failed: failed, visible: visible,
               particles: particleCount, animating: animating };
    }
  };
})();
