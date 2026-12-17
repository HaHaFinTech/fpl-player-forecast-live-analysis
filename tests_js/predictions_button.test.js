// Tests for the "Get predictions" button fix: the pure precheck/hint helpers,
// plus static checks that app.js's module imports resolve and index.html
// wires the visible empty-list hint to the button.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import fc from 'fast-check';
import {
  EMPTY_LIST_HINT, predictionPrecheck, emptyListHintState,
} from '../static/format.js';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');

test('predictionPrecheck: busy wins, then empty list, else ok', () => {
  assert.deepEqual(predictionPrecheck({ busy: true, count: 0 }), { ok: false, reason: 'busy' });
  assert.deepEqual(predictionPrecheck({ busy: true, count: 3 }), { ok: false, reason: 'busy' });
  assert.deepEqual(
    predictionPrecheck({ busy: false, count: 0 }),
    { ok: false, reason: 'empty', message: EMPTY_LIST_HINT },
  );
  assert.deepEqual(predictionPrecheck({ busy: false, count: 1 }), { ok: true });
});

test('property: precheck is ok exactly when not busy and the list is non-empty', () => {
  fc.assert(fc.property(fc.boolean(), fc.integer({ min: 0, max: 5 }), (busy, count) => {
    const result = predictionPrecheck({ busy, count });
    assert.equal(result.ok, !busy && count > 0);
    if (!result.ok && result.reason === 'empty') assert.equal(result.message, EMPTY_LIST_HINT);
  }));
});

test('emptyListHintState: visible only when empty, emphasised only after an attempt', () => {
  assert.deepEqual(emptyListHintState(0, false), { visible: true, emphasised: false });
  assert.deepEqual(emptyListHintState(0, true), { visible: true, emphasised: true });
  assert.deepEqual(emptyListHintState(2, true), { visible: false, emphasised: false });
  assert.deepEqual(emptyListHintState(1, false), { visible: false, emphasised: false });
});

test('EMPTY_LIST_HINT tells the user how to add a player', () => {
  assert.match(EMPTY_LIST_HINT, /Add at least one player/);
  assert.match(EMPTY_LIST_HINT, /"Add to comparison"/);
});

// A missing named export makes the whole module graph fail to load in the
// browser (no handlers attached at all), and `node --check` does not catch it.
test('every named import in static/app.js is exported by its module', async () => {
  const source = read('../static/app.js');
  const importRe = /import\s*\{([^}]*)\}\s*from\s*['"](\.\/[^'"]+)['"]/g;
  let found = 0;
  for (const [, names, spec] of source.matchAll(importRe)) {
    const mod = await import(new URL(`../static/${spec.slice(2)}`, import.meta.url));
    for (const raw of names.split(',')) {
      const name = raw.trim().split(/\s+as\s+/)[0].trim();
      if (!name) continue;
      found += 1;
      assert.ok(name in mod, `${spec} does not export ${name}`);
    }
  }
  assert.ok(found > 0, 'no imports parsed');
});

test('index.html has the predictions hint linked to the button with matching text', () => {
  const html = read('../static/index.html');
  const button = html.match(/<button[^>]*id="get-predictions"[^>]*>/s)?.[0] ?? '';
  assert.match(button, /type="submit"/);
  assert.match(button, /aria-describedby="predictions-hint"/);
  const hint = html.match(/<p id="predictions-hint"[^>]*>([^<]*)<\/p>/)?.[1];
  assert.equal(hint, EMPTY_LIST_HINT);
  assert.match(html, /<form id="horizon-form">/);
});
