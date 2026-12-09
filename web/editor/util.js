// Small pure helpers for the editor and the live and copy pages. No DOM.

import { PAGE_W, PAGE_H, clone, newId } from './design.js';

// A short name for a layer in the layers list.
export function layerLabel(layer) {
  if (layer.type === 'text') {
    const t = String(layer.text || '').replace(/\s+/g, ' ').trim();
    if (!t) return 'Text';
    return t.length > 24 ? t.slice(0, 23) + '…' : t;
  }
  if (layer.type === 'image') return 'Image';
  if (layer.type === 'box') return 'Box';
  if (layer.type === 'qr') {
    const t = String(layer.text || '').replace(/^https?:\/\//, '');
    return 'QR ' + (t.length > 20 ? t.slice(0, 19) + '…' : t);
  }
  return layer.type;
}

// Where to put a new image of iw x ih: as big as fits in max x max,
// keeping its shape, centred on the page.
export function placeImage(iw, ih, max = 800) {
  if (!iw || !ih) return { x: (PAGE_W - max) / 2, y: (PAGE_H - max) / 2, w: max, h: max };
  const k = Math.min(max / iw, max / ih);
  const w = Math.round(iw * k);
  const h = Math.round(ih * k);
  return { x: Math.round((PAGE_W - w) / 2), y: Math.round((PAGE_H - h) / 2), w, h };
}

// Every uploaded image name a design uses, background first, no repeats.
export function imageNames(design) {
  const names = [];
  const add = (n) => { if (n && !names.includes(n)) names.push(n); };
  add(design.background && design.background.image);
  for (const l of design.layers) if (l.type === 'image') add(l.src);
  return names;
}

// Copy another design's background and layers into a new one. Image names
// are swapped through rename (old name to new); names missing from it are
// dropped. Every layer gets a fresh id.
export function copyContent(source, rename = {}) {
  const bg = clone(source.background || { color: '#ffffff', image: null });
  bg.image = bg.image ? rename[bg.image] || null : null;
  const layers = [];
  for (const l of clone(source.layers || [])) {
    if (l.type === 'image') {
      if (!rename[l.src]) continue;
      l.src = rename[l.src];
    }
    l.id = newId();
    layers.push(l);
  }
  return { background: bg, layers };
}

// "Fri 14 Aug 2026, 09:00" in the viewer's own time zone.
export function formatWhen(value, locale = undefined, timeZone = undefined) {
  if (value === null || value === undefined || value === '') return '';
  let d;
  if (typeof value === 'number') d = new Date(value < 1e12 ? value * 1000 : value);
  else d = new Date(value);
  if (isNaN(d.getTime())) return String(value);
  return d.toLocaleString(locale, {
    weekday: 'short', day: 'numeric', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit', timeZone,
  });
}
