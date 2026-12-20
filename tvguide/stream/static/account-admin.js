'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let state = null, nextId = 1, dirty = false, busy = false;
  const profiles = $('profiles');

  function status(message, mode = 'ready') {
    $('status').textContent = message;
    $('status').dataset.state = mode;
  }
  function controls(value) {
    busy = value;
    document.body.dataset.busy = String(value);
    $('config').inert = value;
    $('save').disabled = value || !state;
    $('add').disabled = value || !state;
    $('reload').disabled = value;
    $('kids').disabled = value;
  }
  function edited() {
    dirty = true;
    status(`Unsaved edits · based on revision ${state.document.revision}`, 'dirty');
  }
  function card(profile) {
    const section = $('profile-template').content.firstElementChild.cloneNode(true);
    section.dataset.id = String(profile.id);
    section.querySelector('h3').textContent = `Profile ${profile.id}`;
    for (const key of ['username', 'pin', 'role', 'avatar', 'enabled', 'customization']) {
      const field = section.querySelector(`[data-key="${key}"]`);
      const value = profile[key];
      if (key === 'enabled') field.checked = value;
      else if (key === 'customization') field.value = JSON.stringify(value, null, 2);
      else field.value = value ?? (key === 'avatar' ? '📺' : '');
    }
    section.querySelector('.remove').addEventListener('click', () => {
      section.remove();
      edited();
    });
    section.addEventListener('input', edited);
    section.addEventListener('change', edited);
    profiles.appendChild(section);
  }
  async function responseData(response) {
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Request failed (${response.status})`);
    return result;
  }
  async function load() {
    controls(true);
    status('Reading latest local configuration…');
    try {
      const result = await responseData(await fetch('/api/config', {cache: 'no-store'}));
      state = result;
      nextId = result.next_id;
      profiles.replaceChildren();
      result.document.accounts.forEach(card);
      $('kids').value = result.document.kids_channels.join('\n');
      $('inventory').textContent = result.channels.length
        ? result.channels.map(c => `${c.slug} — ${c.name}`).join(' · ')
        : 'No channels in this database.';
      const archived = result.profiles.filter(p => p.archived_at !== null).length;
      $('retained').textContent = `${result.document.accounts.length} configured · ${archived} archived identities retained`;
      dirty = false;
      status(`Loaded revision ${result.document.revision} · no unsaved edits`);
    } catch (error) {
      state = null;
      status(error.message, 'error');
    } finally { controls(false); }
  }
  function snapshot() {
    const document = {
      version: 1, revision: state.document.revision,
      kids_channels: $('kids').value.split(/[\s,]+/).filter(Boolean),
      accounts: []
    };
    for (const section of profiles.children) {
      const value = key => section.querySelector(`[data-key="${key}"]`).value;
      const role = value('role');
      document.accounts.push({
        id: Number(section.dataset.id), username: value('username'), pin: value('pin') || null,
        role, avatar: value('avatar'),
        enabled: section.querySelector('[data-key="enabled"]').checked,
        channels: {allowed: role === 'adult' ? 'all' : 'designated'},
        customization: JSON.parse(value('customization'))
      });
    }
    return document;
  }
  $('add').addEventListener('click', () => {
    card({id: nextId++, username: '', pin: null, role: 'adult', enabled: true,
      channels: {allowed: 'all'}, customization: {}, avatar: '📺'});
    edited();
  });
  $('kids').addEventListener('input', edited);
  $('reload').addEventListener('click', () => {
    if (!dirty || window.confirm('Discard staged edits and load the newest revision?')) load();
  });
  $('config').addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !state) return;
    let document;
    try { document = snapshot(); }
    catch (_) { status('Customization must be valid JSON. No changes were applied.', 'error'); return; }
    controls(true);
    status('Validating and syncing local accounts…');
    try {
      await responseData(await fetch('/api/config', {
        method: 'POST', headers: {'Content-Type': 'application/json',
          'X-CSRF-Token': state.csrf, 'If-Match': state.etag},
        body: JSON.stringify(document)
      }));
      // The completed write has its own revision. Fetch the complete inventory.
      dirty = false;
      await load();
    } catch (error) {
      status(`${error.message}. Edits retained here; reload before retrying a conflict.`, 'error');
    } finally { controls(false); }
  });
  window.addEventListener('beforeunload', event => {
    if (dirty) { event.preventDefault(); event.returnValue = ''; }
  });
  load();
})();
