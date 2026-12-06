// ======================================================================
// Service detection in URL bar
// Extracted from app.js (mechanical split — same global functions, no behaviour
// change). Loaded AFTER app.js in index.html, so it sees S/api/toast/etc.
// ======================================================================

// ── Service detection in URL bar ─────────────────────────────────
const SVC_COLORS = {apple:'#fc3c44',qobuz:'#1b68d3',deezer:'#a238ff',tidal:'#00d4b3',spotify:'#1db954',soundcloud:'#ff5500',beatport:'#a6ce39',yandex:'#ffcc00',jiosaavn:'#2bc5b4',youtube:'#ff0000'};
const SVC_LABELS = {
  apple:      '🍎 Apple Music',
  qobuz:      '🎼 Qobuz',
  deezer:     '🎵 Deezer',
  tidal:      '🌊 Tidal',
  spotify:    '🟢 Spotify',
  soundcloud: '🎵 SoundCloud',
  beatport:   '🟣 Beatport',
  jiosaavn:   '🇮🇳 JioSaavn',
  yandex:     '🟡 Yandex Music',
  youtube:    '▶️ YouTube',
};

// Чистое определение сервиса по ссылке — БЕЗ трогания разметки. Отдельно от
// detectUrlService затем, что то же знание требовалось другим вкладкам, и они
// заводили свои перечни: у Раскопок он знал шесть сервисов из десяти, и клик по
// находке с Beatport/Яндекса уходил в плеер без имени сервиса. Зеркало этой
// функции на бэкенде — service_layer.detect_service.
function svcFromUrl(val) {
  val = String(val || '');
  if(val.includes('music.apple.com'))      return 'apple';
  if(val.includes('qobuz.com'))            return 'qobuz';
  if(val.includes('deezer.com'))           return 'deezer';
  if(val.includes('deezer.page'))          return 'deezer';
  if(val.includes('tidal.com'))            return 'tidal';
  if(val.includes('soundcloud.com'))       return 'soundcloud';
  if(val.includes('spotify.com'))          return 'spotify';
  if(val.includes('beatport.com'))         return 'beatport';
  if(val.includes('jiosaavn.com'))         return 'jiosaavn';
  if(val.includes('music.yandex.'))        return 'yandex';
  if(val.includes('bbc.co.uk'))            return 'bbc';
  // Зеркало service_layer.detect_service: музыкальная витрина — тот же движок,
  // но проверяем раньше общего хоста, чтобы правило читалось.
  if(val.includes('music.youtube.'))       return 'youtube';
  if(val.includes('youtube.com') || val.includes('youtu.be')) return 'youtube';
  return '';
}

function detectUrlService(val) {
  const svc = svcFromUrl(val);

  const dot = document.getElementById('url-svc-dot');
  const lbl = document.getElementById('url-svc-label');
  if(dot) dot.style.background = svc ? (SVC_COLORS[svc]||'var(--muted)') : 'var(--muted)';
  if(lbl) {
    let label = SVC_LABELS[svc] || svc || (val.startsWith('http') ? t('u.unknown_svc') : '');
    if(svc === 'spotify') {
      const spEng = (S.config && S.config['spotify-engine']) || 'convert';
      label = (spEng === 'orpheus_spotify') ? '🟢 Spotify → OrpheusDL' : '🟢 Spotify — ' + t('u.will_convert');
    }
    lbl.textContent = label;
  }

  // Swap quality selector to match the pasted service
  if(svc) updateQualitySelector(svc);
}

// Service pill switcher — updates active service context (for quality list etc)
const SVC_BTN_COLS = {apple:'var(--red)',qobuz:'#1b68d3',deezer:'#a238ff',tidal:'#00d4b3',beatport:'#01f49c'};
function setActiveService(svc, btn) {
  // Style all buttons
  document.querySelectorAll('.svc-btn').forEach(b=>{
    b.style.background='transparent'; b.style.color='var(--muted)';
  });
  if(btn){ btn.style.background=SVC_BTN_COLS[svc]||'var(--red)'; btn.style.color='#fff'; }

  // Update URL bar placeholder
  const inp = document.getElementById('url-input');
  const placeholders = {
    apple:  ti('u.ph_svc',{svc:'Apple Music',types:'album, song, playlist, artist'}),
    qobuz:  ti('u.ph_svc',{svc:'Qobuz',types:'album, track, playlist'}),
    deezer: ti('u.ph_svc',{svc:'Deezer',types:'album, track, playlist, artist'}),
    tidal:  ti('u.ph_svc',{svc:'Tidal',types:'album, track, playlist'}),
  };
  if(inp) inp.placeholder = placeholders[svc] || t('u.ph_generic');

  // Update dot color
  const dot = document.getElementById('url-svc-dot');
  if(dot) dot.style.background = SVC_BTN_COLS[svc]||'var(--red)';

  // For Apple: also update engine (show engine-specific quality)
  // For others: quality list from their own qualities
  S._activeSvc = svc;
  if(svc === 'apple') {
    // switch engine quality back
  }
}

function detectSpotifyInUrl(val) {
  // If user pastes a Spotify link in the main URL bar, offer to convert
  if(val && val.includes('spotify.com')) {
    toast(t('u.sp_hint'), 'var(--green,#1db954)');
  }
}
// ══ SETTINGS TABS ════════════════════════════════════════════════
// Сворачиваемые блоки «Дополнительно» (класс .block.coll): клик по заголовку
// разворачивает/сворачивает. help-q внутри заголовка сам делает stopPropagation,
// так что «?» не триггерит сворачивание. DOM не трогаем — только класс .coll-open.
document.addEventListener('click', function(e){
  const title = e.target.closest && e.target.closest('.block.coll > .block-title');
  if(!title) return;
  title.parentElement.classList.toggle('coll-open');
});

function _syncSettingsHub() {
  const th = document.documentElement.dataset.theme || (S.config && S.config['ui-theme']) || 'dark';
  document.querySelectorAll('#hub-theme-row .set-theme-dot').forEach(b => {
    b.classList.toggle('is-on', b.dataset.theme === th);
  });
  const sk = (typeof getSkin === 'function') ? getSkin() : (document.documentElement.dataset.skin || 'classic');
  document.querySelectorAll('#hub-skin-seg button').forEach(b => {
    b.classList.toggle('is-on', b.dataset.skin === sk);
  });
  const f = (S.config && S.config['ui-font']) || localStorage.getItem('amd-font') || 'system';
  const fsel = document.getElementById('hub-font-sel');
  if (fsel) fsel.value = f;
  const dv = document.getElementById('hub-design-val');
  if (dv) dv.textContent = (S.config && S.config['ui-design']) || document.documentElement.dataset.design || 'Classic';
  const fpv = document.getElementById('hub-fp-val');
  if (fpv && typeof getFpStyle === 'function') {
    const s = getFpStyle();
    fpv.textContent = s === 'apple' ? (typeof t === 'function' ? t('pset.fp_style_apple') : 'Pure Minimal') : (s === 'fullbleed' ? (typeof t === 'function' ? t('pset.fp_style_fullbleed') : 'Full-Bleed') : 'Classic');
  }
}

const _STAB_LABELS = {
  global: 'Общие', files: 'Файлы и папки', player: 'Плеер',
  apple: 'Apple Music', qobuz: 'Qobuz', deezer: 'Deezer', tidal: 'Tidal',
  spotify: 'Spotify', soundcloud: 'SoundCloud', beatport: 'Beatport',
  jiosaavn: 'JioSaavn', yandex: 'Яндекс.Музыка',
  digs: 'Раскопки', releases: 'Релизы', about: 'О сервисе',
};

function showStab(id, btn) {
  document.querySelectorAll('.stab-panel').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.stab').forEach(b=>b.classList.remove('active'));
  const backBtn = document.getElementById('settings-back-btn');
  const titleEl = document.getElementById('settings-view-title');
  const subEl = document.getElementById('settings-sub-title');
  if (backBtn) backBtn.style.display = (id === 'hub') ? 'none' : 'inline-flex';
  if (titleEl) titleEl.style.display = (id === 'hub') ? '' : 'none';
  if (subEl) {
    subEl.style.display = (id === 'hub') ? 'none' : '';
    subEl.textContent = _STAB_LABELS[id] || id;
  }
  if(id==='hub') {
    const el=document.getElementById('stab-hub'); if(el) el.classList.add('active');
    _syncSettingsHub();
  } else if(id==='global') {
    const el=document.getElementById('stab-global'); if(el) el.classList.add('active');
  } else {
    const el=document.getElementById('stab-'+id); if(el) el.classList.add('active');
    // «Файлы» (бывш. stab-global-shared) держит сетку цветов сервисов — рисуем её здесь.
    if(id==='files') { try { renderSvcColorGrid?.(); } catch {} }
    // Блок аудиодвижка спрашивает устройства у сервера, поэтому наполняется
    // при ОТКРЫТИИ вкладки, а не при загрузке страницы: иначе список тянулся
    // бы у каждого, кто в настройки даже не заходил.
    if(id==='player') { try { audioEngineInit?.(); } catch {} }
  }
  if(btn) btn.classList.add('active');
  const vb = document.querySelector('#view-settings .view-body');
  if(vb) vb.scrollTop = 0;
  // Spotify tab → live token auto-sync log (extension pushes); stop polling elsewhere.
  try { if(id==='spotify') startSpotifyTokenPoll?.(); else stopSpotifyTokenPoll?.(); } catch {}
  // Repopulate fields of newly visible tab from S.config
  const c = S.config||{};
  if(id==='deezer')  {
    _setSecret('s-deezer-arl', c['deezer-arl']); setVal('s-deezer-qual',c['deezer-quality']||'flac'); setVal('s-deezer-path',c['deezer-save-path']||'');
    if(c['deezer-arl']) testAuth('deezer');
    try { loadDeezerAccounts?.(); } catch {}
  }
  if(id==='qobuz')   {
    setVal('s-qobuz-userid',c['qobuz-user-id']||''); _setSecret('s-qobuz-authtok',c['qobuz-auth-token']); setVal('s-qobuz-email',c['qobuz-email']||''); _setSecret('s-qobuz-pass',c['qobuz-password']); setVal('s-qobuz-appid',c['qobuz-app-id']||''); setVal('s-qobuz-secrets',c['qobuz-secrets']||''); setVal('s-qobuz-qual',c['qobuz-quality']||'7'); setVal('s-qobuz-path',c['qobuz-save-path']||'');
    if(c['qobuz-auth-token'] || (c['qobuz-email'] && c['qobuz-password'])) testAuth('qobuz');
    try { loadQobuzAccounts?.(); } catch {}
  }
  if(id==='tidal')   {
    _setSecret('s-tidal-token',c['tidal-token']); _setSecret('s-tidal-refresh',c['tidal-refresh']); setVal('s-tidal-userid',c['tidal-user-id']||''); setVal('s-tidal-country',c['tidal-country']||'US'); setVal('s-tidal-expiry',c['tidal-token-expiry']||''); setVal('s-tidal-qual',c['tidal-quality']||'lossless'); setVal('s-tidal-path',c['tidal-save-path']||'');
    if(c['tidal-token']) testAuth('tidal');
    loadTokenExpiry('tidal');
    try { loadTidalAccounts?.(); } catch {}
  }
  if(id==='spotify') { setVal('s-sp-cid',c['spotify-client-id']||''); setVal('s-sp-csecret',c['spotify-client-secret']||''); _setSecret('s-sp-dc',c['spotify-sp-dc']); _setSecret('s-sp-radar-dc',c['spotify-radar-sp-dc']); setVal('s-sp-radar-cid',c['spotify-radar-client-id']||''); _setSecret('s-sp-radar-csecret',c['spotify-radar-client-secret']); setVal('s-orp-path',c['orpheus-save-path']||''); setChk('s-orp-mp3',c['orpheus-convert-mp3']===true); setVal('s-orp-quality',c['orpheus-quality']||'hifi'); _renderSpotifySavedTarget(); loadSpotifyStatus(); loadOrpheusStatus(); loadSpotifyRadarStatus?.(); loadSpotifyAccounts?.(); testAuth('spotify'); }
  if(id==='digs') {
    setVal('s-dg-shape',   c['digs-shape']   || 'circle');
    setVal('s-dg-size',    String(c['digs-size'] || 44));
    setVal('s-dg-bg',      c['digs-bg']      || 'earth');
    setVal('s-dg-density', c['digs-density'] || 'normal');
    setVal('s-dg-motion',  c['digs-motion']  || 'full');
    setVal('s-dg-click',   c['digs-click']   || 'play');
    setVal('s-dg-dbl',     c['digs-dblclick']|| 'bubbles');
    const fd = document.getElementById('s-dg-forgot');
    if(fd) fd.value = c['digs-forgotten-days'] || 45;
    setChk('s-dg-covers', c['digs-covers'] !== false);
    setChk('s-dg-coon',   c['digs-coon']   !== false);
    try { digsBuildSettingChips?.(); } catch(e) {}
  }
  if(id==='apple')   {
    updateEngineUI(c['engine']||'zhaarey');
    setVal('s-wrapper-email',c['wrapper-apple-id']||'');
    setVal('s-wrapper-pass',c['wrapper-password']||'');
    const wm = c['wrapper-mode'] || 'docker-remote';
    const radio = document.querySelector(`input[name="wrapper-mode"][value="${wm}"]`);
    if(radio) radio.checked = true;
    _applyWrapperModeUI(wm, null);
    refreshAppleAuthStatus();
    loadWrapperSessionStatus();
    if(c['media-user-token'] && c['authorization-token']) testAuth('apple');
    try { loadAppleAccounts?.(); } catch {}
  }
  if(id==='soundcloud') { setVal('s-sc-path', c['soundcloud-save-path']||''); setVal('s-sc-oauth', c['soundcloud-oauth-token']||''); setVal('s-sc-wvd-wrapper', c['sc-widevine-wrapper-url']||''); setChk('s-sc-isrc-fallback', !!c['sc-isrc-fallback']); if(c['soundcloud-oauth-token']) testAuth('soundcloud'); scEngineCheck(); try { _scCheckWvd?.(); _scCheckWvdWrapper?.(); loadSoundcloudAccounts?.(); } catch {} }
  if(id==='beatport') {
    setVal('s-bp-user', c['beatport-username']||'');
    setVal('s-bp-pass', c['beatport-password']||'');
    setVal('s-bp-path', c['beatport-save-path']||'');
    const bpq = document.getElementById('s-bp-quality');
    if(bpq) bpq.value = c['beatport-quality']||'hifi';
    loadBeatportStatus();
    if(c['beatport-username'] && c['beatport-password']) testAuth('beatport');
  }
  if(id==='jiosaavn') {
    const jq = document.getElementById('s-js-quality');
    if(jq) jq.value = c['jiosaavn-quality']||'high';
    setVal('s-js-path', c['jiosaavn-save-path']||'');
    loadJiosaavnStatus();
  }
  if(id==='yandex') {
    _setSecret('s-yandex-token', c['yandex-token']);
    setVal('s-yandex-qual', c['yandex-quality']||'flac');
    setVal('s-yandex-path', c['yandex-save-path']||'');
    try { loadYandexAccounts?.(); } catch {}
  }
  if(id==='admin') {
    loadAdminLinks();
    loadRemoteStatus();
    loadTunnelStatus();
  }
  if(id==='bot') loadBotConfig();
  if(id==='global')  {
    loadAuthStatus();
    pairFillHint();
    setChk('s-queue-autostart', c['queue-autostart']!==false);
    if (window.RpQueueTidy) RpQueueTidy.fill(c);
    setChk('s-notify-on-done', !!c['notify-on-done']);
    // Release toasts default ON — the point of a watchlist is being told.
    setChk('s-notify-on-release', c['notify-on-release'] !== false);
    // NZ-Friday pass is opt-in (default OFF) — the user decides.
    setChk('s-watchlist-nz-early', c['watchlist-nz-early'] === true || c['watchlist-nz-early'] === 'true');
    setChk('s-voice-wake', c['voice-wakeword-enot'] === true || c['voice-wakeword-enot'] === 'true');
    loadWlNzStatus();
    setChk('s-minimize-to-tray', c['minimize-to-tray']!==false);
    const _mz = document.getElementById('s-minimize-to');
    if(_mz) _mz.value = (c['minimize-to'] === 'tray') ? 'tray' : 'taskbar';
    const mp = +(c['max-parallel'] || 1);
    const sl = document.getElementById('s-max-parallel');
    const vl = document.getElementById('s-max-parallel-val');
    if(sl) sl.value = mp;
    if(vl) vl.textContent = mp;
  }
}

// Watchlist NZ-early: which services really have an NZ account (read by the
// server from measured account countries, not a fixed list) + next NZ pass.
async function loadWlNzStatus() {
  const el = document.getElementById('s-wl-nz-status');
  if (!el) return;
  let r;
  try { r = await api('GET', '/api/watchlist/nz-status'); } catch (_) { el.textContent = ''; return; }
  if (!r) return;
  const svcName = s => ({tidal:'Tidal', qobuz:'Qobuz', deezer:'Deezer', apple:'Apple Music'}[s] || s);
  const have = (r.accounts || []).map(a => svcName(a.service) + (a.via === 'amd-region-rotation' ? ' (AMD)' : '')).join(', ');
  const parts = [];
  parts.push(have ? ti('s.wl_nz_have', {list: have}) : t('s.wl_nz_none'));
  if ((r.missing || []).length) parts.push(ti('s.wl_nz_missing', {list: r.missing.map(svcName).join(', ')}));
  if (r.enabled && r.next_nz) {
    const d = new Date(r.next_nz);
    if (!isNaN(d)) parts.push(ti('s.wl_nz_next', {when: d.toLocaleString([], {weekday:'short', day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'})}));
  }
  el.textContent = parts.join(' · ');
}

// ══ BOT CONFIG TAB ════════════════════════════════════════════════════
// Reads/writes tgbot/config.json via /api/admin/bot-config so the bot token,
// owner id, local Bot API, cache channel etc. are edited from the UI instead of
// hand-editing the file (TASKS #12). Secrets (bot_token/api_hash) are never sent
// back from the server — only a "set" flag — and a blank secret field leaves the
// stored value untouched.
async function loadBotConfig(){
  const setSet = (elId, on) => { const e=document.getElementById(elId); if(e){ e.textContent = on ? t('prot.set') : t('prot.not_set'); e.style.color = on ? 'var(--green)' : 'var(--muted)'; } };
  try {
    const c = await api('GET','/api/admin/bot-config');
    setVal('b-owner-id',        c['owner_id'] ?? '');
    setVal('b-api-id',          c['api_id'] ?? '');
    setVal('b-local-api',       c['local_bot_api'] ?? '');
    setVal('b-max-upload',      c['max_upload_mb'] ?? '');
    setVal('b-cache-id',        c['cache_channel_id'] ?? '');
    setVal('b-cache-link',      c['cache_channel_link'] ?? '');
    setVal('b-backend-url',     c['backend_url'] ?? '');
    setVal('b-default-quality', c['default_quality'] ?? '');
    // Secrets: never populate the input, just show whether one is stored.
    const tok=document.getElementById('b-bot-token'); if(tok) tok.value='';
    const ah =document.getElementById('b-api-hash');  if(ah)  ah.value='';
    setSet('bot-token-set',   c['bot_token_set']);
    setSet('bot-apihash-set', c['api_hash_set']);
  } catch(e) {
    const s=document.getElementById('bot-config-status');
    if(s){ s.textContent=t('err.generic')+': '+e.message; s.style.color='var(--red)'; }
  }
}

async function saveBotConfig(){
  const s = document.getElementById('bot-config-status');
  const v = id => (document.getElementById(id)?.value ?? '').trim();
  // Non-secret fields are pre-filled by loadBotConfig, so they carry the current
  // value unless the user changed them. Blank secrets are skipped server-side.
  const body = {
    bot_token:          v('b-bot-token'),
    owner_id:           v('b-owner-id'),
    api_id:             v('b-api-id'),
    api_hash:           v('b-api-hash'),
    local_bot_api:      v('b-local-api'),
    max_upload_mb:      v('b-max-upload'),
    cache_channel_id:   v('b-cache-id'),
    cache_channel_link: v('b-cache-link'),
    backend_url:        v('b-backend-url'),
    default_quality:    v('b-default-quality'),
  };
  if(s){ s.textContent='…'; s.style.color='var(--muted)'; }
  try {
    const r = await api('POST','/api/admin/bot-config', body);
    const n = (r.changed||[]).length;
    let msg = n ? `${t('prot.saved')} (${n})` : t('prot.no_changes');
    if(r.restart_required) msg += t('prot.bot_restart');
    if(s){ s.textContent=msg; s.style.color = r.restart_required ? 'var(--orange)' : 'var(--green)'; }
    try { toast(msg, r.restart_required ? 'var(--orange)' : 'var(--green)'); } catch {}
    loadBotConfig();
  } catch(e) {
    if(s){ s.textContent=t('err.generic')+': '+e.message; s.style.color='var(--red)'; }
    try { toast('✗ '+e.message, 'var(--red)'); } catch {}
  }
}

// ══ APP AUTH ══════════════════════════════════════════════════════
async function loadAuthStatus(){
  const st = document.getElementById('sec-status');
  const curWrap = document.getElementById('sec-current-wrap');
  const logoutBtn = document.getElementById('sec-logout-btn');
  try {
    const r = await fetch('/api/auth-status');
    const d = await r.json();
    if(d.enabled) {
      if(st) { st.innerHTML = t('prot.on_html'); st.style.background = 'rgba(62,207,170,.08)'; }
      if(curWrap) curWrap.style.display = '';
      if(logoutBtn) logoutBtn.style.display = '';
    } else {
      if(st) { st.innerHTML = t('prot.off_html'); st.style.background = 'rgba(255,255,255,.04)'; }
      if(curWrap) curWrap.style.display = 'none';
      if(logoutBtn) logoutBtn.style.display = 'none';
    }
  } catch(e) {
    if(st) st.textContent = t('ui.err_pfx')+e.message;
  }
}

async function saveAppPassword(){
  const newPw = document.getElementById('sec-new')?.value || '';
  const curPw = document.getElementById('sec-current')?.value || '';
  const msgEl = document.getElementById('sec-msg');
  if(msgEl) { msgEl.textContent = t('prot.saving'); msgEl.style.color = 'var(--muted)'; }
  try {
    const r = await fetch('/api/set-password', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({password: newPw, current: curPw}),
    });
    const d = await r.json().catch(()=>({}));
    if(!r.ok) {
      if(msgEl) { msgEl.textContent = d.detail || t('ui.err_pfx')+r.status; msgEl.style.color = 'var(--red)'; }
      if(r.status === 401) {
        const curWrap = document.getElementById('sec-current-wrap');
        if(curWrap) curWrap.style.display = '';
      }
      return;
    }
    if(msgEl) { msgEl.textContent = d.auth_enabled ? t('prot.pw_set') : t('prot.off_done'); msgEl.style.color = 'var(--green)'; }
    document.getElementById('sec-new').value = '';
    document.getElementById('sec-current').value = '';
    loadAuthStatus();
  } catch(e) {
    if(msgEl) { msgEl.textContent = t('ui.net_err_pfx')+e.message; msgEl.style.color = 'var(--red)'; }
  }
}

async function logoutApp(){
  await fetch('/api/logout', {method:'POST'}).catch(()=>{});
  location.href = '/login';
}

// ── Сопряжение с телефоном ──────────────────────────────────────────────
async function pairStart(){
  const codeEl=document.getElementById('pair-code');
  const ttlEl=document.getElementById('pair-code-ttl');
  const msgEl=document.getElementById('pair-msg');
  if(msgEl){ msgEl.textContent=''; }
  try{
    const r=await fetch('/api/pair/start',{method:'POST'});
    const d=await r.json().catch(()=>({}));
    if(!r.ok){
      if(msgEl){ msgEl.textContent=(d.detail||d.error||('HTTP '+r.status)); msgEl.style.color='var(--red)'; }
      return;
    }
    if(codeEl) codeEl.textContent=d.code;
    let left=(d.expires_in||300);
    if(window._pairTtlTimer) clearInterval(window._pairTtlTimer);
    const tick=()=>{
      if(!ttlEl) return;
      if(left<=0){ ttlEl.textContent=t('s.pair_expired'); if(codeEl) codeEl.textContent='— — —'; clearInterval(window._pairTtlTimer); return; }
      const m=Math.floor(left/60), s=(''+(left%60)).padStart(2,'0');
      ttlEl.textContent=t('s.pair_valid')+' '+m+':'+s; left--;
    };
    tick(); window._pairTtlTimer=setInterval(tick,1000);
  }catch(e){ if(msgEl){ msgEl.textContent=t('ui.net_err_pfx')+e.message; msgEl.style.color='var(--red)'; } }
}

// Отдача учёток — НЕ общий переключатель на все телефоны: право разбирается по
// каждому устройству, и по умолчанию оно выключено (24.09.2026). Прежний
// глобальный тумблер отсутствовал в интерфейсе вовсе, поэтому телефон забирал
// учётки владельца, которые он никогда не включал.
async function pairShareDevice(devId,on,el){
  const msgEl=document.getElementById('pair-msg');
  const revert=()=>{ if(el) el.checked=!on; };
  if(on && !confirm(t('s.pair_share_warn'))) { revert(); return; }
  try{
    const r=await fetch('/api/pair/share',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device_id:devId,enabled:!!on})});
    const d=await r.json().catch(()=>({}));
    if(!r.ok){
      revert();   // сервер отказал — тумблер не имеет права остаться в том положении, которого нет
      if(msgEl){ msgEl.textContent=(d.detail||d.error||('HTTP '+r.status)); msgEl.style.color='var(--red)'; }
      return;
    }
    const dev=(window._pairDevices||[]).find(x=>x.device_id===devId);
    if(dev) dev.share_credentials=!!d.share_credentials;
    if(msgEl){
      msgEl.textContent = on ? t('s.pair_share_on_dev') : t('s.pair_share_off_dev');
      msgEl.style.color  = on ? 'var(--orange)' : 'var(--green)';
    }
    pairRenderDevices();
  }catch(e){ if(msgEl){ msgEl.textContent=t('ui.net_err_pfx')+e.message; msgEl.style.color='var(--red)'; } revert(); }
}

function _pairDeviceMeta(d){
  const parts=[];
  if(d.online) parts.push(t('s.pair_now'));
  else if(d.seen) parts.push(t('s.pair_lastseen')+' '+_pairRel(d.seen));
  parts.push(d.share_credentials ? t('s.pair_creds_on')
                                 : (d.synced_at ? t('s.pair_creds_off_after') : t('s.pair_creds_never')));
  return parts.join(' · ');
}

// Порядок важнее числа: на живой машине в списке 40 записей — эмуляторы и
// перепаривания, а реальный телефон надо найти глазами. Поэтому первые 10 по
// последней активности, остальные под кнопкой «показать все».
const _PAIR_LIST_CAP = 10;

function pairRenderDevices(){
  const wrap=document.getElementById('pair-devices-wrap');
  const box=document.getElementById('pair-devices');
  if(!wrap||!box) return;
  const all=(window._pairDevices||[]).slice().sort((a,b)=>(b.seen||0)-(a.seen||0));
  wrap.style.display = all.length ? '' : 'none';
  const shown = window._pairDevicesAll ? all : all.slice(0,_PAIR_LIST_CAP);
  box.innerHTML = shown.map(d=>{
    const id=escapeHtml(d.device_id||''), on=!!d.share_credentials;
    return '<div class="toggle-row" style="margin-top:8px">'
      + '<div class="toggle-info"><div class="toggle-label">'
      +   (escapeHtml(d.name||'') || t('s.pair_unnamed'))
      +   (d.online ? ' <span style="color:var(--green)">●</span>' : '')
      + '</div><div class="toggle-sub">'+_pairDeviceMeta(d)+'</div></div>'
      + '<label class="toggle-wrap"><input type="checkbox" class="toggle-inp" data-dev="'+id+'"'
      +   (on?' checked':'')+' onchange="pairShareDevice(this.dataset.dev,this.checked,this)"'
      +   ' aria-label="'+escapeHtml(t('s.pair_share'))+'"><div class="toggle-slider"></div></label>'
      + '</div>';
  }).join('');
  if(all.length>shown.length || window._pairDevicesAll){
    const more = window._pairDevicesAll
      ? t('s.pair_show_fewer')
      : ti('s.pair_show_all',{n:all.length-shown.length});
    box.innerHTML += '<div><button class="btn-ghost btn-sm" style="margin-top:8px" '
      + 'onclick="pairToggleAllDevices()">'+escapeHtml(more)+'</button></div>';
  }
}

function pairToggleAllDevices(){
  window._pairDevicesAll = !window._pairDevicesAll;
  pairRenderDevices();
}

async function pairRevokeAll(){
  const msgEl=document.getElementById('pair-msg');
  if(!confirm(t('s.pair_revoke_confirm'))) return;
  try{
    const r=await fetch('/api/pair/revoke-all',{method:'POST'});
    const d=await r.json().catch(()=>({}));
    if(msgEl){
      msgEl.textContent = r.ok ? (t('s.pair_revoked')+' ('+(d.revoked||0)+')') : (d.detail||d.error||('HTTP '+r.status));
      msgEl.style.color = r.ok ? 'var(--green)' : 'var(--red)';
    }
    const codeEl=document.getElementById('pair-code'); if(codeEl) codeEl.textContent='';
    const ttlEl=document.getElementById('pair-code-ttl'); if(ttlEl) ttlEl.textContent='';
  }catch(e){ if(msgEl){ msgEl.textContent=t('ui.net_err_pfx')+e.message; msgEl.style.color='var(--red)'; } }
}

function _pairRel(ts){
  if(!ts) return '';
  const s=Math.max(0,Math.floor(Date.now()/1000)-ts);
  if(s<60) return s+' '+t('s.pair_sec');
  if(s<3600) return Math.floor(s/60)+' '+t('s.pair_min');
  if(s<86400) return Math.floor(s/3600)+' '+t('s.pair_hr');
  return Math.floor(s/86400)+' '+t('s.pair_day');
}
function _pairModeDesc(m){
  return t('s.pair_mode_'+(m||'mirror')+'_d') || '';
}
function _pairApplyMode(m){
  window._pairMode = m || 'mirror';
  document.querySelectorAll('#pair-mode-wrap [data-mode]').forEach(b=>{
    b.classList.toggle('active', b.dataset.mode===window._pairMode);
  });
  const d=document.getElementById('pair-mode-desc');
  if(d) d.textContent=_pairModeDesc(window._pairMode);
}
async function pairSetMode(m){
  const msgEl=document.getElementById('pair-msg');
  _pairApplyMode(m);
  try{
    const r=await fetch('/api/pair/mode',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode:m})});
    const d=await r.json().catch(()=>({}));
    if(msgEl){
      msgEl.textContent = r.ok ? (t('s.pair_mode')+': '+(t('s.pair_mode_'+m)||m)) : (d.detail||d.error||('HTTP '+r.status));
      msgEl.style.color = r.ok ? 'var(--green)' : 'var(--red)';
    }
  }catch(e){ if(msgEl){ msgEl.textContent=t('ui.net_err_pfx')+e.message; msgEl.style.color='var(--red)'; } }
}
async function pairFillHint(){
  const el=document.getElementById('pair-addr-hint');
  if(!el) return;
  try{
    const r=await fetch('/api/pair/status'); const d=await r.json().catch(()=>({}));

    // Адреса ЭТОГО ПК — как их видит телефон (LAN / mDNS / внешний, если есть).
    const eps=(d.endpoints||[]);
    let addrLine;
    if(eps.length){
      addrLine = t('s.pair_addr_hint')+' '+eps.map(e=>'<code>'+e.url+'</code>').join(' ');
    }else{
      addrLine = t('s.pair_addr_lan_only');
    }
    let pcLine='';
    if(d.pc_name) pcLine = '<div style="margin-top:4px;color:var(--muted)">'+t('s.pair_this_pc')+' <b>'+d.pc_name+'</b>'
      + (d.pc_id ? ' · <code>'+String(d.pc_id).slice(0,8)+'…</code>' : '') + '</div>';

    // Каждое устройство — своей строкой с тумблером отдачи учёток; имена и
    // «активность» отсюда убраны, чтобы не повторять список ниже.
    const devs=(d.devices||[]);
    window._pairDevices = devs;
    pairRenderDevices();
    let statusLine='';
    if(devs.length){
      const online=d.online_devices||0;
      const sharing=('sharing_devices' in d) ? d.sharing_devices : devs.filter(x=>x.share_credentials).length;
      statusLine = '<div style="margin-top:6px;color:'+(online>0?'var(--green)':'var(--muted)')+'">📱 '
        + ti('s.pair_devices',{n:devs.length})
        + (online>0 ? ' · '+ti('s.pair_online',{n:online}) : '')
        + ' · <span style="color:'+(sharing>0?'var(--orange)':'var(--muted)')+'">🔑 '
        + ti('s.pair_sharing_count',{now:sharing,total:devs.length})+'</span></div>';
    }
    el.innerHTML = addrLine + pcLine + statusLine;

    // режим fan-out — показываем блок только когда есть спаренные устройства
    const mw=document.getElementById('pair-mode-wrap');
    if(mw){
      mw.style.display = devs.length ? 'block' : 'none';
      _pairApplyMode(d.mode||'mirror');
    }
  }catch(e){ el.innerHTML = t('s.pair_addr_lan_only'); window._pairDevices=[]; pairRenderDevices(); }
}

// country code → flag emoji
function _countryFlag(code) {
  if(!code || code.length !== 2) return '';
  const c = code.toUpperCase();
  return String.fromCodePoint(0x1F1E6+c.charCodeAt(0)-65, 0x1F1E6+c.charCodeAt(1)-65);
}

// ── JioSaavn settings tab (OrpheusDL module, no login) ─────────────────
async function loadJiosaavnStatus() {
  const el = document.getElementById('js-install-label');
  const btn = document.getElementById('btn-js-install');
  if(!el) return;
  try {
    const st = await api('GET','/api/jiosaavn/status');
    const ok = !!(st && st.module_installed);
    el.textContent = ok ? t('s.module_ok') : t('js.module_missing');
    el.style.color = ok ? '#2bc5b4' : 'var(--orange)';
    if(btn) btn.textContent = ok ? t('js.reinstall') : t('js.install');
  } catch(e) {
    el.textContent = t('js.status_err');
    el.style.color = 'var(--muted)';
  }
}

async function installJiosaavnModule() {
  try {
    const r = await api('POST','/api/setup/component/jiosaavn');
    toast(r && r.ok === false ? (r.error || t('js.status_err')) : t('js.installing'));
  } catch(e) { toast(t('js.status_err'), 'var(--red)'); return; }
  // Install runs in the background (git clone, a few seconds) — re-check a few times.
  for(const ms of [3000, 8000, 20000]) setTimeout(loadJiosaavnStatus, ms);
}
