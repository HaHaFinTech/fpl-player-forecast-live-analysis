// Unit and property tests for the prediction helpers in static/format.js
// (task 12.4: horizon validation and response merging).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import {
  HORIZON_RANGES, validateHorizon, clampHorizon, mergePredictions, predictionsHeading,
} from '../static/format.js';

const { short, long } = HORIZON_RANGES;

test('validateHorizon accepts whole numbers within the range (Req 8.1)', () => {
  assert.deepEqual(validateHorizon('3', short), { value: 3 });
  assert.deepEqual(validateHorizon(' 6 ', short), { value: 6 });
  assert.deepEqual(validateHorizon('7', long), { value: 7 });
  assert.deepEqual(validateHorizon('20', long), { value: 20 });
});

test('validateHorizon rejects out-of-range, empty and non-integer input', () => {
  for (const text of ['0', '7', '', '2.5', '-1', 'abc', '1e1']) {
    assert.ok('error' in validateHorizon(text, short), `short: ${text}`);
  }
  for (const text of ['6', '21', '10.0']) {
    assert.ok('error' in validateHorizon(text, long), `long: ${text}`);
  }
  assert.match(validateHorizon('9', short).error, /from 1 to 6/);
});

test('clampHorizon keeps valid values and falls back to the range default', () => {
  assert.equal(clampHorizon('4', short), 4);
  assert.equal(clampHorizon('3', long), 10);
  assert.equal(clampHorizon('12', short), 3);
  assert.equal(clampHorizon('', long), 10);
});

test('predictionsHeading states the horizon (Req 9.1)', () => {
  assert.equal(predictionsHeading(3), 'Predictions for the next 3 gameweeks');
  assert.equal(predictionsHeading(1), 'Predictions for the next gameweek');
});

test('mergePredictions keeps list order and marks errors and missing players (Req 8.9, 9.1)', () => {
  const players = [{ player_id: 3 }, { player_id: 1 }, { player_id: 2 }];
  const predictions = [
    { player_id: 1, total: '5.00', gameweeks: [] },
    { player_id: 3, error: 'Player 3 not found' },
  ];
  const merged = mergePredictions(players, predictions);
  assert.deepEqual(merged.map((m) => m.player.player_id), [3, 1, 2]);
  assert.deepEqual(merged.map((m) => m.status), ['error', 'ok', 'missing']);
  assert.equal(merged[0].error, 'Player 3 not found');
  assert.equal(merged[1].prediction.total, '5.00');
});

test('property: mergePredictions returns one row per player in list order (Req 9.1)', () => {
  fc.assert(fc.property(
    fc.uniqueArray(fc.integer({ min: 1, max: 50 }), { minLength: 0, maxLength: 5 }),
    fc.array(fc.integer({ min: 1, max: 50 }), { maxLength: 8 }),
    (ids, responseIds) => {
      const players = ids.map((player_id) => ({ player_id }));
      const predictions = responseIds.map((player_id) => ({ player_id, total: '0.00' }));
      const merged = mergePredictions(players, predictions);
      assert.deepEqual(merged.map((m) => m.player.player_id), ids);
      for (const row of merged) {
        const expected = responseIds.includes(row.player.player_id) ? 'ok' : 'missing';
        assert.equal(row.status, expected);
      }
    },
  ));
});
