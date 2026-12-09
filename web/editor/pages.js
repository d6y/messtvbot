// The Make live and Copy pages. Both show the slide's PNG and one button.

import { formatWhen } from './util.js';

const $ = (id) => document.getElementById(id);
const designId = new URLSearchParams(location.search).get('id');
const api = (path = '') => '/editor/api/designs/' + encodeURIComponent(designId || '') + path;

function note(text, warn = false) {
  const n = $('note');
  n.textContent = text;
  n.classList.toggle('warn', warn);
  n.hidden = !text;
}

async function errorText(res) {
  try {
    const body = await res.json();
    if (body && body.error) return body.error;
  } catch (e) { /* not JSON */ }
  return 'the server said ' + res.status;
}

// Load the design's status. Shows a message and returns null when the
// slide is missing or the server can't be reached.
async function load() {
  $('edit').href = './?id=' + encodeURIComponent(designId || '');
  let res = null;
  try {
    if (designId) res = await fetch(api());
  } catch (e) {
    note("Couldn't reach the server. Check you're on the right network.", true);
    return null;
  }
  if (!res || res.status === 404) {
    $('heading').textContent = "This slide doesn't exist";
    $('edit').hidden = true;
    return null;
  }
  if (!res.ok) {
    note("Couldn't load this slide: " + await errorText(res), true);
    return null;
  }
  const data = await res.json();
  if (data.has_png) {
    const img = $('preview');
    img.src = api('/files/slide.png') + '?t=' + Date.now();
    img.hidden = false;
  }
  return data;
}

function editFirst() {
  $('go').hidden = true;
  note('Edit it first. The slide has nothing on it yet.', true);
}

export async function initLive() {
  const data = await load();
  if (!data) return;
  if (!data.has_png) return editFirst();
  const go = $('go');
  const label = () => (data.status === 'live' ? 'Update the TV' : 'Put it on the TV');
  go.textContent = label();
  go.hidden = false;
  if (data.status === 'live') {
    note('On the TV until ' + formatWhen(data.remove_at) + '. Press Update the TV to show your latest changes.');
  }
  go.addEventListener('click', async () => {
    go.disabled = true;
    try {
      const res = await fetch(api('/live'), { method: 'POST' });
      if (res.status === 409) return editFirst();
      if (!res.ok) throw new Error(await errorText(res));
      const body = await res.json();
      data.status = body.status || 'live';
      $('heading').textContent = 'This slide is on the TV';
      go.textContent = label();
      note('On the TV until ' + formatWhen(body.remove_at) + '.');
    } catch (e) {
      note("Couldn't put it on the TV: " + e.message, true);
    } finally {
      go.disabled = false;
    }
  });
}

export async function initCopy() {
  const data = await load();
  if (!data) return;
  const go = $('go');
  go.hidden = false;
  go.addEventListener('click', async () => {
    go.disabled = true;
    note('Making a copy…');
    try {
      const res = await fetch(api('/copy'), { method: 'POST' });
      if (!res.ok) throw new Error(await errorText(res));
      const body = await res.json();
      location.href = './?id=' + encodeURIComponent(body.id);
    } catch (e) {
      note("Couldn't make a copy: " + e.message, true);
      go.disabled = false;
    }
  });
}
