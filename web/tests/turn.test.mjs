import assert from 'node:assert/strict';
import test from 'node:test';
import { queueStatus, readTurn } from '../components/app/vision/turn.ts';

const turn = { active: 'a', id: 'turn-1', waiting: ['b', 'c'], count: 2, endsAt: 60000 };

test('only a grant makes the local visitor the publisher', () => {
  assert.deepEqual(readTurn(JSON.stringify(turn)), turn);
  assert.equal(queueStatus(null, 'a', true).state, 'pending');
  assert.equal(queueStatus({ ...turn, id: '' }, 'a', true).state, 'pending');
  assert.equal(queueStatus(turn, 'a', true).state, 'active');
  assert.equal(queueStatus(turn, 'c', true).label, 'Queue position 2');
});

test('a rejoin stays pending until the worker confirms it', () => {
  assert.equal(queueStatus(turn, 'd', false).state, 'watching');
  assert.equal(queueStatus(turn, 'd', true).state, 'pending');
  const crowded = { ...turn, count: 600 };
  assert.equal(queueStatus(crowded, 'd', true).label, 'In queue');
  assert.equal(queueStatus(crowded, 'd', false).state, 'watching');
});

test('missing or malformed queue updates are ignored', () => {
  for (const attribute of [undefined, '{', 'null', '{}', JSON.stringify({ ...turn, count: 0 })]) {
    assert.equal(readTurn(attribute), null);
  }
});
