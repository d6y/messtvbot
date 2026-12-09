// Design state for the slide editor. Pure functions, no DOM.
// A design is plain JSON: {version, background, layers}. Functions that
// change a design return a new one and leave the old one alone, which keeps
// undo simple.

export const PAGE_W = 1920;
export const PAGE_H = 1080;
export const FONTS = ['sans', 'serif', 'mono', 'display'];
export const FITS = ['cover', 'contain', 'stretch'];
export const DOT_SHAPES = ['square', 'rounded', 'round'];
export const CORNER_SHAPES = ['square', 'rounded'];
export const EC_LEVELS = ['L', 'M', 'Q', 'H'];
export const MIN_SIZE = 24;
export const SNAP_THRESHOLD = 12;

let counter = 0;
export function newId() {
  counter += 1;
  return 'l' + Date.now().toString(36) + counter.toString(36) +
    Math.floor(Math.random() * 1296).toString(36);
}

export function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

export function newDesign() {
  return {
    version: 1,
    background: { color: '#ffffff', image: null },
    layers: [],
  };
}

export function makeTextLayer(over = {}) {
  return {
    id: newId(), type: 'text',
    x: 360, y: 440, w: 1200, h: 200,
    text: 'Your text', font: 'sans', size: 96, color: '#111111',
    bold: false, italic: false, align: 'center', lineHeight: 1.2,
    ...over,
  };
}

export function makeImageLayer(over = {}) {
  return {
    id: newId(), type: 'image',
    x: 560, y: 240, w: 800, h: 600,
    src: '', fit: 'cover',
    ...over,
  };
}

export function makeBoxLayer(over = {}) {
  return {
    id: newId(), type: 'box',
    x: 660, y: 340, w: 600, h: 400,
    fill: '#e0e0e0', borderColor: '#111111', borderWidth: 0, radius: 0,
    ...over,
  };
}

export function makeQrLayer(over = {}) {
  return {
    id: newId(), type: 'qr',
    x: 760, y: 340, w: 400, h: 400,
    text: 'https://example.com',
    dotColor: '#000000', bgColor: '#ffffff', transparentBg: false,
    dotShape: 'square', cornerShape: 'square', ecLevel: 'M', margin: true,
    ...over,
  };
}

const FACTORIES = {
  text: makeTextLayer, image: makeImageLayer, box: makeBoxLayer, qr: makeQrLayer,
};

export function makeLayer(type, over = {}) {
  const make = FACTORIES[type];
  if (!make) throw new Error('unknown layer type: ' + type);
  return make(over);
}

export function findLayer(design, id) {
  return design.layers.find((l) => l.id === id) || null;
}

// Layers are listed bottom to top, so the last one is drawn on top.
export function addLayer(design, layer) {
  const next = clone(design);
  next.layers.push(layer);
  return next;
}

export function updateLayer(design, id, changes) {
  const next = clone(design);
  const i = next.layers.findIndex((l) => l.id === id);
  if (i < 0) return next;
  next.layers[i] = { ...next.layers[i], ...changes };
  if (next.layers[i].type === 'qr') {
    // A qr layer is always square.
    const s = Math.max(next.layers[i].w, next.layers[i].h);
    next.layers[i].w = s;
    next.layers[i].h = s;
  }
  return next;
}

export function removeLayer(design, id) {
  const next = clone(design);
  next.layers = next.layers.filter((l) => l.id !== id);
  return next;
}

// direction: 'up' moves towards the top of the stack, 'down' towards the
// bottom, 'front' and 'back' go all the way.
export function reorderLayer(design, id, direction) {
  const next = clone(design);
  const layers = next.layers;
  const i = layers.findIndex((l) => l.id === id);
  if (i < 0) return next;
  const [layer] = layers.splice(i, 1);
  let j = i;
  if (direction === 'up') j = Math.min(layers.length, i + 1);
  else if (direction === 'down') j = Math.max(0, i - 1);
  else if (direction === 'front') j = layers.length;
  else if (direction === 'back') j = 0;
  layers.splice(j, 0, layer);
  return next;
}

export function moveLayer(layer, dx, dy) {
  return { ...layer, x: layer.x + dx, y: layer.y + dy };
}

// Snap a moved layer to the page edges and the page centre lines. The left,
// centre and right edges try the vertical lines; top, middle and bottom try
// the horizontal ones. Returns the snapped position and the guides hit, each
// {axis: 'x'|'y', at}. An 'x' guide is a vertical line at that x.
export function snapPosition(rect, threshold = SNAP_THRESHOLD, page = {}) {
  const pw = page.w || PAGE_W;
  const ph = page.h || PAGE_H;
  const best = (starts, targets, size) => {
    let pick = null;
    for (const t of targets) {
      for (const off of [0, size / 2, size]) {
        const d = t - (starts + off);
        if (Math.abs(d) <= threshold && (!pick || Math.abs(d) < Math.abs(pick.d))) {
          pick = { d, at: t };
        }
      }
    }
    return pick;
  };
  const guides = [];
  let x = rect.x;
  let y = rect.y;
  const sx = best(rect.x, [0, pw / 2, pw], rect.w);
  if (sx) { x += sx.d; guides.push({ axis: 'x', at: sx.at }); }
  const sy = best(rect.y, [0, ph / 2, ph], rect.h);
  if (sy) { y += sy.d; guides.push({ axis: 'y', at: sy.at }); }
  return { x, y, guides };
}

// Resize from a handle: 'nw', 'n', 'ne', 'e', 'se', 's', 'sw' or 'w'.
// dx and dy are how far the handle moved. The opposite side stays put.
// qr layers stay square. Nothing goes below min.
export function resizeLayer(layer, handle, dx, dy, min = MIN_SIZE) {
  let left = layer.x;
  let top = layer.y;
  let right = layer.x + layer.w;
  let bottom = layer.y + layer.h;
  if (handle.includes('w')) left += dx;
  if (handle.includes('e')) right += dx;
  if (handle.includes('n')) top += dy;
  if (handle.includes('s')) bottom += dy;

  let w = Math.max(min, right - left);
  let h = Math.max(min, bottom - top);
  if (handle.includes('w')) left = right - w;
  if (handle.includes('n')) top = bottom - h;

  if (layer.type === 'qr') {
    const horizontal = handle.includes('w') || handle.includes('e');
    const vertical = handle.includes('n') || handle.includes('s');
    let s;
    if (horizontal && vertical) s = Math.max(w, h);
    else s = horizontal ? w : h;
    s = Math.max(min, s);
    // Keep the corner opposite the handle fixed. A pure edge handle keeps
    // the layer's centre on the other axis.
    const fixedRight = handle.includes('w');
    const fixedBottom = handle.includes('n');
    if (horizontal) {
      left = fixedRight ? layer.x + layer.w - s : layer.x;
    }
    if (vertical) {
      top = fixedBottom ? layer.y + layer.h - s : layer.y;
    }
    if (!vertical) top = layer.y + (layer.h - s) / 2;
    if (!horizontal) left = layer.x + (layer.w - s) / 2;
    w = s;
    h = s;
  }
  return { ...layer, x: left, y: top, w, h };
}

// Undo history. Each entry is a snapshot of the design before a change.
export function createHistory(limit = 100) {
  return { past: [], limit, lastKey: null };
}

// Call before a change, with the design as it is now. Pass a key for a
// stream of changes that should undo as one step, such as a drag: only the
// first push with that key is kept, until endCoalesce is called.
export function pushSnapshot(history, design, key = null) {
  if (key !== null && history.lastKey === key) return history;
  history.past.push(clone(design));
  if (history.past.length > history.limit) history.past.shift();
  history.lastKey = key;
  return history;
}

// Call when a drag or typing burst ends.
export function endCoalesce(history) {
  history.lastKey = null;
  return history;
}

export function canUndo(history) {
  return history.past.length > 0;
}

// Returns the previous design, or null when there is nothing to undo.
export function undo(history) {
  history.lastKey = null;
  return history.past.pop() || null;
}
