// Example tests for static/comparison.js (Requirement 7).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MAX, LIMIT_MESSAGE, add, remove } from '../static/comparison.js';

const player = (id) => ({ player_id: id, player_name: `P${id}` });

test('MAX is 5', () => {
  assert.equal(MAX, 5);
});

test('add appends a new player', () => {
  const result = add([player(1)], player(2));
  assert.deepEqual(result, { list: [player(1), player(2)] });
});

test('add of a duplicate leaves the list unchanged with no error', () => {
  const list = [player(1), player(2)];
  const result = add(list, { ...player(2) });
  assert.equal(result.list, list);
  assert.equal(result.error, undefined);
});

test('adding a sixth player returns a limit error and the list unchanged', () => {
  const list = [1, 2, 3, 4, 5].map(player);
  const result = add(list, player(6));
  assert.equal(result.list, list);
  assert.deepEqual(result.error, { code: 'limit', message: LIMIT_MESSAGE });
});

test('remove drops the player and ignores unknown ids', () => {
  const list = [player(1), player(2), player(3)];
  assert.deepEqual(remove(list, 2), [player(1), player(3)]);
  assert.deepEqual(remove(list, 99), list);
});

test('inputs are never mutated', () => {
  const list = Object.freeze([player(1), player(2)]);
  add(list, player(3));
  add(list, player(1));
  remove(list, 1);
  assert.deepEqual(list, [player(1), player(2)]);
});

test('invalid inputs throw TypeError', () => {
  assert.throws(() => add(null, player(1)), TypeError);
  assert.throws(() => add([], {}), TypeError);
  assert.throws(() => remove('x', 1), TypeError);
});
