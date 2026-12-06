// ======================================================================
// cookies.txt upload UI
// Extracted from app.js (mechanical split — same global functions, no behaviour
// change). Loaded AFTER app.js in index.html, so it sees S/api/toast/etc.
// ======================================================================

// Карточки (поиск/артист/альбом) читаются прямым `fetch`, а не через `api()`,
// поэтому пару `error_key`+`error_args` здесь никто центрально не разворачивает:
// без этой подстановки в английский интерфейс приехала бы русская причина
// отказа. Русский `error` движок отдаёт нарочно — его читают бот и healthcheck.
function _engineError(d) {
  return errKeyText(d.error_key, d.error_args) || d.error || '';
}

// ── COOKIES.TXT ────────────────────────────────────────────────
async function importCookiesFile(input) {
  const file = input.files[0];
  if(!file) return;
  const text = await file.text();
  const r    = await api('POST','/api/upload-cookies',{
    content: text,
    path: S.config['gamdl-cookies-path'] || '',
  });
  if(r.ok){
    S.config['gamdl-cookies-path'] = r.path || '';
    setVal('s-cookies-path', r.path||'');
    setVal('t-cookies-path', r.path||'');
    toast(t('ck.imported'),'var(--green)');
    checkCookies();
  } else toast(t('t.error_c')+(r.detail||r.msg||''),'var(--red)');
  input.value='';
}

// Pick a cookies.txt from the file explorer for the gamdl Apple section: read it,
// drop it into the #apple-cookies textarea, and save via the same /api/apple/cookies
// endpoint as the manual paste — so users don't have to open + copy the file by hand.
async function importAppleCookiesFile(input) {
  const file = input.files[0];
  if(!file) return;
  const st = document.getElementById('apple-cookies-status');
  try {
    const text = await file.text();
    const el = document.getElementById('apple-cookies');
    if(el) el.value = text;                         // reflect what was loaded
    if(st){ st.textContent='…'; st.style.color='var(--muted)'; }
    const r = await api('POST','/api/apple/cookies',{text});
    if(r&&r.ok){
      if(st){ st.textContent = r.exists?(t('ck.saved_c')+r.lines+' cookies'+(r.looks_apple?'':' ⚠ '+t('ck.no_apple'))):'🗑 '+t('ck.cleared'); st.style.color='var(--green,#30d158)'; }
      toast(t('ck.loaded'),'var(--green)');
    } else {
      if(st){ st.textContent='✗ '+((r&&r.error)||t('t.error')); st.style.color='#fc3c44'; }
    }
  } catch(e){ if(st){ st.textContent='✗ '+e; st.style.color='#fc3c44'; } }
  input.value='';
}

async function checkCookies() {
  const statusEl  = document.getElementById('cookies-status');
  const tokEl     = document.getElementById('cookies-tok-status');
  const cookiePill= document.getElementById('cookies-pill');
  const ituaWarn  = document.getElementById('cookies-itua-warn');
  if(statusEl) statusEl.textContent = '⏳…';
  try {
    const r = await fetch('/api/check-cookies');
    const d = await r.json();
    const ok  = d.valid;

    // Show/hide itua warning — the most common failure
    if(ituaWarn) ituaWarn.style.display = (d.exists && d.has_itua===false) ? '' : 'none';

    const msg = ok
      ? `✓ ${d.account||'Apple Music'}${d.storefront?' · '+d.storefront.toUpperCase():''}  (${d.lines||0} cookies)`
      : `✗ ${d.msg||'Invalid'}`;
    const col = ok ? 'var(--green)' : (d.has_itua===false ? 'var(--orange)' : 'var(--red)');
    if(statusEl){ statusEl.textContent=msg; statusEl.style.color=col; }
    if(tokEl)   { tokEl.textContent=msg;    tokEl.style.color=col;    }
    if(cookiePill){
      cookiePill.className = 'pill '+(ok?'pill-ok':'pill-err');
      cookiePill.innerHTML = `<div class="dot"></div>Cookies: ${ok?'OK ✓':d.has_itua===false?'No itua':'✗'}`;
      cookiePill.title = msg;
    }
  } catch(e) {
    if(statusEl){ statusEl.textContent='✗ '+t('t.error'); statusEl.style.color='var(--red)'; }
  }
}

// ══ SEARCH ═══════════════════════════════════════════════════════
const _SEARCH_SVCS = [
  {value: 'apple',    label: '🍎 Apple Music', key: 'apple'},
  {value: 'deezer',   label: '🎵 Deezer',       key: 'deezer'},
  {value: 'qobuz',    label: '🎼 Qobuz',         key: 'qobuz'},
  {value: 'tidal',    label: '🌊 Tidal',         key: 'tidal'},
  {value: 'spotify',  label: '🟢 Spotify',       key: 'spotify'},
  {value: 'soundcloud', label: '☁️ SoundCloud',  key: 'soundcloud'},
  {value: 'beatport', label: '🎧 Beatport',      key: 'beatport'},
  {value: 'jiosaavn', label: '🇮🇳 JioSaavn',      key: 'jiosaavn'},
  // Геттер, а не строка: t() должен вызваться В МОМЕНТ отрисовки списка, иначе
  // (модульный const вычисляется при загрузке) в англ. интерфейсе навсегда
  // осталось бы русское «Яндекс.Музыка».
  {value: 'yandex',   get label(){ return '🟡 ' + (typeof t === 'function' ? t('s.svc_yandex') : 'Яндекс.Музыка'); }, key: 'yandex'},
];

// Первый показ вкладки за эту загрузку страницы стартовал ВСЕГДА с Apple —
// select собран статикой без selected, а браузер берёт первый <option>. Теперь
// первый раз подставляем дефолт из настроек (default-search-service); дальше
// select уже живёт своей жизнью в DOM и cur ниже сохраняет то, что там стоит.
//
// 19.09.2026: порядок изменён. Серверный `_last_svc` (последний ручной выбор)
// стоял ВПЕРЕДИ настройки — и один поиск в Apple навсегда уводил туда и кнопку
// «Открыть дискографию» в подсказках, где Apple ничего не проигрывает. Теперь
// при загрузке страницы побеждает настройка; не задана («Авто») — первый
// подключённый сервис с мгновенным превью (Deezer → Spotify → Qobuz). Выбор,
// сделанный в самой вкладке, живёт до перезагрузки: select его просто держит.
let _searchSvcInitialized = false;
// Промис последнего обновления списка: подсказка ждёт его, прежде чем искать,
// иначе поиск уходил в первый <option> статичной разметки (Apple).
let _searchSvcReady = Promise.resolve();

function _searchSvcInitial(avail) {
  const cfg = String((S.config && S.config['default-search-service']) || '').trim();
  if (cfg && avail.includes(cfg)) return cfg;
  for (const s of ['deezer', 'spotify', 'qobuz']) if (avail.includes(s)) return s;
  return avail[0] || '';
}

// Сменили дефолт в Настройках — применяем сразу, без ручного выбора во вкладке.
function _searchSvcApplyDefault() {
  _searchSvcInitialized = false;
  return _refreshSearchSvcSelect();
}

function _refreshSearchSvcSelect() {
  _searchSvcReady = _refreshSearchSvcSelectRun();
  return _searchSvcReady;
}

async function _refreshSearchSvcSelectRun() {
  const sel = document.getElementById('search-svc');
  // Пикер в Настройках показывает то, что реально сохранено ("" = «Авто»).
  const pick = document.getElementById('s-default-search-svc');
  if (pick && S.config) pick.value = String(S.config['default-search-service'] || '');
  if (!sel) return;
  try {
    const status = await fetch('/api/services/status').then(r => r.json());
    const opts = _SEARCH_SVCS.filter(o => status[o.key] !== false && status[o.key]);
    if (!opts.length) return;
    let cur = sel.value;
    if (!_searchSvcInitialized && S.config) {
      cur = _searchSvcInitial(opts.map(o => o.value)) || cur;
      _searchSvcInitialized = true;
    }
    sel.innerHTML = opts.map(o => `<option value="${o.value}">${o.label}</option>`).join('');
    if ([...sel.options].some(o => o.value === cur)) sel.value = cur;
    onSearchSvcChange();
  } catch (_) {}
}

function onSearchSvcChange() {
  const svc   = document.getElementById('search-svc')?.value;
  const hint  = document.getElementById('search-svc-hint');
  const typeEl= document.getElementById('search-type');
  if(hint) { hint.textContent = ''; hint.style.display = 'none'; }
  // Beatport has tracks/releases instead of album/track/artist
  if(typeEl) {
    if(svc === 'beatport') {
      typeEl.innerHTML = `<option value="tracks">${t('ck.opt_tracks')}</option><option value="releases">${t('ck.opt_releases')}</option>`;
    } else {
      typeEl.innerHTML = `
        <option value="album" data-i18n="search.type_album">${t('search.type_album')}</option>
        <option value="track" data-i18n="search.type_track">${t('search.type_track')}</option>
        <option value="artist" data-i18n="search.type_artist">${t('search.type_artist')}</option>
        ${svc === 'apple' ? '<option value="video">'+t('ck.opt_video')+'</option>' : ''}`;
    }
  }
}

let _srchItems = [];   // last raw results (relevance order)

// Выбранная сортировка — предпочтение ЧЕЛОВЕКА, а не свойство запроса.
// Жалоба пользователя с GitHub 09.08.2026: «сбрасывается сортировка при каждом
// поиске». Так и было: после каждой выдачи кнопки принудительно возвращались
// на «релевантность».
//
// Храним в браузере, а не в конфиге: во-первых, это личный выбор конкретного
// человека за конкретным экраном (как и `_last_svc`), во-вторых — ключ
// `_last_sort` НЕ проходит белый список записи конфига, и серверное сохранение
// молча отвергалось бы. Проверено до правки, а не после.
var _SRCH_SORT_KEY = 'ripster.search.sort';

function _srchSortRemembered() {
  try { return localStorage.getItem(_SRCH_SORT_KEY) || 'relevance'; }
  catch (e) { return 'relevance'; }
}

function _searchSort(btn, key) {
  try { localStorage.setItem(_SRCH_SORT_KEY, key); } catch (e) {}
  document.querySelectorAll('.srch-sort-btn').forEach(b => {
    const active = b === btn;
    b.style.background = active ? 'var(--surface2)' : 'var(--surface)';
    b.style.color      = active ? 'var(--text)'     : 'var(--muted)';
    b.classList.toggle('active', active);
  });
  const grid = document.getElementById('search-results');
  if(!grid || !_srchItems.length) return;
  let data = _srchItems.slice();
  if(key === 'date_desc')   data.sort((a,b)=>(b.date||b.year||'').localeCompare(a.date||a.year||''));
  else if(key === 'date_asc')  data.sort((a,b)=>(a.date||a.year||'').localeCompare(b.date||b.year||''));
  else if(key === 'tracks_desc') data.sort((a,b)=>(b.tracks||0)-(a.tracks||0));
  else if(key === 'tracks_asc') data.sort((a,b)=>(a.tracks||0)-(b.tracks||0));
  // relevance: restore original order
  _renderSearchGrid(grid, data);
}

function _renderSearchGrid(grid, items) {
  const svc = document.getElementById('search-svc')?.value || 'apple';
  grid.innerHTML = items.map(item => _renderSearchCard(item, svc)).join('');
  const cnt = document.getElementById('search-count');
  if(cnt) cnt.textContent = ti('ck.n_results',{n:items.length});
  // Панель поиска — в тон первого результата: видно, чей результат на экране.
  // Первый, а не «средний по выдаче»: он и есть ответ на запрос, остальные —
  // хвост. Нет обложки или нет цвета — панель остаётся обычной.
  if (typeof tintSearchPanel === 'function') {
    const first = items && items[0];
    tintSearchPanel(first && (first.cover || first.artwork || first.artworkUrl) || '');
  }
}

async function doSearch() {
  const q    = document.getElementById('search-q')?.value?.trim();
  const svc  = document.getElementById('search-svc')?.value || 'apple';
  const type = document.getElementById('search-type')?.value || 'album';
  const st   = document.getElementById('search-status');
  const grid = document.getElementById('search-results');
  const sortBar = document.getElementById('search-sort-bar');
  if(!q){ toast(t('cd.enter_query')); return; }

  // Запоминаем выбранный сервис после реального поиска — переживает и смену
  // вкладки (select не пересобирается), и перезагрузку страницы (уходит в
  // конфиг: владельцу на сервер, гостю в его localStorage через saveSetting).
  if (svc && S.config && S.config['_last_svc'] !== svc) {
    S.config['_last_svc'] = svc;
    if (typeof saveSetting === 'function') saveSetting('_last_svc', svc);
  }

  // If it's a direct URL — use smart service modal (same as main URL bar)
  if(q.startsWith('http')) {
    const urlSvc2 = detectSvcFromUrl(q);
    const qual2   = resolveQuality(urlSvc2 || 'apple');
    if(urlSvc2 === 'spotify') {
      const spEng2 = (S.config && S.config['spotify-engine']) || 'convert';
      if(spEng2 === 'orpheus_spotify') {
        await _doAddUrl(q, S.config['orpheus-quality']||'hifi', 'spotify');
      } else {
        showUrlServiceModal(q, qual2, urlSvc2);
      }
    } else {
      await _doAddUrl(q, qual2, urlSvc2);
    }
    document.getElementById('search-q').value='';
    return;
  }
  if(st){ st.textContent=t('ck.searching'); st.style.display='block'; }
  if(grid) grid.innerHTML='';
  try {
    let items = [], error = null;

    if(svc === 'beatport') {
      // Route to dedicated Beatport search API
      const bpType = (type === 'tracks' || type === 'track') ? 'tracks' : 'releases';
      const r = await fetch(`/api/beatport/search?q=${encodeURIComponent(q)}&type=${bpType}&per_page=24`);
      let d; try { d = await r.json(); } catch(_) { d = {detail: `HTTP ${r.status}`}; }
      if(!r.ok || d.detail) { error = d.detail || `HTTP ${r.status}`; }
      else { items = d.results || []; }
    } else {
      const r = await fetch(`/api/search?q=${encodeURIComponent(q)}&service=${svc}&type=${type}&limit=24`);
      // Body can be empty (401, CORS preflight, network blip) — guard the parse.
      // Safari throws "Unexpected end of JSON" / "did not match the expected pattern"
      // when feeding "" to JSON.parse, which used to surface as a cryptic toast.
      let d;
      try { d = await r.json(); }
      catch (_) {
        if (r.status === 401) { error = t('ck.need_login'); }
        else { error = `HTTP ${r.status}${r.statusText ? ' — '+r.statusText : ''}`; }
        d = null;
      }
      // Через туннель долгий поиск (>~3 с: Deezer/Apple альбомы 5–8 с) сервер
      // досчитывает фоном и отвечает {pending:true} (ripster/tunnel_early.py).
      // Этот путь шёл мимо api() и повтор не делал — показывал «ничего не найдено»:
      // «поиск работает через раз» с телефона (22.11.2026). Повтор забирает готовое
      // из кэша сервера мгновенно.
      for (let i = 0; i < 8 && d && d.pending; i++) {
        await new Promise(res => setTimeout(res, 2500));
        try {
          const r2 = await fetch(`/api/search?q=${encodeURIComponent(q)}&service=${svc}&type=${type}&limit=24`);
          d = await r2.json();
        } catch (_) { d = null; }
      }
      if (d && d.pending) { error = t('err.tunnel_pending'); d = null; }
      if (d) {
        if (d.error && !d.results?.length) { error = _engineError(d); }
        else { items = d.results || []; }
      }
    }

    if(st) st.style.display='none';
    if(error){ if(st){st.textContent=t('t.error_c')+error;st.style.display='block';} return; }
    if(!items.length){
      if(sortBar) sortBar.style.display='none';
      // Suggest other services for the same query — Qobuz/Tidal/Beatport
      // catalogs vary a lot; the user shouldn't have to guess.
      const others = ['apple','deezer','qobuz','tidal','spotify','beatport','yandex'].filter(s => s !== svc);
      const links = others.map(s =>
        `<button onclick="document.getElementById('search-svc').value='${s}';doSearch()" style="padding:4px 11px;background:rgba(255,255,255,.06);color:${_svcColor(s)};border:1px solid ${_svcColor(s)}55;border-radius:7px;font-size:12px;font-weight:600;cursor:pointer;font-family:var(--font);margin:2px">${esc(_svcLabel(s))}</button>`
      ).join('');
      if(st){
        st.innerHTML = `${t('ck.nf_pre')} <b style="color:${_svcColor(svc)}">${esc(_svcLabel(svc))}</b>.<br><span style="font-size:11px;color:var(--muted2)">${t('ck.nf_try')}</span><div style="margin-top:8px">${links}</div>`;
        st.style.display='block';
      }
      return;
    }

    // Store raw (relevance) order, reset sort UI, render
    _srchItems = items.slice();
    if(sortBar) {
      sortBar.style.display = 'flex';
      // Восстанавливаем ПОСЛЕДНЮЮ выбранную сортировку, а не сбрасываем на
      // «релевантность»: человек выбрал её один раз и ждёт, что она останется.
      const _want = _srchSortRemembered();
      document.querySelectorAll('.srch-sort-btn').forEach(b => {
        const active = b.dataset.sort === _want;
        b.style.background = active ? 'var(--surface2)' : 'var(--surface)';
        b.style.color      = active ? 'var(--text)'     : 'var(--muted)';
        b.classList.toggle('active', active);
      });
    }
    // Подсветить кнопку мало — надо применить саму сортировку к данным,
    // иначе выдача рисуется по релевантности при активной кнопке «по дате»,
    // и это хуже честного сброса: интерфейс показывает не то, что делает.
    if(grid) {
      const _want = _srchSortRemembered();
      const _btn = document.querySelector('.srch-sort-btn[data-sort="' + _want + '"]');
      if (_want && _want !== 'relevance' && _btn) _searchSort(_btn, _want);
      else _renderSearchGrid(grid, items);
    }
  } catch(e) {
    if(st){ st.textContent=t('t.error_c')+e.message; st.style.display='block'; }
  }
}

// Downloadable-quality badges, derived deterministically from the SERVICE (and the
// hi-res flag the search API already returns) — no extra per-release metadata calls,
// so it can't slow search down or fail. Rendered top-right on the cover, stacked.
function _qualityTags(item) {
  // The AVAILABLE download tiers for this service (best-first), NOT just the max —
  // these are what the user can actually pick, rendered stacked top→bottom. Per-
  // release specifics (e.g. Atmos on a given Tidal album) come from item.available
  // when the engine reports it; this is the cheap service-wide fallback.
  const svc = item.service || '';
  const hr  = !!item.hires;
  if (svc === 'apple')       return ['ALAC', 'AAC'];             // lossless catalog-wide + AAC
  if (svc === 'qobuz')       return hr ? ['HI-RES', 'FLAC'] : ['FLAC'];
  if (svc === 'tidal')       return hr ? ['HI-RES', 'FLAC', 'AAC'] : ['FLAC', 'AAC'];
  if (svc === 'deezer')      return ['FLAC', 'MP3'];
  if (svc === 'beatport')    return ['FLAC', 'AAC'];
  if (svc === 'jiosaavn')    return ['AAC'];
  if (svc === 'yandex')      return ['FLAC', 'AAC'];
  if (svc === 'soundcloud')  return ['AAC'];
  if (svc === 'spotify')     return ['320'];
  return [];
}
function _qualityBadges(item) {
  // Prefer the REAL available tiers the engine reported for THIS release
  // (Tidal audioModes/tags, Qobuz hires) over the service-max fallback.
  const tags = (Array.isArray(item.available) && item.available.length)
    ? item.available
    : _qualityTags(item);
  if (!tags.length) return '';
  const col = q => (q === 'HI-RES' || q === 'ALAC') ? '#ffd60a'
                 : q === 'FLAC' ? '#3ecfaa'
                 : q === 'ATMOS' ? '#9090c8'
                 : (q === 'AAC' || q === 'MP3' || q === '320') ? '#EF9F27'
                 : '#c8c8d0';
  const chip = q => `<span style="background:rgba(0,0,0,.72);color:${col(q)};font-size:8px;`
    + `font-weight:800;padding:2px 5px;border-radius:3px;letter-spacing:.4px;`
    + `backdrop-filter:blur(4px)">${escapeHtml(q)}</span>`;
  return `<div style="position:absolute;top:6px;right:6px;display:flex;flex-direction:column;`
    + `gap:3px;align-items:flex-end;z-index:2;pointer-events:none">${tags.map(chip).join('')}</div>`;
}

function _renderSearchCard(item, svc) {
    const artUrl = item.artworkUrl || item.cover || '';
    const cover = artUrl
      ? `<img src="${esc(artUrl)}" data-lightbox style="width:100%;aspect-ratio:1;object-fit:cover;display:block;cursor:zoom-in" loading="lazy" onerror="coverFail(this)"/>`
      : `<div style="width:100%;aspect-ratio:1;background:rgba(255,255,255,.05);display:flex;align-items:center;justify-content:center;font-size:28px">♪</div>`;

    const dateStr = item.date || '';
    const dateFmt = dateStr.length >= 10
      ? new Date(dateStr + 'T00:00:00').toLocaleDateString(_dateLoc(), {day:'numeric', month:'short', year:'numeric'})
      : escapeHtml(item.year || '');
    const hiresBadge = item.hires ? `<span style="font-size:8px;padding:1px 4px;border-radius:3px;background:rgba(255,214,10,.15);color:#ffd60a;font-weight:700;margin-left:3px">HI-RES</span>` : '';

    function _srCopy(txt) {
      if (!txt) return;
      const done = () => toast(t('toast.link_copied'), 'var(--green)');
      const fb = () => {
        try {
          const ta = document.createElement('textarea');
          ta.value = txt; ta.setAttribute('readonly', '');
          ta.style.cssText = 'position:fixed;left:-9999px;opacity:0';
          document.body.appendChild(ta); ta.select();
          document.execCommand('copy'); document.body.removeChild(ta);
          done();
        } catch (e) {}
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(done).catch(fb);
      } else fb();
    }
    window._srCopy = _srCopy;
    window._srCloseMenus = function () {
      document.querySelectorAll('.sr-card.rel-menu-open').forEach(c => c.classList.remove('rel-menu-open'));
      document.querySelectorAll('body > .rel-menu[data-sr-portal], .sr-card .rel-menu').forEach(m => {
        m.hidden = true;
        m.style.top = ''; m.style.left = ''; m.style.right = ''; m.style.bottom = '';
        if (m._srHome && m.parentNode !== m._srHome) m._srHome.appendChild(m);
      });
    };
    window._srToggleMenu = function (el, ev) {
      if (ev) { ev.preventDefault(); ev.stopPropagation(); }
      const card = el && el.closest ? el.closest('.sr-card') : null;
      if (!card) return false;
      const m = card.querySelector('.rel-menu') || Array.from(document.querySelectorAll('body > .rel-menu[data-sr-portal]')).find(x => x._srHomeCard === card);
      if (!m) return false;
      const wasOpen = !m.hidden;
      window._srCloseMenus();
      if (!wasOpen) {
        card.classList.add('rel-menu-open');
        m._srHome = m.parentNode;
        m._srHomeCard = card;
        m.dataset.srPortal = '1';
        document.body.appendChild(m);
        m.hidden = false;
        m.classList.remove('rel-menu--up', 'rel-menu--right');
        if (window.innerWidth > 768) {
          const anchor = (el.classList && el.classList.contains('sr-more-btn') ? el : card).getBoundingClientRect();
          m.style.position = 'fixed';
          m.style.zIndex = '99999';
          let left = Math.min(anchor.left, window.innerWidth - 248);
          left = Math.max(8, left);
          let top = anchor.bottom + 6;
          if (top + 220 > window.innerHeight) top = Math.max(8, anchor.top - 210);
          m.style.left = left + 'px';
          m.style.top = top + 'px';
        }
      }
      return false;
    };
    if (!window._srMenuBound) {
      window._srMenuBound = true;
      document.addEventListener('click', (e) => {
        if (!e.target.closest || !e.target.closest('.rel-menu')) {
          if (!e.target.closest || !e.target.closest('.sr-more-btn')) window._srCloseMenus();
        } else if (e.target.closest('.rel-m-row') && !e.target.closest('.rel-m-row--wrap')) {
          setTimeout(window._srCloseMenus, 120);
        }
      }, true);
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape') window._srCloseMenus(); });
    }

    const _moreBtn = `<button class="rel-more-btn sr-more-btn" onclick="return _srToggleMenu(this,event)" title="${esc(t('rl.more'))}" aria-label="${esc(t('rl.more'))}"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="19" cy="12" r="1.9"/></svg></button>`;
    const _followRow = (typeof afButton === 'function' && item.artist)
      ? `<label class="rel-m-row rel-m-row--wrap" onclick="event.stopPropagation()">${afButton(item.artist, '')}<span>${esc(t('rl.m_follow'))}</span></label>`
      : '';
    window._srSendToBot = async function (url, title, artist, service) {
      if (!url) return;
      try {
        const q = (typeof resolveQuality === 'function' && service) ? resolveQuality(service) : '';
        const r = await api('POST', '/api/bot/send-task', { url, title, artist, service, quality: q });
        if (r && r.ok) toast('🤖 ' + t('toast.sent_to_bot'), 'var(--green)');
        else toast((r && r.error) || t('toast.bot_not_linked'), 'var(--orange)');
      } catch (e) {
        toast(e.message || t('toast.bot_not_linked'), 'var(--orange)');
      }
    };
    const _botRow = item.url
      ? `<button type="button" class="rel-m-row" data-ic="🤖" onclick="event.stopPropagation();_srSendToBot('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.service)}')">${esc(t('rl.m_send_bot'))}</button>`
      : '';
    const _copyRow = item.url
      ? `<button type="button" class="rel-m-row" data-ic="⎘" onclick="event.stopPropagation();_srCopy('${escJ(item.url)}')">${esc(t('ck.copy_link'))}</button>`
      : '';
    const _extRow = item.url
      ? `<a class="rel-m-row" data-ic="↗" href="${esc(item.url)}" onclick="event.preventDefault();event.stopPropagation();openExternal(this.href);return false">${esc(t('ck.open_on'))} ${esc((item.service || '').toUpperCase())}</a>`
      : '';
    function _srMenu(extraRows) {
      const rows = (extraRows || '') + _followRow + _botRow + _copyRow + _extRow;
      if (!rows) return '';
      return `<div class="rel-menu" role="menu" hidden>${rows}</div>`;
    }

    const linkBtn = '';
    const copyBtn = '';
    const followBtn = '';


      // ── Beatport track card ─────────────────────────────────────
      // Only fire for ACTUAL Beatport results — earlier this branch was
      // gating on `type==='track'` alone and ate Qobuz / Tidal / Apple tracks
      // (all also have type:'track'), painting them with a green BEATPORT badge.
      if(item.type === 'track' && item.service === 'beatport') {
        const previewUrl = item.previewUrl || item.preview || '';
        const previewBtn = previewUrl
          ? `<button onclick="event.stopPropagation();playPreview('${escJ(previewUrl)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.cover||item.artworkUrl||'')}')" style="padding:4px 7px;background:rgba(1,244,156,.15);color:#01f49c;border:1px solid rgba(1,244,156,.4);border-radius:6px;font-size:11px;cursor:pointer" title="${t('ck.listen')}">▶</button>`
          : '';
        const bpmLabel = item.bpm ? `<span style="font-size:9px;color:var(--muted2)">${escapeHtml(item.bpm)} BPM</span>` : '';
        const genreLabel = item.genre ? `<span style="font-size:9px;background:rgba(1,244,156,.12);color:#01f49c;padding:1px 5px;border-radius:3px;flex-shrink:0">${esc(item.genre)}</span>` : '';
        const mixLabel = item.mix ? ` <span style="color:var(--muted2);font-weight:400">(${esc(item.mix)})</span>` : '';
        return `
          <div style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:border-color .15s;position:relative" onmouseover="this.style.borderColor='#01f49c'" onmouseout="this.style.borderColor='var(--border)'">
            <div onclick="searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" style="cursor:pointer">${cover}</div>
            <div style="position:absolute;top:6px;left:6px;background:rgba(0,0,0,.7);color:#01f49c;font-size:8px;font-weight:700;padding:2px 5px;border-radius:3px;letter-spacing:.4px">BEATPORT</div>
            <div style="padding:8px 9px">
              <div style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer" onclick="searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" title="${escJ(item.title)}">${esc(item.title)||'—'}${mixLabel}</div>
              <div style="font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(item.artist)||''}</div>
              <div style="display:flex;align-items:center;gap:4px;margin-top:2px;margin-bottom:6px;flex-wrap:wrap">
                ${genreLabel}${bpmLabel}
                ${dateFmt ? `<span style="font-size:9px;color:var(--muted2);margin-left:auto">${dateFmt}</span>` : ''}
              </div>
              <div style="display:flex;gap:4px">
                <button onclick="searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" style="flex:1;padding:4px 0;background:#01f49c;color:#000;border:none;border-radius:6px;font-size:10px;font-weight:700;cursor:pointer;font-family:var(--font)">⬇</button>
                ${previewBtn}${followBtn}${linkBtn}${copyBtn}
              </div>
            </div>
          </div>`;
      }

      // ── Beatport release card ────────────────────────────────────
      // Same scope-fix as the track branch above.
      if(item.type === 'release' && item.service === 'beatport') {
        const tcLabel = item.trackCount ? `<span style="font-size:10px;color:var(--muted2);flex-shrink:0">${escapeHtml(item.trackCount)} ${t('p.trk_abbr')}</span>` : '';
        const labelRow = item.label ? `<div style="font-size:10px;color:var(--muted2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:1px;cursor:pointer" title="${escJ(item.label)} — ${t('lbl.open_page')}" onclick="event.stopPropagation();openLabelPage('${escJ(item.label)}')" onmouseover="this.style.textDecoration='underline'" onmouseout="this.style.textDecoration='none'">🏷 ${esc(item.label)}</div>` : '';
        const upcomingBadge = item.is_upcoming ? `<span style="font-size:8px;background:rgba(255,214,10,.15);color:#ffd60a;padding:1px 4px;border-radius:3px;font-weight:700">PRE</span>` : '';
        return `
          <div style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:border-color .15s;position:relative" onmouseover="this.style.borderColor='#01f49c'" onmouseout="this.style.borderColor='var(--border)'">
            ${cover}
            <div style="position:absolute;top:6px;left:6px;background:rgba(0,0,0,.7);color:#01f49c;font-size:8px;font-weight:700;padding:2px 5px;border-radius:3px;letter-spacing:.4px">${t('ck.release_badge')} ${upcomingBadge}</div>
            <div style="padding:8px 9px">
              <div style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${escJ(item.title)}">${esc(item.title)||'—'}</div>
              <div style="font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px">${esc(item.artist)||''}</div>
              ${labelRow}
              <div style="display:flex;align-items:center;gap:4px;margin-top:2px;margin-bottom:7px">
                <div style="font-size:10px;color:var(--muted2);flex:1">${dateFmt}</div>
                ${tcLabel}
              </div>
              <div style="display:flex;gap:4px">
                <button onclick="searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" style="flex:1;padding:5px 0;background:#01f49c;color:#000;border:none;border-radius:6px;font-size:10px;font-weight:700;cursor:pointer;font-family:var(--font)">⬇</button>
                ${followBtn}${linkBtn}${copyBtn}
              </div>
            </div>
          </div>`;
      }

      // ── Standard artist card ────────────────────────────────────
      if(item.type === 'artist') {
        return `
          <div class="rel-card sr-card" oncontextmenu="return _srToggleMenu(this,event)" style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:border-color .15s;position:relative" onmouseover="this.style.borderColor='var(--red)'" onmouseout="this.style.borderColor='var(--border)'">
            ${cover}
            <div style="position:absolute;top:6px;right:6px;background:rgba(0,0,0,.7);color:#fff;font-size:9px;font-weight:700;padding:2px 6px;border-radius:4px;letter-spacing:.5px">${t('ck.artist_badge')}</div>
            <div class="rel-body" style="padding:8px 9px">
              <div style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${escJ(item.title)}">${escapeHtml(item.title)||'—'}</div>
              <div style="font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-bottom:7px">${escapeHtml(item.artist)||''}</div>
              <div style="display:flex;gap:5px;align-items:center">
                <button onclick="openArtistPage('${escJ(item.service)}','${escJ(item.id)}')" style="flex:1;padding:6px 0;background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:7px;font-size:11px;font-weight:600;cursor:pointer;font-family:var(--font)">→ ${t('ck.discography')}</button>
                ${_moreBtn}
              </div>
              ${_srMenu('')}
            </div>
          </div>`;
      }

      // ── Standard album / playlist card ──────────────────────────
      if(item.type === 'album' || item.type === 'playlist') {
        const tcLabel = item.tracks ? `<span style="font-size:10px;color:var(--muted2);flex-shrink:0">${escapeHtml(item.tracks)} ${t('p.trk_abbr')}</span>` : '';
        const typeTag = item.type === 'playlist' ? t('card.playlist') : t('card.album');
        const labelRow = item.label ? `<div style="font-size:10px;color:var(--muted2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:1px;cursor:pointer" title="${escJ(item.label)} — ${t('lbl.open_page')}" onclick="event.stopPropagation();openLabelPage('${escJ(item.label)}')" onmouseover="this.style.textDecoration='underline'" onmouseout="this.style.textDecoration='none'">🏷 ${esc(item.label)}</div>` : '';
        const canStream = (item.service === 'qobuz' || item.service === 'tidal' || item.service === 'deezer');
        // Apple не стримится сам (DRM), но играет КРОСС-СЕРВИСНО: playRelease
        // резолвит ту же запись по UPC на Deezer. URL берём из результата, иначе
        // синтезируем из id (release-expand достаёт id по regex /album/_/<id>).
        const _appleStream = (item.service === 'apple' && (item.url || item.id));
        const _playClick = _appleStream
          ? `playRelease('apple','${escJ(item.url || ('https://music.apple.com/us/album/_/' + item.id))}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')`
          : `playAlbumById('${item.service}','${escJ(item.id)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')`;
        const playOverlay = (canStream || _appleStream)
          ? `<div style="position:absolute;bottom:6px;right:6px;background:rgba(0,0,0,.72);border-radius:50%;width:32px;height:32px;display:flex;align-items:center;justify-content:center;font-size:13px;color:#fff;cursor:pointer;backdrop-filter:blur(6px);transition:transform .12s,background .12s" onclick="event.stopPropagation();${_playClick}" onmouseover="this.style.transform='scale(1.08)';this.style.background='var(--red)'" onmouseout="this.style.transform='';this.style.background='rgba(0,0,0,.72)'" title="${t('ck.listen_album')}">▶</div>`
          : '';
        const _albumTracksRow = `<button type="button" class="rel-m-row" data-ic="☰" onclick="event.stopPropagation();openAlbumPage('${escJ(item.service)}','${escJ(item.id)}')">${esc(t('btn.tracks'))}</button>`;
        return `
          <div class="rel-card sr-card" oncontextmenu="return _srToggleMenu(this,event)" style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:border-color .15s;position:relative" onmouseover="this.style.borderColor='var(--red)'" onmouseout="this.style.borderColor='var(--border)'">
            <div style="position:relative">${cover}${playOverlay}${_qualityBadges(item)}<div style="position:absolute;top:6px;left:6px;background:rgba(0,0,0,.65);color:rgba(255,255,255,.65);font-size:8px;font-weight:700;padding:2px 5px;border-radius:3px;letter-spacing:.4px;z-index:2">${typeTag}</div></div>
            <div class="rel-body" style="padding:8px 9px">
              <div style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${escJ(item.title)}">${escapeHtml(item.title)||'—'}${hiresBadge}</div>
              <div style="font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px${item.artist_id ? ';cursor:pointer' : ''}"
                ${item.artist_id ? `onclick="event.stopPropagation();openArtistPage('${esc(item.service)}','${escJ(item.artist_id)}')" title="${t('ck.discography')}" onmouseover="this.style.textDecoration='underline'" onmouseout="this.style.textDecoration='none'"` : ''}>${escapeHtml(item.artist)||''}</div>
              ${labelRow}
              <div style="display:flex;align-items:center;gap:4px;margin-top:2px;margin-bottom:7px">
                <div style="font-size:10px;color:var(--muted2);flex:1">${dateFmt}</div>
                ${tcLabel}
              </div>
              <div class="sr-act-row">
                <button type="button" class="sr-act-btn" onclick="event.stopPropagation();${(canStream || _appleStream) ? _playClick : `openAlbumPage('${escJ(item.service)}','${escJ(item.id)}')`}" title="${esc(t('ck.listen_album'))}" aria-label="${esc(t('ck.listen_album'))}">▶</button>
                <button type="button" class="sr-act-btn" onclick="event.stopPropagation();queueRelease('${escJ(item.service)}','${escJ(item.url || ('https://music.apple.com/us/album/_/' + item.id))}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')" title="${esc(t('rl.queue_listen') !== 'rl.queue_listen' ? t('rl.queue_listen') : 'В плейлист')}" aria-label="В плейлист">+♫</button>
                <button type="button" class="sr-act-btn sr-act-btn--dl" onclick="event.stopPropagation();searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" title="${esc(t('btn.download'))}" aria-label="${esc(t('btn.download'))}">⬇</button>
                ${_moreBtn}
              </div>
              ${_srMenu(_albumTracksRow)}
            </div>
          </div>`;
      }

      // ── Standard track card (fallback) ──────────────────────────
      const svcColor = _svcColor(item.service);
      const svcLabel = (item.service || '').toUpperCase();
      const canStream = (item.service === 'qobuz' || item.service === 'tidal' || item.service === 'deezer');
      const playFull = canStream && item.id
        ? `<button onclick="event.stopPropagation();playStreamTrack('${item.service}','${escJ(item.id)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')" style="padding:4px 7px;background:rgba(${item.service==='qobuz'?'24,112,245':item.service==='tidal'?'0,212,179':'162,56,255'},.12);color:${svcColor};border:1px solid rgba(${item.service==='qobuz'?'24,112,245':item.service==='tidal'?'0,212,179':'162,56,255'},.25);border-radius:6px;font-size:11px;cursor:pointer" title="${t('ck.full_play')}">▶</button>`
        : '';
      const previewBtn = item.preview
        ? `<button onclick="event.stopPropagation();playPreview('${escJ(item.preview)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.cover||item.artworkUrl||'')}')" style="padding:4px 7px;background:rgba(255,255,255,.08);color:var(--text);border:1px solid var(--border);border-radius:6px;font-size:11px;cursor:pointer" title="${t('ck.sec30')}">▶30</button>`
        : '';
      const _trkPlayRow = (canStream && item.id)
        ? `<button type="button" class="rel-m-row" data-ic="▶" onclick="event.stopPropagation();playStreamTrack('${item.service}','${escJ(item.id)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')">${esc(t('ck.full_play'))}</button>`
        : (item.preview
          ? `<button type="button" class="rel-m-row" data-ic="▶" onclick="event.stopPropagation();playPreview('${escJ(item.preview)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.cover||item.artworkUrl||'')}')">${esc(t('ck.sec30'))}</button>`
          : '');
      return `
        <div class="rel-card sr-card" oncontextmenu="return _srToggleMenu(this,event)" style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:border-color .15s;position:relative" onmouseover="this.style.borderColor='${svcColor}'" onmouseout="this.style.borderColor='var(--border)'">
          <div onclick="searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" style="cursor:pointer;position:relative">${cover}
            ${svcLabel ? `<div style="position:absolute;top:6px;left:6px;background:rgba(0,0,0,.72);color:${svcColor};font-size:8px;font-weight:700;padding:2px 5px;border-radius:3px;letter-spacing:.4px;backdrop-filter:blur(4px)">${esc(svcLabel)}</div>` : ''}
            ${_qualityBadges(item)}
          </div>
          <div class="rel-body" style="padding:8px 9px">
            <div style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer" onclick="searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" title="${escJ(item.title)}">${escapeHtml(item.title)||'—'}</div>
            <div style="font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-bottom:6px">${item.artist_id
              ? `<span style="cursor:pointer" onclick="event.stopPropagation();openArtistPage('${esc(item.service)}','${escJ(item.artist_id)}')" title="${t('ck.discography')}" onmouseover="this.style.textDecoration='underline'" onmouseout="this.style.textDecoration='none'">${escapeHtml(item.artist)||''}</span>`
              : escapeHtml(item.artist||'')}${dateFmt ? ' · '+dateFmt : ''}</div>
            <div class="sr-act-row">
              <button type="button" class="sr-act-btn" onclick="event.stopPropagation();${(canStream && item.id) ? `playStreamTrack('${item.service}','${escJ(item.id)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')` : (item.preview ? `playPreview('${escJ(item.preview)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.cover||item.artworkUrl||'')}')` : `playRelease('${escJ(item.service)}','${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}','${escJ(item.artworkUrl||item.cover||'')}')`)}" title="${esc(t('ck.full_play'))}" aria-label="Слушать">▶</button>
              <button type="button" class="sr-act-btn" onclick="event.stopPropagation();pqAddItems([{title:'${escJ(item.title)}',artist:'${escJ(item.artist)}',service:'${escJ(item.service)}',id:'${escJ(item.id||'')}',url:'${escJ(item.preview||'')}',cover:'${escJ(item.artworkUrl||item.cover||'')}'}])" title="В плейлист" aria-label="В плейлист">+♫</button>
              <button type="button" class="sr-act-btn sr-act-btn--dl" onclick="event.stopPropagation();searchAddToQueue('${escJ(item.url)}','${escJ(item.title)}','${escJ(item.artist)}')" title="${esc(t('btn.download'))}" aria-label="${esc(t('btn.download'))}">⬇</button>
              ${_moreBtn}
            </div>
            ${_srMenu(_trkPlayRow)}
          </div>
        </div>`;
}

// Escape a user string for safe inclusion inside an HTML attribute that wraps
// a single-quoted JS string literal, e.g. onclick="foo('VALUE')".
//
// Two layers to escape for: the HTML attribute parser (decodes &amp; &lt; etc)
// AND the JS string literal that the parser then executes. The order matters:
//   1. HTML entity encoding first (so &quot;/&lt;/&amp; work correctly)
//   2. JS backslash escaping on what the engine actually sees
// This correctly handles apostrophes in titles like "Guns N' Roses" —
// the old one-liner silently did nothing because "\'" in a JS string is
// simply "'".
function escJ(s) {
  if (s == null) return '';
  let out = String(s);
  // HTML-entity layer
  out = out.replace(/&/g, '&amp;');
  out = out.replace(/</g, '&lt;');
  out = out.replace(/>/g, '&gt;');
  out = out.replace(/"/g, '&quot;');
  // JS-string layer (real chars after HTML decoding)
  out = out.replace(/\\/g, '\\\\');
  out = out.replace(/'/g, "\\'");
  out = out.replace(/\r?\n/g, '\\n');
  return out;
}

// ─── Detail overlay (artist / album pages) ────────────────────────────────
// Both pages share the same overlay element and a simple state object.
const Detail = {
  currentArtist: null,   // {service, id, releases, filter}
  currentAlbum:  null,   // {service, id, tracks}
  currentLabel:  null,   // {name, label, releases, filter} — лейбл, ключ = имя
  _stack:        [],     // navigation history for ← back
};

function _detailUpdateBack() {
  const btn = document.getElementById('detail-back-btn');
  if(btn) btn.style.display = Detail._stack.length > 0 ? '' : 'none';
}

function detailGoBack() {
  const prev = Detail._stack.pop();
  if(!prev) { closeDetail(); return; }
  if(prev.type === 'artist') {
    Detail.currentArtist = prev;
    Detail.currentAlbum  = null;
    renderArtistPage();
  } else if(prev.type === 'album') {
    Detail.currentAlbum  = prev;
    Detail.currentArtist = null;
    renderAlbumPage();
  } else if(prev.type === 'label') {
    Detail.currentLabel  = prev;
    Detail.currentArtist = null;
    Detail.currentAlbum  = null;
    renderLabelPage();
  }
  _detailUpdateBack();
}

function closeDetail(){
  const el = document.getElementById('detail-overlay');
  if(!el) return;
  el.classList.remove('open');
  setTimeout(() => { if(!el.classList.contains('open')) el.style.display = 'none'; }, 300);
  Detail.currentArtist = null;
  Detail.currentAlbum  = null;
  Detail.currentLabel  = null;
  Detail._stack        = [];
  _detailUpdateBack();
}

function _detailLoading(msg){
  const c  = document.getElementById('detail-content');
  const bc = document.getElementById('detail-breadcrumb');
  if(c)  c.innerHTML = `<div style="text-align:center;padding:80px 0;color:var(--muted)">${msg||t('player.loading')}</div>`;
  if(bc) bc.textContent = '';
  const o = document.getElementById('detail-overlay');
  if(!o) return;
  if(o.style.display === 'none' || !o.style.display) {
    o.style.display = 'block';
    requestAnimationFrame(() => o.classList.add('open'));
  }
}

function _detailError(msg){
  const c = document.getElementById('detail-content');
  if(c) c.innerHTML = `<div style="text-align:center;padding:80px 0;color:var(--red)">${t('t.error_c')}${esc(msg)}</div>`;
}


// Открытие страницы релиза из дискографии: несём, какие дорожки принадлежат
// ЭТОМУ артисту (подсветка) и под каким именем он там указан (алиас), чтобы
// страница компиляции сразу показала ВЕСЬ треклист с выделенными треками.
// Релиз ищем по id в текущем контексте — в onclick-атрибут JSON не тащим.
function _artistContextReleases(){
  return (Detail.currentArtist && Detail.currentArtist.releases)
      || (Detail.currentLabel && Detail.currentLabel.releases) || [];
}
function _openCompilationById(service, albumId){
  const r = _artistContextReleases().find(x => String(x.id) === String(albumId)) || {};
  const hl = (r.highlight || []).map(String);
  // Подсветку несём только когда есть что подсвечивать: свой заглавный микс —
  // весь альбом артиста, баннер «у артиста нет своего трека» там был бы ложью.
  const ctx = (hl.length && (r.is_compilation || r.type === 'compilation' || r.type === 'appears_on'))
    ? {highlight: hl,
       artist: (Detail.currentArtist && Detail.currentArtist.artist && Detail.currentArtist.artist.name) || '',
       creditedAs: r.credited_as || ''}
    : null;
  openAlbumPageWithCtx(service, albumId, ctx);
}
function openAlbumPageWithCtx(service, albumId, ctx){
  Detail._openCtx = ctx || null;
  openAlbumPage(service, albumId);
}

// ─── Artist page ─────────────────────────────────────────────────────────
async function openArtistPage(service, artistId){
  Detail._stack = [];          // root navigation — clear history
  _detailUpdateBack();
  _detailLoading(t('ck.loading_artist'));
  try {
    // Ask backend for every release type; we filter client-side for responsiveness.
    const r = await fetch(`/api/artist/${service}/${encodeURIComponent(artistId)}?types=album,single,ep,compilation,live`);
    const d = await r.json();
    if(d.error){ _detailError(_engineError(d)); return; }
    Detail.currentArtist = {
      service, id: artistId,
      artist: d.artist || {name:'?'},
      releases: d.releases || [],
      filter: 'all',
    };
    // Needed before the first render so the follow button opens in the right
    // state instead of flipping a moment later.
    if(typeof wlIndex === 'function') { try { await wlIndex(true); } catch {} }
    renderArtistPage();
  } catch(e){ _detailError(e.message); }
}

function renderArtistPage(){
  const {artist, releases, filter} = Detail.currentArtist;
  // Дискография в тон артиста — тем же способом, что карточки радара. Цвет
  // берётся из его же обложки и уходит ТОЛЬКО в окантовку: заливать им фон
  // страницы нельзя, под ним лежит текст.
  if (typeof tintDetailPanel === 'function') {
    tintDetailPanel(artist.picture || artist.cover || (releases[0] || {}).cover || '');
  }
  const counts = releases.reduce((acc, r) => {
    acc.all = (acc.all||0)+1;
    acc[r.type] = (acc[r.type]||0)+1;
    return acc;
  }, {});
  const filtered = filter==='all' ? releases : releases.filter(r => r.type===filter);

  const pill = (key, label) => {
    const n = counts[key] || 0;
    if(key !== 'all' && n === 0) return '';  // hide empty categories
    const active = filter===key;
    return `<button onclick="setArtistFilter('${key}')" style="padding:6px 13px;border-radius:8px;background:${active?'var(--red)':'var(--surface)'};color:${active?'#fff':'var(--muted)'};border:1px solid ${active?'var(--red)':'var(--border)'};font-size:12px;font-weight:600;cursor:pointer;font-family:var(--font)">${label} <span style="opacity:.7">${n}</span></button>`;
  };

  const header = `
    <div style="display:flex;gap:20px;margin-bottom:24px;align-items:flex-start;flex-wrap:wrap">
      ${artist.picture ? `<img src="${escapeHtml(artist.picture)}" data-lightbox style="width:140px;height:140px;border-radius:50%;object-fit:cover;flex-shrink:0;cursor:zoom-in" onerror="coverFail(this)"/>` : ''}
      <div style="flex:1;min-width:260px">
        <div style="font-size:11px;color:var(--muted);letter-spacing:.8px;text-transform:uppercase;font-family:var(--display)">${t('card.artist')} · ${escapeHtml(artist.service)}</div>
        <div style="font-family:var(--display);font-size:32px;font-weight:800;color:var(--text);margin-top:4px;line-height:1.1">${esc(artist.name||'—')}</div>
        <div style="font-size:12px;color:var(--muted);margin-top:8px">
          ${artist.albums_total ? `${escapeHtml(artist.albums_total)} ${t('ck.releases_word')} · ` : ''}${artist.fans ? escapeHtml(artist.fans.toLocaleString('ru'))+' '+t('ck.listeners_word')+' · ' : ''}${artist.genre ? esc(artist.genre) : ''}
        </div>
        ${artist.url ? `<a href="${escapeHtml(artist.url)}" onclick="event.preventDefault();event.stopPropagation();openExternal(this.href);return false" style="font-size:11px;color:var(--red);margin-top:6px;display:inline-block">↗ ${t('ck.open_on')} ${escapeHtml(artist.service)}</a>` : ''}
      </div>
    </div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:18px">
      ${pill('all', t('ck.f_all'))}
      ${pill('album', t('ck.f_albums'))}
      ${pill('ep', 'EP')}
      ${pill('single', t('ck.f_singles'))}
      ${pill('compilation', t('ck.f_comps'))}
      ${pill('live', t('ck.f_live'))}
      ${pill('appears_on', t('ck.f_appears'))}
    </div>
    <div style="margin-bottom:18px;display:flex;gap:8px;flex-wrap:wrap">
      <button onclick="downloadArtistDiscography()"
        style="padding:8px 16px;border-radius:9px;background:var(--red);color:#fff;border:none;font-size:12px;font-weight:700;cursor:pointer;font-family:var(--font);display:inline-flex;align-items:center;gap:7px">
        ⬇ ${filter==='all' ? t('ck.dl_all') : t('ck.dl_filtered')}
        <span style="opacity:.75;font-weight:600">${filtered.length}</span>
      </button>
      ${typeof wlFollowButton === 'function'
          ? wlFollowButton(artist.service || Detail.currentArtist.service, artist.name || '', artist.url || '')
          : ''}
    </div>`;

  // Компляции/участие — отдельной секцией: у них ДРУГОЙ альбом-артист, и валить
  // их в общий ряд со «своими» релизами значит снова подписать их артистом
  // дискографии (та же ошибка, что жаловался владелец).
  const isComp = r => r.type === 'compilation' || r.group === 'compilation'
                    || r.type === 'appears_on';
  let grid;
  if (filter === 'all' && filtered.some(isComp) && filtered.some(r => !isComp(r))) {
    const own = filtered.filter(r => !isComp(r));
    const comps = filtered.filter(isComp);
    grid = _discoGridHTML(own, artist.name || '')
         + `<div style="font-family:var(--display);font-size:13px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.6px;margin:22px 0 10px">${t('ck.comp_section')}</div>`
         + _discoGridHTML(comps, artist.name || '');
  } else {
    grid = _discoGridHTML(filtered, artist.name || '');
  }

  const bc = document.getElementById('detail-breadcrumb');
  if(bc) bc.textContent = artist.name || t('card.artist');
  document.getElementById('detail-content').innerHTML = header + grid;
}

// Сетка релизов — ОДИН рендер на дискографию артиста и на дискографию лейбла.
// Второй рендер означал бы, что кнопки и вёрстка разъедутся на первой же правке
// (у лейбла тот же .card-grid, те же ⬇ и ≡, тот же порядок полей).
function _discoGridHTML(list, ownerName){
  return (list || []).length === 0
    ? `<div style="text-align:center;padding:60px 0;color:var(--muted)">${t('ck.cat_empty')}</div>`
    : `<div class="card-grid">
        ${(list || []).map(r => {
          const comp = r.is_compilation || r.type === 'compilation' || r.type === 'appears_on';
          const shownArtist = comp ? (r.album_artist || ownerName || '') : (r.album_artist || ownerName || '');
          const alias = comp && r.credited_as ? ti('ck.as_alias', {name: esc(r.credited_as)}) : '';
          const typeBadge = comp ? t('rl.comp_badge') : (r.type || '?');
          return `
          <div style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;transition:border-color .15s" onmouseover="this.style.borderColor='var(--red)'" onmouseout="this.style.borderColor='var(--border)'">
            ${r.cover ? `<img src="${escapeHtml(r.cover)}" data-lightbox style="width:100%;aspect-ratio:1;object-fit:cover;display:block;cursor:zoom-in" loading="lazy" onerror="coverFail(this)"/>` : `<div style="width:100%;aspect-ratio:1;background:rgba(255,255,255,.05);display:flex;align-items:center;justify-content:center;font-size:26px">♪</div>`}
            <div style="padding:8px 10px">
              <div style="font-size:12px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(r.title)}">${esc(r.title)}</div>
              ${comp ? `<div style="font-size:10px;color:var(--muted2);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(shownArtist)}">${esc(shownArtist)}${alias?` <span style="color:var(--muted)">· ${alias}</span>`:''}</div>`:''}
              <div style="font-size:10px;color:var(--muted);margin-top:3px;display:flex;justify-content:space-between;gap:4px;margin-bottom:${r.label?'2px':'7px'}">
                <span>${escapeHtml(r.year||'')}</span>
                <span style="text-transform:uppercase;letter-spacing:.4px;background:${comp?'rgba(250,45,85,.16)':'rgba(255,255,255,.06)'};color:${comp?'var(--red)':'var(--muted)'};padding:1px 5px;border-radius:3px;font-size:9px">${escapeHtml(typeBadge)}</span>
              </div>
              ${r.label ? `<div style="font-size:10px;color:var(--muted);margin-top:2px;margin-bottom:7px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(r.label)}">${esc(r.label)}</div>` : ''}
              <div style="display:flex;gap:5px">
                <button onclick="artistReleaseDownload('${escJ(r.service)}','${esc(r.id)}','${escJ(r.title)}','${escJ(shownArtist || r.artist || '')}')" style="flex:1;padding:5px 0;background:var(--red);color:#fff;border:none;border-radius:6px;font-size:10px;font-weight:700;cursor:pointer;font-family:var(--font)" title="${t('btn.download_album')}">⬇</button>
                ${comp ? `<button onclick="_openCompilationById('${escJ(r.service)}','${esc(r.id)}')" style="padding:5px 8px;background:var(--surface2);color:var(--red);border:1px solid var(--border);border-radius:6px;font-size:10px;font-weight:600;cursor:pointer;font-family:var(--font)" title="${t('ck.dl_only_tracks')}">♪</button>`:''}
                <button onclick="${comp ? `_openCompilationById('${escJ(r.service)}','${esc(r.id)}')` : `openAlbumPage('${escJ(r.service)}','${esc(r.id)}')`}" style="padding:5px 10px;background:var(--surface2);color:var(--muted);border:1px solid var(--border);border-radius:6px;font-size:10px;font-weight:600;cursor:pointer;font-family:var(--font)" title="${t('btn.tracks')}">≡</button>
              </div>
            </div>
          </div>`; }).join('')}
      </div>`;
}

// ─── Label page ──────────────────────────────────────────────────────────
// У лейбла нет id и нет страницы в каталоге — ключ это его имя, поэтому бэкенд
// отвечает тем же `_label_releases`, которым живёт подписка на лейбл в вишлисте
// (второго источника «что выпустил лейбл» не существует: отвечают только
// Spotify и Deezer). Карточки рисует общий `_discoGridHTML`.
async function openLabelPage(name){
  name = (name || '').trim();
  if(!name) return;
  Detail._stack = [];          // root navigation — clear history
  _detailUpdateBack();
  _detailLoading(t('lbl.loading'));
  try {
    const r = await fetch(`/api/label/${encodeURIComponent(name)}`);
    const d = await r.json();
    if(d.error || d.detail){ _detailError(d.error || d.detail); return; }
    Detail.currentArtist = null;
    Detail.currentAlbum  = null;
    Detail.currentLabel  = {name, label: d.label || {name}, releases: d.releases || [], filter: 'all'};
    // Как и на странице артиста: состояние кнопки «следить» нужно ДО первой
    // отрисовки, иначе она перещёлкнется на глазах.
    if(typeof wlIndex === 'function') { try { await wlIndex(true); } catch {} }
    renderLabelPage();
  } catch(e){ _detailError(e.message); }
}

function renderLabelPage(){
  if(!Detail.currentLabel) return;
  const {label, releases, filter} = Detail.currentLabel;
  if (typeof tintDetailPanel === 'function') {
    tintDetailPanel((releases[0] || {}).cover || '');
  }
  const counts = releases.reduce((acc, r) => {
    acc.all = (acc.all||0)+1;
    acc[r.type] = (acc[r.type]||0)+1;
    return acc;
  }, {});
  const filtered = filter==='all' ? releases : releases.filter(r => r.type===filter);

  const pill = (key, txt) => {
    const n = counts[key] || 0;
    if(key !== 'all' && n === 0) return '';
    const active = filter===key;
    return `<button onclick="setLabelFilter('${key}')" style="padding:6px 13px;border-radius:8px;background:${active?'var(--red)':'var(--surface)'};color:${active?'#fff':'var(--muted)'};border:1px solid ${active?'var(--red)':'var(--border)'};font-size:12px;font-weight:600;cursor:pointer;font-family:var(--font)">${txt} <span style="opacity:.7">${n}</span></button>`;
  };

  const header = `
    <div style="display:flex;gap:20px;margin-bottom:24px;align-items:flex-start;flex-wrap:wrap">
      <div style="width:140px;height:140px;border-radius:16px;background:rgba(62,207,170,.10);border:1px solid rgba(62,207,170,.25);display:flex;align-items:center;justify-content:center;font-size:52px;flex-shrink:0">🏷</div>
      <div style="flex:1;min-width:260px">
        <div style="font-size:11px;color:var(--muted);letter-spacing:.8px;text-transform:uppercase;font-family:var(--display)">${t('lbl.badge')}</div>
        <div style="font-family:var(--display);font-size:32px;font-weight:800;color:var(--text);margin-top:4px;line-height:1.1">${esc(label.name||'—')}</div>
        <div style="font-size:12px;color:var(--muted);margin-top:8px">${releases.length} ${t('ck.releases_word')} · ${t('lbl.source')}</div>
      </div>
    </div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:18px">
      ${pill('all', t('ck.f_all'))}
      ${pill('album', t('ck.f_albums'))}
      ${pill('ep', 'EP')}
      ${pill('single', t('ck.f_singles'))}
      ${pill('compilation', t('ck.f_comps'))}
    </div>
    <div style="margin-bottom:18px;display:flex;gap:8px;flex-wrap:wrap">
      ${typeof wlLabelFollowButton === 'function' ? wlLabelFollowButton(label.name || '') : ''}
    </div>`;

  const bc = document.getElementById('detail-breadcrumb');
  if(bc) bc.textContent = label.name || t('lbl.badge');
  document.getElementById('detail-content').innerHTML =
    // Владельца карточки не подставляем: на лейбле у каждого релиза СВОЙ
    // артист, и подпись «скачать от лейбла» была бы неправдой.
    header + _discoGridHTML(filtered, '');
}

function setLabelFilter(f){
  if(!Detail.currentLabel) return;
  Detail.currentLabel.filter = f;
  renderLabelPage();
}

function setArtistFilter(f){
  if(!Detail.currentArtist) return;
  Detail.currentArtist.filter = f;
  renderArtistPage();
}

// ─── Album page ──────────────────────────────────────────────────────────
async function openAlbumPage(service, albumId){
  // Save current context for back navigation
  if(Detail.currentArtist) {
    Detail._stack.push({type:'artist', ...Detail.currentArtist});
    _detailUpdateBack();
  } else if(Detail.currentLabel) {
    Detail._stack.push({type:'label', ...Detail.currentLabel});
    _detailUpdateBack();
  } else if(Detail.currentAlbum) {
    Detail._stack.push({type:'album', ...Detail.currentAlbum});
    _detailUpdateBack();
  }
  _detailLoading(t('ck.loading_album'));
  try {
    const r = await fetch(`/api/album/${service}/${encodeURIComponent(albumId)}`);
    const d = await r.json();
    if(d.error){ _detailError(_engineError(d)); return; }
    Detail.currentAlbum  = {service, id: albumId, album: d.album||{}, tracks: d.tracks||[],
                            _ctx: Detail._openCtx || null};
    Detail._openCtx = null;
    Detail.currentArtist = null;
    Detail.currentLabel  = null;
    renderAlbumPage();
  } catch(e){ _detailError(e.message); }
}

function renderAlbumPage(){
  const {album, tracks, service} = Detail.currentAlbum;
  // Qobuz, Tidal, Deezer have full streaming via /api/stream/{service}/{id}
  const canStream   = (service === 'qobuz' || service === 'tidal' || service === 'deezer');
  const streamColor = service === 'qobuz' ? '#1870f5' : (service === 'tidal' ? '#00d4b3' : '#a238ff');

  // Build a preview queue so next/prev works across all tracks (for services with preview URLs).
  const _prevTracks = [];
  const _prevIdx = {};
  tracks.forEach(t => {
    if (t.preview) {
      _prevIdx[t.preview] = _prevTracks.length;
      _prevTracks.push({url: t.preview, title: t.title, artist: t.artist || album.artist || '',
                        cover: t.cover || album.cover || ''});
    }
  });
  window._albumPreviews = _prevTracks;

  // Map each streamable track to its position in the full-album play queue (the
  // queue playAlbumStreamTrack builds — tracks with an id, in order), so clicking
  // any track plays it WITHIN the album queue → next/prev + gapless work, instead
  // of a lone single-track queue.
  const _streamIdx = {};
  if (canStream) {
    let _si = 0;
    tracks.forEach(t => { if (t.id != null) { _streamIdx[t.id] = _si++; } });
  }

  const bc = document.getElementById('detail-breadcrumb');
  if(bc) bc.textContent = `${album.artist||''} — ${album.title||''}`.replace(/^— /, '');
  const coverHtml = album.cover
    ? `<img src="${escapeHtml(album.cover)}" data-lightbox style="width:220px;height:220px;border-radius:8px;object-fit:cover;flex-shrink:0;cursor:zoom-in" onerror="coverFail(this)"/>`
    : `<div style="width:220px;height:220px;border-radius:8px;background:rgba(255,255,255,.05);display:flex;align-items:center;justify-content:center;font-size:48px;flex-shrink:0">♪</div>`;

  const meta = [
    album.label ? `${t('ck.lbl_label')}: <span style="color:var(--text);cursor:pointer;text-decoration:underline dotted" title="${t('lbl.open_page')}" onclick="openLabelPage('${escJ(album.label)}')">${esc(album.label)}</span>` : '',
    album.date ? `${t('ck.lbl_release')}: <span style="color:var(--text)">${esc(album.date)}</span>` : '',
    album.genre ? `${t('ck.lbl_genre')}: <span style="color:var(--text)">${esc(album.genre)}</span>` : '',
    album.upc ? `UPC: <span style="color:var(--text);font-family:var(--mono);font-size:11px">${esc(album.upc)}</span>` : '',
    album.tracks ? `${t('ck.lbl_tracks')}: <span style="color:var(--text)">${escapeHtml(album.tracks)}</span>` : '',
  ].filter(Boolean).join(' · ');

  const header = `
    <div style="display:flex;gap:24px;margin-bottom:24px;flex-wrap:wrap">
      ${coverHtml}
      <div style="flex:1;min-width:280px">
        <div style="font-size:11px;color:var(--muted);letter-spacing:.8px;text-transform:uppercase;font-family:var(--display)">${t('card.album')} · ${escapeHtml(album.service)}</div>
        <div style="font-family:var(--display);font-size:28px;font-weight:800;color:var(--text);margin-top:4px;line-height:1.15">${esc(album.title||'—')}</div>
        <div style="font-size:14px;color:var(--muted2);margin-top:4px">${esc(album.artist||'')}</div>
        <div style="font-size:11px;color:var(--muted);margin-top:12px;line-height:1.7">${meta}</div>
        <div style="display:flex;gap:8px;margin-top:16px;flex-wrap:wrap">
          <button onclick="albumAddAll()" style="padding:8px 16px;background:var(--red);color:#fff;border:none;border-radius:8px;font-size:12px;font-weight:700;cursor:pointer;font-family:var(--font)">${t('btn.download_album')}</button>
          ${canStream ? `<button onclick="playAlbumAll()" style="padding:8px 16px;background:rgba(${service==='qobuz'?'24,112,245':service==='tidal'?'0,212,179':'162,56,255'},.16);color:${streamColor};border:1px solid rgba(${service==='qobuz'?'24,112,245':service==='tidal'?'0,212,179':'162,56,255'},.4);border-radius:8px;font-size:12px;font-weight:700;cursor:pointer;font-family:var(--font)">${t('btn.play_album')}</button>` : ''}
          ${canStream ? `<button onclick="pqAddItems(_buildAlbumStreamQueue())" style="padding:8px 14px;background:var(--surface2);color:var(--muted);border:1px solid var(--border);border-radius:8px;font-size:12px;font-weight:600;cursor:pointer;font-family:var(--font)" title="${t('lib.add_queue')}">＋ ${t('lib.add_queue')}</button>
          <button onclick="pqPlayNext(_buildAlbumStreamQueue())" style="padding:8px 14px;background:var(--surface2);color:var(--muted);border:1px solid var(--border);border-radius:8px;font-size:12px;font-weight:600;cursor:pointer;font-family:var(--font)" title="${t('pq.add_next')}">↳ ${t('pq.add_next')}</button>` : ''}
          ${service === 'apple' ? `<button onclick="playRelease('apple','${escJ(album.url || ('https://music.apple.com/us/album/_/' + album.id))}','${escJ(album.title||'')}','${escJ(album.artist||'')}','${escJ(album.cover||'')}')" style="padding:8px 16px;background:rgba(250,45,85,.14);color:#fa2d55;border:1px solid rgba(250,45,85,.4);border-radius:8px;font-size:12px;font-weight:700;cursor:pointer;font-family:var(--font)" title="${t('ck.listen_album')}">▶ ${t('btn.play_album')}</button>` : ''}
          ${service === 'apple' ? `<button onclick="downloadAndPlayApple('${escJ(album.url || ('https://music.apple.com/us/album/_/' + album.id))}','${escJ(album.title||'')}','${escJ(album.artist||'')}','${escJ(album.cover||'')}',${Number(album.tracks)||0})" style="padding:8px 16px;background:rgba(192,132,160,.16);color:#c084a0;border:1px solid rgba(192,132,160,.4);border-radius:8px;font-size:12px;font-weight:700;cursor:pointer;font-family:var(--font)" title="${t('btn.dl_play_hint')}">⬇▶ ${t('btn.dl_play')}</button>` : ''}
          ${album.url ? `<a href="${escapeHtml(album.url)}" onclick="event.preventDefault();event.stopPropagation();openExternal(this.href);return false" style="padding:8px 14px;background:var(--surface);color:var(--muted);border:1px solid var(--border);border-radius:8px;font-size:12px;font-weight:600;text-decoration:none;font-family:var(--font)">↗ ${t('ck.open_on')} ${escapeHtml(album.service)}</a>` : ''}
        </div>
      </div>
    </div>`;

  const _emptyMsg = service === 'apple'
    ? t('ck.apple_no_tracks')
    : t('ck.tl_unavail_dl');
  // Компilation opened from a discography: banner naming whose tracks are marked.
  const _hl = (Detail.currentAlbum._ctx && Detail.currentAlbum._ctx.highlight) || [];
  const _ctxArt = Detail.currentAlbum._ctx || {};
  const _compBanner = _ctxArt.artist ? `
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px;padding:8px 12px;background:rgba(250,45,85,.08);border:1px solid rgba(250,45,85,.3);border-radius:9px;font-size:12px;color:var(--text)">
      <span style="font-weight:700;color:var(--red);text-transform:uppercase;letter-spacing:.5px;font-size:10px">${t('rl.comp_badge')}</span>
      <span style="color:var(--muted)">${esc(_ctxArt.creditedAs ? ti('ck.as_alias',{name:_ctxArt.creditedAs}) : _ctxArt.artist)}</span>
      <span style="color:var(--muted);flex:1;min-width:160px" id="comp-hl-count">${_hl.length ? ti('ck.tracks_here',{n:_hl.length}) : tiHtml('ck.tracks_here_none',{name:_ctxArt.artist})}</span>
    </div>` : '';
  // Per-track selection toolbar (checkboxes + select-all / per-disc / clear all).
  const _discsSet = [...new Set(tracks.map(t => t.disc || 1))].sort((a,b)=>(+a)-(+b));
  const _selBtnCss = 'padding:5px 11px;background:var(--surface);color:var(--muted);border:1px solid var(--border);border-radius:7px;font-size:11px;font-weight:600;cursor:pointer;font-family:var(--font)';
  // Precomputed: the per-track template below shadows `t` (map param = track).
  const _TT = {sel:t('ck.sel_for_dl'), full:t('ck.full_play'), prev:t('ck.prev30'), q:t('ck.to_queue')};
  const _pubwCb = (service === 'apple' && !S.guestMode) ? `
      <label title="${esc(t('ck.pubw_tip'))}" style="display:flex;align-items:center;gap:5px;font-size:10px;color:var(--muted);cursor:pointer;padding:5px 8px;border:1px solid var(--border);border-radius:7px">
        <input type="checkbox" id="alb-pubw-cb" style="width:auto;margin:0;padding:0;background:none;border:none;cursor:pointer">
        ${t('ck.pubw_override')}
      </label>` : '';
  const _selToolbar = tracks.length === 0 ? '' : `
    <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin-bottom:10px">
      <button onclick="albumSelectAll(true)" style="${_selBtnCss}">☑ ${t('ck.sel_all')}</button>
      <button onclick="albumSelectAll(false)" style="${_selBtnCss}">☐ ${t('ck.sel_none')}</button>
      ${_discsSet.length>1 ? _discsSet.map(d=>`<button onclick="albumSelectDisc('${d}')" style="${_selBtnCss}">💿 ${t('ck.disc_word')} ${d}</button>`).join('') : ''}
      ${_pubwCb}
      <button id="alb-dl-sel" onclick="albumDownloadSelected()" disabled style="margin-left:auto;padding:6px 14px;background:var(--red);color:#fff;border:none;border-radius:7px;font-size:11px;font-weight:700;cursor:pointer;font-family:var(--font);opacity:.5">⬇ ${ti('ck.dl_sel_n',{n:0})}</button>
    </div>`;
  const tracksList = tracks.length === 0
    ? `<div style="text-align:center;padding:40px 0;color:var(--muted)">
        <div style="font-size:28px;margin-bottom:8px">📻</div>
        <div style="margin-bottom:4px">${service === 'apple' ? t('ck.tl_itunes') : t('ck.tl_unavail')}</div>
        <div style="font-size:11px;margin-bottom:14px">${_emptyMsg}</div>
        <button onclick="albumAddAll()" style="padding:7px 16px;background:var(--red);color:#fff;border:none;border-radius:8px;font-size:12px;font-weight:700;cursor:pointer;font-family:var(--font)">${t('btn.download_album')}</button>
      </div>`
    : _selToolbar + `<div style="background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden">
        ${tracks.map((t, i) => `
          <div id="alb-row-${t.id}" data-trk-artist="${esc(t.artist||'')}" style="display:flex;align-items:center;gap:12px;padding:9px 14px;border-bottom:1px solid var(--border);${i===tracks.length-1?'border-bottom:none':''}" onmouseover="this.style.background='rgba(255,255,255,.03)'" onmouseout="this.style.background=''">
            <input type="checkbox" class="alb-trk-cb" data-disc="${t.disc||1}" data-url="${esc(t.url||'')}" ${t.url?'':'disabled'} onchange="_albumUpdateSelCount()" style="width:auto;margin:0;padding:0;background:none;border:none;flex-shrink:0;cursor:pointer" title="${_TT.sel}"/>
            <div style="width:26px;text-align:center;color:var(--muted);font-size:11px;font-family:var(--mono);flex-shrink:0">${t.track_no||i+1}</div>
            ${canStream
              ? `<button id="alb-play-${t.id}" onclick="playAlbumStreamTrack(${_streamIdx[t.id]??0})" style="width:28px;height:28px;border-radius:50%;background:rgba(${service==='qobuz'?'24,112,245':service==='tidal'?'0,212,179':'162,56,255'},.12);color:${streamColor};border:1px solid rgba(${service==='qobuz'?'24,112,245':service==='tidal'?'0,212,179':'162,56,255'},.25);cursor:pointer;font-size:10px;flex-shrink:0;transition:background .12s,color .12s;display:inline-flex;align-items:center;justify-content:center;line-height:1" title="${_TT.full} ▶">▶</button>`
              : t.preview ? `<button onclick="playAlbumTrackPreview(${_prevIdx[t.preview]??0})" style="width:28px;height:28px;border-radius:50%;background:rgba(255,255,255,.08);color:var(--text);border:none;cursor:pointer;font-size:10px;flex-shrink:0" title="${_TT.prev}">▶</button>` : `<div style="width:28px;flex-shrink:0"></div>`}
            <div style="flex:1;min-width:0">
              <div style="font-size:13px;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(t.title)}">${esc(t.title)}${t.explicit?' <span style="background:rgba(255,255,255,.15);color:var(--muted);font-size:9px;padding:0 4px;border-radius:2px;vertical-align:middle">E</span>':''}</div>
              ${t.artist && t.artist!==album.artist ? `<div style="font-size:10px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.artist)}</div>` : ''}
            </div>
            <div style="color:var(--muted);font-size:11px;font-family:var(--mono);flex-shrink:0">${fmtDur(t.duration)}</div>
            <button onclick="albumAddTrack('${escJ(t.url||t.id)}','${escJ(t.title)}','${escJ(t.artist||album.artist||'')}')" style="padding:4px 10px;background:transparent;color:var(--muted);border:1px solid var(--border);border-radius:6px;font-size:10px;cursor:pointer;font-family:var(--font);flex-shrink:0" title="${_TT.q}">⬇</button>
          </div>`).join('')}
      </div>`;

  document.getElementById('detail-content').innerHTML = header + _compBanner + tracksList;
  _applyCompilationHighlight();
  // Re-mark the currently-playing track (pause glyph + row highlight) — the rows
  // are freshly built, so without this a card reopened mid-playback shows no
  // indication of what's playing. Safe no-op when nothing is playing.
  try { if (typeof _syncAlbumPlayBtns === 'function') _syncAlbumPlayBtns(); } catch {}
}

// Подсветка дорожек этого артиста на открытой компиле: отмечаем галками,
// красим строку и доводим первую до глаза — «открыть из дискографии → весь
// релиз с выделенным треком» вместо «показать один трек».
function _applyCompilationHighlight(){
  const ctx = Detail.currentAlbum && Detail.currentAlbum._ctx;
  if (!ctx) return;
  const want = new Set((ctx.highlight || []).map(String));
  // Радарный микс приносит только ИМЕНА участников — id дорожек он не знает;
  // строка хранит автора трека в data-trk-artist, совпадение по нему.
  const names = new Set((ctx.artists || []).map(function (s) { return String(s).toLowerCase().trim(); }).filter(Boolean));
  if (!want.size && !names.size) return;
  let first = null, matched = 0;
  document.querySelectorAll('[id^="alb-row-"]').forEach(row => {
    const tid = row.id.replace('alb-row-', '');
    const byName = names.size && names.has((row.getAttribute('data-trk-artist') || '').toLowerCase().trim());
    if (!want.has(tid) && !byName) return;
    matched++;
    row.style.background = 'rgba(250,45,85,.12)';
    row.style.boxShadow = 'inset 3px 0 0 var(--red)';
    const cb = row.querySelector('.alb-trk-cb');
    if (cb && !cb.disabled) { cb.checked = true; }
    if (!first) first = row;
  });
  // Баннер посчитан по id; если сработала подсветка по именам — честно правим счётчик.
  const cnt = document.getElementById('comp-hl-count');
  if (cnt && matched && !want.size) cnt.textContent = ti('ck.tracks_here', {n: matched});
  try { if (typeof _albumUpdateSelCount === 'function') _albumUpdateSelCount(); } catch {}
  if (first) { try { first.scrollIntoView({block:'center', behavior:'smooth'}); } catch {} }
}

// Update play buttons in the open album page to reflect current playback state.
// Called after track start, pause/resume, and from previewToggle in player.js.
function _syncAlbumPlayBtns() {
  const cur = Preview.queue[Preview.idx];
  const curPosKey = cur?.posKey || '';
  // `_WA` is a top-level const in player.js — accessible by name across scripts,
  // but NOT as a window property, so the old `window._WA` was always undefined.
  const _wa = (typeof _WA !== 'undefined') ? _WA : null;
  const isWA = typeof _waEnabled === 'function' && _waEnabled() && _wa?.curSource;
  const isPaused = isWA
    ? (typeof _waIsPaused === 'function' && _waIsPaused())
    : (() => { const a = document.getElementById('pp-audio'); return !a || a.paused; })();
  document.querySelectorAll('[id^="alb-play-"]').forEach(btn => {
    const tid = btn.id.replace('alb-play-', '');
    const detail = typeof Detail !== 'undefined' ? Detail.currentAlbum : null;
    if (!detail) return;
    const svc = detail.service;
    const posKey = `${svc}:${tid}`;
    const rgb = svc === 'qobuz' ? '24,112,245' : svc === 'tidal' ? '0,212,179' : '162,56,255';
    const sc  = svc === 'qobuz' ? '#1870f5'    : svc === 'tidal' ? '#00d4b3'   : '#a238ff';
    const row = document.getElementById('alb-row-' + tid);
    if (curPosKey && posKey === curPosKey) {
      btn.style.background   = isPaused ? `rgba(${rgb},.3)` : `rgba(${rgb},.88)`;
      btn.style.color        = isPaused ? sc : '#fff';
      btn.style.borderColor  = `rgba(${rgb},${isPaused ? '.55' : '.0'})`;
      btn.textContent        = isPaused ? '▶' : '⏸';
      if (row) { row.classList.add('alb-row-playing'); row.style.setProperty('--alb-svc', sc); }
    } else {
      btn.style.background  = `rgba(${rgb},.12)`;
      btn.style.color       = sc;
      btn.style.borderColor = `rgba(${rgb},.25)`;
      btn.textContent       = '▶';
      if (row) row.classList.remove('alb-row-playing');
    }
  });
}

function fmtDur(s){
  if(!s) return '—';
  s = Math.round(s);
  const m = Math.floor(s/60), sec = s%60;
  return `${m}:${sec.toString().padStart(2,'0')}`;
}

// Галка «через публичный враппер» одной задачи (тулбар Apple-релиза).
// Владелец — про ЭТУ загрузку; настройку `apple-public-mode` она не меняет.
// Гость галку не видит, а бэкенд и так вырезает флаг у чужой сессии.
function _albumPubwChecked(){
  try { const c = document.getElementById('alb-pubw-cb'); return !!(c && c.checked); }
  catch { return false; }
}

async function albumAddAll(){
  const {album} = Detail.currentAlbum;
  if(!album?.url){ toast(t('t.no_alb_url'),'var(--red)'); return; }
  // Веб-гость + Qobuz/Deezer → весь альбом прямо в устройство, мимо очереди.
  if (typeof _tryGuestDirect === 'function' && _tryGuestDirect(album.url)) return;
  const body = {url: album.url, quality: resolveQuality(detectSvcFromUrl(album.url) || 'apple'), title: album.title, artist: album.artist};
  if(_albumPubwChecked()) body.public_wrapper = true;
  const r = await api('POST', '/api/queue/add', body);
  if(r.ok) toast('+ '+album.title+' → '+t('q.queue_word'));
  else toast(t('t.error_c')+(r.detail||'?'),'var(--red)');
}

