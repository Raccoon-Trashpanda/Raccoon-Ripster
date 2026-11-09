/* token_lock.js — умное сокрытие токенов (ДОП-ПРОМТ 09.11, п.7). Не зависит от дизайна:
 * работает и в «Классике», и в «Экосистеме».
 *
 * а) Сервис уже настроен → поля ввода и кнопки входа этого сервиса не показываются вовсе.
 *    Остаются ровно два действия: «Проверить» (POST /api/test-auth/<svc> через штатный testAuth)
 *    и «Удалить старый» (POST /api/logout/<svc> через штатный logoutService). Ввести заново —
 *    только после удаления: logoutService сам зовёт loadTokensToUI, мы перечитываем обзор и
 *    открываем поля. Значения секретов не выводим: сервер и так отдаёт их замаскированными.
 *    Признак «настроен» — /api/accounts/overview (поле configured), без новых запросов к сервисам.
 * б) Гость, вошедший по Premium-ключу (S.keyMode): выбор «Ключ / Свои токены». На «Ключе» полей
 *    сервисов нет совсем. «Свои токены» раскрывает их. Вернуться на «Ключ» при уже сохранённых
 *    своих токенах можно только удалив их (POST /api/guest/tokens с пустыми значениями — так
 *    сервер и переводит ссылку обратно в token_mode=owner), с подтверждением.
 *    Гостю свои токены проверить нечем: сервер не даёт гостевой пробы (test-auth — только
 *    владельцу), поэтому «Проверить» у гостя показан недоступным с причиной, а не нарисован
 *    рабочим (правило «настройка без провода»).
 *
 * Пулы дополнительных учёток (второй ARL, второй Apple ID…) не прячутся: это ДРУГИЕ аккаунты,
 * и в строках пула уже виден только хвост. Это сознательное решение, оно описано в SPEC.
 */
(function () {
  'use strict';

  var tr = function (k, p) {
    if (p && typeof ti === 'function') return ti(k, p);
    return typeof t === 'function' ? t(k) : k;
  };

  // Основные реквизиты каждого сервиса: поля, которые прячем, и кнопки, которые ведут к вводу.
  var OWNER = {
    apple:      { inputs: ['s-wrapper-email', 's-wrapper-pass', 't-mut', 't-bearer', 'apple-cookies'],
                  buttons: ['wrapperRelogin(', 'saveTokens(', 'autoFetchBearer(', "saveServiceTab('apple'"] },
    qobuz:      { inputs: ['s-qobuz-authtok', 's-qobuz-email', 's-qobuz-pass'],
                  buttons: ['qobuzPasswordLogin(', "saveServiceTab('qobuz'"] },
    deezer:     { inputs: ['s-deezer-arl'], buttons: ["svcLogin('deezer'", "saveServiceTab('deezer'"] },
    tidal:      { inputs: ['s-tidal-token', 's-tidal-refresh', 'tidal-import-json'],
                  buttons: ['tidalTvLogin(', 'toggleTidalImport(', 'importTidalToken(', "saveServiceTab('tidal'"] },
    spotify:    { inputs: ['s-sp-dc'], buttons: ['autoExtractSpDc('] },
    soundcloud: { inputs: ['s-sc-oauth'], buttons: ["svcLogin('soundcloud'", "saveServiceTab('soundcloud'"] },
    yandex:     { inputs: ['s-yandex-token'], buttons: ["svcLogin('yandex'"] },
    beatport:   { inputs: ['s-bp-user', 's-bp-pass'], buttons: ["saveServiceTab('beatport'"] }
  };

  function esc(s) { var d = document.createElement('div'); d.textContent = s == null ? '' : String(s); return d.innerHTML; }

  // ── владелец ────────────────────────────────────────────────────────────
  var _overview = null;

  async function fetchOverview() {
    try {
      var r = await fetch('/api/accounts/overview');
      var d = await r.json();
      if (!d || !d.ok) return null;
      var by = {};
      (d.accounts || []).forEach(function (a) { if (a && a.service) by[a.service] = a; });
      return by;
    } catch (_) { return null; }
  }

  function hideables(svc) {
    var spec = OWNER[svc], panel = document.getElementById('stab-' + svc);
    if (!spec || !panel) return [];
    var out = [];
    spec.inputs.forEach(function (id) {
      var el = document.getElementById(id);
      if (!el || !panel.contains(el)) return;
      out.push(el.closest('.field-group') || el.parentElement);
    });
    panel.querySelectorAll('button[onclick]').forEach(function (b) {
      var oc = (b.getAttribute('onclick') || '').trim();
      if (spec.buttons.some(function (p) { return oc.indexOf(p) === 0; })) out.push(b);
      // Штатные «Проверить/Выйти» сервиса дублировали бы карточку — пока она есть, прячем их.
      if (oc.indexOf("testAuth('" + svc + "')") === 0 || oc.indexOf("logoutService('" + svc + "'") === 0) out.push(b);
    });
    return out.filter(Boolean);
  }

  function lockCard(svc, row) {
    var sub = '';
    if (row.sub_end) sub = tr('tl.sub_until', { d: row.sub_end });
    else if (row.sub_active === true) sub = tr('tl.sub_active');
    var n = row.accounts > 1 ? ' · ' + tr('tl.accounts_n', { n: row.accounts }) : '';
    var el = document.createElement('div');
    el.className = 'tlock';
    el.dataset.tlock = svc;
    el.innerHTML =
      '<span class="tlock-dot" aria-hidden="true"></span>' +
      '<div class="tlock-body"><div class="tlock-title">' + esc(tr('tl.saved')) +
      ' <span class="tlock-mask" aria-label="' + esc(tr('tl.hidden')) + '">••••••</span></div>' +
      '<div class="tlock-sub">' + esc(sub + n) + '</div>' +
      '<div class="test-auth-out tlock-out" data-svc="' + esc(svc) + '"></div></div>' +
      '<div class="tlock-acts">' +
      '<button type="button" class="btn-ghost btn-sm tlock-check">' + esc(tr('tl.check')) + '</button>' +
      '<button type="button" class="btn-ghost btn-sm tlock-del">' + esc(tr('tl.delete_old')) + '</button></div>';
    el.querySelector('.tlock-check').addEventListener('click', function () {
      if (typeof testAuth === 'function') testAuth(svc);
    });
    el.querySelector('.tlock-del').addEventListener('click', function (e) {
      if (typeof logoutService === 'function') logoutService(svc, e.currentTarget);
    });
    return el;
  }

  function applyOwner(by) {
    Object.keys(OWNER).forEach(function (svc) {
      var panel = document.getElementById('stab-' + svc);
      if (!panel) return;
      var row = by && by[svc];
      var locked = !!(row && row.configured);
      var old = panel.querySelector('.tlock[data-tlock="' + svc + '"]');
      hideables(svc).forEach(function (el) {
        if (locked) { if (!el.hasAttribute('data-tlock-hidden')) el.setAttribute('data-tlock-hidden', el.style.display || ''); el.style.display = 'none'; }
        else if (el.hasAttribute('data-tlock-hidden')) { el.style.display = el.getAttribute('data-tlock-hidden'); el.removeAttribute('data-tlock-hidden'); }
      });
      // Обёртка, в которой после скрытия не осталось ни одного поля/кнопки (рамка «ARL токен»
      // с подсказкой «где взять»), — тоже прячется: подсказка без поля ввода только путает.
      var block = panel.querySelector('.block');
      var live = function (p) {
        return Array.prototype.some.call(p.querySelectorAll('input,textarea,select,button'), function (x) {
          return !x.closest('[data-tlock-hidden]') && !x.closest('.tlock');
        });
      };
      if (locked) {
        hideables(svc).forEach(function (el) {
          var p = el.parentElement;
          while (p && p !== panel && p !== block && !p.contains(block)) {
            if (live(p) || p.querySelector('.tlock')) break;
            if (!p.hasAttribute('data-tlock-hidden')) p.setAttribute('data-tlock-hidden', p.style.display || '');
            p.style.display = 'none';
            p = p.parentElement;
          }
        });
      } else {
        panel.querySelectorAll('[data-tlock-hidden]').forEach(function (p) {
          p.style.display = p.getAttribute('data-tlock-hidden'); p.removeAttribute('data-tlock-hidden');
        });
      }
      if (locked) {
        var card = lockCard(svc, row);
        if (old) old.replaceWith(card);
        else {
          var block = panel.querySelector('.block');
          var title = block && block.querySelector('.block-title');
          if (title) title.after(card); else if (block) block.prepend(card); else panel.prepend(card);
        }
      } else if (old) {
        old.remove();
      }
    });
  }

  async function refreshOwner() {
    if (typeof S !== 'undefined' && S.guestMode) return;
    if (!document.getElementById('stab-deezer')) return; // настройки ещё не загружены
    _overview = await fetchOverview();
    if (_overview) applyOwner(_overview);
  }

  // ── гость ───────────────────────────────────────────────────────────────
  var _gConfigured = null;
  var LS_SRC = 'rp-gt-source';

  function lsGet(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }

  function anyOwn() {
    if (!_gConfigured) return false;
    return Object.keys(_gConfigured).some(function (k) { return !!_gConfigured[k]; });
  }

  function guestCard(svc) {
    var el = document.createElement('div');
    el.className = 'tlock';
    el.dataset.tlock = svc;
    el.innerHTML =
      '<span class="tlock-dot" aria-hidden="true"></span>' +
      '<div class="tlock-body"><div class="tlock-title">' + esc(tr('tl.saved')) +
      ' <span class="tlock-mask" aria-label="' + esc(tr('tl.hidden')) + '">••••••</span></div>' +
      '<div class="tlock-sub">' + esc(tr('tl.guest_no_check')) + '</div></div>' +
      '<div class="tlock-acts">' +
      '<button type="button" class="btn-ghost btn-sm tlock-check" disabled aria-disabled="true" title="' +
      esc(tr('tl.guest_no_check')) + '">' + esc(tr('tl.check')) + '</button>' +
      '<button type="button" class="btn-ghost btn-sm tlock-del">' + esc(tr('tl.delete_old')) + '</button></div>';
    el.querySelector('.tlock-del').addEventListener('click', function () {
      if (typeof clearGuestTokens === 'function') clearGuestTokens(svc);
    });
    return el;
  }

  function applyGuest() {
    var view = document.getElementById('view-guest-tokens');
    if (!view || !_gConfigured) return;
    var src = currentSource();
    var keyMode = typeof S !== 'undefined' && S.keyMode;
    view.classList.toggle('tl-src-key', keyMode && src === 'key');
    view.querySelectorAll('.gt-svc').forEach(function (b) {
      var svc = b.dataset.gtSvc;
      var on = !!_gConfigured[svc];
      b.classList.toggle('tl-locked', on);
      var old = b.querySelector('.tlock');
      if (on && !old) {
        var title = b.querySelector('.block-title');
        if (title) title.after(guestCard(svc)); else b.prepend(guestCard(svc));
      } else if (!on && old) old.remove();
    });
    renderSourceSwitch(view, keyMode, src);
  }

  function currentSource() {
    if (anyOwn()) return 'own';
    return lsGet(LS_SRC) === 'own' ? 'own' : 'key';
  }

  function renderSourceSwitch(view, keyMode, src) {
    var host = view.querySelector('.tl-source');
    if (!keyMode) { if (host) host.remove(); return; }
    if (!host) {
      host = document.createElement('div');
      host.className = 'block tl-source';
      var body = view.querySelector('.view-body') || view;
      body.prepend(host);
    }
    host.innerHTML =
      '<div class="block-title">' + esc(tr('tl.source_title')) + '</div>' +
      '<div class="tl-seg" role="radiogroup" aria-label="' + esc(tr('tl.source_title')) + '">' +
      '<button type="button" role="radio" data-src="key" aria-checked="' + (src === 'key') + '">' + esc(tr('tl.src_key')) + '</button>' +
      '<button type="button" role="radio" data-src="own" aria-checked="' + (src === 'own') + '">' + esc(tr('tl.src_own')) + '</button>' +
      '<span class="tl-seg-thumb" aria-hidden="true"></span></div>' +
      '<div class="tl-source-note">' + esc(tr(src === 'key' ? 'tl.src_key_note' : 'tl.src_own_note')) + '</div>';
    host.querySelectorAll('[data-src]').forEach(function (b) {
      b.addEventListener('click', function () { chooseSource(b.dataset.src); });
    });
  }

  async function chooseSource(src) {
    if (src === currentSource()) return;
    if (src === 'own') { lsSet(LS_SRC, 'own'); applyGuest(); return; }
    // назад на ключ: свои токены есть → их надо стереть, иначе сервер продолжит качать ими
    if (anyOwn()) {
      if (!confirm(tr('tl.src_key_confirm'))) return;
      var keys = {};
      var fields = (typeof _gtFields !== 'undefined' && _gtFields) || {};
      Object.keys(_gConfigured).forEach(function (svc) {
        if (_gConfigured[svc]) (fields[svc] || []).forEach(function (k) { keys[k] = ''; });
      });
      if (Object.keys(keys).length && typeof _gtPost === 'function') {
        try {
          var r = await _gtPost(keys);
          if (!r || !r.ok) { if (typeof toast === 'function') toast(tr('dlg.err'), 'var(--red)'); return; }
          if (typeof _refreshSearchSvcSelect === 'function') _refreshSearchSvcSelect();
        } catch (_) { if (typeof toast === 'function') toast(tr('err.network'), 'var(--red)'); return; }
      }
    }
    lsSet(LS_SRC, 'key');
    applyGuest();
  }

  // ── провода: оборачиваем штатные функции, а не дублируем их ──────────────
  function wrap(name, after) {
    var orig = window[name];
    if (typeof orig !== 'function' || orig.__tlock) return;
    var w = function () {
      var res = orig.apply(this, arguments);
      Promise.resolve(res).then(function () { try { after.apply(null, arguments); } catch (_) {} }, function () {});
      return res;
    };
    w.__tlock = true;
    window[name] = w;
  }

  function install() {
    wrap('loadTokensToUI', function () { refreshOwner(); });
    var origBadges = window._gtBadges;
    if (typeof origBadges === 'function' && !origBadges.__tlock) {
      var wb = function (configured) {
        var r = origBadges.apply(this, arguments);
        _gConfigured = configured || null;
        try { applyGuest(); } catch (_) {}
        return r;
      };
      wb.__tlock = true;
      window._gtBadges = wb;
    }
  }

  window.RpTokenLock = { refreshOwner: refreshOwner, applyGuest: applyGuest, OWNER: OWNER };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
})();
