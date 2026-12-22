import assert from 'node:assert/strict';
import test from 'node:test';
import { FrameIndex } from '../components/app/vision/frame-index.ts';

function vector(x, y) {
  const bytes = Buffer.alloc(768 * 4);
  bytes.writeFloatLE(x, 0);
  bytes.writeFloatLE(y, 4);
  return bytes.toString('base64');
}

const red = vector(1, 0);
const blue = vector(0, 1);
const photo = (label) => new Blob([label], { type: 'image/jpeg' });
const time = (ms) => new Date(ms).toISOString();

test('pairs out-of-order results with the exact photo and searches across sources', async () => {
  const index = new FrameIndex();
  index.addPhoto('a', 1, photo('red'), time(1000));
  index.addVector('b', 1, blue);
  assert.equal(index.size(), 0);
  index.addPhoto('b', 1, photo('blue'), time(3000));
  index.addVector('a', 1, red);
  index.addPhoto('a', 2, photo('dropped'), time(4000));
  index.drop('a', 2);
  index.addVector('a', 2, red);
  assert.equal(index.size(), 2);
  const [best] = await index.find(vector(42, 0));
  assert.equal(await best.photo.text(), 'red');
  assert.equal(best.observedAt, 1000);
  assert.equal(best.score, 1);
  assert.equal(await (await index.find(blue))[0].photo.text(), 'blue');
  index.clear();
  index.addPhoto('a', 2, photo('late'), time(4000));
  assert.equal(index.size(), 0);
  assert.deepEqual(await index.find(red), []);
});

test('keeps the best frame per moment and rejects invalid vectors', async () => {
  const index = new FrameIndex();
  for (const [frame, ms, embedding] of [
    [1, 0, vector(0.8, 0.2)],
    [2, 120, red],
    [3, 3000, vector(0.5, 0.3)],
  ]) {
    index.addVector('cam', frame, embedding);
    index.addPhoto('cam', frame, photo(String(frame)), time(ms));
  }
  const matches = await index.find(red);
  assert.deepEqual(
    matches.map((match) => match.id),
    ['cam:2', 'cam:3']
  );
  assert.throws(() => index.addVector('cam', 4, vector(NaN, 1)));
  await assert.rejects(index.find('b2s='));
});

test('long turns evict old photos and vectors together', async () => {
  const index = new FrameIndex();
  const image = photo('sample');
  for (let i = 0; i < 1502; i++) {
    index.addPhoto('cam', i, image, time(i * 1000));
    index.addVector('cam', i, i < 2 ? red : blue);
  }
  assert.equal(index.size(), 1500);
  assert.ok((await index.find(red)).every((match) => match.score === 0));
});
