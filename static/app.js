// FPL Player Insights UI entry point (ES module), loaded by index.html.
//
// Task 12.2: freshness header, update banner and the player search combobox.
// Task 12.3: player performance view (`openPlayer`): overall/averages tables,
// news notice, weekly table, Chart.js points chart with a text-alternative
// table (table only if Chart.js is unavailable), "Add to comparison", and a
// basic `renderComparison()` list with remove buttons.
// Task 12.4: prediction panel (`initPredictions`): short/long horizon controls
// with inline validation, POST /api/predictions, the side-by-side grid with
// low-confidence and per-player error notices, request-failure handling that
// leaves the Comparison_List unchanged, and an "Out of date" label when a
// newer data_version appears (Req 7–9).
//
// Data-version hook for 12.4 (Req 9.4): whenever /api/meta reports a
// data_version different from the one on screen, a CustomEvent
// 'fpl:data-version' is dispatched on `document` with
//   detail = { phase: 'available' | 'applied', dataVersion, previousVersion }
// 'available' fires when polling detects newer data (banner shown);
// 'applied' fires after the user presses "Reload data" and the page state has
// been refreshed in place. `onDataVersionChange(cb)` is a shortcut listener.
//
// The reload button refreshes data in-page rather than calling
// location.reload(), so the comparison list and other UI state survive.
//
// All API data is written with textContent / DOM APIs only (never innerHTML).

import {
  formatCost, formatExtractedAt, resultsStatus, nextIndex, DASH,
  formatStat, formatPercent, formatChunkPoints, chartSeries, chartSummary, NO_DATA,
  HORIZON_RANGES, validateHorizon, clampHorizon, mergePredictions, predictionsHeading,
  predictionPrecheck, emptyListHintState,
} from './format.js';
import { add as addToList, remove as removeFromList, MAX } from './comparison.js';

export const META_POLL_MS = 60_000;
export const SEARCH_DEBOUNCE_MS = 150;
export const SEARCH_MIN_CHARS = 2;
export const SEARCH_LIMIT = 20;
export const DATA_VERSION_EVENT = 'fpl:data-version';

/** Shared UI state; the player view and prediction panel add `player` / `predictions`. */
export const state = {
  dataVersion: null,        // version currently shown on screen
  pendingVersion: null,     // newer version seen by polling, not yet applied
  comparison: [],           // Comparison_List (task 12.4, see comparison.js)
  currentPlayerId: null,    // player shown in the player view (task 12.3)
  search: {
    results: [],
    activeIndex: -1,
    seq: 0,                 // increments per request; stale responses are ignored
    controller: null,       // AbortController of the in-flight request
    debounceTimer: null,
  },
};

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------

/**
 * Announce a message via the polite live region. Clearing first and setting
 * the text on the next frame makes repeated identical messages re-announce.
 */
export function announce(message) {
  const region = $('announcer');
  if (!region) return;
  region.textContent = '';
  window.setTimeout(() => { region.textContent = message; }, 50);
}

/** GET/POST JSON; throws on network errors and non-2xx responses. */
export async function fetchJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    // Merge caller headers (e.g. Content-Type) without losing Accept.
    headers: { Accept: 'application/json', ...(options.headers ?? {}) },
  });
  if (!response.ok) {
    const error = new Error(`${options.method ?? 'GET'} ${url} failed: ${response.status}`);
    error.status = response.status;
    try { error.body = await response.json(); } catch { /* non-JSON body */ }
    throw error;
  }
  return response.json();
}

/** Register a callback for data-version events; returns an unsubscribe fn. */
export function onDataVersionChange(callback) {
  const handler = (event) => callback(event.detail);
  document.addEventListener(DATA_VERSION_EVENT, handler);
  return () => document.removeEventListener(DATA_VERSION_EVENT, handler);
}

function dispatchDataVersion(phase, dataVersion, previousVersion) {
  document.dispatchEvent(new CustomEvent(DATA_VERSION_EVENT, {
    detail: { phase, dataVersion, previousVersion },
  }));
}

// ---------------------------------------------------------------------------
// Small DOM builders (textContent only)
// ---------------------------------------------------------------------------

/** Create an element with optional class name and text content. */
function el(tag, { className, text } = {}) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** A two-column table of row headers and values, with a caption. */
function keyValueTable(caption, rows) {
  const table = el('table');
  table.append(el('caption', { text: caption }));
  const tbody = el('tbody');
  for (const [label, value] of rows) {
    const tr = el('tr');
    const th = el('th', { text: label });
    th.scope = 'row';
    tr.append(th, el('td', { className: 'num', text: value }));
    tbody.append(tr);
  }
  table.append(tbody);
  return table;
}

function headerRow(labels, numericFrom = 1) {
  const thead = el('thead');
  const tr = el('tr');
  labels.forEach((label, i) => {
    const th = el('th', { className: i >= numericFrom ? 'num' : undefined, text: label });
    th.scope = 'col';
    tr.append(th);
  });
  thead.append(tr);
  return thead;
}

function scrollWrap(table) {
  const wrap = el('div', { className: 'table-scroll' });
  wrap.append(table);
  return wrap;
}

// ---------------------------------------------------------------------------
// Player view (Req 4.5, 5.1, 5.4, 5.5, 6.1–6.4, 7.1)
// ---------------------------------------------------------------------------

const DEFAULT_PLAYER_HEADING = 'Player performance';
const CHART_TABLE_ID = 'points-chart-table';

/** Player-view state: request sequencing and the live Chart.js instance. */
state.player = {
  seq: 0,          // increments per openPlayer; stale responses are ignored
  controller: null,
  chart: null,     // Chart.js instance, destroyed before re-rendering
  data: null,      // last rendered /api/players/{id} response
};

function destroyChart() {
  try {
    state.player.chart?.destroy();
  } catch (error) {
    console.error('Destroying chart failed', error);
  }
  state.player.chart = null;
}

function setPlayerHeading(text) {
  const heading = $('player-view-heading');
  if (heading) heading.textContent = text;
}

function focusPlayerHeading() {
  const heading = $('player-view-heading');
  if (!heading) return;
  heading.setAttribute('tabindex', '-1');
  heading.focus();
}

function showPlayerMessage(text, className = 'muted') {
  destroyChart();
  $('player-view-content')?.replaceChildren(el('p', { className, text }));
}

function renderOverall(overall) {
  const o = overall ?? {};
  return keyValueTable('Season totals', [
    ['Total points', formatStat(o.total_points)],
    ['Minutes', formatStat(o.minutes)],
    ['Goals scored', formatStat(o.goals_scored)],
    ['Assists', formatStat(o.assists)],
    ['Clean sheets', formatStat(o.clean_sheets)],
    ['Bonus', formatStat(o.bonus)],
    ['Expected goals (xG)', formatStat(o.expected_goals, 2)],
    ['Expected assists (xA)', formatStat(o.expected_assists, 2)],
    ['Form', formatStat(o.form)],
    ['Cost', formatCost(o.now_cost)],
    ['Selected by', formatPercent(o.selected_by_percent)],
  ]);
}

function renderAverages(averages) {
  if (!averages) {
    return el('p', { text: 'Averages: Not available (no appearances yet)' });
  }
  return keyValueTable('Averages per appearance', [
    ['Points', formatStat(averages.points)],
    ['Minutes', formatStat(averages.minutes)],
    ['Goals scored', formatStat(averages.goals_scored)],
    ['Assists', formatStat(averages.assists)],
    ['Bonus', formatStat(averages.bonus)],
  ]);
}

const WEEKLY_COLUMNS = ['Gameweek(s)', 'Points', 'Minutes', 'Goals', 'Assists',
  'Clean sheets', 'Bonus', 'xG', 'xA'];

function rowHeader(text) {
  const th = el('th', { text });
  th.scope = 'row';
  return th;
}

function renderWeeklyTable(weekly) {
  const table = el('table');
  table.append(el('caption', { text: 'Weekly performance' }), headerRow(WEEKLY_COLUMNS));
  const tbody = el('tbody');
  for (const row of weekly) {
    const tr = el('tr');
    tr.append(rowHeader(row.label));
    if (row.type === 'chunk') {
      const values = [
        formatChunkPoints(row),
        formatStat(row.minutes),
        formatStat(row.goals_scored),
        formatStat(row.assists),
        formatStat(row.clean_sheets),
        formatStat(row.bonus),
        formatStat(row.expected_goals, 2),
        formatStat(row.expected_assists, 2),
      ];
      for (const value of values) tr.append(el('td', { className: 'num', text: value }));
    } else {
      const td = el('td', { text: NO_DATA });
      td.colSpan = WEEKLY_COLUMNS.length - 1;
      tr.append(td);
    }
    tbody.append(tr);
  }
  table.append(tbody);
  return scrollWrap(table);
}

/** Text alternative for the chart: every chunk's points (Req 5.5). */
function renderChartTable(weekly) {
  const table = el('table');
  table.id = CHART_TABLE_ID;
  table.append(el('caption', { text: 'Points per gameweek' }), headerRow(['Gameweek(s)', 'Points']));
  const tbody = el('tbody');
  for (const row of weekly) {
    const tr = el('tr');
    const text = row.type === 'chunk' ? formatChunkPoints(row) : NO_DATA;
    tr.append(rowHeader(row.label), el('td', { className: 'num', text }));
    tbody.append(tr);
  }
  table.append(tbody);
  return table;
}

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

/**
 * Points chart with its text-alternative table (Req 5.1, 5.5). The table is
 * visually hidden while the chart renders; if Chart.js is missing or throws,
 * the canvas is dropped and the table is shown instead.
 */
function renderChart(container, playerName, weekly) {
  const heading = el('h3', { text: 'Points per gameweek' });
  const table = renderChartTable(weekly);
  table.classList.add('visually-hidden');
  const chartBox = el('div', { className: 'chart-container' });
  container.append(heading, chartBox, table);

  const showTableOnly = () => {
    destroyChart();
    chartBox.remove();
    table.classList.remove('visually-hidden');
  };

  const Chart = window.Chart;
  if (typeof Chart !== 'function' || weekly.length === 0) {
    showTableOnly();
    return;
  }

  const canvas = el('canvas');
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', chartSummary(playerName, weekly));
  canvas.setAttribute('aria-describedby', CHART_TABLE_ID);
  // Fallback content for browsers that do not render canvas.
  canvas.textContent = 'Chart of points per gameweek; see the table that follows.';
  chartBox.append(canvas);

  const { labels, data } = chartSeries(weekly);
  const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
  const accent = cssVar('--color-accent', '#37003c');
  const text = cssVar('--color-text', '#1a1f24');
  const grid = cssVar('--color-border', '#6b7785');
  try {
    state.player.chart = new Chart(canvas, {
      type: 'bar',
      data: {
        labels,
        datasets: [{ label: 'Points', data, backgroundColor: accent, borderColor: accent }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: reducedMotion ? false : undefined,
        plugins: { legend: { display: false } },
        scales: {
          x: { ticks: { color: text }, grid: { color: grid } },
          y: { beginAtZero: true, ticks: { color: text, precision: 0 }, grid: { color: grid } },
        },
      },
    });
  } catch (error) {
    console.error('Chart.js failed; showing the table only', error);
    showTableOnly();
  }
}

function comparisonEntry(player) {
  return {
    player_id: player.player_id,
    player_name: player.player_name,
    club_name: player.club_name,
    position_name: player.position_name,
    now_cost: player.now_cost,
  };
}

/**
 * Show the outcome next to the "Add to comparison" button. The comparison
 * list is usually off-screen, so without this a click looks like it did
 * nothing. Not a live region: announce() already speaks the same message.
 */
function showAddStatus(status, message, isError = false) {
  if (!status) return;
  const link = el('a', { text: 'View comparison list' });
  link.href = '#comparison-section';
  status.replaceChildren(document.createTextNode(`${message}. `), link);
  status.classList.toggle('error', isError);
}

/** Add a player to the Comparison_List and announce the outcome (Req 7.1–7.4). */
function addToComparison(player, status) {
  const entry = comparisonEntry(player);
  const result = addToList(state.comparison, entry);
  if (result.error) {
    announce(result.error.message);
    showAddStatus(status, result.error.message.replace(/\.$/, ''), true);
    return;
  }
  if (result.list === state.comparison) {
    const message = `${entry.player_name} is already in the comparison list`;
    announce(message);
    showAddStatus(status, message);
    return;
  }
  state.comparison = result.list;
  renderComparison();
  const message = `${entry.player_name} added to comparison`;
  announce(message);
  showAddStatus(status, `${message} (${state.comparison.length} of ${MAX})`);
}

function renderPlayer(data) {
  destroyChart();
  state.player.data = data;
  const player = data.player;
  const weekly = Array.isArray(data.weekly) ? data.weekly : [];
  setPlayerHeading(
    `${player.player_name} (${player.club_name}, ${player.position_name}, ${formatCost(player.now_cost)})`,
  );

  const content = $('player-view-content');
  const nodes = [];

  if (data.news) {
    const banner = el('div', { className: 'banner banner-warning' });
    const p = el('p');
    p.append(el('strong', { text: 'Player news: ' }), document.createTextNode(data.news));
    banner.append(p);
    nodes.push(banner);
  }

  const addButton = el('button', { text: 'Add to comparison' });
  addButton.type = 'button';
  const addStatus = el('p', { className: 'status' });
  addButton.addEventListener('click', () => addToComparison(player, addStatus));
  nodes.push(addButton, addStatus);

  nodes.push(renderOverall(data.overall), renderAverages(data.averages));

  const weeklyHeading = el('h3', { text: 'Weekly performance' });
  nodes.push(weeklyHeading);
  if (weekly.length === 0) {
    nodes.push(el('p', { className: 'muted', text: 'No weekly data yet.' }));
  } else {
    nodes.push(renderWeeklyTable(weekly));
  }
  content.replaceChildren(...nodes);
  if (weekly.length > 0) renderChart(content, player.player_name, weekly);
}

/**
 * Open a player's performance view (Req 4.5). `focus: false` is used when
 * re-rendering after a data update so keyboard focus is not moved.
 */
export async function openPlayer(playerId, { focus = true } = {}) {
  const view = state.player;
  state.currentPlayerId = playerId;
  view.seq += 1;
  const seq = view.seq;
  view.controller?.abort();
  const controller = new AbortController();
  view.controller = controller;

  if (focus) {
    setPlayerHeading(DEFAULT_PLAYER_HEADING);
    showPlayerMessage('Loading player…');
  }

  try {
    const data = await fetchJson(`/api/players/${encodeURIComponent(playerId)}`, {
      signal: controller.signal,
    });
    if (seq !== view.seq) return; // a newer player was opened
    renderPlayer(data);
  } catch (error) {
    if (error.name === 'AbortError' || seq !== view.seq) return;
    console.error('Loading player failed', error);
    view.data = null;
    setPlayerHeading(DEFAULT_PLAYER_HEADING);
    const message = error.status === 404
      ? 'Player not found'
      : 'Could not load player. Please try again.';
    showPlayerMessage(message, error.status === 404 ? 'muted' : 'error');
    announce(message);
  } finally {
    if (view.controller === controller) view.controller = null;
  }
  if (focus && seq === view.seq) focusPlayerHeading();
}

// ---------------------------------------------------------------------------
// Comparison list (Req 7.1, 7.5). Task 12.4 adds predictions around it.
// ---------------------------------------------------------------------------

/** Remove a player, re-render and keep keyboard focus in the panel. */
function removeFromComparison(playerId) {
  const index = state.comparison.findIndex((p) => p.player_id === playerId);
  if (index < 0) return;
  const { player_name: name } = state.comparison[index];
  state.comparison = removeFromList(state.comparison, playerId);
  renderComparison();
  announce(`${name} removed from comparison`);

  const buttons = $('comparison-list')?.querySelectorAll('button') ?? [];
  const next = buttons[Math.min(index, buttons.length - 1)];
  if (next) {
    next.focus();
  } else {
    const heading = $('comparison-heading');
    heading?.setAttribute('tabindex', '-1');
    heading?.focus();
  }
}

/** Render the Comparison_List with a labelled remove button per player. */
export function renderComparison() {
  const list = $('comparison-list');
  const empty = $('comparison-empty');
  if (!list) return;
  const items = state.comparison.map((player) => {
    const li = el('li');
    const name = el('span', { text: player.player_name });
    // Accessible name "Remove <name>"; the name is visually hidden because it
    // is already shown next to the button.
    const button = el('button', { text: 'Remove' });
    button.append(el('span', { className: 'visually-hidden', text: ` ${player.player_name}` }));
    button.type = 'button';
    button.addEventListener('click', () => removeFromComparison(player.player_id));
    li.append(name, button);
    return li;
  });
  list.replaceChildren(...items);
  if (empty) empty.hidden = state.comparison.length > 0;
  updateEmptyListHint();
  updateListChangedNote();
}

// ---------------------------------------------------------------------------
// Predictions (Req 8.1, 8.8, 8.9, 9.1–9.4, 10.1, 10.2)
// ---------------------------------------------------------------------------

const HORIZON_ERROR_ID = 'horizon-error';
const EMPTY_LIST_HINT_ID = 'predictions-hint';
const SEASON_COMPLETE_MESSAGE = 'The season is complete; no gameweeks remain to predict.';
const REQUEST_FAILED_MESSAGE = 'Could not get predictions. Please try again.';
const LOW_CONFIDENCE_MESSAGE = 'Low confidence: fewer than 3 gameweeks of data';

/** Prediction-panel state. */
state.predictions = {
  busy: false,
  dataVersion: null,     // data_version of the rendered predictions (null = none shown)
  playerIds: null,       // Comparison_List ids when the predictions were made
  outOfDate: false,      // "Out of date" label shown and announced
  outOfDateNode: null,   // banner node, hidden until a newer data_version appears
  listChangedNode: null, // note shown when the Comparison_List changes afterwards
  emptyAttempted: false, // user submitted with an empty list (hint shown as an error)
};

/**
 * Show the visible "add a player first" hint while the Comparison_List is
 * empty (the button's aria-describedby target); hide it once players exist.
 */
function updateEmptyListHint() {
  const hint = $(EMPTY_LIST_HINT_ID);
  if (!hint) return;
  if (state.comparison.length > 0) state.predictions.emptyAttempted = false;
  const { visible, emphasised } = emptyListHintState(
    state.comparison.length, state.predictions.emptyAttempted,
  );
  hint.hidden = !visible;
  hint.classList.toggle('error', emphasised);
}

function selectedRange() {
  return $('horizon-long')?.checked ? HORIZON_RANGES.long : HORIZON_RANGES.short;
}

function clearHorizonError() {
  const input = $('horizon');
  input?.removeAttribute('aria-invalid');
  input?.removeAttribute('aria-describedby');
  $(HORIZON_ERROR_ID)?.remove();
}

function showHorizonError(message) {
  const input = $('horizon');
  if (!input) return;
  let error = $(HORIZON_ERROR_ID);
  if (!error) {
    error = el('p', { className: 'error' });
    error.id = HORIZON_ERROR_ID;
    input.insertAdjacentElement('afterend', error);
  }
  error.textContent = message;
  input.setAttribute('aria-invalid', 'true');
  input.setAttribute('aria-describedby', HORIZON_ERROR_ID);
  announce(message);
  input.focus();
}

/** Switch the number input between 1–6 and 7–20, keeping a valid value. */
function onHorizonRangeChange() {
  const input = $('horizon');
  if (!input) return;
  const range = selectedRange();
  input.min = String(range.min);
  input.max = String(range.max);
  input.value = String(clampHorizon(input.value, range));
  clearHorizonError();
}

function setPredictionsBusy(busy) {
  state.predictions.busy = busy;
  const button = $('get-predictions');
  if (button) button.disabled = busy;
  const container = $('predictions');
  if (!container) return;
  if (busy) container.setAttribute('aria-busy', 'true');
  else container.removeAttribute('aria-busy');
}

/** Replace the grid with a single message and forget the old predictions. */
function showPredictionsMessage(text, className = 'error') {
  const p = state.predictions;
  p.dataVersion = null;
  p.playerIds = null;
  p.outOfDate = false;
  p.outOfDateNode = null;
  p.listChangedNode = null;
  const message = el('p', { className: `predictions-header ${className}`, text });
  $('predictions')?.replaceChildren(message);
}

function predictionTable(name, prediction) {
  const table = el('table');
  table.append(
    el('caption', { text: name }),
    headerRow(['Gameweek', 'Predicted', 'Low', 'High']),
  );
  const tbody = el('tbody');
  for (const gw of prediction.gameweeks ?? []) {
    const tr = el('tr');
    tr.append(
      rowHeader(`GW${gw.gameweek}`),
      el('td', { className: 'num', text: formatStat(gw.predicted) }),
      el('td', { className: 'num', text: formatStat(gw.lower) }),
      el('td', { className: 'num', text: formatStat(gw.upper) }),
    );
    tbody.append(tr);
  }
  const tfoot = el('tfoot');
  const total = el('tr');
  total.append(
    rowHeader('Total'),
    el('td', { className: 'num', text: formatStat(prediction.total) }),
    el('td'),
    el('td'),
  );
  tfoot.append(total);
  table.append(tbody, tfoot);
  return scrollWrap(table);
}

function predictionCard(row) {
  const { player } = row;
  const card = el('article', { className: 'prediction-card' });
  card.append(el('h4', { text: player.player_name }));
  const details = [player.club_name, player.position_name].filter(Boolean).join(', ');
  if (details) card.append(el('p', { className: 'muted', text: details }));

  if (row.status !== 'ok') {
    card.append(el('p', { className: 'error', text: `Prediction unavailable: ${row.error}` }));
    return card;
  }
  if (row.prediction.low_confidence) {
    card.append(el('p', { className: 'banner banner-warning', text: LOW_CONFIDENCE_MESSAGE }));
  }
  card.append(predictionTable(player.player_name, row.prediction));
  const { method, reasoning } = row.prediction;
  const source = method === 'claude' ? 'Predicted by Claude' : 'Statistical model';
  card.append(el('p', { className: 'muted', text: source }));
  if (reasoning) card.append(el('p', { className: 'prediction-reasoning', text: reasoning }));
  return card;
}

function renderPredictions(data, players, horizon) {
  const p = state.predictions;
  const rows = mergePredictions(players, data.predictions);

  const header = el('div', { className: 'predictions-header' });
  const heading = el('h3', { text: predictionsHeading(horizon) });
  heading.id = 'predictions-results-heading';
  heading.setAttribute('tabindex', '-1');
  header.append(heading);

  const formatted = formatExtractedAt(data.based_on_extracted_at);
  const basedOn = el('p', { className: 'muted' });
  if (formatted) {
    basedOn.append(document.createTextNode('Based on data extracted '));
    const time = el('time', { text: formatted });
    time.setAttribute('datetime', data.based_on_extracted_at);
    basedOn.append(time);
  } else {
    basedOn.textContent = 'Based on data extracted: not available';
  }
  header.append(basedOn);

  // Out-of-date banner (Req 9.4): text badge plus hint, hidden until needed.
  const outOfDate = el('div', { className: 'banner banner-warning' });
  const outText = el('p');
  outText.append(
    el('span', { className: 'badge', text: 'Out of date' }),
    document.createTextNode(' Get predictions again to use the latest data'),
  );
  outOfDate.append(outText);
  outOfDate.hidden = true;

  const listChanged = el('p', {
    className: 'muted',
    text: 'Comparison list changed since these predictions were made',
  });
  listChanged.hidden = true;
  header.append(outOfDate, listChanged);

  p.dataVersion = data.data_version ?? null;
  p.playerIds = players.map((player) => player.player_id);
  p.outOfDate = false;
  p.outOfDateNode = outOfDate;
  p.listChangedNode = listChanged;

  $('predictions')?.replaceChildren(header, ...rows.map(predictionCard));
  heading.focus();

  const ok = rows.filter((row) => row.status === 'ok').length;
  const failed = rows.length - ok;
  let message = `Predictions ready for ${ok} ${ok === 1 ? 'player' : 'players'}`;
  if (failed > 0) message += `; ${failed} unavailable`;
  announce(message);

  // Newer data was already detected while the request ran.
  if (state.pendingVersion !== null && state.pendingVersion !== p.dataVersion) {
    markPredictionsOutOfDate({ silent: true });
  }
}

/** Show the "Out of date" label once for the rendered predictions (Req 9.4). */
function markPredictionsOutOfDate({ silent = false } = {}) {
  const p = state.predictions;
  if (p.dataVersion === null || p.outOfDate || !p.outOfDateNode) return;
  p.outOfDate = true;
  p.outOfDateNode.hidden = false;
  if (!silent) announce('Predictions are out of date. Get predictions again to use the latest data.');
}

function updateListChangedNote() {
  const p = state.predictions;
  if (!p.listChangedNode || !p.playerIds) return;
  const ids = state.comparison.map((player) => player.player_id);
  const same = ids.length === p.playerIds.length && ids.every((id, i) => id === p.playerIds[i]);
  p.listChangedNode.hidden = same;
}

async function onGetPredictions(event) {
  event.preventDefault();
  const check = predictionPrecheck({
    busy: state.predictions.busy, count: state.comparison.length,
  });
  if (!check.ok) {
    if (check.reason === 'empty') {
      // Visible inline hint (error styling) plus the live-region announcement.
      state.predictions.emptyAttempted = true;
      updateEmptyListHint();
      announce(check.message);
    }
    return;
  }
  const input = $('horizon');
  const result = validateHorizon(input?.value, selectedRange());
  if ('error' in result) {
    showHorizonError(result.error);
    return;
  }
  clearHorizonError();

  // Snapshot the list so later edits don't change what is rendered.
  const players = state.comparison.slice();
  const horizon = result.value;
  setPredictionsBusy(true);
  try {
    const data = await fetchJson('/api/predictions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ player_ids: players.map((p) => p.player_id), horizon }),
    });
    renderPredictions(data, players, horizon);
  } catch (error) {
    // The Comparison_List is left unchanged on failure (Req 8.9).
    console.error('Getting predictions failed', error);
    const message = error.status === 422 && error.body?.detail === 'season complete'
      ? SEASON_COMPLETE_MESSAGE
      : REQUEST_FAILED_MESSAGE;
    showPredictionsMessage(message);
    announce(message);
  } finally {
    setPredictionsBusy(false);
    // Disabling the button can drop focus to <body>; keep it in the panel.
    if (!document.activeElement || document.activeElement === document.body) {
      $('get-predictions')?.focus();
    }
  }
}

function initPredictions() {
  $('horizon-form')?.addEventListener('submit', onGetPredictions);
  for (const id of ['horizon-short', 'horizon-long']) {
    $(id)?.addEventListener('change', onHorizonRangeChange);
  }
  $('horizon')?.addEventListener('input', () => {
    if ($(HORIZON_ERROR_ID)) clearHorizonError();
  });
  onDataVersionChange(({ dataVersion }) => {
    if (state.predictions.dataVersion !== null && dataVersion !== state.predictions.dataVersion) {
      markPredictionsOutOfDate();
    }
  });
}

// ---------------------------------------------------------------------------
// Freshness and update banner (Req 3.1–3.3)
// ---------------------------------------------------------------------------

function renderFreshness(meta) {
  const timeEl = $('freshness-extracted');
  const gwEl = $('freshness-gameweek');
  const formatted = formatExtractedAt(meta?.latest_extracted_at);
  if (timeEl) {
    if (formatted) {
      timeEl.setAttribute('datetime', meta.latest_extracted_at);
      timeEl.textContent = formatted;
    } else {
      timeEl.removeAttribute('datetime');
      timeEl.textContent = 'No data imported yet';
    }
  }
  if (gwEl) {
    const gw = meta?.latest_gameweek;
    gwEl.textContent = gw === null || gw === undefined ? DASH : String(gw);
  }
}

function setBannerVisible(visible) {
  const banner = $('update-banner');
  if (banner) banner.hidden = !visible;
}

/** Initial load: show freshness and remember the first data_version. */
async function loadMeta() {
  try {
    const meta = await fetchJson('/api/meta');
    state.dataVersion = meta.data_version;
    renderFreshness(meta);
  } catch (error) {
    console.error('Could not load /api/meta', error);
  }
}

/** One poll tick: show the banner when the data_version changes. */
async function pollMeta() {
  try {
    const meta = await fetchJson('/api/meta');
    if (state.dataVersion === null) {
      // Initial load failed earlier; treat this as the first load.
      state.dataVersion = meta.data_version;
      renderFreshness(meta);
      return;
    }
    if (meta.data_version !== state.dataVersion && meta.data_version !== state.pendingVersion) {
      state.pendingVersion = meta.data_version;
      setBannerVisible(true);
      announce('Updated data available');
      dispatchDataVersion('available', meta.data_version, state.dataVersion);
    }
  } catch (error) {
    console.error('Polling /api/meta failed; will retry', error);
  }
}

/** "Reload data": refresh freshness, filters and search results in place. */
async function applyUpdate() {
  try {
    const meta = await fetchJson('/api/meta');
    const previous = state.dataVersion;
    state.dataVersion = meta.data_version;
    state.pendingVersion = null;
    renderFreshness(meta);
    setBannerVisible(false);
    announce('Data updated');
    runSearch();
    loadFilterOptions();
    dispatchDataVersion('applied', meta.data_version, previous);
  } catch (error) {
    console.error('Reloading data failed', error);
    announce('Could not load updated data. Please try again.');
  }
}

// ---------------------------------------------------------------------------
// Search combobox (Req 4.1, 4.3–4.6, 10.1, 10.2)
// WAI-ARIA APG "combobox with listbox popup" pattern.
// ---------------------------------------------------------------------------

function selectedFilter(id) {
  const value = $(id)?.value ?? '';
  return value === '' ? null : value;
}

function buildSearchUrl(query) {
  // The API caps q at 100 characters (422 beyond that).
  const params = new URLSearchParams({ q: query.slice(0, 100), limit: String(SEARCH_LIMIT) });
  const club = selectedFilter('club-filter');
  const position = selectedFilter('position-filter');
  if (club) params.append('club', club);
  if (position) params.append('position', position);
  return `/api/players/search?${params}`;
}

/** Fill a filter <select> from API values, keeping the selection if present. */
function populateSelect(select, values, allLabel) {
  if (!select || !Array.isArray(values)) return;
  const existing = Array.from(select.options).slice(1).map((o) => o.value);
  if (existing.length === values.length && existing.every((v, i) => v === values[i])) return;
  const previous = select.value;
  const all = document.createElement('option');
  all.value = '';
  all.textContent = allLabel;
  const options = values.map((value) => {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = value;
    return option;
  });
  select.replaceChildren(all, ...options);
  select.value = values.includes(previous) ? previous : '';
}

function updateFilters(data) {
  populateSelect($('club-filter'), data.clubs, 'All clubs');
  populateSelect($('position-filter'), data.positions, 'All positions');
}

/** Fetch clubs/positions with an empty query so filters work before typing. */
async function loadFilterOptions() {
  try {
    updateFilters(await fetchJson('/api/players/search?q='));
  } catch (error) {
    console.error('Could not load search filters', error);
  }
}

function setStatus(text) {
  const status = $('search-status');
  if (status) status.textContent = text;
}

function closeListbox() {
  const input = $('search-input');
  const listbox = $('search-results');
  if (listbox) listbox.hidden = true;
  if (input) {
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }
  state.search.activeIndex = -1;
  listbox?.querySelectorAll('[role="option"]').forEach((el) => el.setAttribute('aria-selected', 'false'));
}

function openListbox() {
  if (state.search.results.length === 0) return;
  $('search-results').hidden = false;
  $('search-input').setAttribute('aria-expanded', 'true');
}

function isListboxOpen() {
  return !$('search-results').hidden;
}

function clearResults() {
  state.search.results = [];
  $('search-results').replaceChildren();
  closeListbox();
}

function renderOption(hit, index) {
  const li = document.createElement('li');
  li.id = `search-option-${index}`;
  li.setAttribute('role', 'option');
  li.setAttribute('aria-selected', 'false');
  li.dataset.index = String(index);

  const name = document.createElement('strong');
  name.textContent = hit.player_name;
  const details = document.createElement('span');
  details.textContent = ` ${hit.club_name}, ${hit.position_name}, ${formatCost(hit.now_cost)}`;
  li.append(name, details);
  return li;
}

function renderResults(results) {
  state.search.results = results;
  state.search.activeIndex = -1;
  $('search-results').replaceChildren(...results.map(renderOption));
  const message = resultsStatus(results.length);
  setStatus(message);
  announce(message);
  if (results.length > 0) openListbox();
  else closeListbox();
}

function setActiveIndex(index) {
  const input = $('search-input');
  const options = $('search-results').querySelectorAll('[role="option"]');
  state.search.activeIndex = index;
  options.forEach((el, i) => el.setAttribute('aria-selected', i === index ? 'true' : 'false'));
  const active = options[index];
  if (active) {
    input.setAttribute('aria-activedescendant', active.id);
    active.scrollIntoView({ block: 'nearest' });
  } else {
    input.removeAttribute('aria-activedescendant');
  }
}

function selectResult(index) {
  const hit = state.search.results[index];
  if (!hit) return;
  closeListbox();
  $('search-input').value = hit.player_name;
  openPlayer(hit.player_id);
}

/** Run a search for the current input value and filters (no debounce). */
async function runSearch() {
  const search = state.search;
  const query = $('search-input').value.trim();
  search.seq += 1;
  const seq = search.seq;
  search.controller?.abort();
  search.controller = null;

  if (query.length < SEARCH_MIN_CHARS) {
    clearResults();
    setStatus('');
    return;
  }

  const controller = new AbortController();
  search.controller = controller;
  try {
    const data = await fetchJson(buildSearchUrl(query), { signal: controller.signal });
    if (seq !== search.seq) return; // stale response
    updateFilters(data);
    renderResults(Array.isArray(data.results) ? data.results : []);
  } catch (error) {
    if (error.name === 'AbortError' || seq !== search.seq) return;
    console.error('Search failed', error);
    clearResults();
    setStatus('Search is unavailable. Please try again.');
    announce('Search is unavailable. Please try again.');
  } finally {
    if (search.controller === controller) search.controller = null;
  }
}

function scheduleSearch() {
  window.clearTimeout(state.search.debounceTimer);
  state.search.debounceTimer = window.setTimeout(runSearch, SEARCH_DEBOUNCE_MS);
}

function moveActive(direction) {
  const length = state.search.results.length;
  if (length === 0) return;
  if (!isListboxOpen()) openListbox();
  setActiveIndex(nextIndex(state.search.activeIndex, length, direction));
}

function onSearchKeydown(event) {
  switch (event.key) {
    case 'ArrowDown':
      event.preventDefault();
      if (event.altKey) openListbox(); // Alt+Down opens without moving
      else moveActive('next');
      break;
    case 'ArrowUp':
      event.preventDefault();
      moveActive('prev');
      break;
    case 'Home':
    case 'End':
      // Only take over Home/End while an option is active; otherwise the
      // keys move the text caret as usual.
      if (isListboxOpen() && state.search.activeIndex >= 0) {
        event.preventDefault();
        moveActive(event.key === 'Home' ? 'first' : 'last');
      }
      break;
    case 'Enter':
      event.preventDefault(); // never submit the form
      if (isListboxOpen() && state.search.activeIndex >= 0) {
        selectResult(state.search.activeIndex);
      }
      break;
    case 'Escape':
      if (isListboxOpen()) {
        event.preventDefault();
        closeListbox();
      } else if (event.target.value !== '') {
        event.preventDefault();
        event.target.value = '';
        runSearch();
      }
      break;
    default:
      break;
  }
}

function initSearch() {
  const form = $('search-form');
  const input = $('search-input');
  const listbox = $('search-results');

  form.addEventListener('submit', (event) => event.preventDefault());
  input.addEventListener('input', scheduleSearch);
  input.addEventListener('keydown', onSearchKeydown);
  // Close on blur; delayed so a click on an option can register first.
  input.addEventListener('blur', () => {
    window.setTimeout(() => {
      if (document.activeElement !== input) closeListbox();
    }, 150);
  });
  // Re-open existing results when the user clicks back into the input.
  input.addEventListener('click', () => {
    if (!isListboxOpen() && state.search.results.length > 0) openListbox();
  });

  // Keep focus in the input while pressing an option (prevents blur closing
  // the list before the click lands), then select on click.
  listbox.addEventListener('mousedown', (event) => event.preventDefault());
  listbox.addEventListener('click', (event) => {
    const option = event.target.closest('[role="option"]');
    if (option) selectResult(Number(option.dataset.index));
  });

  for (const id of ['club-filter', 'position-filter']) {
    $(id).addEventListener('change', () => {
      window.clearTimeout(state.search.debounceTimer);
      runSearch();
    });
  }
}

// ---------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------

function init() {
  initSearch();
  initPredictions();
  $('update-reload')?.addEventListener('click', applyUpdate);
  // Re-fetch the open player once updated data has been applied (Req 3.3).
  onDataVersionChange(({ phase }) => {
    if (phase === 'applied' && state.currentPlayerId !== null) {
      openPlayer(state.currentPlayerId, { focus: false });
    }
  });
  renderComparison();
  loadMeta();
  loadFilterOptions();
  window.setInterval(pollMeta, META_POLL_MS);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init, { once: true });
} else {
  init();
}
