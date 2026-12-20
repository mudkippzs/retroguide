/* Shared cookie-session UI. Never persist PINs or take an account id for progress. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const nativeFetch = window.fetch.bind(window);
  const loginPage = !!$('profile-list');
  const playing = new WeakSet();
  let stopped = false, account = null, mediaSession = null, stopPlayer = () => {}, historyRequest = 0;
  let historyProfile = null, historyOffset = 0, historyBefore = null;
  const store = {
    get(key) { try { return localStorage.getItem(key); } catch (_) { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch (_) {} },
    remove(key) { try { localStorage.removeItem(key); } catch (_) {} }
  };
  function clearLegacy() {
    ['retro_prev_ch', 'retro_last_ch', 'retro_hidden_ch', 'retro_cat'].forEach(k => store.remove(k));
  }
  clearLegacy();
  function stop() {
    if (stopped) return;
    stopped = true;
    try { stopPlayer(); } catch (_) { /* Always clear the media even if a player already died. */ }
    document.querySelectorAll('video').forEach(video => {
      video.pause();
      video.removeAttribute('src');
      video.load();
    });
    document.querySelectorAll('input').forEach(input => { input.value = ''; });
    document.querySelectorAll('#account-history,#bingelist,#guidelist,#chanlist,#chrail,#gchrail,#sheet')
      .forEach(el => el.replaceChildren());
    document.querySelectorAll('#pwrap,#scrim').forEach(el => { el.hidden = true; });
    clearLegacy();
    document.body.inert = true;
  }
  function returnToPicker() {
    stop();
    // The session-gated page renders the picker when the cookie has expired.
    location.replace(pickerDestination());
  }
  function pickerDestination() {
    if (location.pathname === '/embed') return '/embed' + (location.search || '');
    return location.pathname === '/m' ? '/m' : '/';
  }
  function announceSessionChange() {
    store.set('retro_session_epoch', Date.now() + ':' + Math.random());
  }
  window.addEventListener('storage', event => {
    if (!loginPage && event.key === 'retro_session_epoch') returnToPicker();
  });
  window.addEventListener('pageshow', event => {
    if (!loginPage && event.persisted) location.reload();
  });
  document.addEventListener('play', event => {
    if (stopped && event.target && typeof event.target.pause === 'function') event.target.pause();
  }, true);
  document.addEventListener('playing', event => { playing.add(event.target); }, true);
  ['pause', 'waiting', 'stalled', 'ended', 'seeking', 'emptied'].forEach(name => {
    document.addEventListener(name, event => { playing.delete(event.target); }, true);
  });
  window.fetch = async (...args) => {
    if (stopped) throw new Error('Profile session ended');
    const [input, init = {}] = args;
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    if (account && url.origin === location.origin) {
      const headers = new Headers(init.headers || (input instanceof Request ? input.headers : undefined));
      headers.set('X-Retro-Account', String(account.id));
      args = [input, {...init, headers}];
    }
    const response = await nativeFetch(...args);
    if (!loginPage && response.status === 401 && url.pathname !== '/api/pin') {
      returnToPicker();
      throw new Error('Profile session expired');
    }
    if (stopped) throw new Error('Profile session ended');
    return response;
  };
  async function request(path, body) {
    const response = await window.fetch(path, body === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    const data = await response.json().catch(() => ({}));
    if (stopped) throw new Error('Profile session ended');
    if (!response.ok) throw new Error(data.error || 'Request failed (' + response.status + ')');
    return data;
  }
  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function avatar(profile) {
    // Configured emoji/names remain text, including anything resembling HTML.
    return String(profile.avatar || '📺');
  }
  async function logout() {
    stop();
    try {
      const response = await nativeFetch('/api/logout', {method: 'POST',
        headers: {'Content-Type': 'application/json',
          ...(account ? {'X-Retro-Account': String(account.id)} : {})}, body: '{}'});
      if (response.status === 401) {
        location.replace(pickerDestination());
        return;
      }
      if (!response.ok) throw new Error('Sign out failed');
      announceSessionChange();
      location.replace(pickerDestination());
    } catch (_) {
      document.body.inert = false;
      const status = $('account-status');
      if (status) status.textContent = 'Could not sign out. Playback is stopped. Retry switching profile.';
    }
  }
  async function picker() {
    const status = $('login-status'), form = $('login-form');
    let selected = null;
    function choose(profile) {
      selected = profile;
      store.set('retro_account_id', String(profile.id));
      form.reset();
      form.hidden = false;
      $('login-heading').textContent = avatar(profile) + ' ' + profile.name;
      $('login-help').textContent = profile.pin_set ? 'Enter your PIN.' : 'First visit: choose a PIN and confirm it.';
      $('login-confirm-label').hidden = !!profile.pin_set;
      $('login-confirm').required = !profile.pin_set;
      $('login-pin').autocomplete = profile.pin_set ? 'current-password' : 'new-password';
      $('profile-list').querySelectorAll('button').forEach(b =>
        b.setAttribute('aria-pressed', String(b.dataset.id === String(profile.id))));
      status.textContent = '';
      $('login-pin').focus();
    }
    form.onsubmit = async event => {
      event.preventDefault();
      if (!selected) return;
      const pin = $('login-pin').value;
      if (!selected.pin_set && pin !== $('login-confirm').value) {
        status.textContent = 'PINs do not match.'; return;
      }
      const button = form.querySelector('button');
      button.disabled = true;
      try {
        const data = await request('/api/login', {account_id: Number(selected.id), pin, setup: !selected.pin_set});
        if (!data.ok) throw new Error('Sign in failed');
        announceSessionChange();
        clearLegacy();
        form.reset();
        const next = document.body.dataset.next || '/';
        location.replace(next.startsWith('/') && !next.startsWith('//') && !next.includes('\\') ? next : '/');
      } catch (error) {
        form.reset();
        status.textContent = error.message;
      } finally { button.disabled = false; }
    };
    try {
      const data = await request('/api/accounts');
      const profiles = data.accounts || [];
      $('profile-list').replaceChildren();
      profiles.forEach(profile => {
        const button = element('button');
        button.type = 'button'; button.dataset.id = String(profile.id);
        button.title = 'Sign in as ' + profile.name;
        button.setAttribute('aria-pressed', 'false');
        button.append(element('span', avatar(profile), 'profile-avatar'), element('span', profile.name));
        button.onclick = () => choose(profile);
        $('profile-list').append(button);
      });
      status.textContent = profiles.length ? '' : 'No profiles configured. Ask the local operator to add one.';
      const remembered = profiles.find(p => String(p.id) === store.get('retro_account_id'));
      if (remembered) choose(remembered);
    } catch (error) { status.textContent = error.message; }
  }
  async function history(id, append = false) {
    const sequence = ++historyRequest;
    if (!append || String(id) !== String(historyProfile)) {
      historyProfile = id;
      historyOffset = 0;
      historyBefore = null;
      $('account-history').replaceChildren();
    }
    $('history-more').hidden = true;
    $('history-status').textContent = 'Loading history…';
    try {
      const suffix = historyBefore ? '&before_id=' + historyBefore :
        historyOffset ? '&offset=' + historyOffset : '';
      const data = await request('/api/history?account_id=' + encodeURIComponent(id) + suffix);
      if (sequence !== historyRequest) return;
      const rows = data.history || [];
      rows.forEach(row => {
        const seconds = value => Math.max(0, Math.floor(Number(value) || 0));
        const position = seconds(row.position), duration = seconds(row.duration);
        const timestamp = row.updated_at || row.started_at;
        const date = timestamp ? new Date(typeof timestamp === 'number' ? timestamp * 1000 : timestamp) : null;
        const when = date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : '';
        const title = [row.title || row.key || 'Playback', row.subtitle].filter(Boolean).join(' · ');
        const detail = [row.channel_slug, position + (duration ? '/' + duration : '') + 's',
          row.event, when].filter(Boolean).join(' · ');
        $('account-history').append(element('li', title + '\n' + detail));
      });
      historyOffset += rows.length;
      if (rows.length) historyBefore = rows[rows.length - 1].id || null;
      $('history-more').hidden = !data.has_more;
      $('history-status').textContent = historyOffset ? 'Client-reported playback' : 'No playback reported for this profile.';
    } catch (error) {
      if (sequence === historyRequest) {
        $('history-status').textContent = error.message;
        $('history-more').hidden = !append;
      }
    }
  }
  function wireMenu() {
    $('account-badge').textContent = avatar(account) + ' ' + account.name;
    $('account-badge').onclick = async () => {
      const dialog = $('account-dialog');
      if (!dialog.open) dialog.showModal();
      $('account-heading').textContent = avatar(account) + ' ' + account.name;
      $('account-status').textContent = '';
      $('account-pin-form').reset();
      const select = $('history-account');
      select.replaceChildren(new Option(account.name, account.id));
      $('history-label').hidden = account.role !== 'adult';
      if (account.role === 'adult') {
        try {
          const data = await request('/api/history/accounts');
          select.replaceChildren();
          (data.accounts || []).forEach(profile => {
            const suffix = profile.archived || profile.archived_at ? ' (archived)' : profile.enabled === false || profile.enabled === 0 ? ' (disabled)' : '';
            select.add(new Option(profile.name + suffix, profile.id));
          });
          select.value = String(account.id);
        } catch (error) { $('account-status').textContent = error.message; }
      }
      history(account.id);
    };
    if ($('paccount')) $('paccount').onclick = $('account-badge').onclick;
    $('history-account').onchange = e => history(e.target.value);
    $('history-more').onclick = () => history(historyProfile, true);
    $('account-close').onclick = () => { $('account-pin-form').reset(); $('account-dialog').close(); };
    $('account-dialog').addEventListener('close', () => $('account-pin-form').reset());
    $('account-switch').onclick = logout;
    $('account-pin-form').onsubmit = async event => {
      event.preventDefault();
      const form = event.target;
      const oldPin = form.elements.old_pin.value, newPin = form.elements.new_pin.value;
      if (newPin !== form.elements.confirm_pin.value) {
        $('account-status').textContent = 'PINs do not match.'; return;
      }
      try {
        await request('/api/pin', {old_pin: oldPin, new_pin: newPin});
        form.reset();
        announceSessionChange();
        returnToPicker();
      } catch (error) { form.reset(); $('account-status').textContent = error.message; }
    };
  }
  async function wireAudio() {
    const select = $('audioout');
    if (!select) return;
    const devices = navigator.mediaDevices;
    const supported = typeof HTMLMediaElement !== 'undefined' &&
      typeof HTMLMediaElement.prototype.setSinkId === 'function';
    if (!supported) { select.disabled = true; select.title = 'This browser uses the system audio output'; return; }
    let selected = store.get('retro_sink') || '';
    async function apply(id) {
      for (const video of document.querySelectorAll('video')) await video.setSinkId(id);
      selected = id; store.set('retro_sink', id); select.value = id;
    }
    async function refresh() {
      try {
        const outputs = devices && devices.enumerateDevices ?
          (await devices.enumerateDevices()).filter(d => d.kind === 'audiooutput' && d.deviceId) : [];
        select.replaceChildren(new Option('System audio', ''));
        outputs.forEach((d, index) => {
          if (d.deviceId !== 'default') select.add(new Option(d.label || 'Audio output ' + (index + 1), d.deviceId));
        });
        if (devices && typeof devices.selectAudioOutput === 'function') select.add(new Option('Choose / allow device…', '__choose__'));
        if (selected === 'default') selected = '';
        const exists = !selected || outputs.some(d => d.deviceId === selected);
        if (!exists) selected = '';
        try { await apply(selected); } catch (_) { selected = ''; await apply(''); }
      } catch (_) { select.title = 'Device list unavailable; using system audio'; }
    }
    select.onchange = async () => {
      try {
        let id = select.value;
        if (id === '__choose__') {
          // Permission is requested only by this explicit user action. No microphone request.
          const picked = await devices.selectAudioOutput();
          id = picked.deviceId;
          if (![...select.options].some(o => o.value === id)) select.add(new Option(picked.label || 'Selected audio output', id));
        }
        await apply(id);
      } catch (_) { select.value = selected; select.title = 'Audio device unavailable or permission declined'; }
    };
    if (devices && devices.addEventListener) devices.addEventListener('devicechange', refresh);
    await refresh();
  }
  const ready = loginPage ? Promise.resolve(null) : (async () => {
    try {
      const data = await request('/api/session');
      if (!data.account || !data.media_session) { returnToPicker(); return null; }
      account = data.account;
      mediaSession = data.media_session;
      store.set('retro_account_id', String(account.id));
      wireMenu();
      wireAudio();
      const checkSession = async () => {
        if (stopped) return;
        try {
          const current = await request('/api/session');
          if (!current.account || current.account.id !== account.id ||
              current.media_session !== mediaSession) returnToPicker();
        } catch (_) { /* A transient outage is not an implicit profile switch. */ }
      };
      setInterval(checkSession, 10000);
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden) checkSession();
      });
      return account;
    } catch (_) { returnToPicker(); return null; }
  })();
  window.RetroAccounts = {
    ready,
    get stopped() { return stopped; },
    isPlaying(video) { return !stopped && playing.has(video); },
    registerStop(fn) { stopPlayer = fn; if (stopped) fn(); },
    storageKey(name) { return 'retro_account_' + (account ? account.id : 'none') + '_' + name; },
    storage: store,
    mediaUrl(path) {
      if (stopped || !mediaSession) throw new Error('Profile media session unavailable');
      const url = new URL(path, location.href);
      if (url.origin !== location.origin) throw new Error('Media must use the RetroGuide origin');
      url.searchParams.set('media_session', mediaSession);
      return url.pathname + url.search;
    },
    livePlaybackId(programId) {
      if (stopped || !mediaSession) throw new Error('Profile media session unavailable');
      return mediaSession + ':' + programId;
    },
    playbackId() {
      return globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function' ?
        globalThis.crypto.randomUUID() : Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    }
  };
  if (loginPage) picker();
})();
