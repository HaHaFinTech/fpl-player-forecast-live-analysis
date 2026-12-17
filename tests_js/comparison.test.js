// Property tests for static/comparison.js (Requirement 7).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import { MAX, LIMIT_MESSAGE, add, remove } from '../static/comparison.js';

const player = (id) => Object.freeze({ player_id: id, player_name: `P${id}` });

// Small id pool so duplicates and the limit are hit often.
const opArb = fc.oneof(
  fc.record({ op: fc.constant('add'), id: fc.integer({ min: 1, max: 8 }) }),
  fc.record({ op: fc.constant('remove'), id: fc.integer({ min: 1, max: 8 }) }),
);

// Feature: fpl-player-insights, Property 14: Comparison list stays within limits
// **Validates: Requirements 7.2**
test('Property 14: comparison list never exceeds MAX and never has duplicates', () => {
  fc.assert(
    fc.property(fc.array(opArb, { maxLength: 40 }), (ops) => {
      let list = Object.freeze([]);
      for (const { op, id } of ops) {
        const snapshot = [...list];
        const next = op === 'add' ? add(list, player(id)).list : remove(list, id);
        // Inputs are never mutated (frozen arrays would also throw on mutation).
        assert.deepEqual(list, snapshot);

        assert.ok(next.length <= MAX, `length ${next.length} exceeds ${MAX}`);
        const ids = next.map((p) => p.player_id);
        assert.equal(new Set(ids).size, ids.length, `duplicate ids: ${ids}`);

        list = Object.freeze(next);
      }
    }),
    { numRuns: 100 },
  );
});

// Valid lists: 0..MAX unique ids from the same small pool as p.
const listArb = fc
  .uniqueArray(fc.integer({ min: 1, max: 8 }), { maxLength: MAX })
  .map((ids) => Object.freeze(ids.map(player)));

// Feature: fpl-player-insights, Property 15: Comparison list operations match a set model
// **Validates: Requirements 7.1, 7.3, 7.4, 7.5**
test('Property 15: comparison list add/remove match an id-array model', () => {
  fc.assert(
    fc.property(listArb, fc.integer({ min: 1, max: 8 }), (L, pid) => {
      const p = player(pid);
      const snapshot = [...L];
      const lIds = L.map((x) => x.player_id);
      const ids = (xs) => xs.map((x) => x.player_id);

      const added = add(L, p);
      if (lIds.includes(pid)) {
        // Req 7.4: duplicate add leaves the list unchanged, no error.
        assert.deepEqual(added.list, L);
        assert.equal(added.error, undefined);
      } else if (L.length < MAX) {
        // Req 7.1: new player is appended.
        assert.deepEqual(ids(added.list), [...lIds, pid]);
        assert.equal(added.error, undefined);
      } else {
        // Req 7.3: full list is unchanged and reports a limit error.
        assert.deepEqual(added.list, L);
        assert.deepEqual(added.error, { code: 'limit', message: LIMIT_MESSAGE });
      }

      // Req 7.5: remove drops exactly that player, preserving order.
      assert.deepEqual(ids(remove(L, pid)), lIds.filter((id) => id !== pid));

      // L is never mutated.
      assert.deepEqual(L, snapshot);
    }),
    { numRuns: 100 },
  );
});
