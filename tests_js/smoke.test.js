// Smoke test confirming node --test and fast-check are wired up.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';

test('fast-check runs', () => {
  fc.assert(fc.property(fc.integer(), (n) => n + 0 === n), { numRuns: 10 });
  assert.ok(true);
});
