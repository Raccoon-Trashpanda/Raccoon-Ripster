// ======================================================================
// Settings per-service color picker
// Extracted from app.js (mechanical split — same global functions, no behaviour
// change). Loaded AFTER app.js in index.html, so it sees S/api/toast/etc.
// ======================================================================

// ── Settings → Цвета сервисов: per-service color picker ───────────────────
const _SVC_PICKER_LIST = ['apple','qobuz','tidal','deezer','spotify','soundcloud','bbc','beatport','jiosaavn','youtube'];
function renderSvcColorGrid() {
  const grid = document.getElementById('svc-color-grid');
  if (!grid) return;
  const cfg = (S.config && S.config['service-colors']) || {};
  grid.innerHTML = _SVC_PICKER_LIST.map(svc => {
    const val = escapeHtml(cfg[svc] || SVC_BRAND[svc] || '#888888');
    return `
      <label style="display:flex;align-items:center;gap:8px;padding:6px 10px;background:var(--surface);border:1px solid var(--border);border-radius:8px;cursor:pointer">
        <input type="color" value="${val}" onchange="saveSvcColor('${svc}',this.value)"
          style="width:32px;height:24px;padding:0;border:none;background:transparent;cursor:pointer;flex-shrink:0"/>
        <span style="font-size:12px;font-weight:700;color:${val}">${esc(_svcLabel(svc))}</span>
      </label>`;
  }).join('');
}
async function saveSvcColor(svc, color) {
  const cfg = {...(S.config['service-colors'] || {}), [svc]: color};
  S.config['service-colors'] = cfg;
  try { await api('POST', '/api/config', {'service-colors': cfg}); } catch {}
  renderSvcColorGrid();
  // Re-render dynamic views so the new colour shows everywhere immediately.
  try { renderQueue?.(); } catch {}
  try { _scRender?.(); } catch {}
  try { _applyRelFilter?.(); } catch {}
  try { _libApplyFilter?.(); } catch {}
}
// ── Settings export/import ───────────────────────────────────────────────────
// Export excludes credentials server-side (see core.py _EXPORT_EXCLUDE_KEYS) —
// the frontend never even sees a token/password/account-list value to leak.
function exportSettings() {
  const a = document.createElement('a');
  a.href = '/api/config/export';
  a.download = 'ripster-settings.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function importSettings(ev) {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = '';   // allow re-selecting the same file next time
  if (!file) return;
  let parsed;
  try {
    parsed = JSON.parse(await file.text());
  } catch (e) {
    toast(t('t.error_c') + 'invalid JSON', 'var(--red)');
    return;
  }
  // Accept either our own export shape ({settings: {...}}) or a bare
  // key:value object someone hand-edited.
  const settings = (parsed && typeof parsed === 'object' && parsed.settings) ? parsed.settings : parsed;
  if (!settings || typeof settings !== 'object' || Array.isArray(settings)) {
    toast(t('t.error_c') + 'not a settings file', 'var(--red)');
    return;
  }
  try {
    const r = await api('POST', '/api/config', settings);
    Object.assign(S.config, settings);
    const applied = Object.keys(settings).length - (r.blocked || []).length;
    toast(`✓ ${applied} applied` + ((r.blocked && r.blocked.length) ? `, ${r.blocked.length} skipped` : ''), 'var(--green)');
    location.reload();   // simplest way to reflect every changed field across all tabs
  } catch (e) {
    toast('✗ ' + e.message, 'var(--red)');
  }
}

// ── Lists export/import (093 п.3) ─────────────────────────────────────────────
function exportList(kind) {
  const a = document.createElement('a');
  a.href = '/api/export/' + encodeURIComponent(kind) + '?format=json';
  a.download = 'ripster-' + kind + '.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function importWatchlist() {
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = '.json,application/json';
  inp.onchange = async function (ev) {
    const file = ev.target.files && ev.target.files[0];
    if (!file) return;
    let text;
    try { text = await file.text(); } catch { return; }
    try {
      const r = await fetch('/api/import/watchlist', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: text
      });
      const j = await r.json();
      if (r.ok) {
        toast('✓ ' + (j.added || 0) + ' added', 'var(--green)');
        try { loadWatchlist?.(); } catch {}
      } else {
        toast('✗ ' + (j.detail || 'import failed'), 'var(--red)');
      }
    } catch (e) {
      toast('✗ ' + e.message, 'var(--red)');
    }
  };
  inp.click();
}

async function resetSvcColors() {
  S.config['service-colors'] = {};
  try { await api('POST', '/api/config', {'service-colors': {}}); } catch {}
  renderSvcColorGrid();
  try { renderQueue?.(); } catch {}
  try { _scRender?.(); } catch {}
  try { _applyRelFilter?.(); } catch {}
}

// Holds pending Spotify picker data by notif id, keyed so button handlers
// can fetch url/quality without stuffing JSON into HTML attributes (which
// breaks on the double-quotes in ``https://``).
const _spPickerData = new Map();

function _showSpotifyChoiceToast(url, quality) {
  const stack = document.getElementById('notif-stack');
  if(!stack) return;
  const id = 'sp_choice_' + Date.now();
  _spPickerData.set(id, { url, quality });

  // Each target gets its own compact quality select underneath — service +
  // quality picked together, both remembered as one choice.
  const targets = [
    {svc:'apple',  label:'Apple Music', clr:'var(--red)', bg:'rgba(192,132,160,.15)', bd:'rgba(192,132,160,.25)'},
    {svc:'deezer', label:'Deezer',      clr:'#a238ff',    bg:'rgba(162,56,255,.18)',  bd:'rgba(162,56,255,.3)'},
    {svc:'qobuz',  label:'Qobuz',       clr:'#1b68d3',    bg:'rgba(27,104,211,.18)',  bd:'rgba(27,104,211,.3)'},
  ];
  const colsHtml = targets.map(tg => `
        <div style="display:flex;flex-direction:column;gap:4px">
          <button data-target="${tg.svc}"
            style="padding:5px 6px;background:${tg.bg};border:1px solid ${tg.bd};border-radius:8px;font-size:10px;font-weight:700;color:${tg.clr};cursor:pointer;font-family:var(--font);white-space:nowrap">${tg.label}</button>
          <select class="sp-pick-q" data-svc="${tg.svc}" title="${t('rl.quality_label')}" onclick="event.stopPropagation()"
            style="width:100%;padding:2px 4px;background:var(--surface2);border:1px solid var(--border);border-radius:6px;font-size:9px;color:var(--muted);cursor:pointer;outline:none">
            <option value="${esc(resolveQuality(tg.svc))}">${esc(resolveQuality(tg.svc))}</option>
          </select>
        </div>`).join('');

  const el = document.createElement('div');
  el.className = 'notif notif-enter';
  el.id = id;
  el.style.maxWidth = '340px';
  el.innerHTML = `
    <div class="notif-dot" style="background:#1db954;color:#1db954"></div>
    <div class="notif-body">
      <div class="notif-msg">${t('q.sp_conv_via')}</div>
      <div class="sp-picker-btns" style="display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-top:8px">${colsHtml}
      </div>
      <label class="sp-remember" style="display:flex;align-items:center;gap:6px;margin-top:8px;font-size:11px;color:var(--muted);cursor:pointer;user-select:none">
        <input type="checkbox" class="sp-remember-chk" style="accent-color:#1db954"/>
        ${t('q.remember_choice')}
      </label>
    </div>
    <div class="notif-close" onclick="_closeNotif('${id}')">✕</div>`;

  // Wire up button handlers via JS — this is the key fix.
  el.querySelectorAll('.sp-picker-btns button').forEach(btn => {
    btn.addEventListener('click', () => {
      const target   = btn.dataset.target;
      const remember = !!el.querySelector('.sp-remember-chk')?.checked;
      const qSel     = el.querySelector(`.sp-pick-q[data-svc="${target}"]`);
      const qChosen  = (qSel && qSel.value) ? qSel.value : resolveQuality(target);
      _chooseSpTarget(id, target, remember, qChosen);
    });
  });

  stack.appendChild(el);
  requestAnimationFrame(()=>requestAnimationFrame(()=>el.classList.remove('notif-enter')));
  // Auto-dismiss after 15s — bit longer now that there's a checkbox to read.
  _notifTimers.set(id, setTimeout(()=>_closeNotif(id), 15000));

  // Upgrade each compact select from its single placeholder option to the
  // full per-service quality list (cached — cheap after the first fetch).
  ['apple','deezer','qobuz'].forEach(async svc => {
    let list;
    try { list = await _qualitiesForEngine(svc); } catch(e) { return; }
    if(!Array.isArray(list) || !list.length) return;
    const sel = el.querySelector(`.sp-pick-q[data-svc="${svc}"]`);
    if(!sel) return;
    const cur = resolveQuality(svc);
    sel.innerHTML = list.map(q =>
      `<option value="${esc(q.id)}" ${q.id===cur?'selected':''}>${esc(q.badge||q.label||q.id)}</option>`
    ).join('');
  });
}

async function _chooseSpTarget(notifId, target, remember, quality) {
  const ctx = _spPickerData.get(notifId);
  if(!ctx) return;                         // already handled or expired
  _spPickerData.delete(notifId);
  _closeNotif(notifId);

  const qFinal = quality || resolveQuality(target);
  const qualityKeyMap = {apple:'quality', deezer:'deezer-quality', qobuz:'qobuz-quality'};

  // Persist the preference IMMEDIATELY so if the convert call is slow
  // and the user tries another URL, the new choice is already remembered.
  // Service + quality are remembered together — one picker, one decision.
  if(remember) {
    try {
      const patch = { 'spotify-default-target': target, [qualityKeyMap[target]]: qFinal };
      await api('POST','/api/config', patch);
      if(S.config) Object.assign(S.config, patch);
      toast('Spotify → '+_svcLabel(target)+' '+t('q.remembered'), _svcColor(target));
    } catch(e) {
      console.warn('save remember:', e);
    }
  } else {
    toast(t('t.conv_sp'), '#1db954');
  }

  const r = await api('POST','/api/convert/spotify', { url: ctx.url, target });
  if(r.ok && r.target?.url) {
    await api('POST','/api/queue/add', { url: r.target.url, quality: qFinal, title: r.target.title });
    document.getElementById('url-input').value = '';
    detectUrlService('');
    toast('+ '+r.target.title, _svcColor(target), _svcLabel(target));
  } else {
    handleSpotifyNotFound(r, qFinal);
  }
}

function detectSvcFromUrl(url) {
  if(url.includes('music.apple.com'))  return 'apple';
  if(url.includes('qobuz.com'))        return 'qobuz';
  if(url.includes('deezer.com'))       return 'deezer';
  if(url.includes('tidal.com'))        return 'tidal';
  if(url.includes('soundcloud.com'))   return 'soundcloud';
  if(url.includes('spotify.com'))      return 'spotify';
  if(url.includes('beatport.com'))     return 'beatport';
  if(url.includes('jiosaavn.com'))     return 'jiosaavn';
  if(url.includes('music.yandex.'))    return 'yandex';
  if(url.includes('music.youtube.'))   return 'youtube';
  if(url.includes('youtube.com') || url.includes('youtu.be')) return 'youtube';
  return null;
}

// Show a modal asking which engine/service to use for this URL
function showUrlServiceModal(url, quality, detectedSvc) {
  const existing = document.getElementById('url-svc-modal');
  if(existing) existing.remove();

  const SVC_INFO = {
    apple:    {label:'Apple Music', color:'#fc3c44', engines:['gamdl','zhaarey']},
    qobuz:    {label:'Qobuz',       color:'#1b68d3', engines:['Qobuz API']},
    deezer:   {label:'Deezer',      color:'#a238ff', engines:['Deezer ARL']},
    tidal:    {label:'Tidal',       color:'#00d4b3', engines:['Tidal API']},
    spotify:  {label:'Spotify',     color:'#1db954', engines:['→ Apple Music','→ Deezer','→ Qobuz']},
    beatport: {label:'Beatport',    color:'#01f49c', engines:['OrpheusDL']},
    jiosaavn: {label:'JioSaavn',    color:'#2bc5b4', engines:['OrpheusDL']},
    youtube:  {label:'YouTube',     color:'#ff0000', engines:['yt-dlp']},
  };

  const svcInfo = SVC_INFO[detectedSvc] || {label:detectedSvc,color:'var(--muted)',engines:[t('q.auto_word')]};
  const shortUrl = escapeHtml(url.length > 60 ? url.slice(0,57)+'…' : url);

  const modal = document.createElement('div');
  modal.id = 'url-svc-modal';
  modal.style.cssText = 'position:fixed;inset:0;z-index:9999;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.7);backdrop-filter:blur(4px)';

  const isSpotify = detectedSvc === 'spotify';
  const targetOptions = isSpotify
    ? ['apple','qobuz','deezer']
    : [detectedSvc];

  const targetBtns = targetOptions.map(sk => {
    const si = SVC_INFO[sk]||{label:sk,color:'var(--muted)'};
    return `<button onclick="chooseUrlSvc(${escapeHtml(JSON.stringify(url))},${escapeHtml(JSON.stringify(quality))},${escapeHtml(JSON.stringify(detectedSvc))},${escapeHtml(JSON.stringify(sk))})"
      style="flex:1;padding:10px 14px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:9px;cursor:pointer;font-family:var(--font);transition:.15s;text-align:center"
      onmouseover="this.style.borderColor='${si.color}'" onmouseout="this.style.borderColor='rgba(255,255,255,.12)'">
      <div style="font-size:13px;font-weight:700;color:${si.color}">${si.label}</div>
      ${isSpotify?'<div style="font-size:10px;color:var(--muted);margin-top:3px">'+t('q.convert_word')+'</div>':''}
    </button>`;
  }).join('');

  modal.innerHTML = `<div style="background:var(--surface,#1c1c1e);border:1px solid rgba(255,255,255,.1);border-radius:16px;padding:24px;width:420px;max-width:90vw">
    <div style="font-size:11px;color:var(--muted,#888);margin-bottom:4px">${t('q.svc_detected')}</div>
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:14px">
      <div style="width:10px;height:10px;border-radius:50%;background:${svcInfo.color}"></div>
      <div style="font-size:16px;font-weight:700;color:var(--text)">${svcInfo.label}</div>
    </div>
    <div style="font-size:11px;color:var(--muted,#888);font-family:monospace;background:rgba(0,0,0,.3);border-radius:7px;padding:7px 10px;margin-bottom:16px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${shortUrl}</div>
    <div style="font-size:12px;font-weight:600;color:var(--text);margin-bottom:10px">${isSpotify?t('q.conv_via'):t('q.dl_via')}</div>
    <div style="display:flex;gap:8px;margin-bottom:16px">${targetBtns}</div>
    <div style="display:flex;justify-content:flex-end">
      <button onclick="document.getElementById('url-svc-modal').remove()"
        style="padding:6px 14px;background:transparent;border:1px solid rgba(255,255,255,.1);border-radius:8px;cursor:pointer;font-size:12px;color:var(--muted,#888);font-family:var(--font)">
        ${t('s.cancel')}
      </button>
    </div>
  </div>`;

  document.body.appendChild(modal);
  modal.onclick = e => { if(e.target===modal) modal.remove(); };
}

async function chooseUrlSvc(url, quality, srcSvc, targetSvc) {
  const modal = document.getElementById('url-svc-modal');
  if(modal) modal.remove();

  if(srcSvc === 'spotify') {
    // Convert Spotify → target service then add with target-service quality
    toast(t('t.conv_sp'), '#1db954');
    const r = await api('POST','/api/convert/spotify',{url,target:targetSvc});
    if(r.ok && r.target?.url) {
      await api('POST','/api/queue/add',{url:r.target.url, quality: resolveQuality(targetSvc), title:r.target.title});
      document.getElementById('url-input').value='';
      toast('+ '+r.target.title+' → '+t('q.queue_word'),'#1db954');
    } else {
      handleSpotifyNotFound(r, resolveQuality(targetSvc));
    }
    return;
  }

  await _doAddUrl(url, quality, targetSvc);
}

// Guest-direct dispatch: веб-гость + сервис, который умеем тянуть ПРЯМО в
// устройство (Apple/Deezer/Qobuz) → качаем в браузере гостя, байты мимо нашего
// сервера и мимо очереди (ОДИН раз, а не сервер→потом устройство). Владелец/бот:
// все shouldHandle → false → штатная серверная очередь. Прямые модули домашние
// (в зеркале их нет) — гарды по window делают это инертным в зеркале.
// Единая точка и для вставки ССЫЛКИ, и для кнопок ⬇ на карточках поиска/альбома.
function _tryGuestDirect(url) {
  if (!url) return false;
  if (window.AppleWeb && AppleWeb.shouldHandle && AppleWeb.shouldHandle(url)) { AppleWeb.open(url); return true; }
  if (window.deezerShouldHandle && deezerShouldHandle(url)) { deezerDirectFromUrl(url); return true; }
  if (window.qobuzShouldHandle && qobuzShouldHandle(url)) { qobuzDirectFromUrl(url); return true; }
  return false;
}

async function _doAddUrl(url, quality, svc) {
  // Веб-гость → прямой путь в устройство (мимо очереди). Владелец/бот — очередь.
  if (_tryGuestDirect(url)) {
    const inp = document.getElementById('url-input');
    if (inp) inp.value = '';
    if (typeof detectUrlService === 'function') detectUrlService('');
    return;
  }
  const r = await api('POST','/api/queue/add',{url,quality});
  if(r.ok) {
    document.getElementById('url-input').value='';
    detectUrlService(''); // clear indicator
    toast(r.count > 1 ? ti('t.added_n',{n:r.count}) : t('t.added_q'));
    pullQueue();   // reflect immediately even if the WS push is lagging/dead
    // ISRC cross-service check (non-blocking; skip for tidal — no metadata ISRC)
    if(svc !== 'tidal') _checkIsrc(url, svc);
  } else if(r.spotify) {
    // Backend rejected Spotify URL — spotify-engine not set to a direct engine
    toast(t('svc.enable_orph'), 'var(--orange)');
  } else if(r.duplicate) {
    toast(t('cd.in_queue'), 'var(--muted)');
  } else {
    toast(r.msg || r.detail || t('t.url_error'), 'var(--red)');
  }
}

function _isrcQualLabel(svc, m) {
  if (svc === 'qobuz') {
    if (m.hires && m.bit_depth >= 20)
      return `Hi-Res ${m.bit_depth}bit / ${m.sample_rate}kHz`;
    return m.hires ? 'Hi-Res FLAC' : 'FLAC 16bit';
  }
  if (svc === 'tidal') {
    const q = (m.audio_quality || '').toUpperCase();
    if (q === 'MASTER')   return 'MQA Master';
    if (q === 'HI_RES')   return 'Hi-Res';
    if (q === 'LOSSLESS') return 'FLAC';
    if (q === 'HIGH')     return 'AAC 320';
    return 'FLAC';
  }
  if (svc === 'deezer') return 'FLAC / MP3';
  return '';
}

async function _checkIsrc(url, skipSvc = '') {
  try {
    const r = await api('POST', '/api/isrc/resolve', { url, skip: skipSvc });
    if (!r.ok || !r.matches) return;
    const svcs = Object.keys(r.matches);
    if (!svcs.length) return;

    const stack = document.getElementById('notif-stack');
    if (!stack) return;

    const title  = r.title  ? `«${esc(r.title)}»`  : t('card.track');
    const artist = r.artist ? ` — ${esc(r.artist)}` : '';

    const n = document.createElement('div');
    n.className = 'notif';
    // display:block overrides the .notif class's `display:flex` — otherwise the
    // title and the per-service rows lay out horizontally and the title column
    // collapses to one word per line. We want a vertical stack here.
    n.style.cssText = 'display:block;background:var(--surface2);border:1px solid var(--border2);border-radius:10px;padding:10px 14px;font-size:11.5px;width:300px;max-width:calc(100vw - 24px);position:relative';

    const rowsHtml = svcs.map(s =>
      `<div class="isrc-row" data-svc="${s}" style="display:flex;align-items:center;gap:8px;padding:5px 6px;margin:0 -6px;cursor:pointer;border-radius:6px">
        <span style="color:${_svcColor(s)};font-weight:700;min-width:50px">${esc({qobuz:'Qobuz',tidal:'Tidal',deezer:'Deezer'}[s]||s)}</span>
        <span style="color:var(--muted);flex:1;font-size:10.5px">${esc(_isrcQualLabel(s, r.matches[s]))}</span>
        <span style="opacity:.7;font-size:13px" title="${t('q.add_queue')}">⬇</span>
      </div>`
    ).join('');

    n.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:7px">
        <span style="font-weight:600;color:var(--text);line-height:1.3">🔍 ${title}${artist}</span>
        <span class="isrc-x" style="cursor:pointer;color:var(--muted);padding-left:10px;font-size:18px;line-height:1;flex-shrink:0">×</span>
      </div>
      ${rowsHtml}`;

    n.querySelector('.isrc-x').onclick = e => { e.stopPropagation(); n.remove(); };

    n.querySelectorAll('.isrc-row').forEach(row => {
      const svc = row.dataset.svc;
      const m   = r.matches[svc];
      if (!m) return;
      row.addEventListener('mouseenter', () => row.style.background = 'var(--surface3,rgba(255,255,255,.05))');
      row.addEventListener('mouseleave', () => row.style.background = '');
      row.addEventListener('click', async () => {
        const trackUrl = m.track_url || m.url;
        if (!trackUrl) return;
        const res = await api('POST', '/api/queue/add', { url: trackUrl });
        if (res.ok) { toast(t('t.added_q')); n.remove(); }
        else toast(res.msg || res.detail || t('t.error'), 'var(--red)');
      });
    });

    stack.appendChild(n);
    setTimeout(() => { try { n.remove(); } catch(_){} }, 18000);
  } catch(_) {}
}

function addCurrentPage() {
  document.getElementById('url-input').value = location.href;
  addUrl();
}

// Обложка ряда очереди: ячейка .qi-art — 44×44, а mzstatic/dzcdn/… отдают
// полный адрес в ~600×600. relCover (живёт в sc_tab.js, грузится ПОЗЖЕ этого
// файла — отсюда guarded вызов) переписывает размер на ~96px (retina-ocr,
// ~2–4 КБ вместо ~40 КБ). По клику lightbox.js апгрейдит обратно до 1000, а
// чтобы зум не зависел от формата миниатюры — несём оригинал в data-lightbox-src.
function _qiCoverThumb(url) {
  if (!url) return url;
  try { return (typeof relCover === 'function') ? relCover(url, 96) : url; }
  catch (e) { return url; }
}

// ── Вкладки очереди владельца: «Мои задачи» / «Гостевые задачи» ──────────
// Сервер помечает каждую задачу в снимке владельца полем `who`
// ('owner' | 'guest' | 'bot'). Гостю это поле не приходит: его снимок и так
// состоит только из его задач, поэтому у него всё остаётся в основном списке.
let _queueTab = 'mine';
try { if (localStorage.getItem('rp-queue-tab') === 'guests') _queueTab = 'guests'; } catch {}

function _isGuestTask(task) { return !!task.who && task.who !== 'owner'; }

function setQueueTab(tab) {
  _queueTab = tab === 'guests' ? 'guests' : 'mine';
  try { localStorage.setItem('rp-queue-tab', _queueTab); } catch {}
  renderQueue();
}

// Компактная строка на задачу: гостей может быть тысячи, полные карточки
// (обложка, треклист, кнопки) здесь не нужны — только кто, что и как идёт.
function _renderGuestQueue(tasks) {
  const box = document.getElementById('queue-guest-list');
  if (!box) return;
  if (!tasks.length) { box.innerHTML = `<div class="qg-empty">${esc(t('q.guests_empty'))}</div>`; return; }
  const order = { running: 0, queued: 1 };
  const rows = tasks.slice().sort((a, b) => (order[a.status] ?? 2) - (order[b.status] ?? 2));
  box.innerHTML = rows.map(tk => {
    const m = tk.meta || {};
    const title = [m.artist, m.title || m.album].filter(Boolean).join(' — ') || tk.url || tk.id;
    const kind = tk.who === 'bot' ? t('q.guest_kind_bot') : t('q.guest_kind_link');
    const who = tk.who_name ? `${kind} · ${tk.who_name}` : kind;
    let st = '…', cls = '';
    if (tk.status === 'running') { st = Math.max(0, Math.min(100, Math.round(tk.progress || 0))) + '%'; cls = 'run'; }
    else if (tk.status === 'done') st = '✓';
    else if (tk.status === 'error' || tk.status === 'failed') { st = '✕'; cls = 'err'; }
    return `<div class="qg-row" data-id="${esc(tk.id)}" title="${esc(tk.url || '')}">`
      + `<span class="qg-dot" style="background:${_svcColor(tk.service || m.service)}"></span>`
      + `<span class="qg-title">${esc(title)}</span>`
      + `<span class="qg-who">${esc(who)}</span>`
      + `<span class="qg-st ${cls}">${esc(st)}</span></div>`;
  }).join('');
}

// Живой процент в гостевой строке на каждое 'progress' — без перерисовки списка.
function guestQueueProgress(task) {
  if (!task || !_isGuestTask(task) || _queueTab !== 'guests' || task.status !== 'running') return;
  const cell = document.querySelector(`#queue-guest-list .qg-row[data-id="${task.id}"] .qg-st`);
  if (cell) cell.textContent = Math.max(0, Math.min(100, Math.round(task.progress || 0))) + '%';
}

function renderQueue() {
  const el = document.getElementById('queue-list');
  const empty = document.getElementById('queue-empty');
  if (!el || !empty) return;   // views/queue.html приезжает асинхронно: до его загрузки рисовать нечего (JS-ошибка из отчёта 080)

  // Вкладки показываются только там, где видна хозяйская обвязка (.owner-only);
  // где её прячет CSS (гость, Mini App), гостевые задачи не отделяем — иначе
  // они пропали бы из вида без способа их открыть.
  const tabs = document.getElementById('queue-tabs');
  const gbox = document.getElementById('queue-guest-list');
  if (tabs) tabs.style.display = 'flex';
  const split = !!(tabs && tabs.offsetParent && gbox);
  const guestTasks = split ? S.queue.filter(_isGuestTask) : [];
  const mine = split ? S.queue.filter(tk => !_isGuestTask(tk)) : S.queue;
  if (split) {
    const nEl = document.getElementById('queue-guest-n');
    const active = guestTasks.filter(tk => tk.status === 'queued' || tk.status === 'running').length;
    if (nEl) nEl.textContent = guestTasks.length ? (active ? `${active}/${guestTasks.length}` : String(guestTasks.length)) : '';
    tabs.querySelectorAll('.queue-tab').forEach(b => b.classList.toggle('active', b.dataset.qtab === _queueTab));
    const showGuests = _queueTab === 'guests';
    gbox.style.display = showGuests ? '' : 'none';
    el.style.display = showGuests ? 'none' : '';
    if (showGuests) _renderGuestQueue(guestTasks);
  } else if (gbox) {
    gbox.style.display = 'none';
    el.style.display = '';
  }

  if(!mine.length){ empty.style.display='flex'; el.querySelectorAll('.qi').forEach(n=>n.remove()); if(empty.parentNode!==el) el.appendChild(empty); _queueBadge(mine); return; }
  empty.style.display='none';

  // keep existing items, add/remove as needed
  const existing = new Map([...el.querySelectorAll('.qi')].map(n=>[n.dataset.id,n]));
  const ids = new Set(mine.map(t=>t.id));

  // remove gone — play exit animation instead of instant removal (task 064).
  var goneNodes = [];
  existing.forEach(function(node, id) {
    if (!ids.has(id) && !node.dataset.leaving) goneNodes.push(node);
  });
  if (goneNodes.length && typeof RpQueueExit !== 'undefined') {
    if (goneNodes.length === 1) {
      RpQueueExit.leave(goneNodes[0]);
    } else {
      RpQueueExit.leaveWave(goneNodes);
    }
  } else {
    goneNodes.forEach(function(n) { n.remove(); });
  }

  mine.forEach(task=>{
    // Per-task try/catch: a single malformed task (missing meta etc.) must NOT
    // throw out of forEach and abort the loop — that left every task AFTER it
    // unrendered ("some tasks show, some don't"). Skip the bad one, keep going.
    try {
      if(existing.has(task.id)){
        updateQueueItem(task, existing.get(task.id));
      } else {
        el.appendChild(buildQueueItem(task));
      }
    } catch(e){
      console.error('renderQueue: skipped bad task', task && task.id, e);
    }
  });

  _queueBadge(mine);
  if (typeof renderPcQueueDrawer === 'function') renderPcQueueDrawer();
}

function togglePcQueueDrawer(forceState) {
  const el = document.getElementById('pc-queue-drawer');
  if (!el) return;
  const open = (typeof forceState === 'boolean') ? forceState : !el.classList.contains('open');
  el.classList.toggle('open', open);
  document.body.classList.toggle('pc-qd-open', open);
  el.setAttribute('aria-hidden', open ? 'false' : 'true');
  try { localStorage.setItem('rp-pc-qd-open', open ? '1' : '0'); } catch (_) {}
}

function renderPcQueueDrawer() {
  const list = (typeof S !== 'undefined' && Array.isArray(S.queue)) ? S.queue : [];
  const activeN = list.filter(t => t.status === 'running' || t.status === 'queued').length;
  const tbCnt = document.getElementById('tb-q-count');
  const qdCnt = document.getElementById('pc-qd-cnt');
  if (tbCnt) tbCnt.textContent = String(activeN || list.length);
  if (qdCnt) qdCnt.textContent = String(list.length);

  const box = document.getElementById('pc-qd-list');
  if (!box) return;
  if (!list.length) {
    box.innerHTML = `<div class="pc-qd-empty">${typeof t === 'function' ? esc(t('q.empty')) : ''}</div>`;
    return;
  }
  const ordered = list.slice().reverse().slice(0, 30);
  box.innerHTML = ordered.map(tk => {
    const m = tk.meta || {};
    const title = m.title || tk.url || tk.id || '—';
    const artist = m.artist || (tk.service || '').toUpperCase();
    const art = m.artworkUrl || m.cover || '';
    const pct = Math.max(0, Math.min(100, Number(tk.progress || (tk.status === 'done' ? 100 : 0))));
    const cls = tk.status === 'done' ? 'is-done' : (tk.status === 'error' ? 'is-err' : '');
    const stText = tk.status === 'running' ? `${pct}%` : (tk.status === 'done' ? '✓' : (tk.status === 'error' ? '✗' : '⏳'));
    return `<div class="pc-qd-item ${cls}">` +
      (art ? `<img class="pc-qd-art" src="${esc(art)}" loading="lazy" alt=""/>` : `<div class="pc-qd-art"></div>`) +
      `<div class="pc-qd-meta">` +
        `<div class="pc-qd-name" title="${esc(title)}">${esc(title)}</div>` +
        `<div class="pc-qd-sub"><span>${esc(artist)}</span><span class="pc-qd-q">${esc(tk.quality || tk.service || '')}</span><span>${stText}</span></div>` +
        `<div class="pc-qd-bar"><i style="width:${pct}%"></i></div>` +
      `</div>` +
    `</div>`;
  }).join('');
}

(function _initPcQueueDrawer() {
  try {
    if (window.innerWidth >= 1024 && localStorage.getItem('rp-pc-qd-open') === '1') {
      document.addEventListener('DOMContentLoaded', () => togglePcQueueDrawer(true), { once: true });
    }
  } catch (_) {}
})();

function renderServiceNotice() {
  const cfg = (window.S && S.config) || {};
  const active = !!cfg['service-notice-active'];
  const text = String(cfg['service-notice-text'] || '').trim();
  const existing = document.getElementById('rp-service-notice');
  if (!active || !text) {
    if (existing) existing.remove();
    return;
  }
  const key = 'rp-sn-dismissed:' + text.slice(0, 64);
  try { if (sessionStorage.getItem(key) === '1') { if (existing) existing.remove(); return; } } catch (_) {}
  const main = document.querySelector('.main') || document.querySelector('.app');
  if (!main) return;
  let box = existing;
  if (!box) {
    box = document.createElement('div');
    box.id = 'rp-service-notice';
    box.className = 'rp-service-notice';
    main.insertBefore(box, main.firstChild);
  }
  const btnLbl = String(cfg['service-notice-btn'] || '').trim();
  const btnUrl = String(cfg['service-notice-url'] || '').trim();
  const safeHref = /^https?:\/\//i.test(btnUrl) || btnUrl.startsWith('/') ? btnUrl : '';
  box.innerHTML =
    `<div class="rp-sn-text">📢 ${esc(text)}</div>` +
    (btnLbl && safeHref ? `<a class="rp-sn-btn" href="${esc(safeHref)}" target="_blank" rel="noopener">${esc(btnLbl)}</a>` : '') +
    `<button type="button" class="rp-sn-close" aria-label="Close">✕</button>`;
  const clsBtn = box.querySelector('.rp-sn-close');
  if (clsBtn) clsBtn.onclick = () => {
    try { sessionStorage.setItem(key, '1'); } catch (_) {}
    box.remove();
  };
}
document.addEventListener('DOMContentLoaded', () => setTimeout(renderServiceNotice, 400), { once: true });

// Значок на пункте меню — ожидающие ТВОИ задачи; гостевые считает своя вкладка.
function _queueBadge(list) {
  const pending = list.filter(t=>t.status==='queued').length;
  const badge = document.getElementById('queue-badge');
  if (!badge) return;
  if(pending>0){ badge.textContent=pending; badge.style.display=''; }
  else badge.style.display='none';
}

// Cache of qualities per engine so we don't refetch for every row
const _QUALITIES_BY_ENGINE = {};
async function _qualitiesForEngine(engine) {
  if(!engine) return QUALITIES;
  if(_QUALITIES_BY_ENGINE[engine]) return _QUALITIES_BY_ENGINE[engine];
  try {
    // Ask about the service we were actually given. The old code mapped a
    // handful of known names and sent everything ELSE as 'apple', so a BBC card
    // was offered Apple's ALAC/Atmos list — qualities BBC cannot produce (its
    // engine declares exactly one: MP3 320 from the Sounds stream).
    const qs = await (await fetch(`/api/qualities?service=${encodeURIComponent(engine)}`)).json();
    _QUALITIES_BY_ENGINE[engine] = (Array.isArray(qs) && qs.length) ? localizeQualities(qs) : QUALITIES;
    return _QUALITIES_BY_ENGINE[engine];
  } catch(e) { return QUALITIES; }
}

// Смена языка: кэш качеств по движкам живёт отдельно от QUALITIES, и бейдж
// «AAC-LC 320 · эфир» в карточке очереди переживал перезагрузку страницы только
// потому, что кэш заполнялся уже на новом языке. Перекладываем весь кэш.
function _localizeCachedEngineQualities() {
  Object.keys(_QUALITIES_BY_ENGINE).forEach(e => localizeQualities(_QUALITIES_BY_ENGINE[e]));
}

function _qualityFor(task) {
  // Look up the per-engine quality list first, fall back to the Apple one.
  const list = _QUALITIES_BY_ENGINE[task.engine] || QUALITIES;
  return list.find(x => x.id === task.quality)
      || { color:'#888', label: (task.quality||'—').toUpperCase(), badge:'—', sub:'' };
}

function _tracksDone(task) {
  // Returns {done, total} using the most accurate source available.
  // Prefer engine's actual current/total (when total > 1, i.e. real track counter).
  // Fall back to estimating from progress% × meta.trackCount.
  const metaTotal = (task.meta?.trackCount || task.meta?.totalTracks || 0);
  const isSingle  = task.meta?.type === 'song' || task.meta?.type === 'track';
  const tc = isSingle ? 1 : metaTotal;

  // StreamripMixin: explicit track-completion counter (total=0 sentinel events)
  if ((task._tracksCompleted || 0) > 0) {
    return { done: task._tracksCompleted, total: tc || task._tracksCompleted };
  }

  const engTotal   = task._progTotal   || 0;
  const engCurrent = task._progCurrent || 0;

  // Engine reports actual track N/M (not percentage 0-100)
  if (engTotal > 1 && engTotal !== 100) {
    const total = tc > 1 ? Math.max(tc, engTotal) : engTotal;
    return { done: engCurrent, total };
  }

  // Only percentage known — estimate
  const pct = Math.max(0, Math.min(100, task.progress || 0));
  if (tc > 1) {
    return { done: pct >= 100 ? tc : Math.floor(pct / 100 * tc), total: tc };
  }
  return { done: 0, total: tc };
}

function _renderBlocks(progress, trackCount, color, isRunning, task) {
  const pct = Math.max(0, Math.min(100, progress || 0));
  const tc  = trackCount || 0;

  // Animated raccoon for ANY running task — sits to the LEFT of the bar/blocks.
  const raccoon = isRunning
    ? `<span class="qi-raccoon" style="display:inline-block;animation:qiRaccoonBob .9s ease-in-out infinite;font-size:14px;line-height:1;margin-right:6px;vertical-align:middle">🦝</span>`
    : '';

  // No track count known — raccoon + 6-char filled bar
  if (!tc) {
    if (!isRunning) return `<span style="opacity:.15;font-family:monospace;letter-spacing:0">░░░░░░░░</span>`;
    const filledW = Math.round(pct / 100 * 6);
    return `<span style="display:inline-flex;align-items:center">${raccoon}` +
      `<span style="font-family:monospace;letter-spacing:0">` +
        `<span style="color:${color}">${'█'.repeat(filledW)}</span>` +
        `<span style="opacity:.15">${'░'.repeat(6 - filledW)}</span>` +
      `</span></span>`;
  }

  // Known track count — show real blocks (capped at 20 visually)
  const n = Math.min(tc, 20);
  const { done: doneTracks } = task ? _tracksDone(task) : { done: pct >= 100 ? tc : Math.floor(pct / 100 * tc) };
  const done = Math.min(Math.round(doneTracks / tc * n), n);

  if (pct >= 100)
    return `<span style="color:${color};font-family:monospace;letter-spacing:0">${'█'.repeat(n)}</span>`;

  if (!isRunning)
    return `<span style="opacity:.15;font-family:monospace;letter-spacing:0">${'█'.repeat(n)}</span>`;

  const empty = Math.max(0, n - done - 1);
  let h = `<span style="display:inline-flex;align-items:center">${raccoon}<span style="font-family:monospace;letter-spacing:0">`;
  if (done  > 0) h += `<span style="color:${color}">${'█'.repeat(done)}</span>`;
  h += `<span class="qi-blk-cur" style="color:${color}">█</span>`;
  if (empty > 0) h += `<span style="opacity:.15">${'█'.repeat(empty)}</span>`;
  h += '</span></span>';
  return h;
}

function _blocksInfo(progress, trackCount, task) {
  const pct = Math.max(0, Math.min(100, progress || 0));
  const n   = trackCount || 0;
  if (n > 1) {
    const { done, total } = task ? _tracksDone(task) : { done: pct >= 100 ? n : Math.floor(pct / 100 * n), total: n };
    return `${done}/${total}`;
  }
  return pct > 0 && pct < 100 ? `${Math.round(pct)}%` : '';
}

// Per-task log lines for the queue-tile panel. Guests get a laconic subset
// (milestones only) so raw engine output never reaches them.
function _visibleLog(task) {
  let lines = task.log || [];
  if (_isGuest()) {
    lines = lines.filter(t => _isMilestone({
      level: /ERROR|✗/.test(t) ? 'error' : /WARN|⚠/.test(t) ? 'warn'
           : /✓|Done|Saved/.test(t) ? 'success' : 'stdout',
      text: t,
    }));
  }
  return lines.slice(-20);
}

function _qiStatusChip(task) {
  if(task._awaits_release) return `<span class="qi-st st-partial">⏳ ${t('q.st_awaits')}</span>`;
  if(task.partial || task._partial) return `<span class="qi-st st-partial">⚠ ${t('q.st_partial')}</span>`;
  if(task.status==='running') return `<span class="qi-st st-run"><span class="qi-spinner"></span>${task._retry_count?(t('q.st_refetch')+' '+task._retry_count):(task._auto_retry?t('q.st_refetch'):t('q.st_dl'))}</span>`;
  if(task.status==='done')   return `<span class="qi-st st-done">✓ ${t('q.st_done')}</span>`;
  if(task.status==='error')  return `<span class="qi-st st-err">✗ ${t('q.st_err')}</span>`;
  if(task.status==='paused') return `<span class="qi-st">⏸ ${t('q.st_paused')}</span>`;
  if(task.status==='scheduled') return `<span class="qi-st st-q">⏰ ${ti('q.st_scheduled',{time:_fmtSchedFor(task.scheduled_for)})}</span>`;
  return `<span class="qi-st st-q">${t('q.st_queued')}</span>`;
}

// «scheduled_for» планировщика — UTC ISO («2026-09-20T22:00:00Z»); человеку
// показываем локальное время: сегодня — только часы, иначе и дату.
function _fmtSchedFor(iso) {
  if (!iso) return '—';
  const d = new Date(iso.endsWith('Z') || /[+T].*[+Z]\d{0,4}:?\d{2}$/.test(iso) ? iso : iso + 'Z');
  if (isNaN(d)) return String(iso);
  const hm = d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay ? hm : `${String(d.getDate()).padStart(2,'0')}.${String(d.getMonth()+1).padStart(2,'0')} ${hm}`;
}

// Значки кнопок карточки очереди — свои SVG, а не символы ⬇ 🔗 🎯: на iPhone
// они рисовались цветными эмодзи-плитками («кнопки кривые», 10.11.2026) — тот
// же класс, что глифы мини-плеера 09.11. Цвет — currentColor (= --c кнопки).
var RP_QI_ICO = window.RP_QI_ICO || (window.RP_QI_ICO = {
  dl: '<svg class="qi-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4.5v11M7 11l5 5 5-5M5.5 19.5h13"/></svg>',
  link: '<svg class="qi-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1.2 1.2"/><path d="M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1.2-1.2"/></svg>',
  target: '<svg class="qi-ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4"/><circle cx="12" cy="12" r=".9" fill="currentColor"/></svg>',
});
function buildQueueItem(task) {
  // Kick off a quality-list fetch for this engine so the badge updates
  // automatically on the next render pass.
  if(task.engine && !_QUALITIES_BY_ENGINE[task.engine]) {
    _qualitiesForEngine(task.engine).then(()=>updateQueueItem(task));
  }
  // Мета треков пришла бы с задачей, но восстановленная после перезапуска
  // карточка её не имеет — просим один раз здесь, а не по клику.
  if(typeof qtLoad === 'function' &&
     (task.status === 'running' || task.status === 'queued')) qtLoad(task);
  const q = _qualityFor(task);
  const m = task.meta;
  const el = document.createElement('div');
  const _isPartial = !!(task.partial || task._partial);
  el.className = `qi ${task.status}${_isPartial?' partial':''}`;
  el.dataset.id = task.id;
  el.dataset.st = task.status;
  el.dataset.partial = String(_isPartial);
  el.dataset.tree = (typeof _qtSig === 'function') ? _qtSig(task) : '';
  el.style.setProperty('--qi-p', (task.progress||0) + '%');
  const _isSingleTrack = m?.type === 'song' || m?.type === 'track';
  const trackCount = _isSingleTrack ? 1 : (m?.trackCount || m?.totalTracks || 0);
  const trackInfo  = trackCount > 1 ? ti('q.n_tracks',{n:trackCount}) : (trackCount === 1 ? t('q.one_track') : '');
  const hasMeta    = m && (m.title || m.artist);
  const typeLabel  = _typeLabel(m);
  const durInfo    = (m && m.duration && ['soundcloud','bbc'].includes(m.service)) ? _scDur(m.duration) : '';
  // «Исполнитель — Название», как принято у нас (владелец 25.09: «сначала
  // трек, потом артист — через жопу»). Артист уходит в заголовок, во второй
  // половине строки остаются год, лейбл, тип и число треков.
  const _qiHead = (m?.artist && m?.title) ? `${m.artist} — ${m.title}`
                : (m?.title || _titleFromUrl(task.url));
  const artistLine = hasMeta
    ? [(m.title ? '' : (m.artist || '—')), m.year, m.label, typeLabel, trackInfo, durInfo].filter(Boolean).join(' · ')
    : (m?.meta_error ? `⚠ ${m.meta_error}` : (m?.enriched ? '' : t('q.meta_loading')));
  const logLines   = (task.log || []).slice(-20);
  const logHtml    = logLines.map(l => {
    const lvl = /ERROR|✗/.test(l) ? 'error' : /WARN|⚠/.test(l) ? 'warn' : /✓|Done|Saved/.test(l) ? 'success' : /INFO|STEP/.test(l) ? 'info' : 'stdout';
    return `<div class="ll-${lvl}">${esc(l)}</div>`;
  }).join('');
  // ── compact-row state: progress, count, status chip, actions ──
  const _pct      = Math.max(0, Math.min(100, task.progress||0));
  const _partial  = task.partial || task._partial;
  const _got      = task.got || task._got || (task._files?.length) || 0;
  const _tdone    = trackCount > 1 ? _tracksDone(task).done : 0;
  const _countTxt = _partial ? `${_got||_tdone}/${trackCount}`
                  : trackCount > 1 ? `${_tdone}/${trackCount}`
                  : (_pct>0 && _pct<100 ? `${Math.round(_pct)}%` : '');
  const _showBar  = task.status==='running' || task.status==='queued';
  const _st       = _qiStatusChip(task);
  const _acts =
    (task.service==='spotify' ? `<button class="dl-action-btn" onclick="isrcUpgrade('${task.id}')" title="🎯 ${t('q.isrc_upgrade')}" style="--c:#c084f5">${RP_QI_ICO.target}</button>` : '') +
    // Прямое скачивание НА УСТРОЙСТВО (трек → файл, альбом → zip). Отдаётся
    // стримом в браузер гостя через /api/download-file. На больших альбомах
    // через serveo-туннель упрётся в лимит — для них рядом есть 🔗 (gofile).
    // Qobuz — особый случай: байты летят с CDN Qobuz ПРЯМО в браузер гостя
    // (qobuz_direct.js), мимо нашего сервера/туннеля; теги+обложку браузер
    // вшивает сам (бит-в-бит). Лимита туннеля тут нет даже на больших альбомах.
    // Deezer тут НЕ особый случай: с 11.2026 его CDN (cdnt-stream / f-cdnt-stream
    // .dzcdn.net) отдаёт Access-Control-Allow-Origin только www.deezer.com, и
    // браузер падал «Load failed». Файл на сервере уже лежит — отдаём его штатно.
    (task.status==='done' ? (task.service==='qobuz'
      ? `<button class="dl-action-btn dl-btn" onclick="qobuzDownloadFromTask('${task.id}')" title="${t('q.download_device')}" style="--c:#3ecfaa">${RP_QI_ICO.dl}${(task._dl_file||0)>0?`<span class="dl-cnt">${task._dl_file}</span>`:''}</button>`
      : trackCount>1
      ? `<button class="dl-action-btn dl-zip-btn" onclick="downloadTaskZip('${task.id}')" title="${t('q.download_device')}" style="--c:#3ecfaa">${RP_QI_ICO.dl}${(task._dl_zip||0)>0?`<span class="dl-cnt">${task._dl_zip}</span>`:''}</button>`
      : `<button class="dl-action-btn dl-btn" onclick="downloadTask('${task.id}')" title="${t('q.download_device')}" style="--c:#3ecfaa">${RP_QI_ICO.dl}${(task._dl_file||0)>0?`<span class="dl-cnt">${task._dl_file}</span>`:''}</button>`) : '') +
    (task.status==='done' ? `<button class="dl-action-btn dl-cloud-btn" onclick="uploadToCloud('${task.id}',this)" title="${t('q.gofile')}" style="--c:#f0a050">${RP_QI_ICO.link}${(task._dl_gofile||0)>0?`<span class="dl-cnt">${task._dl_gofile}</span>`:''}</button>` : '') +
    ((task.status==='error'||task.status==='cancelled'||_partial) ? `<button class="dl-action-btn" onclick="retryTask('${task.id}')" title="↺ ${t('q.retry_missing')}" style="--c:#ffd60a">↺</button>` : '');

  // Кнопки действий (qi-actions) идут справа от строки, у крестика: владелец
  // просил «крестики справа от трека, а не снизу». Селектор
  // .qi .qi-actions .dl-cloud-btn в player_lib.js ищет по потомкам, так что
  // смена уровня вложенности его не задевает. Держать здесь пояснение
  // HTML-комментарием нельзя: внутри шаблонной строки это уже не комментарий,
  // а текст — он уезжает в DOM каждого ряда и взрывается на обратных кавычках
  // (08.08.2026 очередь перестала рисоваться целиком).
  el.innerHTML = `
    <div class="qi-art">${(m?.artworkUrl||m?.cover)?`<img src="${esc(_qiCoverThumb(m.artworkUrl||m.cover))}" data-cover data-lightbox data-lightbox-src="${esc(m.artworkUrl||m.cover)}" onload="this.classList.add('loaded')" style="cursor:zoom-in" loading="lazy"/>`:'🎵'}</div>
    <div class="qi-body">
      <div class="qi-l1">
        <span class="qi-title">${esc(_qiHead)}</span>
        ${artistLine?`<span class="qi-artist">· ${esc(artistLine)}</span>`:''}
      </div>
      <div class="qi-l2">
        <span class="qi-badge" style="background:${q.color}22;color:${q.color}">${esc(q.label)}</span>
        ${_showBar?`<div class="qi-prog-wrap"><div class="qi-prog-bar" style="width:${_pct}%;background:${q.color}"></div></div>`:''}
        ${_countTxt?`<span class="qi-count">${_countTxt}</span>`:''}
        ${_st}
        ${logLines.length?`<button class="qi-log-toggle" onclick="toggleTaskLog('${task.id}',this)" title="${t('q.show_log')}">▶${logLines.length}</button>`:''}
        ${typeof qtToggleBtn === 'function' ? qtToggleBtn(task) : ''}
      </div>
      ${typeof qtPanel === 'function' ? qtPanel(task) : ''}
      ${logLines.length?`<div class="qi-log-panel" id="qi-log-${task.id}">${logHtml}</div>`:''}
    </div>
    <div class="qi-actions">${_acts}</div>
    <button class="qi-close owner-only" onclick="removeTask('${task.id}')" title="${t('q.remove')}">✕</button>
  `;
  return el;
}

async function coderMix(taskId) {
  let p;
  try { p = await api('POST','/api/coder/preview',{task_id:taskId}); }
  catch(e){ toast('Ripster Coder: '+e.message,'var(--red)'); return; }
  if(!p || !p.ok){ toast('Ripster Coder: '+((p&&p.detail)||t('cd.failed')),'var(--red)'); return; }

  const warn = p.lossless ? '' :
    `<div style="margin:8px 0;padding:8px 10px;background:rgba(255,85,0,.12);border:1px solid rgba(255,85,0,.35);border-radius:8px;font-size:11px;color:#ff7a3d;line-height:1.4">
      ${ti('cd.lossy_warn',{codec:escapeHtml(p.codec||p.source_ext||'?')})}</div>`;

  const ov = document.createElement('div');
  ov.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:9999;display:flex;align-items:center;justify-content:center';
  ov.innerHTML = `
    <div style="background:var(--panel,#1a1a1f);border:1px solid #ffffff18;border-radius:14px;padding:18px 20px;width:min(440px,92vw);box-shadow:0 20px 60px #000a">
      <div style="font-size:15px;font-weight:700;color:#c9a0ff;margin-bottom:2px">🎚 Ripster Coder</div>
      <div style="font-size:11px;color:#888;margin-bottom:12px">${ti('cd.mix_desc',{n:p.count})} → <code>${escapeHtml(p.out_dir)}</code></div>
      <label style="font-size:11px;color:#aaa">${t('cd.out_name')}</label>
      <input id="coder-name" value="${escapeHtml(p.name||'')}" style="width:100%;margin:4px 0 10px;padding:8px 10px;border-radius:8px;border:1px solid #ffffff22;background:#0e0e12;color:#eee;font-size:13px">
      ${warn}
      <label style="font-size:11px;color:#aaa">${t('cd.mix_fmt')}</label>
      <select id="coder-fmt" style="width:100%;margin:4px 0 14px;padding:8px 10px;border-radius:8px;border:1px solid #ffffff22;background:#0e0e12;color:#eee;font-size:13px">
        <option value="source"${p.lossless?' selected':''}>${t('cd.fmt_source')}</option>
        <option value="flac">FLAC — lossless</option>
        <option value="alac">ALAC — Apple Lossless (.m4a)</option>
        <option value="mp3"${!p.lossless?' selected':''}>MP3 320</option>
      </select>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button id="coder-cancel" style="padding:8px 14px;border-radius:8px;border:1px solid #ffffff22;background:transparent;color:#aaa;cursor:pointer">${t('s.cancel')}</button>
        <button id="coder-go" style="padding:8px 16px;border-radius:8px;border:none;background:#7c5cff;color:#fff;font-weight:600;cursor:pointer">${t('cd.mix_btn')}</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.addEventListener('click', e => { if(e.target===ov) close(); });
  ov.querySelector('#coder-cancel').onclick = close;
  ov.querySelector('#coder-go').onclick = async () => {
    const name = ov.querySelector('#coder-name').value.trim();
    const fmt  = ov.querySelector('#coder-fmt').value;
    const go = ov.querySelector('#coder-go');
    go.disabled = true; go.textContent = t('cd.mixing');
    try {
      const r = await api('POST','/api/coder/mix',{task_id:taskId,name,fmt});
      if(r && r.ok){
        toast(t('svc.coder_done')+r.name, 'var(--green)', (r.warning||(t('cd.cue_out')+r.out_dir)));
        close();
      } else { throw new Error((r&&r.detail)||t('t.error')); }
    } catch(e){
      go.disabled = false; go.textContent = t('cd.mix_btn');
      toast('Ripster Coder: '+e.message,'var(--red)');
    }
  };
}

