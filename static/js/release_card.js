/* release_card.js — карточка релиза в радаре (задача 065).
   Точка входа: window.RpReleaseCard.render(rel, attrs, opts).
   Все действия — через data-act + один делегированный обработчик. */
(function () {
  'use strict';

  /* ── Делегированный обработчик ────────────────────────────────────────────
     Один слушатель на #releases-grid ловит все клики по [data-act].
     Старые inline onclick каждый раз вызывали event.stopPropagation();
     делегат делает то же самое, чтобы клики не всплывали до карточки. */
  /* ── Измеренная битность скачанного (из истории) ──────────────────────────
     Бейдж «24 бит / 96 кГц» на карточке релиза, который уже качали: цифры — по
     ФАЙЛУ (пишет раннер), а не по флагу витрины. Нет замера — бейджа нет. */
  var _depthByUrl = null, _depthAt = 0, _depthBusy = false;
  function _depthBadge(rel) {
    if (!_depthByUrl || !rel || !rel.url) return '';
    var h = _depthByUrl[rel.url];
    if (!h || !h.audio_bits) return '';
    var hi = h.audio_bits, lo = h.audio_bits_min || hi, txt;
    if (lo !== hi) txt = ti('history.audio_fmt_mixed', {lo: lo, hi: hi});
    else if (h.audio_khz) txt = ti('history.audio_fmt', {bits: hi, khz: h.audio_khz});
    else txt = ti('history.audio_fmt_nokhz', {bits: hi});
    var style = hi > 16 ? '' : ' style="background:transparent;color:var(--muted)"';
    return '<span class="rel-badge--hires rel-badge--depth"' + style +
      ' title="' + esc(t('rl.dl_depth_title')) + '">' + esc(txt) + '</span>';
  }
  function _loadDepth() {
    if (_depthBusy || (_depthByUrl && Date.now() - _depthAt < 60000)) return;
    if (typeof api !== 'function') return;
    if (typeof _isGuest === 'function' && _isGuest()) return;   // история загрузок владельца гостю не отдаётся
    _depthBusy = true;
    api('GET', '/api/history?limit=500').then(function (r) {
      var m = {};
      ((r && r.items) || []).forEach(function (h) {
        if (h.status === 'done' && h.audio_bits && h.url && !m[h.url]) m[h.url] = h;
      });
      _depthByUrl = m; _depthAt = Date.now();
      // Уже нарисованные карточки: дописываем бейдж, не перерисовывая сетку.
      document.querySelectorAll('.rel-card .rel-dl-btn[data-url]').forEach(function (b) {
        var card = b.closest('.rel-card'), ttl = card && card.querySelector('.rel-title');
        if (!ttl || ttl.querySelector('.rel-badge--depth')) return;
        var html = _depthBadge({url: b.dataset.url});
        if (html) ttl.insertAdjacentHTML('beforeend', html);
      });
    }).catch(function () {}).then(function () { _depthBusy = false; });
  }

  var _bound = false;
  function _ensureBound() {
    if (_bound) return;
    _bound = true;
    document.addEventListener('click', function (e) {
      var el = e.target.closest('[data-act]');
      if (!el) return;
      e.preventDefault();
      e.stopPropagation();
      var act = el.dataset.act;
      var h = _actions[act];
      if (h) h(el, e);
    });
    _bindMenu();
    document.addEventListener('change', function (e) {
      if (e.target.matches('.rel-q-select')) {
        e.stopPropagation();
        if (typeof _relSetQuality === 'function') _relSetQuality(e.target);
      }
    });
  }

  /* ── Действия ───────────────────────────────────────────────────────────── */
  var _actions = {};

  _actions.play = function (el) {
    if (typeof playRelease === 'function')
      playRelease(el.dataset.service, el.dataset.url, el.dataset.title, el.dataset.artist, el.dataset.cover || '');
  };
  _actions['play-bbc'] = function (el) {
    if (typeof playRelease === 'function')
      playRelease('bbc', el.dataset.url, el.dataset.title, el.dataset.artist, el.dataset.cover || '');
  };
  _actions['play-sc'] = function (el) {
    if (typeof playStreamTrack === 'function')
      playStreamTrack('soundcloud', el.dataset.trackId, el.dataset.title, el.dataset.artist, el.dataset.cover || '');
  };
  _actions['open-release'] = function (el) {
    var fn = el.dataset.openFn;
    if (fn === 'album' && typeof openAlbumPage === 'function')
      openAlbumPage(el.dataset.service, el.dataset.albumId);
    else if (fn === 'comp' && typeof relOpenRelease === 'function')
      relOpenRelease(el.dataset.service, el.dataset.albumId, el.dataset.namesCsv || '');
    else if (typeof playRelease === 'function')
      playRelease(el.dataset.service, el.dataset.url, el.dataset.title, el.dataset.artist, el.dataset.cover || '');
  };
  _actions['open-artist'] = function (el) {
    if (typeof openArtistPage === 'function')
      openArtistPage(el.dataset.service, el.dataset.artistId);
  };
  _actions['sc-browse'] = function (el) {
    if (typeof scBrowseUser === 'function' && typeof showView === 'function') {
      showView('soundcloud', document.querySelector('.nav-item[data-view=soundcloud]'));
      setTimeout(function () { scBrowseUser(el.dataset.artistId, el.dataset.artist); }, 60);
    }
  };
  _actions['open-label'] = function (el) {
    if (typeof openLabelPage === 'function') openLabelPage(el.dataset.label);
  };
  _actions.download = function (el) {
    var btn = el.closest('.rel-dl-btn') || el;
    if (typeof downloadRelease === 'function')
      downloadRelease(btn, el.dataset.service, el.dataset.url, el.dataset.title, el.dataset.artist);
  };
  _actions['dl-bbc'] = function (el) {
    if (typeof bbcDownload === 'function')
      bbcDownload(el.dataset.pid, '', el.dataset.title, el.dataset.artist, el.dataset.cover || '');
  };
  _actions['dl-sc'] = function (el) {
    if (typeof _relScDownload === 'function')
      _relScDownload(el, el.dataset.url, el.dataset.title, el.dataset.artist, el.dataset.cover || '', Number(el.dataset.duration) || 0);
  };
  _actions['smart-download'] = function (el) {
    if (typeof smartDownloadRelease === 'function')
      smartDownloadRelease(el, el.dataset.url, el.dataset.title, el.dataset.artist);
  };
  _actions['toggle-fav'] = function (el) {
    if (typeof toggleRelFav === 'function') toggleRelFav(el.dataset.uid);
  };
  function _copyText(txt) {
    if (!txt) return;
    var ok = function () { if (typeof toast === 'function') toast(t('toast.link_copied')); };
    var fb = function () {
      try {
        var ta = document.createElement('textarea');
        ta.value = txt;
        ta.setAttribute('readonly', '');
        ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        try { ta.setSelectionRange(0, txt.length); } catch (e) {}
        var copied = document.execCommand('copy');
        document.body.removeChild(ta);
        if (copied) ok();
      } catch (e) {}
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(ok).catch(fb);
    } else {
      fb();
    }
  }
  _actions['copy-link'] = function (el) {
    _copyText(el.dataset.url || '');
  };
  _actions['open-external'] = function (el) {
    if (typeof openExternal === 'function') openExternal(el.dataset.url);
  };
  _actions['check-avail'] = function (el) {
    if (typeof relCheckAvail === 'function')
      relCheckAvail(el, el.dataset.url, el.dataset.title, el.dataset.artist);
  };
  _actions['bbc-cue'] = function (el) {
    if (typeof bbcGetCue === 'function') bbcGetCue(el.dataset.pid, el.dataset.title, el.dataset.artist);
  };
  _actions['bbc-schedule'] = function (el) {
    if (typeof bbcScheduleToggle === 'function')
      bbcScheduleToggle(el, el.dataset.channel || '', el.dataset.start || '',
        Number(el.dataset.duration) || 0, el.dataset.title, el.dataset.artist, el.dataset.cover || '');
  };
  _actions['queue-listen'] = function (el) {
    if (typeof queueRelease === 'function')
      queueRelease(el.dataset.service, el.dataset.url, el.dataset.title, el.dataset.artist, el.dataset.cover);
  };
  _actions['send-to-bot'] = async function (el) {
    const url = el.dataset.url || '';
    if (!url) return;
    const svc = el.dataset.service || '';
    const card = el.closest('.rel-card');
    const qSel = card ? card.querySelector('.rel-q-select') : null;
    const quality = qSel ? (qSel.value || '') : '';
    try {
      const res = await api('POST', '/api/bot/send-task', { url, service: svc, quality });
      if (res && res.ok) {
        toast((t('toast.sent_to_bot') !== 'toast.sent_to_bot') ? t('toast.sent_to_bot') : 'Sent to Telegram bot', 'var(--green)');
      } else {
        const msg = (res && res.error === 'bot_not_linked')
          ? ((t('toast.bot_not_linked') !== 'toast.bot_not_linked') ? t('toast.bot_not_linked') : 'Account not linked to Telegram bot')
          : ((res && res.error) || t('t.error_c'));
        toast(msg, 'var(--orange)');
      }
    } catch (e) {
      const msg = (e && e.message && e.message.includes('bot_not_linked'))
        ? ((t('toast.bot_not_linked') !== 'toast.bot_not_linked') ? t('toast.bot_not_linked') : 'Account not linked to Telegram bot')
        : (t('t.error_c') + (e && e.message ? e.message : ''));
      toast(msg, 'var(--orange)');
    }
  };

  /* ── Утилиты ────────────────────────────────────────────────────────────── */
  function _d(el, k, fb) { return el.dataset[k] !== undefined ? el.dataset[k] : (fb || ''); }

  /* ── Рендер: обычная карточка ───────────────────────────────────────────── */
  function render(rel, attrs, opts) {
    _ensureBound();
    if (rel && (rel.service === 'bbc' || rel.service === 'soundcloud')) return renderMix(rel, attrs, opts);

    var view = (opts && opts.view) || 'all';
    var dt = _shortDate(rel.date);
    var head = (typeof relHeadArtist === 'function') ? relHeadArtist(rel) : (rel.alb_artist || rel.artist || '');
    var feat = (typeof relFeaturedArtists === 'function') ? relFeaturedArtists(rel) : [];
    var featCsv = feat.join(', ');
    var isWatched = !rel.alb_artist || rel.alb_artist === rel.artist;
    var canOpen = !!rel.id && ['apple','spotify','deezer','qobuz','tidal'].indexOf(rel.service) >= 0;
    var isComp = !!(feat.length || (rel.alb_artist && rel.alb_artist !== rel.artist));
    var openFn = !canOpen ? 'play' : (isComp ? 'comp' : 'album');

    var svcClr = _svcColor(rel.service);
    var typeMap = {album:'ALBUM', single:'SINGLE', ep:'EP', compilation:t('rl.comp_badge'), mix:t('rl.mix_badge'), appears_on:t('rl.appears_badge'), live:'LIVE'};
    var typeClr = rel.type === 'single' ? 'var(--orange)' : (rel.type === 'album' ? '#1db954' : 'var(--muted2)');
    var typeTag = typeMap[rel.type] || escapeHtml((rel.type || '').toUpperCase());
    var uid = (typeof _relUID === 'function') ? _relUID(rel) : (rel.service + '|' + (rel.id || rel.url || ''));
    var isNew = (typeof _relIsNew === 'function') ? _relIsNew(rel) : false;
    var isFav = (typeof _relIsFav === 'function') ? _relIsFav(rel) : false;
    var isLive = !!rel.live;
    var baseBorder = isNew ? 'rgba(62,207,170,.55)' : 'var(--border)';
    var isSpotify = rel.service === 'spotify';

    _loadDepth();
    // Измерено по файлу — приоритетнее флага витрины «HI-RES».
    var hiresBadge = _depthBadge(rel) || (rel.hires ? '<span class="rel-badge--hires">HI-RES</span>' : '');

    var qualSelect = isSpotify ? '' :
      '<select class="rel-q-select" data-svc="' + esc(rel.service) + '" title="' + esc(t('rl.quality_label')) + '">' +
        '<option value="' + esc((typeof resolveQuality === 'function') ? resolveQuality(rel.service) : '') + '">' +
          esc((typeof resolveQuality === 'function') ? resolveQuality(rel.service) : '') +
        '</option></select>';

    var _lyricsSvcs = {apple: true, deezer: true};
    var lyricsDefault = rel.service === 'apple'
      ? (typeof S !== 'undefined' && (S.config['embed-lrc'] !== false || !!S.config['save-lrc-file']))
      : false;
    var lyricsToggle = _lyricsSvcs[rel.service] ?
      '<label class="rel-lyrics-toggle">' +
        '<input type="checkbox" class="rel-lyrics-chk"' + (lyricsDefault ? ' checked' : '') + '/>' +
        esc(t('rl.lyrics_toggle')) +
      '</label>' : '';

    var titleTitle = esc(rel.title) + ' — ' + t(canOpen ? 'rl.open_release' : 'rl.listen');

    return '<div class="rel-card' + (isNew ? ' rel-card-new' : '') + '"' +
      ' data-uid="' + esc(uid) + '"' + (attrs || '') +
      ' style="--svc-clr:' + svcClr + ';--base-border:' + baseBorder + '"' +
      '>' +
      '<div class="rel-cover-wrap">' +
        (rel.cover
          ? '<img class="rel-cover" src="' + esc((typeof relCover === 'function') ? relCover(rel.cover, 300) : rel.cover) + '"' +
            ' data-lightbox-src="' + esc((typeof relCover === 'function') ? relCover(rel.cover, 1000) : rel.cover) + '"' +
            ' onerror="if(this.src!==this.dataset.lightboxSrc){this.src=this.dataset.lightboxSrc}"' +
            ' data-lightbox loading="lazy" decoding="async"/>'
          : '<div class="rel-cover-fallback">\u266A</div>') +
        '<button data-act="play" data-service="' + esc(rel.service) + '" data-url="' + esc(rel.url) + '"' +
          ' data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
          ' data-cover="' + esc(rel.cover || '') + '"' +
          ' title="' + esc(t('rl.listen')) + '" class="rel-play" aria-label="' + esc(t('rl.listen')) + '">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6.5 L18 12 L9 17.5 Z"/></svg></button>' +
        '<div class="rel-badge-corner rel-badge-corner--tl"><span class="rel-badge rel-badge--svc">' + escapeHtml((rel.service || '?').toUpperCase()) + '</span></div>' +
        '<div class="rel-badge-corner rel-badge-corner--tr"><span class="rel-badge rel-badge--type" style="--type-clr:' + typeClr + '">' + typeTag + '</span></div>' +
        (isNew ? '<div class="rel-badge-corner rel-badge-corner--bl"><span class="rel-badge--new">' + esc(t('rl.new_badge')) + '</span></div>' : '') +
        (isFav && !isLive ? '<div class="rel-badge-corner rel-badge-corner--br"><span class="rel-badge--fav" title="' + esc(t('rl.fav_word')) + '">\u2605</span></div>' : '') +
        (isLive ? '<div class="rel-badge-corner rel-badge-corner--br" title="' + esc(t('rl.live_title')) + '"><span class="rel-live-badge"><span class="rel-live-dot"></span>' + esc(t('rl.live_badge')) + '</span></div>' : '') +
      '</div>' +
      '<div class="rel-body">' +
        '<div class="rel-title" data-act="open-release" data-open-fn="' + openFn + '"' +
          ' data-service="' + esc(rel.service) + '"' +
          (canOpen ? ' data-album-id="' + esc(rel.id) + '"' : '') +
          (!canOpen ? ' data-url="' + esc(rel.url) + '"' : '') +
          (!canOpen ? ' data-cover="' + esc(rel.cover || '') + '"' : '') +
          ' data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
          (isComp ? ' data-names-csv="' + esc(featCsv) + '"' : '') +
          ' title="' + titleTitle + '">' + esc(rel.title) + hiresBadge + '</div>' +
        '<div class="rel-artist' + ((rel.artist_id && isWatched) ? ' rel-artist--clickable' : '') + '"' +
          ' title="' + esc(head) + '"' +
          ((rel.artist_id && isWatched) ? ' data-act="open-artist" data-service="' + esc(rel.service) + '" data-artist-id="' + esc(rel.artist_id) + '"' : '') +
          '>' + esc(head) + '</div>' +
        (feat.length ? '<div class="rel-featured" title="' + esc(featCsv) + '">\u2728 ' + esc(t('rl.featured')) + ': ' + esc(featCsv) + '</div>' : '') +
        '<div class="rel-sub">' +
          (rel.label ? '<span class="rel-label' + (rel.via_label ? ' rel-label--via' : '') + '"' +
            ' data-act="open-label" data-label="' + esc(rel.label) + '"' +
            ' title="' + esc(rel.label) + ' — ' + esc(t('lbl.open_page')) + '">' +
            (rel.via_label ? '🏷 ' : '') + esc(rel.label) + '</span>' : '') +
          '<span class="rel-meta">' + dt + (rel.tracks ? ' · ' + rel.tracks + ' ' + t('p.trk_abbr') : '') + '</span>' +
        '</div>' +
        (view === 'hidden' && rel.reason ? '<div class="rel-reason" title="' + esc(rel.reason) + '">' + esc(rel.reason) + '</div>' : '') +
        // На виду — одно главное действие и «ещё». Всё остальное (9 органов из 11)
        // живёт в меню: те же кнопки с теми же data-act, поэтому обработчики и код,
        // читающий карточку (.rel-q-select, .rel-lyrics-chk), не менялись.
        '<div class="rel-cta">' +
          '<button class="rel-act-ico rel-act-play" data-act="play"' +
            ' data-service="' + esc(rel.service) + '" data-url="' + esc(rel.url) + '"' +
            ' data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
            ' data-cover="' + esc(rel.cover || '') + '"' +
            ' title="' + esc(t('rl.listen')) + '" aria-label="' + esc(t('rl.listen')) + '">\u25B6</button>' +
          '<button class="rel-act-ico rel-act-queue" data-act="queue-listen"' +
            ' data-service="' + esc(rel.service) + '" data-url="' + esc(rel.url) + '"' +
            ' data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
            ' data-cover="' + esc(rel.cover || '') + '"' +
            ' title="' + esc(t('rl.queue_listen') !== 'rl.queue_listen' ? t('rl.queue_listen') : 'Add to queue') + '"' +
            ' aria-label="' + esc(t('rl.queue_listen') !== 'rl.queue_listen' ? t('rl.queue_listen') : 'Add to queue') + '">+\u266B</button>' +
          '<button class="rel-dl-btn" data-act="download"' +
            ' data-service="' + esc(rel.service) + '" data-url="' + esc(rel.url) + '"' +
            ' data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
            ' title="' + esc(t('btn.download')) + '">' +
            '<span class="rel-dl-ico">\u2B07</span><span class="rel-dl-lbl">' + esc(t('btn.download')) + '</span></button>' +
          _moreBtn() +
        '</div>' +
        '<div class="rel-menu" role="menu" hidden>' +
          (canOpen ? '<button role="menuitem" data-ic="☰" data-act="open-release" data-open-fn="' + openFn + '"' +
            ' data-service="' + esc(rel.service) + '" data-album-id="' + esc(rel.id) + '"' +
            (isComp ? ' data-names-csv="' + esc(featCsv) + '"' : '') +
            ' class="rel-m-row">' + esc(t('rl.m_tracklist')) + '</button>' : '') +
          '<button role="menuitem" data-ic="🤖" data-act="send-to-bot" class="rel-m-row"' +
            ' data-service="' + esc(rel.service) + '" data-url="' + esc(rel.url) + '">' +
            esc(t('rl.m_send_bot') !== 'rl.m_send_bot' ? t('rl.m_send_bot') : 'Send to bot') + '</button>' +
          '<button role="menuitem" data-ic="⚡" data-act="smart-download" class="rel-m-row rel-m-row--smart owner-only"' +
            ' data-url="' + esc(rel.url) + '" data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
            ' title="' + esc(t('rl.auto_src')) + '">' + esc(t('rl.m_auto')) + '</button>' +
          '<div class="rel-avail owner-only"><button role="menuitem" data-ic="🌐" class="rel-m-row" data-act="check-avail" data-keep="1"' +
            ' data-url="' + esc(rel.url) + '" data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '"' +
            ' title="' + esc(t('rl.avail_hint')) + '">' + esc(t('rl.m_avail')) + '</button></div>' +
          '<div class="rel-m-sep"></div>' +
          (typeof afButton === 'function' ? '<label class="rel-m-row rel-m-row--wrap">' + afButton(rel.artist, '') +
            '<span>' + esc(t('rl.m_follow')) + '</span></label>' : '') +
          '<button role="menuitem" data-ic="' + (isFav ? '★' : '☆') + '" data-act="toggle-fav" data-uid="' + esc(uid) + '"' +
            ' class="rel-m-row' + (isFav ? ' rel-m-row--fav-on' : '') + '">' + esc(isFav ? t('sc2.unfav') : t('sc2.fav')) + '</button>' +
          '<button role="menuitem" data-ic="⎘" data-act="copy-link" data-url="' + esc(rel.url) + '"' +
            ' class="rel-m-row">' + esc(t('ck.copy_link')) + '</button>' +
          '<a role="menuitem" data-ic="↗" href="' + esc(rel.url) + '" data-act="open-external" data-url="' + esc(rel.url) + '"' +
            ' class="rel-m-row">' + esc(t('ck.open_on')) + ' ' + escapeHtml(_svcName(rel.service)) + '</a>' +
          _nmaRow(rel) +
          ((qualSelect || lyricsToggle) ? '<div class="rel-m-sep"></div>' : '') +
          (qualSelect ? '<label class="rel-m-field"><span>' + esc(t('rl.quality_label')) + '</span>' + qualSelect + '</label>' : '') +
          lyricsToggle +
        '</div>' +
      '</div>' +
    '</div>';
  }

  /* ── Рендер: микс/эфир (BBC, SoundCloud) ────────────────────────────────── */
  function renderMix(rel, attrs, opts) {
    _ensureBound();
    var isBbc = rel.service === 'bbc';
    var clr = _svcColor(rel.service);
    var uid = (typeof _relUID === 'function') ? _relUID(rel) : (rel.service + '|' + (rel.url || rel.id || ''));
    var isNew = (typeof _relIsNew === 'function') ? _relIsNew(rel) : false;
    var isFav = (typeof _relIsFav === 'function') ? _relIsFav(rel) : false;
    var baseBorder = isNew ? 'rgba(62,207,170,.55)' : 'var(--border)';
    var dt = _shortDate(rel.date);
    var dur = (typeof _relFmtDur === 'function') ? _relFmtDur(rel.duration) : '';
    var pid = isBbc ? ((rel.url || '').match(/programmes\/([a-z0-9]+)/i) || [])[1] || rel.id || '' : '';
    var liveStart = isBbc && typeof _bbcLiveFuture === 'function' ? _bbcLiveFuture(rel) : '';
    var badge = isBbc ? t('rl.episode_badge') : t('rl.upload_badge');

    var playAct = isBbc ? 'play-bbc' : 'play-sc';
    var playData = isBbc
      ? 'data-url="' + esc(rel.url) + '"'
      : 'data-track-id="' + esc(rel.id) + '"';
    var commonData = 'data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '" data-cover="' + esc(rel.cover || '') + '"';

    var dlBtn;
    if (liveStart) {
      dlBtn = '<button class="rel-dl-btn rel-dl-btn--mix bbc-sched-btn" data-act="bbc-schedule"' +
        ' data-key="' + esc((rel.channel || '') + '|' + liveStart) + '"' +
        ' data-channel="' + esc(rel.channel || '') + '" data-start="' + esc(liveStart) + '"' +
        ' data-duration="' + (Number(rel.duration) || 0) + '"' +
        ' ' + commonData + '></button>';
    } else if (isBbc) {
      dlBtn = '<button class="rel-dl-btn rel-dl-btn--mix" data-act="dl-bbc"' +
        ' data-pid="' + esc(pid) + '" ' + commonData + '>\u2B07 MP3</button>';
    } else {
      dlBtn = '<button class="rel-dl-btn rel-dl-btn--mix" data-act="dl-sc"' +
        ' data-url="' + esc(rel.url) + '" data-duration="' + (Number(rel.duration) || 0) + '"' +
        ' ' + commonData + '>' + esc(t('btn.download')) + '</button>';
    }

    var artistClick = '';
    if (!isBbc && rel.artist_id && typeof scBrowseUser === 'function') {
      artistClick = ' data-act="sc-browse" data-artist-id="' + esc(rel.artist_id) + '" data-artist="' + esc(rel.artist) + '"';
    }

    return '<div class="rel-card rel-card-mix' + (isNew ? ' rel-card-new' : '') + '"' +
      ' data-uid="' + esc(uid) + '"' + (attrs || '') +
      ' style="--svc-clr:' + clr + ';--base-border:' + baseBorder + '"' +
      '>' +
      '<div class="rel-cover-wrap">' +
        (rel.cover
          ? '<img class="rel-cover" src="' + esc(rel.cover) + '"' +
            ' data-lightbox-src="' + esc(rel.cover) + '" data-lightbox' +
            ' style="cursor:zoom-in" loading="lazy" decoding="async"' +
            ' onerror="this.removeAttribute(\'src\')"/>'
          : '<div class="rel-cover-fallback">' + (isBbc ? '\uD83D\uDCFB' : '\u2601') + '</div>') +
        (liveStart ? '' :
          '<button data-act="' + playAct + '" ' + playData + ' ' + commonData +
          ' title="' + esc(t('btn.play')) + '" class="rel-play" aria-label="' + esc(t('btn.play')) + '">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6.5 L18 12 L9 17.5 Z"/></svg></button>') +
        '<div class="rel-badge-corner rel-badge-corner--tl"><span class="rel-badge rel-badge--svc">' + (isBbc ? 'BBC' : 'SOUNDCLOUD') + '</span></div>' +
        '<div class="rel-badge-corner rel-badge-corner--tr"><span class="rel-badge rel-badge--type">' + esc(badge) + '</span></div>' +
        (isNew ? '<div class="rel-badge-corner rel-badge-corner--bl"><span class="rel-badge--new">' + esc(t('rl.new_badge')) + '</span></div>' : '') +
        (dur ? '<div class="rel-badge-corner rel-badge-corner--br"><span class="rel-badge--dur">' + esc(dur) + '</span></div>' : '') +
      '</div>' +
      '<div class="rel-body">' +
        '<div class="rel-title" data-act="' + playAct + '" ' + playData + ' ' + commonData +
          ' title="' + esc(rel.title) + '">' + esc(rel.title) + '</div>' +
        '<div class="rel-artist' + (!isBbc && rel.artist_id ? ' rel-artist--clickable' : '') + '"' +
          ' title="' + esc(rel.artist) + '"' + artistClick + '>' +
          (isBbc ? '\uD83D\uDCFB ' : '') + esc(rel.artist) + '</div>' +
        '<div class="rel-meta">' + dt + '</div>' +
        '<div class="rel-cta">' + dlBtn + _moreBtn() + '</div>' +
        '<div class="rel-menu" role="menu" hidden>' +
          (isBbc && !liveStart ? '<button role="menuitem" data-ic="≡" data-act="bbc-cue" class="rel-m-row"' +
            ' data-pid="' + esc(pid) + '" data-title="' + esc(rel.title) + '" data-artist="' + esc(rel.artist) + '">' +
            esc(t('b.dl_cue')) + '</button>' : '') +
          '<button role="menuitem" data-ic="🤖" data-act="send-to-bot" class="rel-m-row"' +
            ' data-service="' + esc(rel.service) + '" data-url="' + esc(rel.url) + '">' +
            esc(t('rl.m_send_bot') !== 'rl.m_send_bot' ? t('rl.m_send_bot') : 'Send to bot') + '</button>' +
          '<button role="menuitem" data-ic="' + (isFav ? '★' : '☆') + '" data-act="toggle-fav" data-uid="' + esc(uid) + '"' +
            ' class="rel-m-row' + (isFav ? ' rel-m-row--fav-on' : '') + '">' + esc(isFav ? t('sc2.unfav') : t('sc2.fav')) + '</button>' +
          '<button role="menuitem" data-ic="⎘" data-act="copy-link" data-url="' + esc(rel.url) + '"' +
            ' class="rel-m-row">' + esc(t('ck.copy_link')) + '</button>' +
          '<a role="menuitem" data-ic="↗" href="' + esc(rel.url) + '" data-act="open-external" data-url="' + esc(rel.url) + '"' +
            ' class="rel-m-row">' + esc(t('ck.open_on')) + ' ' + (isBbc ? 'BBC' : 'SoundCloud') + '</a>' +
          _nmaRow(rel) +
        '</div>' +
      '</div>' +
    '</div>';
  }

  /* Дата в карточке: год пишем, только если он не текущий — в узкой карточке
     «9 нояб. 2026 г.» съедало место у лейбла, а год у свежих релизов очевиден. */
  function _shortDate(iso) {
    if (!iso) return '';
    var d = new Date(iso + 'T00:00:00');
    if (isNaN(d)) return '';
    var o = {day: 'numeric', month: 'short'};
    if (d.getFullYear() !== new Date().getFullYear()) o.year = 'numeric';
    return d.toLocaleDateString(_dateLoc(), o);
  }

  /* ── Кнопка «ещё» и строки меню ─────────────────────────────────────────── */
  function _moreBtn() {
    return '<button class="rel-more-btn" data-act="more" aria-haspopup="menu" aria-expanded="false"' +
      ' title="' + esc(t('rl.more')) + '" aria-label="' + esc(t('rl.more')) + '">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="19" cy="12" r="1.9"/></svg></button>';
  }
  function _nmaRow(rel) {
    if (typeof nmaButton !== 'function') return '';
    var b = nmaButton(rel);
    if (!b) return '';
    var mine = (typeof nmaIsHiddenView === 'function') && nmaIsHiddenView();
    return '<label class="rel-m-row rel-m-row--wrap">' + b + '<span>' + esc(t(mine ? 'nma.mine' : 'nma.not_mine')) + '</span></label>';
  }
  var _SVC_NAME = {spotify:'Spotify', qobuz:'Qobuz', tidal:'Tidal', apple:'Apple Music', deezer:'Deezer'};
  function _svcName(svc) { return _SVC_NAME[svc] || (svc || ''); }

  /* ── Меню карточки ──────────────────────────────────────────────────────────
     Меню лежит ВНУТРИ карточки (а не переносится в body): код скачивания ищет
     качество и галочку текста через closest('.rel-card'). Пока меню открыто,
     карточка снимает свой overflow/contain — иначе меню обрезалось бы её краем. */
  var _openCard = null;
  function _menuClose() {
    if (!_openCard) return;
    var c = _openCard; _openCard = null;
    c.classList.remove('rel-menu-open');
    var m = c.querySelector('.rel-menu') || c._relMenuEl;
    var b = c.querySelector('.rel-more-btn');
    if (m) {
      m.hidden = true;
      m.classList.remove('rel-menu--up', 'rel-menu--right');
      m.style.position = ''; m.style.top = ''; m.style.left = ''; m.style.zIndex = '';
      if (m._relHome && m.parentNode !== m._relHome) m._relHome.appendChild(m);
    }
    if (b) b.setAttribute('aria-expanded', 'false');
  }
  function _menuOpen(card) {
    _menuClose();
    var m = card.querySelector('.rel-menu') || card._relMenuEl, b = card.querySelector('.rel-more-btn');
    if (!m) return;
    _openCard = card;
    card._relMenuEl = m;
    m._relHome = m.parentNode;
    card.classList.add('rel-menu-open');
    document.body.appendChild(m);
    m.hidden = false;
    if (b) b.setAttribute('aria-expanded', 'true');
    if (window.innerWidth > 768) {
      var anchor = (b || card).getBoundingClientRect();
      m.style.position = 'fixed';
      m.style.zIndex = '99999';
      var left = Math.max(8, Math.min(anchor.left, window.innerWidth - 248));
      var top = anchor.bottom + 6;
      m.style.left = left + 'px';
      m.style.top = top + 'px';
      var r = m.getBoundingClientRect();
      if (r.bottom > window.innerHeight - 10 && anchor.top - r.height > 10) {
        m.classList.add('rel-menu--up');
        m.style.top = Math.max(8, anchor.top - r.height - 6) + 'px';
      }
    }
    var first = m.querySelector('.rel-m-row');
    if (first && first.focus) try { first.focus({preventScroll: true}); } catch (e) {}
  }
  _actions.more = function (el) {
    var card = el.closest('.rel-card');
    if (!card) return;
    if (_openCard === card) _menuClose(); else _menuOpen(card);
  };
  function _bindMenu() {
    // Клик мимо меню закрывает его; клик по строке — тоже (кроме тех, чей ответ
    // появляется в самом меню: проверка витрин, выбор качества, галочка текста).
    document.addEventListener('click', function (e) {
      if (!_openCard) return;
      var inMenu = e.target.closest && e.target.closest('.rel-menu');
      if (!inMenu) { if (!(e.target.closest && e.target.closest('.rel-more-btn'))) _menuClose(); return; }
      var row = e.target.closest('.rel-m-row');
      if (row && !row.querySelector('[data-keep]') && !row.dataset.keep && !e.target.closest('.rel-avail')) setTimeout(_menuClose, 80);
    }, true);
    document.addEventListener('keydown', function (e) {
      if (!_openCard) return;
      if (e.key === 'Escape') { var b = _openCard.querySelector('.rel-more-btn'); _menuClose(); if (b) b.focus(); return; }
      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
      var rows = [].slice.call(_openCard.querySelectorAll('.rel-menu .rel-m-row'));
      var cur = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.rel-m-row') : null;
      var i = rows.indexOf(cur) + (e.key === 'ArrowDown' ? 1 : -1);
      var next = rows[(i + rows.length) % rows.length];
      var f = next && (next.matches('button,a') ? next : next.querySelector('button'));
      if (f) { e.preventDefault(); f.focus(); }
    });
    // Правая кнопка по карточке — то же меню (на ПК это привычнее трёх точек).
    document.addEventListener('contextmenu', function (e) {
      var card = e.target.closest && e.target.closest('.rel-card');
      if (!card || e.target.closest('.rel-menu') || !card.querySelector('.rel-menu')) return;
      e.preventDefault();
      _menuOpen(card);
    });
  }

  /* ── Цвет сервиса ───────────────────────────────────────────────────────── */
  var _SVC_CLR = {spotify:'#1db954', qobuz:'#1870f5', tidal:'#00d4b3', apple:'var(--red)', deezer:'#a238ff',
                  bbc:'#ff4d4d', soundcloud:'#ff5500'};
  function _svcColor(svc) { return _SVC_CLR[svc] || 'var(--muted)'; }

  /* ── Меню «ещё» в шапке радара ──────────────────────────────────────────── */
  function relToolsToggle(force) {
    var pop = document.getElementById('rel-tools'), btn = document.getElementById('rel-tools-btn');
    if (!pop) return;
    var open = (typeof force === 'boolean') ? force : pop.hidden;
    pop.hidden = !open;
    if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      // Узкое окно: шапка переносится, кнопка оказывается слева — меню не должно
      // уезжать под боковую панель.
      pop.classList.remove('rel-tools--left');
      var host = pop.closest('.view-body, .view'), lim = host ? host.getBoundingClientRect().left : 0;
      if (pop.getBoundingClientRect().left < lim + 8) pop.classList.add('rel-tools--left');
    }
  }
  window.relToolsToggle = relToolsToggle;
  document.addEventListener('click', function (e) {
    var pop = document.getElementById('rel-tools');
    if (!pop || pop.hidden) return;
    if (e.target.closest && e.target.closest('.rel-tools-wrap')) return;
    relToolsToggle(false);
  });
  document.addEventListener('keydown', function (e) {
    var pop = document.getElementById('rel-tools');
    if (e.key === 'Escape' && pop && !pop.hidden) { relToolsToggle(false); var b = document.getElementById('rel-tools-btn'); if (b) b.focus(); }
  });

  /* ── Экспорт ────────────────────────────────────────────────────────────── */
  window.RpReleaseCard = { render: render, renderMix: renderMix };
})();
