// Canvas drawing for the slide editor. The editor view and the 1920x1080
// export both call draw(), so they match exactly. No DOM is used here except
// the canvas context you pass in.

import { PAGE_W, PAGE_H } from './design.js';

// Only fonts every browser has.
export const FONT_STACKS = {
  sans: 'Helvetica, Arial, "Helvetica Neue", sans-serif',
  serif: 'Georgia, "Times New Roman", Times, serif',
  mono: 'Menlo, Consolas, "Courier New", monospace',
  display: 'Impact, "Arial Black", "Helvetica Neue", Arial, sans-serif',
};

export function fontString(layer, size) {
  return (layer.italic ? 'italic ' : '') + (layer.bold ? 'bold ' : '') +
    size + 'px ' + (FONT_STACKS[layer.font] || FONT_STACKS.sans);
}

// ---- Text layout ----

// Wrap text to a width, and shrink the size until it fits the height.
// measure(str, size) returns the width of str at that size in pixels.
// opts: {width, height, size, lineHeight, minSize}
// Returns {lines, size, shrunk, overflow}. shrunk is true when the size had
// to go below the one asked for. overflow is true when it still did not fit
// at minSize.
export function layoutText(measure, text, opts) {
  const { width, height, lineHeight = 1.2, minSize = 8 } = opts;
  const asked = opts.size;
  let size = asked;
  for (;;) {
    const lines = wrapLines(measure, text, size, width);
    const fits = lines.length * size * lineHeight <= height + 0.001;
    if (fits || size <= minSize) {
      return { lines, size, shrunk: size < asked, overflow: !fits };
    }
    size = Math.max(minSize, Math.min(size - 1, Math.floor(size * 0.95)));
  }
}

function wrapLines(measure, text, size, width) {
  const out = [];
  for (const para of String(text).split('\n')) {
    if (para === '') { out.push(''); continue; }
    let line = '';
    for (const word of para.split(' ')) {
      const tryLine = line === '' ? word : line + ' ' + word;
      if (measure(tryLine, size) <= width) { line = tryLine; continue; }
      if (line !== '') { out.push(line); line = ''; }
      // A word wider than the layer is cut by characters.
      if (measure(word, size) <= width) { line = word; continue; }
      let piece = '';
      for (const ch of word) {
        if (piece !== '' && measure(piece + ch, size) > width) {
          out.push(piece);
          piece = ch;
        } else {
          piece += ch;
        }
      }
      line = piece;
    }
    out.push(line);
  }
  return out;
}

// ---- Colour contrast ----

function parseHex(hex) {
  let h = String(hex).replace('#', '');
  if (h.length === 3) h = h.split('').map((c) => c + c).join('');
  const n = parseInt(h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

export function luminance(hex) {
  const [r, g, b] = parseHex(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

// WCAG contrast ratio, from 1 to 21.
export function contrastRatio(hex1, hex2) {
  const a = luminance(hex1);
  const b = luminance(hex2);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

// Is a qr layer likely to scan? Needs a ratio of 4 or more, and dots darker
// than the background. A see-through background is compared with the page
// background colour.
export function qrContrastOk(layer, pageBg = '#ffffff') {
  const bg = layer.transparentBg ? pageBg : layer.bgColor;
  const ratio = contrastRatio(layer.dotColor, bg);
  const darker = luminance(layer.dotColor) < luminance(bg);
  return { ok: ratio >= 4 && darker, ratio, darker };
}

// ---- QR matrix ----

let injectedEncoder = null;

// Use another encoder (for tests, or if the global is not there yet).
export function setQrEncoder(encoder) {
  injectedEncoder = encoder;
}

function getEncoder(encoder) {
  const enc = encoder || injectedEncoder || globalThis.qrcode;
  if (!enc) throw new Error('QR encoder not loaded');
  return enc;
}

// Returns a boolean 2D array, true for a dark module. Type number 0 lets the
// encoder pick the smallest version that holds the text.
export function qrMatrix(text, ecLevel = 'M', encoder = null) {
  const enc = getEncoder(encoder);
  // Send text as UTF-8 so non-ASCII characters scan correctly.
  if (enc.stringToBytesFuncs && enc.stringToBytesFuncs['UTF-8']) {
    enc.stringToBytes = enc.stringToBytesFuncs['UTF-8'];
  }
  const qr = enc(0, ecLevel);
  qr.addData(String(text));
  qr.make();
  const n = qr.getModuleCount();
  const rows = [];
  for (let r = 0; r < n; r++) {
    const row = [];
    for (let c = 0; c < n; c++) row.push(!!qr.isDark(r, c));
    rows.push(row);
  }
  return rows;
}

// ---- Drawing helpers ----

function rrect(ctx, x, y, w, h, r) {
  r = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.arcTo(x + w, y, x + w, y + r, r);
  ctx.lineTo(x + w, y + h - r);
  ctx.arcTo(x + w, y + h, x + w - r, y + h, r);
  ctx.lineTo(x + r, y + h);
  ctx.arcTo(x, y + h, x, y + h - r, r);
  ctx.lineTo(x, y + r);
  ctx.arcTo(x, y, x + r, y, r);
  ctx.closePath();
}

function imageSize(img) {
  return [img.naturalWidth || img.width, img.naturalHeight || img.height];
}

function drawCover(ctx, img, x, y, w, h) {
  const [iw, ih] = imageSize(img);
  if (!iw || !ih) return;
  const k = Math.max(w / iw, h / ih);
  ctx.save();
  ctx.beginPath();
  ctx.rect(x, y, w, h);
  ctx.clip();
  ctx.drawImage(img, x + (w - iw * k) / 2, y + (h - ih * k) / 2, iw * k, ih * k);
  ctx.restore();
}

function drawImageLayer(ctx, layer, img) {
  const { x, y, w, h } = layer;
  if (layer.fit === 'stretch') {
    ctx.drawImage(img, x, y, w, h);
  } else if (layer.fit === 'contain') {
    const [iw, ih] = imageSize(img);
    if (!iw || !ih) return;
    const k = Math.min(w / iw, h / ih);
    ctx.drawImage(img, x + (w - iw * k) / 2, y + (h - ih * k) / 2, iw * k, ih * k);
  } else {
    drawCover(ctx, img, x, y, w, h);
  }
}

function drawBox(ctx, layer) {
  const { x, y, w, h } = layer;
  const bw = layer.borderWidth || 0;
  ctx.beginPath();
  rrect(ctx, x, y, w, h, layer.radius || 0);
  ctx.fillStyle = layer.fill;
  ctx.fill();
  if (bw > 0) {
    // Draw the border inside the box edge.
    ctx.beginPath();
    rrect(ctx, x + bw / 2, y + bw / 2, w - bw, h - bw,
      Math.max(0, (layer.radius || 0) - bw / 2));
    ctx.lineWidth = bw;
    ctx.strokeStyle = layer.borderColor;
    ctx.stroke();
  }
}

// Draw text. Returns true when the text had to shrink or still overflows.
function drawText(ctx, layer) {
  const measure = (s, size) => {
    ctx.font = fontString(layer, size);
    return ctx.measureText(s).width;
  };
  const res = layoutText(measure, layer.text || '', {
    width: layer.w, height: layer.h, size: layer.size,
    lineHeight: layer.lineHeight || 1.2,
  });
  ctx.font = fontString(layer, res.size);
  ctx.fillStyle = layer.color;
  ctx.textBaseline = 'middle';
  ctx.textAlign = layer.align || 'left';
  const ax = layer.align === 'center' ? layer.x + layer.w / 2
    : layer.align === 'right' ? layer.x + layer.w : layer.x;
  const step = res.size * (layer.lineHeight || 1.2);
  res.lines.forEach((line, i) => {
    ctx.fillText(line, ax, layer.y + step * i + step / 2);
  });
  return res.shrunk || res.overflow;
}

function inFinder(r, c, n) {
  return (r < 7 && c < 7) || (r < 7 && c >= n - 7) || (r >= n - 7 && c < 7);
}

function drawQr(ctx, layer, pageBg) {
  let m;
  try {
    m = qrMatrix(layer.text || ' ', layer.ecLevel || 'M');
  } catch (e) {
    return false;
  }
  const n = m.length;
  const quiet = layer.margin === false ? 0 : 4;
  const cell = layer.w / (n + quiet * 2);
  const ox = layer.x + quiet * cell;
  const oy = layer.y + quiet * cell;
  if (!layer.transparentBg) {
    ctx.fillStyle = layer.bgColor;
    ctx.fillRect(layer.x, layer.y, layer.w, layer.h);
  }
  ctx.fillStyle = layer.dotColor;
  const shape = layer.dotShape || 'square';
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (!m[r][c] || inFinder(r, c, n)) continue;
      const x = ox + c * cell;
      const y = oy + r * cell;
      if (shape === 'square') {
        // A hair of overlap hides gaps between neighbours.
        ctx.fillRect(x, y, cell + 0.4, cell + 0.4);
      } else {
        ctx.beginPath();
        if (shape === 'round') ctx.arc(x + cell / 2, y + cell / 2, cell / 2, 0, Math.PI * 2);
        else rrect(ctx, x, y, cell, cell, cell * 0.35);
        ctx.fill();
      }
    }
  }
  const rounded = layer.cornerShape === 'rounded';
  for (const [r, c] of [[0, 0], [0, n - 7], [n - 7, 0]]) {
    const x = ox + c * cell;
    const y = oy + r * cell;
    ctx.beginPath();
    // Outer ring and inner square. Filling with the even-odd rule leaves
    // the gap between them open, so a see-through background stays so.
    rrect(ctx, x, y, 7 * cell, 7 * cell, rounded ? 2 * cell : 0);
    rrect(ctx, x + cell, y + cell, 5 * cell, 5 * cell, rounded ? 1.2 * cell : 0);
    ctx.fill('evenodd');
    ctx.beginPath();
    rrect(ctx, x + 2 * cell, y + 2 * cell, 3 * cell, 3 * cell, rounded ? 1 * cell : 0);
    ctx.fill();
  }
  return true;
}

// ---- Main entry ----

// Draw the whole design. ctx is a 2D canvas context. opts:
//   scale: canvas pixels per page pixel (default 1)
//   images: {uploadName: loaded image}
//   placeholders: draw a light box for image layers whose image is missing
// Returns {flagged: [layer ids whose text shrank or overflowed]}.
export function draw(ctx, design, opts = {}) {
  const scale = opts.scale || 1;
  const images = opts.images || {};
  const flagged = [];
  ctx.save();
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  ctx.fillStyle = design.background.color;
  ctx.fillRect(0, 0, PAGE_W, PAGE_H);
  const bgImg = design.background.image && images[design.background.image];
  if (bgImg) drawCover(ctx, bgImg, 0, 0, PAGE_W, PAGE_H);

  for (const layer of design.layers) {
    ctx.save();
    if (layer.type === 'box') {
      drawBox(ctx, layer);
    } else if (layer.type === 'text') {
      if (drawText(ctx, layer)) flagged.push(layer.id);
    } else if (layer.type === 'image') {
      const img = images[layer.src];
      if (img) {
        drawImageLayer(ctx, layer, img);
      } else if (opts.placeholders) {
        ctx.fillStyle = '#e6e6e6';
        ctx.fillRect(layer.x, layer.y, layer.w, layer.h);
      }
    } else if (layer.type === 'qr') {
      drawQr(ctx, layer, design.background.color);
    }
    ctx.restore();
  }
  ctx.restore();
  return { flagged };
}
