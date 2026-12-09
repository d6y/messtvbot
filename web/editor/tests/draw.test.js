import test from 'node:test';
import assert from 'node:assert/strict';
import { layoutText, qrMatrix, contrastRatio, qrContrastOk, setQrEncoder } from '../draw.js';
import { qrcode } from './helpers.js';

// Every character is 0.5 of the font size wide.
const measure = (s, size) => s.length * size * 0.5;

test('wraps words by width', () => {
  // At size 20 each char is 10 wide, so 100 wide holds 10 chars.
  const r = layoutText(measure, 'hello brave new world', { width: 100, height: 1000, size: 20 });
  assert.deepEqual(r.lines, ['hello', 'brave new', 'world']);
  assert.equal(r.shrunk, false);
  assert.equal(r.size, 20);
});

test('keeps explicit newlines and blank lines', () => {
  const r = layoutText(measure, 'a\n\nb', { width: 500, height: 1000, size: 20 });
  assert.deepEqual(r.lines, ['a', '', 'b']);
});

test('cuts a word wider than the layer', () => {
  const r = layoutText(measure, 'abcdefghijkl', { width: 50, height: 1000, size: 20 });
  assert.deepEqual(r.lines, ['abcde', 'fghij', 'kl']);
});

test('shrinks to fit the height and says so', () => {
  const opts = { width: 100, height: 60, size: 40, lineHeight: 1.2 };
  const r = layoutText(measure, 'hello brave new world', opts);
  assert.equal(r.shrunk, true);
  assert.equal(r.overflow, false);
  assert.ok(r.size < 40);
  assert.ok(r.lines.length * r.size * 1.2 <= 60);
});

test('reports overflow when even the minimum size does not fit', () => {
  const r = layoutText(measure, 'a\nb\nc\nd\ne\nf', { width: 100, height: 10, size: 40, minSize: 8 });
  assert.equal(r.size, 8);
  assert.equal(r.overflow, true);
});

test('contrast ratio', () => {
  assert.equal(Math.round(contrastRatio('#000000', '#ffffff') * 100) / 100, 21);
  assert.equal(contrastRatio('#fff', '#fff'), 1);
});

test('qr contrast check', () => {
  const base = { dotColor: '#000000', bgColor: '#ffffff', transparentBg: false };
  assert.equal(qrContrastOk(base).ok, true);
  assert.equal(qrContrastOk({ ...base, dotColor: '#cccccc' }).ok, false);
  // Light dots on a dark background do not scan on most phones.
  assert.equal(qrContrastOk({ ...base, dotColor: '#ffffff', bgColor: '#000000' }).ok, false);
  // See-through background uses the page colour.
  assert.equal(qrContrastOk({ ...base, transparentBg: true }, '#000000').ok, false);
  assert.equal(qrContrastOk({ ...base, transparentBg: true }, '#ffffff').ok, true);
});

function finderOk(m, r0, c0) {
  for (let r = 0; r < 7; r++) {
    for (let c = 0; c < 7; c++) {
      const ring = r === 0 || r === 6 || c === 0 || c === 6;
      const core = r >= 2 && r <= 4 && c >= 2 && c <= 4;
      if (m[r0 + r][c0 + c] !== (ring || core)) return false;
    }
  }
  return true;
}

test('qr matrix for a known link at each error level', () => {
  const sizes = {};
  for (const level of ['L', 'M', 'Q', 'H']) {
    const m = qrMatrix('https://example.com', level, qrcode);
    const n = m.length;
    assert.ok(m.every((row) => row.length === n));
    assert.equal((n - 17) % 4, 0, level);
    const version = (n - 17) / 4;
    assert.ok(version >= 1 && version <= 40);
    assert.ok(finderOk(m, 0, 0), level + ' top left');
    assert.ok(finderOk(m, 0, n - 7), level + ' top right');
    assert.ok(finderOk(m, n - 7, 0), level + ' bottom left');
    sizes[level] = n;
  }
  // 19 bytes: version 2 holds 32 (L), 26 (M), 20 (Q) and 14 (H) bytes.
  assert.equal(sizes.L, 25);
  assert.equal(sizes.M, 25);
  assert.equal(sizes.Q, 25);
  assert.equal(sizes.H, 29);
  assert.ok(sizes.L <= sizes.M && sizes.M <= sizes.Q && sizes.Q <= sizes.H);
});

test('qrMatrix uses the global encoder or an injected one', () => {
  globalThis.qrcode = qrcode;
  assert.equal(qrMatrix('hi', 'M').length, 21);
  delete globalThis.qrcode;
  setQrEncoder(qrcode);
  assert.equal(qrMatrix('hi', 'M').length, 21);
  setQrEncoder(null);
  assert.throws(() => qrMatrix('hi', 'M'), /not loaded/);
});
