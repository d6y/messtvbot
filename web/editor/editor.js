// The slide editor page: canvas view, DOM overlay for selection and text
// editing, side panel, autosave. Drawing lives in draw.js and state helpers
// in design.js, so this file is mostly events and DOM.

import * as D from './design.js';
import { draw, layoutText, fontString, qrContrastOk } from './draw.js';
import { layerLabel, placeImage, imageNames, copyContent } from './util.js';

const $ = (id) => document.getElementById(id);
const designId = new URLSearchParams(location.search).get('id');
const api = (path = '', id = designId) =>
  '/editor/api/designs/' + encodeURIComponent(id) + path;
const fileUrl = (name, id = designId) => api('/files/' + encodeURIComponent(name), id);

const MAX_UPLOAD = 10 * 1024 * 1024;

const st = {
  design: null,
  status: 'draft',
  history: D.createHistory(),
  selected: null,
  editing: null,  // id of the text layer being typed into
  drag: null,
  guides: [],
  flagged: [],
  images: new Map(),  // upload name -> {img, ready, failed}
  scale: 1,
  changeSeq: 0,
  recent: [],
  uploadFor: 'new',  // what the file picker is for: new, replace, background
};

const save = { timer: null, running: null, again: false, savedSeq: 0, error: null };

// ---- Small DOM helpers ----

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

function button(text, onClick, className) {
  const b = el('button', className, text);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

let toastTimer = null;
function showError(text) {
  let t = $('toast');
  if (!t) {
    t = el('div', 'toast');
    t.id = 'toast';
    t.setAttribute('role', 'alert');
    document.body.append(t);
  }
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 6000);
}

function fail(text) {
  $('app').hidden = true;
  document.querySelector('.bar-actions').hidden = true;
  const m = $('message');
  m.textContent = text;
  m.hidden = false;
}

// ---- Images ----

function loadImage(name, fromId = designId) {
  const key = fromId === designId ? name : fromId + '/' + name;
  let entry = st.images.get(key);
  if (!entry) {
    const img = new Image();
    entry = { img, failed: false };
    entry.ready = new Promise((resolve) => {
      img.onload = () => { resolve(); if (st.design) render({ keepPanel: true }); };
      img.onerror = () => { entry.failed = true; resolve(); };
    });
    img.src = fileUrl(name, fromId);
    st.images.set(key, entry);
  }
  return entry;
}

// The loaded images a design uses, for draw().
function imagesFor(design) {
  const out = {};
  for (const name of imageNames(design)) {
    const { img } = loadImage(name);
    if (img.complete && img.naturalWidth) out[name] = img;
  }
  return out;
}

function allImagesReady(design) {
  return Promise.all(imageNames(design).map((n) => loadImage(n).ready));
}

async function errorText(res) {
  try {
    const body = await res.json();
    if (body && body.error) return body.error;
  } catch (e) { /* not JSON */ }
  return 'the server said ' + res.status;
}

async function uploadImage(blob) {
  if (!blob.type || !blob.type.startsWith('image/')) {
    throw new Error("That file isn't an image.");
  }
  if (blob.size > MAX_UPLOAD) throw new Error('That image is too big. The limit is 10 MB.');
  const res = await fetch(api('/images'), {
    method: 'POST', headers: { 'Content-Type': blob.type }, body: blob,
  });
  if (res.status === 413) throw new Error('That image is too big. The limit is 10 MB.');
  if (!res.ok) throw new Error("Couldn't upload that image: " + await errorText(res));
  const { name } = await res.json();
  const entry = loadImage(name);
  await entry.ready;
  if (entry.failed) throw new Error("Couldn't show that image. Try a PNG or JPEG.");
  return { name, img: entry.img };
}

async function addImageFile(file, mode = 'new') {
  try {
    const { name, img } = await uploadImage(file);
    if (mode === 'background') {
      setBackground({ image: name });
    } else if (mode === 'replace' && selectedLayer() && selectedLayer().type === 'image') {
      setLayer({ src: name });
    } else {
      const layer = D.makeImageLayer({ ...placeImage(img.naturalWidth, img.naturalHeight), src: name });
      st.selected = layer.id;
      commit(D.addLayer(st.design, layer));
    }
  } catch (e) {
    showError(e.message);
  }
}

// ---- State changes ----

function selectedLayer() {
  return st.selected ? D.findLayer(st.design, st.selected) : null;
}

// Replace the design with next, keeping an undo step. key coalesces a
// stream of changes (a drag, typing) into one step. keepPanel leaves the
// settings panel alone so an input being used keeps its focus.
function commit(next, { key = null, keepPanel = false } = {}) {
  D.pushSnapshot(st.history, st.design, key);
  st.design = next;
  afterChange(keepPanel);
}

function afterChange(keepPanel = false) {
  if (st.selected && !D.findLayer(st.design, st.selected)) st.selected = null;
  if (st.editing && !D.findLayer(st.design, st.editing)) stopEditing();
  st.changeSeq += 1;
  scheduleSave();
  render({ keepPanel });
}

function setLayer(changes, continuous = false) {
  const l = selectedLayer();
  if (!l) return;
  const key = continuous ? 'panel:' + l.id + ':' + Object.keys(changes).join(',') : null;
  commit(D.updateLayer(st.design, l.id, changes), { key, keepPanel: continuous });
}

function setBackground(changes, continuous = false) {
  const next = D.clone(st.design);
  next.background = { ...next.background, ...changes };
  const key = continuous ? 'panel:bg:' + Object.keys(changes).join(',') : null;
  commit(next, { key, keepPanel: continuous });
}

function select(id) {
  if (st.editing && st.editing !== id) stopEditing();
  if (st.selected === id) return;
  st.selected = id;
  render();
}

function addLayer(type) {
  const layer = D.makeLayer(type);
  st.selected = layer.id;
  commit(D.addLayer(st.design, layer));
  if (type === 'text') startEditing(layer.id, true);
}

function deleteSelected() {
  const l = selectedLayer();
  if (!l) return;
  if (st.editing) stopEditing();
  commit(D.removeLayer(st.design, l.id));
}

function doUndo() {
  if (st.editing) textEd.blur();
  const prev = D.undo(st.history);
  if (!prev) return;
  st.design = prev;
  afterChange();
}

// ---- Saving ----

function savePending() {
  return !!save.timer || !!save.running || st.changeSeq !== save.savedSeq;
}

function scheduleSave(delay = 1000) {
  clearTimeout(save.timer);
  save.timer = setTimeout(runSave, delay);
  showSaveStatus();
}

async function exportBlob(design) {
  await allImagesReady(design);
  const c = document.createElement('canvas');
  c.width = D.PAGE_W;
  c.height = D.PAGE_H;
  draw(c.getContext('2d'), design, { scale: 1, images: imagesFor(design) });
  return new Promise((resolve, reject) => {
    c.toBlob((b) => (b ? resolve(b) : reject(new Error('could not draw the PNG'))), 'image/png');
  });
}

async function saveOnce() {
  const seq = st.changeSeq;
  const snapshot = D.clone(st.design);
  try {
    let res = await fetch(api(), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(snapshot),
    });
    if (!res.ok) throw new Error(await errorText(res));
    const png = await exportBlob(snapshot);
    res = await fetch(api('/slide.png'), {
      method: 'PUT', headers: { 'Content-Type': 'image/png' }, body: png,
    });
    if (!res.ok) throw new Error(await errorText(res));
    save.savedSeq = seq;
    save.error = null;
  } catch (e) {
    save.error = e;
  }
}

// Saves never overlap: a save asked for while one runs waits and then
// saves the latest design once.
function runSave() {
  clearTimeout(save.timer);
  save.timer = null;
  if (save.running) {
    save.again = true;
    return save.running;
  }
  save.running = (async () => {
    do {
      save.again = false;
      await saveOnce();
    } while (save.again && !save.error);
  })().finally(() => {
    save.running = null;
    if (save.error && !save.timer) save.timer = setTimeout(runSave, 5000);
    showSaveStatus();
  });
  showSaveStatus();
  return save.running;
}

// Save now and wait. True when everything is saved.
async function flushSave() {
  clearTimeout(save.timer);
  save.timer = null;
  while (save.running) await save.running;
  if (st.changeSeq !== save.savedSeq) await runSave();
  while (save.running) await save.running;
  return st.changeSeq === save.savedSeq && !save.error;
}

function showSaveStatus() {
  const s = $('save-status');
  s.classList.toggle('error', !!save.error);
  if (save.error) {
    s.textContent = "Couldn't save";
    s.title = String(save.error.message || save.error) + '. Trying again soon.';
  } else {
    s.textContent = savePending() ? 'Saving…' : 'Saved';
    s.title = '';
  }
}

// ---- Rendering ----

const canvas = $('canvas');
const ctx = canvas.getContext('2d');
const overlay = $('overlay');
const measureCtx = document.createElement('canvas').getContext('2d');

const guideLayer = el('div', 'guides');
const selBox = el('div', 'sel');
for (const h of ['nw', 'ne', 'se', 'sw']) {
  const handle = el('div', 'handle h-' + h);
  handle.dataset.handle = h;
  selBox.append(handle);
}
const textEd = el('textarea', 'text-edit');
textEd.hidden = true;
textEd.spellcheck = true;
textEd.setAttribute('aria-label', 'Text');
overlay.append(guideLayer, selBox, textEd);

function textFit(layer) {
  const measure = (s, size) => {
    measureCtx.font = fontString(layer, size);
    return measureCtx.measureText(s).width;
  };
  return layoutText(measure, layer.text || '', {
    width: layer.w, height: layer.h, size: layer.size, lineHeight: layer.lineHeight || 1.2,
  });
}

function render({ keepPanel = false } = {}) {
  drawView();
  renderOverlay();
  renderLayers();
  if (!keepPanel) renderPanel();
  updateNotes();
  renderHeader();
  renderStartFrom();
}

function drawView() {
  const w = $('page').clientWidth;
  if (!w) return;
  st.scale = w / D.PAGE_W;
  const dpr = window.devicePixelRatio || 1;
  const pw = Math.round(w * dpr);
  const ph = Math.round((w * dpr * D.PAGE_H) / D.PAGE_W);
  if (canvas.width !== pw || canvas.height !== ph) {
    canvas.width = pw;
    canvas.height = ph;
  }
  let design = st.design;
  // The text being typed shows in the textarea, so leave it off the canvas.
  if (st.editing) design = D.updateLayer(design, st.editing, { text: '' });
  const res = draw(ctx, design, { scale: pw / D.PAGE_W, images: imagesFor(design), placeholders: true });
  st.flagged = res.flagged;
  const editing = st.editing && D.findLayer(st.design, st.editing);
  if (editing) {
    const fit = textFit(editing);
    if (fit.shrunk || fit.overflow) st.flagged.push(editing.id);
  }
}

function place(node, x, y, w, h) {
  const s = st.scale;
  node.style.left = x * s + 'px';
  node.style.top = y * s + 'px';
  node.style.width = w * s + 'px';
  node.style.height = h * s + 'px';
}

function renderOverlay() {
  const l = selectedLayer();
  selBox.hidden = !l;
  if (l) {
    place(selBox, l.x, l.y, l.w, l.h);
    selBox.classList.toggle('editing', st.editing === l.id);
  }
  guideLayer.replaceChildren(...st.guides.map((g) => {
    const line = el('div', 'guide guide-' + g.axis);
    if (g.axis === 'x') line.style.left = g.at * st.scale + 'px';
    else line.style.top = g.at * st.scale + 'px';
    return line;
  }));
  const ed = st.editing && D.findLayer(st.design, st.editing);
  textEd.hidden = !ed;
  if (ed) {
    place(textEd, ed.x, ed.y, ed.w, ed.h);
    const size = textFit(ed).size * st.scale;
    textEd.style.font = fontString(ed, size);
    textEd.style.lineHeight = String(ed.lineHeight || 1.2);
    textEd.style.color = ed.color;
    textEd.style.textAlign = ed.align || 'left';
    if (textEd.value !== ed.text) textEd.value = ed.text;
  }
}

function renderHeader() {
  $('undo').disabled = !D.canUndo(st.history);
  $('go-live').textContent = st.status === 'live' ? 'Update the TV' : 'Make live';
  showSaveStatus();
}

function renderLayers() {
  const list = el('ol', 'layers');
  const layers = st.design.layers;
  // Top of the stack first, as people expect.
  for (let i = layers.length - 1; i >= 0; i--) {
    const l = layers[i];
    const li = el('li', l.id === st.selected ? 'selected' : '');
    const name = button(layerLabel(l), () => select(l.id), 'layer-name');
    name.dataset.type = l.type;
    const up = button('▲', () => commit(D.reorderLayer(st.design, l.id, 'up')), 'icon');
    up.title = 'Bring forward';
    up.setAttribute('aria-label', 'Bring forward');
    up.disabled = i === layers.length - 1;
    const down = button('▼', () => commit(D.reorderLayer(st.design, l.id, 'down')), 'icon');
    down.title = 'Send backward';
    down.setAttribute('aria-label', 'Send backward');
    down.disabled = i === 0;
    li.append(name, up, down);
    list.append(li);
  }
  const box = $('layers-box');
  if (!layers.length) box.replaceChildren(el('p', 'hint', 'No layers yet. Add one with the buttons above the page.'));
  else box.replaceChildren(list);
}

// ---- Panel controls ----

function row(label, ...controls) {
  const r = el('label', 'row');
  r.append(el('span', 'row-label', label), ...controls);
  return r;
}

function colorInput(value, set) {
  const i = el('input');
  i.type = 'color';
  i.value = value;
  i.addEventListener('input', () => set(i.value, true));
  i.addEventListener('change', () => D.endCoalesce(st.history));
  return i;
}

function numberInput(value, min, max, step, set) {
  const i = el('input');
  i.type = 'number';
  Object.assign(i, { min, max, step, value });
  i.addEventListener('input', () => {
    const v = Number(i.value);
    if (i.value !== '' && Number.isFinite(v)) set(Math.min(max, Math.max(min, v)), true);
  });
  i.addEventListener('change', () => D.endCoalesce(st.history));
  return i;
}

function rangeInput(value, min, max, step, set, format = String) {
  const i = el('input');
  i.type = 'range';
  Object.assign(i, { min, max, step, value });
  const out = el('output', '', format(value));
  i.addEventListener('input', () => {
    out.textContent = format(Number(i.value));
    set(Number(i.value), true);
  });
  i.addEventListener('change', () => D.endCoalesce(st.history));
  const wrap = el('span', 'range');
  wrap.append(i, out);
  return wrap;
}

function selectInput(value, options, set) {
  const s = el('select');
  for (const [v, label] of options) {
    const o = el('option', '', label);
    o.value = v;
    s.append(o);
  }
  s.value = value;
  s.addEventListener('change', () => set(s.value, false));
  return s;
}

function checkbox(checked, label, set) {
  const wrap = el('label', 'check');
  const i = el('input');
  i.type = 'checkbox';
  i.checked = checked;
  i.addEventListener('change', () => set(i.checked, false));
  wrap.append(i, document.createTextNode(' ' + label));
  return wrap;
}

function toggles(items) {
  const g = el('span', 'seg');
  for (const [label, pressed, onClick, title] of items) {
    const b = button(label, onClick);
    b.setAttribute('aria-pressed', String(pressed));
    if (title) { b.title = title; b.setAttribute('aria-label', title); }
    g.append(b);
  }
  return g;
}

function textControls(l) {
  const prop = (name) => (v, cont) => setLayer({ [name]: v }, cont);
  return [
    el('p', 'hint', 'Double-click the text on the page to type.'),
    row('Font', selectInput(l.font, [['sans', 'Sans'], ['serif', 'Serif'], ['mono', 'Mono'], ['display', 'Heavy']], prop('font'))),
    row('Size', numberInput(l.size, 8, 600, 1, prop('size'))),
    row('Colour', colorInput(l.color, prop('color'))),
    row('Style', toggles([
      ['B', l.bold, () => setLayer({ bold: !l.bold }), 'Bold'],
      ['I', l.italic, () => setLayer({ italic: !l.italic }), 'Italic'],
    ])),
    row('Align', toggles([
      ['Left', l.align === 'left', () => setLayer({ align: 'left' })],
      ['Centre', l.align === 'center', () => setLayer({ align: 'center' })],
      ['Right', l.align === 'right', () => setLayer({ align: 'right' })],
    ])),
    row('Line spacing', rangeInput(l.lineHeight || 1.2, 0.8, 2.5, 0.05, prop('lineHeight'), (v) => v.toFixed(2))),
    noteEl('shrink-note', 'The text is too big for its box, so it has been shrunk to fit. Make the box bigger to show it at full size.'),
  ];
}

function imageControls(l) {
  return [
    row('Fit', selectInput(l.fit, [['cover', 'Fill (crop)'], ['contain', 'Fit inside'], ['stretch', 'Stretch']],
      (v) => setLayer({ fit: v }))),
    button('Replace image…', () => pickFile('replace')),
  ];
}

function boxControls(l) {
  const prop = (name) => (v, cont) => setLayer({ [name]: v }, cont);
  return [
    row('Fill', colorInput(l.fill, prop('fill'))),
    row('Border', colorInput(l.borderColor, prop('borderColor'))),
    row('Border width', numberInput(l.borderWidth, 0, 200, 1, prop('borderWidth'))),
    row('Corner radius', rangeInput(l.radius, 0, 540, 1, prop('radius'))),
  ];
}

function qrControls(l) {
  const prop = (name) => (v, cont) => setLayer({ [name]: v }, cont);
  const text = el('input');
  text.type = 'text';
  text.value = l.text;
  text.placeholder = 'https://…';
  text.addEventListener('input', () => setLayer({ text: text.value }, true));
  text.addEventListener('change', () => D.endCoalesce(st.history));
  const bg = colorInput(l.bgColor, prop('bgColor'));
  bg.disabled = !!l.transparentBg;
  return [
    row('Link or text', text),
    row('Dot colour', colorInput(l.dotColor, prop('dotColor'))),
    row('Background', bg),
    checkbox(!!l.transparentBg, 'See-through background', prop('transparentBg')),
    row('Dots', selectInput(l.dotShape, [['square', 'Square'], ['rounded', 'Rounded'], ['round', 'Round']], prop('dotShape'))),
    row('Corners', selectInput(l.cornerShape, [['square', 'Square'], ['rounded', 'Rounded']], prop('cornerShape'))),
    row('Error correction', selectInput(l.ecLevel, [['L', 'Low'], ['M', 'Medium'], ['Q', 'Quartile'], ['H', 'High']], prop('ecLevel'))),
    checkbox(l.margin !== false, 'Quiet margin', prop('margin')),
    noteEl('contrast-note', 'Phones may not scan this: the dots need to be much darker than the background.'),
  ];
}

function noteEl(id, text) {
  const p = el('p', 'note warn', text);
  p.id = id;
  p.hidden = true;
  return p;
}

const TITLES = { text: 'Text', image: 'Image', box: 'Box', qr: 'QR code' };
const CONTROLS = { text: textControls, image: imageControls, box: boxControls, qr: qrControls };

function renderPanel() {
  const box = $('layer-settings');
  const l = selectedLayer();
  if (!l) {
    box.replaceChildren(el('p', 'hint', 'Click a layer on the page to change it.'));
  } else {
    box.replaceChildren(
      el('h2', '', TITLES[l.type]),
      ...CONTROLS[l.type](l),
      button('Delete', deleteSelected, 'danger'),
    );
  }
  const bg = st.design.background;
  const bgBox = $('bg-settings');
  const items = [
    el('h2', '', 'Background'),
    row('Colour', colorInput(bg.color, (v, cont) => setBackground({ color: v }, cont))),
    button(bg.image ? 'Change image…' : 'Add image…', () => pickFile('background')),
  ];
  if (bg.image) items.push(button('Clear image', () => setBackground({ image: null })));
  bgBox.replaceChildren(...items);
}

// Notes that change while an input keeps focus, so they update without a
// panel rebuild.
function updateNotes() {
  const l = selectedLayer();
  const shrink = $('shrink-note');
  if (shrink) shrink.hidden = !(l && st.flagged.includes(l.id));
  const contrast = $('contrast-note');
  if (contrast) contrast.hidden = !(l && l.type === 'qr' && !qrContrastOk(l, st.design.background.color).ok);
}

// ---- Start from an earlier slide ----

function renderStartFrom() {
  const show = st.status === 'draft' && st.design.layers.length === 0 && st.recent.length > 0;
  $('start-from').hidden = !show;
}

async function loadRecent() {
  if (st.status !== 'draft' || st.design.layers.length) return;
  try {
    const res = await fetch('/editor/api/recent');
    if (!res.ok) return;
    const list = await res.json();
    st.recent = list.filter((r) => r.id !== designId).slice(0, 20);
  } catch (e) {
    return;
  }
  const strip = $('start-list');
  strip.replaceChildren(...st.recent.map((r) => {
    const b = button('', () => startFrom(r.id, b), 'thumb');
    const img = el('img');
    img.loading = 'lazy';
    img.alt = 'An earlier slide';
    img.src = r.thumb || fileUrl('slide.png', r.id);
    b.append(img);
    return b;
  }));
  renderStartFrom();
}

async function startFrom(otherId, btn) {
  const strip = $('start-from');
  strip.classList.add('busy');
  btn.classList.add('picked');
  try {
    const res = await fetch(api('', otherId));
    if (!res.ok) throw new Error(await errorText(res));
    const source = (await res.json()).design;
    // The images belong to the other design, so upload a copy of each here.
    const rename = {};
    for (const name of imageNames(source)) {
      const r = await fetch(fileUrl(name, otherId));
      if (!r.ok) continue;
      const blob = await r.blob();
      rename[name] = (await uploadImage(blob)).name;
    }
    const content = copyContent(source, rename);
    if (st.design.layers.length) return;  // someone added a layer meanwhile
    commit({ ...D.clone(st.design), background: content.background, layers: content.layers });
  } catch (e) {
    showError("Couldn't copy that slide: " + e.message);
  } finally {
    strip.classList.remove('busy');
    btn.classList.remove('picked');
  }
}

// ---- Text editing in place ----

function startEditing(id, selectAll = false) {
  const l = D.findLayer(st.design, id);
  if (!l || l.type !== 'text') return;
  st.selected = id;
  st.editing = id;
  textEd.value = l.text;
  render();
  textEd.focus();
  if (selectAll) textEd.select();
}

function stopEditing() {
  if (!st.editing) return;
  st.editing = null;
  D.endCoalesce(st.history);
  textEd.hidden = true;
  if (st.design) render();
}

textEd.addEventListener('input', () => {
  if (!st.editing) return;
  commit(D.updateLayer(st.design, st.editing, { text: textEd.value }),
    { key: 'type:' + st.editing, keepPanel: true });
});
textEd.addEventListener('blur', () => stopEditing());
textEd.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') { ev.preventDefault(); textEd.blur(); }
});

// ---- Pointer: select, move, resize ----

function toPage(ev) {
  const r = overlay.getBoundingClientRect();
  return { x: (ev.clientX - r.left) / st.scale, y: (ev.clientY - r.top) / st.scale };
}

function hitTest(p) {
  const layers = st.design.layers;
  for (let i = layers.length - 1; i >= 0; i--) {
    const l = layers[i];
    if (p.x >= l.x && p.x <= l.x + l.w && p.y >= l.y && p.y <= l.y + l.h) return l;
  }
  return null;
}

overlay.addEventListener('pointerdown', (ev) => {
  if (ev.target === textEd || ev.button !== 0) return;
  const handle = ev.target.dataset ? ev.target.dataset.handle : null;
  const active = document.activeElement;
  if (active && active !== document.body && active !== overlay) active.blur();
  const p = toPage(ev);
  const layer = handle ? selectedLayer() : hitTest(p);
  if (!layer) {
    select(null);
    return;
  }
  const wasSelected = st.selected === layer.id;
  select(layer.id);
  st.drag = {
    mode: handle ? 'resize' : 'move', handle, id: layer.id, start: p,
    startLayer: { ...layer }, moved: false, wasSelected,
    cx: ev.clientX, cy: ev.clientY,
  };
  overlay.setPointerCapture(ev.pointerId);
  ev.preventDefault();
});

overlay.addEventListener('pointermove', (ev) => {
  const d = st.drag;
  if (!d) return;
  if (!d.moved && Math.hypot(ev.clientX - d.cx, ev.clientY - d.cy) < 4) return;
  d.moved = true;
  const p = toPage(ev);
  const dx = p.x - d.start.x;
  const dy = p.y - d.start.y;
  const s = d.startLayer;
  let changes;
  if (d.mode === 'move') {
    const threshold = Math.max(D.SNAP_THRESHOLD, 6 / st.scale);
    const snap = D.snapPosition({ x: s.x + dx, y: s.y + dy, w: s.w, h: s.h }, threshold);
    st.guides = snap.guides;
    changes = { x: Math.round(snap.x), y: Math.round(snap.y) };
  } else {
    const r = D.resizeLayer(s, d.handle, dx, dy);
    changes = { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.w), h: Math.round(r.h) };
  }
  commit(D.updateLayer(st.design, d.id, changes), { key: 'drag:' + d.id, keepPanel: true });
});

function endDrag(ev) {
  const d = st.drag;
  if (!d) return;
  st.drag = null;
  st.guides = [];
  if (d.moved) {
    D.endCoalesce(st.history);
    render({ keepPanel: true });
  } else if (ev.type === 'pointerup' && d.wasSelected && d.mode === 'move') {
    // A second click or tap on a selected text layer starts typing.
    const l = D.findLayer(st.design, d.id);
    if (l && l.type === 'text') startEditing(l.id);
  }
}
overlay.addEventListener('pointerup', endDrag);
overlay.addEventListener('pointercancel', endDrag);

// ---- Keyboard ----

function isTyping(target) {
  if (!target || !target.tagName) return false;
  if (target.isContentEditable || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT') return true;
  return target.tagName === 'INPUT' && ['text', 'number', 'search', 'url'].includes(target.type);
}

// Any form control keeps its own keys (a focused slider uses the arrows,
// a focused button must not turn Backspace into deleting the layer).
function inControl(target) {
  return isTyping(target) || ['INPUT', 'BUTTON', 'SELECT', 'TEXTAREA'].includes(target?.tagName);
}

const NUDGE = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };

document.addEventListener('keydown', (ev) => {
  if (!st.design) return;
  const typing = isTyping(ev.target);
  if ((ev.ctrlKey || ev.metaKey) && !ev.shiftKey && !ev.altKey && ev.key.toLowerCase() === 'z') {
    if (typing) return;
    ev.preventDefault();
    doUndo();
    return;
  }
  if (inControl(ev.target) || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  const l = selectedLayer();
  if (!l) return;
  if (ev.key === 'Delete' || ev.key === 'Backspace') {
    ev.preventDefault();
    deleteSelected();
  } else if (NUDGE[ev.key]) {
    ev.preventDefault();
    const step = ev.shiftKey ? 20 : 1;
    const [dx, dy] = NUDGE[ev.key];
    commit(D.updateLayer(st.design, l.id, { x: l.x + dx * step, y: l.y + dy * step }),
      { key: 'nudge:' + l.id, keepPanel: true });
  } else if (ev.key === 'Escape') {
    select(null);
  } else if (ev.key === 'Enter' && l.type === 'text') {
    ev.preventDefault();
    startEditing(l.id);
  }
});

document.addEventListener('keyup', (ev) => {
  if (NUDGE[ev.key]) D.endCoalesce(st.history);
});

// ---- Files, paste, buttons ----

function pickFile(mode) {
  st.uploadFor = mode;
  const input = $('file-pick');
  input.value = '';
  input.click();
}

function bindPage() {
  for (const b of document.querySelectorAll('[data-add]')) {
    b.addEventListener('click', () => addLayer(b.dataset.add));
  }
  $('add-image').addEventListener('click', () => pickFile('new'));
  $('file-pick').addEventListener('change', (ev) => {
    const file = ev.target.files && ev.target.files[0];
    if (file) addImageFile(file, st.uploadFor);
  });
  document.addEventListener('paste', (ev) => {
    const files = ev.clipboardData ? [...ev.clipboardData.files] : [];
    const image = files.find((f) => f.type.startsWith('image/'));
    if (!image) return;
    ev.preventDefault();
    addImageFile(image, 'new');
  });
  $('undo').addEventListener('click', doUndo);
  $('go-live').addEventListener('click', async () => {
    const b = $('go-live');
    b.disabled = true;
    if (st.editing) textEd.blur();
    const ok = await flushSave();
    b.disabled = false;
    if (ok) location.href = 'live.html?id=' + encodeURIComponent(designId);
    else showError("Couldn't save the slide, so it can't go on the TV yet. Try again in a moment.");
  });
  $('download').addEventListener('click', async (ev) => {
    ev.preventDefault();
    try {
      const blob = await exportBlob(D.clone(st.design));
      const url = URL.createObjectURL(blob);
      const a = el('a');
      a.href = url;
      a.download = 'slide.png';
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (e) {
      showError("Couldn't make the PNG: " + e.message);
    }
  });
  window.addEventListener('beforeunload', (ev) => {
    if (savePending()) {
      ev.preventDefault();
      ev.returnValue = '';
    }
  });
  new ResizeObserver(() => render({ keepPanel: true })).observe($('page'));
}

function buildPanel() {
  const panel = $('panel');
  const layersSec = el('section', 'panel-sec');
  const layersBox = el('div');
  layersBox.id = 'layers-box';
  layersSec.append(el('h2', '', 'Layers'), layersBox);
  const layerSec = el('section', 'panel-sec');
  layerSec.id = 'layer-settings';
  const bgSec = el('section', 'panel-sec');
  bgSec.id = 'bg-settings';
  panel.replaceChildren(layersSec, layerSec, bgSec);
}

function normalise(design) {
  const d = design && typeof design === 'object' ? design : {};
  const base = D.newDesign();
  return {
    ...base, ...d,
    background: { ...base.background, ...(d.background || {}) },
    layers: Array.isArray(d.layers) ? d.layers : [],
  };
}

async function init() {
  if (!designId) return fail("This slide doesn't exist.");
  let res;
  try {
    res = await fetch(api());
  } catch (e) {
    return fail("Couldn't reach the server. Check you're on the right network.");
  }
  if (res.status === 404) return fail("This slide doesn't exist.");
  if (!res.ok) return fail("Couldn't load this slide.");
  const data = await res.json();
  st.design = normalise(data.design);
  st.status = data.status || 'draft';
  $('app').hidden = false;
  buildPanel();
  bindPage();
  render();
  loadRecent();
}

init();
