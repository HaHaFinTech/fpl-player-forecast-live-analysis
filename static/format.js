// Pure formatting helpers for the UI (no DOM access), unit-tested in
// tests_js/format.test.js.

/** Placeholder shown for missing values. */
export const DASH = '–';

/**
 * Format `now_cost` as "£7.5m". The dataset stores cost already in £m
 * (e.g. 5.8, range ~3.9–15.6), not the FPL API's tenths, so no scaling is
 * applied. Null/undefined/non-finite → "–".
 * @param {number|null|undefined} nowCost
 * @returns {string}
 */
export function formatCost(nowCost) {
  if (nowCost === null || nowCost === undefined || !Number.isFinite(Number(nowCost))) {
    return DASH;
  }
  return `£${Number(nowCost).toFixed(1)}m`;
}

/**
 * Format an ISO-8601 timestamp for display (Req 3.1). `locale` and `timeZone`
 * default to the browser's (undefined) so the user sees local time; tests pass
 * explicit values. Returns null when the value is missing or unparseable.
 * @param {string|null|undefined} iso
 * @param {string} [locale]
 * @param {string} [timeZone]
 * @returns {string|null}
 */
export function formatExtractedAt(iso, locale = undefined, timeZone = undefined) {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const options = { dateStyle: 'medium', timeStyle: 'short' };
  if (timeZone) options.timeZone = timeZone;
  return new Intl.DateTimeFormat(locale, options).format(date);
}

/**
 * Human status text for a search result count (Req 4.6).
 * @param {number} count
 * @returns {string}
 */
export function resultsStatus(count) {
  if (count === 0) return 'No players found';
  return count === 1 ? '1 player found' : `${count} players found`;
}

/**
 * Next active option index for combobox arrow keys, wrapping at both ends.
 * `current` of -1 means no active option.
 * @param {number} current
 * @param {number} length
 * @param {'next'|'prev'|'first'|'last'} direction
 * @returns {number}
 */
export function nextIndex(current, length, direction) {
  if (length <= 0) return -1;
  switch (direction) {
    case 'first': return 0;
    case 'last': return length - 1;
    case 'next': return current < 0 ? 0 : (current + 1) % length;
    case 'prev': return current < 0 ? length - 1 : (current - 1 + length) % length;
    default: return current;
  }
}

/** Text marker appended to points when FPL adjusted them (Req 5.1; text, not colour). */
export const MISMATCH_MARKER = ' (points adjusted by FPL)';

/** Text shown for gameweeks where the player has no Player_Record (Req 5.4). */
export const NO_DATA = 'No data';

/**
 * Format a stat value for display. Null/undefined/non-numeric → "–".
 * With `decimals`, numbers are shown with that many decimal places (e.g. xG
 * with 2); otherwise numbers are shown as-is. Strings (API 2-dp averages)
 * are returned unchanged.
 * @param {number|string|null|undefined} value
 * @param {number} [decimals]
 * @returns {string}
 */
export function formatStat(value, decimals = undefined) {
  if (value === null || value === undefined || value === '') return DASH;
  if (typeof value === 'string') return value;
  if (!Number.isFinite(value)) return DASH;
  return decimals === undefined ? String(value) : value.toFixed(decimals);
}

/**
 * Format a percentage such as `selected_by_percent` (e.g. 12.3 → "12.3%").
 * @param {number|null|undefined} value
 * @returns {string}
 */
export function formatPercent(value) {
  const text = formatStat(value);
  return text === DASH ? DASH : `${text}%`;
}

/**
 * Points cell text for a weekly chunk, with the text mismatch marker.
 * @param {{points: number, event_points_mismatch?: boolean}} chunk
 * @returns {string}
 */
export function formatChunkPoints(chunk) {
  const base = formatStat(chunk.points);
  return chunk.event_points_mismatch ? `${base}${MISMATCH_MARKER}` : base;
}

/**
 * Chart data for points per chunk: labels and values, with null for
 * no_data rows so no bar is drawn (Req 5.1, 5.4).
 * @param {Array<{type: string, label: string, points?: number}>} weekly
 * @returns {{labels: string[], data: Array<number|null>}}
 */
export function chartSeries(weekly) {
  const labels = [];
  const data = [];
  for (const row of weekly ?? []) {
    labels.push(row.label);
    data.push(row.type === 'chunk' ? row.points : null);
  }
  return { labels, data };
}

/**
 * Short aria-label summary for the points chart canvas (Req 5.5).
 * @param {string} playerName
 * @param {Array<{type: string}>} weekly
 * @returns {string}
 */
export function chartSummary(playerName, weekly) {
  const rows = weekly ?? [];
  const chunks = rows.filter((row) => row.type === 'chunk');
  const total = chunks.reduce((sum, row) => sum + (Number(row.points) || 0), 0);
  const noData = rows.length - chunks.length;
  let text = `Bar chart of points per gameweek for ${playerName}: ${chunks.length} `
    + `${chunks.length === 1 ? 'period' : 'periods'}, ${total} points in total`;
  if (noData > 0) text += `, ${noData} ${noData === 1 ? 'gameweek' : 'gameweeks'} with no data`;
  return `${text}. Full values are in the table that follows.`;
}

/** Prediction_Horizon ranges for the short/long radio group (Req 8.1). */
export const HORIZON_RANGES = Object.freeze({
  short: Object.freeze({ min: 1, max: 6, defaultValue: 3 }),
  long: Object.freeze({ min: 7, max: 20, defaultValue: 10 }),
});

/**
 * Validate the horizon input text against a range. Accepts only whole
 * numbers (digits, optional surrounding whitespace) within [min, max].
 * @param {string} text
 * @param {{min: number, max: number}} range
 * @returns {{value: number} | {error: string}}
 */
export function validateHorizon(text, range) {
  const trimmed = String(text ?? '').trim();
  const message = `Enter a whole number of gameweeks from ${range.min} to ${range.max}`;
  if (!/^\d+$/.test(trimmed)) return { error: message };
  const value = Number(trimmed);
  if (value < range.min || value > range.max) return { error: message };
  return { value };
}

/**
 * Horizon value to keep when switching range: the current value if it is
 * valid for the new range, otherwise the range default.
 * @param {string} text
 * @param {{min: number, max: number, defaultValue: number}} range
 * @returns {number}
 */
export function clampHorizon(text, range) {
  const result = validateHorizon(text, range);
  return 'value' in result ? result.value : range.defaultValue;
}

/**
 * Pair each Comparison_List player with their prediction entry from a
 * POST /api/predictions response, keeping list order (Req 9.1). Entries
 * are matched by player_id; players with no entry are marked 'missing'.
 * @param {Array<{player_id: number}>} players
 * @param {Array<{player_id: number, error?: string}>} predictions
 * @returns {Array<{player: object, status: 'ok'|'error'|'missing', prediction?: object, error?: string}>}
 */
export function mergePredictions(players, predictions) {
  const byId = new Map();
  for (const entry of predictions ?? []) {
    if (entry && !byId.has(entry.player_id)) byId.set(entry.player_id, entry);
  }
  return (players ?? []).map((player) => {
    const entry = byId.get(player.player_id);
    if (!entry) return { player, status: 'missing', error: 'No prediction was returned' };
    if (typeof entry.error === 'string') return { player, status: 'error', error: entry.error };
    return { player, status: 'ok', prediction: entry };
  });
}

/**
 * Heading for the predictions grid, e.g. "Predictions for the next 3 gameweeks".
 * @param {number} horizon
 * @returns {string}
 */
export function predictionsHeading(horizon) {
  return horizon === 1
    ? 'Predictions for the next gameweek'
    : `Predictions for the next ${horizon} gameweeks`;
}

/** Visible hint shown in the prediction panel while the Comparison_List is empty. */
export const EMPTY_LIST_HINT =
  'Add at least one player to the comparison list (use "Add to comparison" on a player\'s page).';

/**
 * Decide whether a "Get predictions" submit may proceed.
 * - busy: a request is already in flight, so ignore the submit.
 * - empty: nothing to predict; the UI shows and announces `message`.
 * @param {{busy: boolean, count: number}} state
 * @returns {{ok: true} | {ok: false, reason: 'busy'} | {ok: false, reason: 'empty', message: string}}
 */
export function predictionPrecheck({ busy, count }) {
  if (busy) return { ok: false, reason: 'busy' };
  if (!(count > 0)) return { ok: false, reason: 'empty', message: EMPTY_LIST_HINT };
  return { ok: true };
}

/**
 * Hint state for the prediction panel. The hint shows whenever the list is
 * empty. `emphasised` (error styling) is set once the user tried to submit an
 * empty list, so the click visibly changes something.
 * @param {number} count Comparison_List length
 * @param {boolean} attempted user submitted while the list was empty
 * @returns {{visible: boolean, emphasised: boolean}}
 */
export function emptyListHintState(count, attempted) {
  const visible = !(count > 0);
  return { visible, emphasised: visible && Boolean(attempted) };
}
