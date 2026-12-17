// Unit tests for static/format.js (UI formatting helpers).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  formatCost, formatExtractedAt, resultsStatus, nextIndex, DASH,
  formatStat, formatPercent, formatChunkPoints, chartSeries, chartSummary,
  MISMATCH_MARKER,
} from '../static/format.js';

test('formatCost shows the dataset £m value (Req 4.3)', () => {
  // The CSV stores now_cost in £m (Groß = 5.8), not tenths.
  assert.equal(formatCost(5.8), '£5.8m');
  assert.equal(formatCost(13), '£13.0m');
  assert.equal(formatCost(3.9), '£3.9m');
  assert.equal(formatCost(15.6), '£15.6m');
  assert.equal(formatCost(null), DASH);
  assert.equal(formatCost(undefined), DASH);
});

test('formatExtractedAt renders in the given time zone (Req 3.1)', () => {
  const iso = '2024-09-20T23:30:00+00:00';
  const utc = formatExtractedAt(iso, 'en-GB', 'UTC');
  const tokyo = formatExtractedAt(iso, 'en-GB', 'Asia/Tokyo');
  assert.match(utc, /20 Sept? 2024/);
  assert.match(utc, /23:30/);
  assert.match(tokyo, /21 Sept? 2024/); // next day in UTC+9
  assert.match(tokyo, /08:30/);
});

test('formatExtractedAt returns null for missing or invalid values', () => {
  assert.equal(formatExtractedAt(null), null);
  assert.equal(formatExtractedAt(''), null);
  assert.equal(formatExtractedAt('not a date'), null);
});

test('resultsStatus gives the "No players found" message (Req 4.6)', () => {
  assert.equal(resultsStatus(0), 'No players found');
  assert.equal(resultsStatus(1), '1 player found');
  assert.equal(resultsStatus(12), '12 players found');
});

test('nextIndex wraps for combobox arrow keys (Req 10.1)', () => {
  assert.equal(nextIndex(-1, 3, 'next'), 0);
  assert.equal(nextIndex(2, 3, 'next'), 0);
  assert.equal(nextIndex(-1, 3, 'prev'), 2);
  assert.equal(nextIndex(0, 3, 'prev'), 2);
  assert.equal(nextIndex(1, 3, 'first'), 0);
  assert.equal(nextIndex(1, 3, 'last'), 2);
  assert.equal(nextIndex(0, 0, 'next'), -1);
});

test('formatStat handles nulls, decimals and API strings (Req 6.1, 6.2)', () => {
  assert.equal(formatStat(null), DASH);
  assert.equal(formatStat(undefined), DASH);
  assert.equal(formatStat(0), '0');
  assert.equal(formatStat(47), '47');
  assert.equal(formatStat(1.5, 2), '1.50');
  assert.equal(formatStat(0.456, 2), '0.46');
  assert.equal(formatStat('9.40'), '9.40');
});

test('formatPercent adds a % suffix (Req 6.1)', () => {
  assert.equal(formatPercent(12.3), '12.3%');
  assert.equal(formatPercent(0), '0%');
  assert.equal(formatPercent(null), DASH);
});

test('formatChunkPoints adds a text marker when FPL adjusted points (Req 5.1)', () => {
  assert.equal(formatChunkPoints({ points: 6, event_points_mismatch: false }), '6');
  assert.equal(formatChunkPoints({ points: 6, event_points_mismatch: true }), `6${MISMATCH_MARKER}`);
  assert.match(MISMATCH_MARKER, /points adjusted by FPL/);
});

const weekly = [
  { type: 'chunk', label: 'GW1–5 combined', points: 47 },
  { type: 'no_data', gameweek: 6, label: 'GW6' },
  { type: 'chunk', label: 'GW7', points: 3 },
];

test('chartSeries uses null for no-data rows (Req 5.1, 5.4)', () => {
  assert.deepEqual(chartSeries(weekly), {
    labels: ['GW1–5 combined', 'GW6', 'GW7'],
    data: [47, null, 3],
  });
  assert.deepEqual(chartSeries([]), { labels: [], data: [] });
});

test('chartSummary summarises totals and no-data gameweeks (Req 5.5)', () => {
  const text = chartSummary('Pascal Groß', weekly);
  assert.match(text, /Pascal Groß/);
  assert.match(text, /2 periods, 50 points in total/);
  assert.match(text, /1 gameweek with no data/);
});
