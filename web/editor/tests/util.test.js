import test from 'node:test';
import assert from 'node:assert/strict';
import { layerLabel, placeImage, imageNames, copyContent, formatWhen } from '../util.js';
import { makeLayer, PAGE_W, PAGE_H } from '../design.js';

test('layer labels are short and readable', () => {
  assert.equal(layerLabel(makeLayer('text', { text: 'Cake\nFriday' })), 'Cake Friday');
  assert.equal(layerLabel(makeLayer('text', { text: '  ' })), 'Text');
  assert.equal(layerLabel(makeLayer('text', { text: 'x'.repeat(40) })).length, 24);
  assert.equal(layerLabel(makeLayer('qr', { text: 'https://a.example' })), 'QR a.example');
  assert.equal(layerLabel(makeLayer('box')), 'Box');
  assert.equal(layerLabel(makeLayer('image')), 'Image');
});

test('placeImage keeps the shape and centres on the page', () => {
  const r = placeImage(1600, 800);
  assert.deepEqual([r.w, r.h], [800, 400]);
  assert.equal(r.x, (PAGE_W - 800) / 2);
  assert.equal(r.y, (PAGE_H - 400) / 2);
  const tall = placeImage(300, 600);
  assert.deepEqual([tall.w, tall.h], [400, 800]);
});

test('imageNames lists background and image layers once', () => {
  const design = {
    background: { color: '#fff', image: 'img-bg.png' },
    layers: [
      makeLayer('image', { src: 'img-a.png' }),
      makeLayer('box'),
      makeLayer('image', { src: 'img-a.png' }),
      makeLayer('image', { src: 'img-b.jpg' }),
    ],
  };
  assert.deepEqual(imageNames(design), ['img-bg.png', 'img-a.png', 'img-b.jpg']);
});

test('copyContent renames images, drops missing ones and gives new ids', () => {
  const a = makeLayer('image', { src: 'img-a.png' });
  const b = makeLayer('image', { src: 'img-gone.png' });
  const t = makeLayer('text');
  const source = { background: { color: '#123456', image: 'img-bg.png' }, layers: [a, b, t] };
  const out = copyContent(source, { 'img-a.png': 'img-new.png', 'img-bg.png': 'img-bg2.png' });
  assert.equal(out.background.color, '#123456');
  assert.equal(out.background.image, 'img-bg2.png');
  assert.equal(out.layers.length, 2);
  assert.equal(out.layers[0].src, 'img-new.png');
  assert.notEqual(out.layers[0].id, a.id);
  assert.equal(out.layers[1].text, t.text);
  assert.equal(source.layers[0].src, 'img-a.png', 'source left alone');
});

test('formatWhen reads ISO text and epoch seconds', () => {
  const iso = formatWhen('2026-08-14T09:00:00+00:00', 'en-GB', 'UTC');
  assert.match(iso, /14 Aug 2026/);
  assert.match(iso, /09:00/);
  assert.match(formatWhen(1786698000, 'en-GB', 'UTC'), /2026/);
  assert.equal(formatWhen(null), '');
});
