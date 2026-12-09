import test from 'node:test';
import assert from 'node:assert/strict';
import {
  newDesign, makeLayer, makeQrLayer, makeBoxLayer, addLayer, removeLayer,
  reorderLayer, snapPosition, resizeLayer, createHistory, pushSnapshot,
  endCoalesce, undo, canUndo, PAGE_W, PAGE_H,
} from '../design.js';

test('new design has the agreed shape', () => {
  const d = newDesign();
  assert.equal(d.version, 1);
  assert.deepEqual(d.background, { color: '#ffffff', image: null });
  assert.deepEqual(d.layers, []);
});

test('every layer type has id, box and defaults', () => {
  for (const type of ['text', 'image', 'box', 'qr']) {
    const l = makeLayer(type);
    assert.equal(l.type, type);
    for (const k of ['id', 'x', 'y', 'w', 'h']) assert.ok(k in l);
  }
  assert.equal(makeLayer('qr').ecLevel, 'M');
  assert.equal(makeLayer('qr').margin, true);
});

test('snaps edges and centre to page lines', () => {
  const near = snapPosition({ x: 7, y: 300, w: 300, h: 100 });
  assert.equal(near.x, 0);
  assert.deepEqual(near.guides, [{ axis: 'x', at: 0 }]);
  const centre = snapPosition({ x: PAGE_W / 2 - 150 + 5, y: PAGE_H / 2 - 50 - 4, w: 300, h: 100 });
  assert.equal(centre.x, PAGE_W / 2 - 150);
  assert.equal(centre.y, PAGE_H / 2 - 50);
  assert.equal(centre.guides.length, 2);
  const right = snapPosition({ x: PAGE_W - 300 - 6, y: 100, w: 300, h: 100 });
  assert.equal(right.x, PAGE_W - 300);
  const far = snapPosition({ x: 100, y: 100, w: 300, h: 100 });
  assert.deepEqual(far, { x: 100, y: 100, guides: [] });
});

test('undo restores snapshots and respects the limit', () => {
  const h = createHistory(3);
  let d = newDesign();
  assert.equal(canUndo(h), false);
  for (let i = 0; i < 5; i++) {
    pushSnapshot(h, d);
    d = addLayer(d, makeBoxLayer());
  }
  assert.equal(h.past.length, 3);
  d = undo(h);
  assert.equal(d.layers.length, 4);
  assert.equal(undo(createHistory()), null);
});

test('coalesced pushes undo as one step', () => {
  const h = createHistory();
  const d = addLayer(newDesign(), makeBoxLayer({ x: 10 }));
  for (let i = 0; i < 10; i++) pushSnapshot(h, d, 'drag');
  assert.equal(h.past.length, 1);
  endCoalesce(h);
  pushSnapshot(h, d, 'drag');
  assert.equal(h.past.length, 2);
});

test('qr layers stay square when resized', () => {
  const q = makeQrLayer({ x: 100, y: 100, w: 200, h: 200 });
  for (const handle of ['se', 'nw', 'ne', 'sw', 'e', 's', 'w', 'n']) {
    const r = resizeLayer(q, handle, 50, 20);
    assert.equal(r.w, r.h, handle);
  }
  const se = resizeLayer(q, 'se', 50, 20);
  assert.deepEqual([se.x, se.y, se.w], [100, 100, 250]);
  const nw = resizeLayer(q, 'nw', -40, -10);
  assert.deepEqual([nw.x, nw.y, nw.w], [60, 60, 240]);
  // The opposite corner stays fixed.
  assert.equal(nw.x + nw.w, 300);
});

test('non-qr resize is free and has a minimum', () => {
  const b = makeBoxLayer({ x: 0, y: 0, w: 100, h: 100 });
  const r = resizeLayer(b, 'se', 50, -500);
  assert.equal(r.w, 150);
  assert.equal(r.h, 24);
});

test('reorder and remove', () => {
  let d = newDesign();
  const a = makeBoxLayer(); const b = makeBoxLayer(); const c = makeBoxLayer();
  d = addLayer(addLayer(addLayer(d, a), b), c);
  assert.deepEqual(reorderLayer(d, a.id, 'up').layers.map((l) => l.id), [b.id, a.id, c.id]);
  assert.deepEqual(reorderLayer(d, c.id, 'down').layers.map((l) => l.id), [a.id, c.id, b.id]);
  assert.deepEqual(reorderLayer(d, c.id, 'up').layers.map((l) => l.id), [a.id, b.id, c.id]);
  assert.deepEqual(reorderLayer(d, a.id, 'front').layers.map((l) => l.id), [b.id, c.id, a.id]);
  assert.deepEqual(removeLayer(d, b.id).layers.map((l) => l.id), [a.id, c.id]);
});
