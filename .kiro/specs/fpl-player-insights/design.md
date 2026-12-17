# Design Document: FPL Player Insights

## Overview

FPL Player Insights is a small local web application. A Python backend imports `fpl_player_statistics.csv` snapshots into SQLite, rebuilds per-gameweek history from successive snapshots, and serves a JSON API plus a static single-page UI. Predictions come from a deterministic statistical model (weighted form, xGI rate, minutes/starts likelihood and a news-based availability adjustment). No LLM is called, so the same stored data and inputs always give the same prediction (Req 8.7). The "AI prediction" wording in the requirements is met by this statistical model.

Key design decisions:

| Decision | Choice | Rationale |
|---|---|---|
| Backend | Python 3.12, FastAPI, stdlib `csv` + `sqlite3` | Few dependencies, runs well on Windows, strong PBT support (Hypothesis) |
| Store | Single SQLite file `data/fpl.db` | Zero-admin, transactional imports (Req 2.4) |
| Import trigger | Background polling of the CSV every 60 s (mtime + SHA-256) | Meets the 5-minute window (Req 2.1) without file-watcher quirks on Windows |
| Weekly history | Snapshot differencing into gameweek "chunks" | CSV has no gameweek column; first snapshot is one baseline chunk (e.g. "GW1–5 combined") |
| Gameweek assignment | Gameweek calendar (deadlines) config, fallback heuristic, manual override | CSV has no gameweek column |
| Predictions | Deterministic statistical model, integer centi-point arithmetic | Determinism (Req 8.7) and exact total = sum (Req 8.3) |
| Frontend | Static HTML + vanilla JS modules, Chart.js (vendored) | No build step; comparison-list logic lives in a pure JS module for testing |
| Tests | pytest + Hypothesis (Python), `node --test` + fast-check (JS) | Established PBT libraries; no hand-rolled PBT |

### Research findings that shape the design

- The data: all rows in the current file share one `extracted_at` (`2026-09-28 14:56:10.205677+00:00`). Names include non-ASCII characters (e.g. "Groß"). `news` and the `*_text` columns can be empty. The file has about 80 columns, more than the glossary lists, so the parser must map columns by header and keep unknown columns (Req 1.2, 1.7).
- FPL's `points_per_game` is `total_points / appearances`. The sample rows confirm this: Groß 47 / 9.4 = 5 and Tarkowski 43 / 8.6 = 5. The design uses it to estimate appearances inside a combined baseline chunk, which the snapshot can't split.
- FPL scoring (fantasy.premierleague.com/help/rules) awards goals by position (GK 10, DEF 6, MID 5, FWD 4), assists 3, clean sheets (GK/DEF 4, MID 1), 1 point for under 60 minutes and 2 points for 60+ minutes, plus bonus and defensive-contribution points. These are model constants. Confirm them against the 2026/27 rules before release.
- FPL can change `total_points` after the fact (e.g. bonus corrections). So a snapshot delta, not `event_points`, is the source of truth for weekly points. `event_points` is only a cross-check.
- Unicode NFKD decomposition strips most accents, but `Ø`, `ß`, `Đ`, `Ł`, `Æ`, `Œ` and `ı` don't decompose (Python `unicodedata` docs). Search normalisation needs an explicit fold table for them, so "odegaard" matches "Ødegaard" (Req 4.2).
- Windows notes: read the CSV as `utf-8-sig` so a BOM from Excel doesn't corrupt the first header, and write with `newline=""` to avoid doubled line endings.

### Clarifications and assumptions

These points refine or resolve gaps in requirements.md. Each is listed so the user can confirm or push back:

1. Baseline chunk (Req 5.1, 5.3): the first imported snapshot is stored as one Weekly_Stats chunk covering GW1..N (N = the snapshot's gameweek). The UI shows it as "GW1–5 combined". Later chunks cover exactly one gameweek unless snapshots were skipped (see 3).
2. Gameweek assignment (Req 2.2): uses `config/gameweeks.json` (gameweek number → deadline, UTC). A snapshot gets the highest gameweek whose deadline is at or before `extracted_at`. If the calendar is missing, the fallback is `max(starts)` across players, with a logged warning. An admin CLI flag `--gameweek N` overrides both. The 2026/27 deadlines must be supplied by the user.
3. Skipped gameweeks: if the previous active snapshot is GW k and the new one is GW m > k+1, the delta becomes one chunk covering GW(k+1)..m, labelled "GW7–8 combined". This keeps the sum invariant (Req 5.3).
4. Keep all vs replace (Req 2.5 and 2.6): every snapshot is kept in the store. Each gameweek has exactly one active snapshot, the one with the latest `extracted_at`. A newer snapshot for the same gameweek replaces the active one, but the old one stays archived.
5. `event_points` cross-check: for single-gameweek chunks, if `total_points` delta ≠ `event_points`, the delta is used and a warning is recorded. The UI shows a small "points adjusted by FPL" marker.
6. Missing player (Req 5.4): if a player is absent from a gameweek's active snapshot, that gameweek shows "no data". The player's next present snapshot is diffed against their last present snapshot. So the chunk covers the missing gameweeks too, e.g. "GW7–8 combined" with GW7 flagged "no data". A player who first appears in a later snapshot is diffed against zero (chunk GW1..m).
7. Average_Stats denominator (Req 6.2): for single-gameweek chunks, an appearance means `minutes` delta > 0. For combined chunks, appearances are estimated as `round(total_points / points_per_game)` differenced across the chunk (FPL's own count). If `points_per_game` is 0 or null, the fallback is `max(starts, ceil(minutes / 90))`. The result is always clamped to [1 if minutes > 0 else 0, chunk length].
8. Low-confidence rule (Req 8.8): "Weekly_Stats for fewer than 3 Gameweeks" counts gameweeks covered by the player's present chunks. The baseline chunk counts as N. Alternative: count only separately resolved gameweeks. Please confirm which one is wanted.
9. Mixed `extracted_at` values in one file are rejected as a validation error. A snapshot is identified by one timestamp.
10. Prediction horizon beyond GW38 is truncated to the remaining gameweeks. With no gameweeks remaining, the prediction request is rejected with a clear message.
11. Fixtures and opponent strength aren't in the CSV, so the model is fixture-agnostic. This is a known limitation shown in the prediction notice.

## Architecture

```mermaid
flowchart LR
    CSV[fpl_player_statistics.csv] -->|poll 60s| IMP[Data_Importer]
    CAL[config/gameweeks.json] --> IMP
    IMP --> PARSER[CSV_Parser]
    PARSER --> IMP
    IMP -->|transaction| DB[(Snapshot_Store<br/>SQLite)]
    DB --> STATS[Stats_Engine]
    STATS --> PRED[Prediction_Engine]
    DB --> SEARCH[Search index]
    STATS --> API[FastAPI JSON API]
    PRED --> API
    SEARCH --> API
    API --> UI[Static UI<br/>HTML + JS + Chart.js]
    UI -->|poll /api/meta 60s| API
```

Runtime layout (one process):

- `uvicorn app.main:app` serves the API and `static/`.
- On startup and every 60 s, a background task calls `Data_Importer.check_and_import()`.
- After each successful import, the Stats_Engine cache and the search index are rebuilt, and the `data_version` (latest active `extracted_at` + snapshot count) changes. The UI polls `/api/meta` and shows an "updated data available" banner when `data_version` changes (Req 3.3). Predictions tagged with an older `data_version` are marked out of date (Req 9.4).

### Import flow

```mermaid
sequenceDiagram
    participant T as Poll timer
    participant I as Data_Importer
    participant P as CSV_Parser
    participant S as Snapshot_Store
    T->>I: check_and_import()
    I->>I: hash file; unchanged? stop
    I->>P: parse(file)
    P-->>I: ParseResult / ValidationError
    alt validation error
        I->>I: log error, keep store unchanged
    else extracted_at already stored
        I->>I: no-op (idempotent)
    else new snapshot
        I->>I: assign gameweek
        I->>S: BEGIN; insert snapshot + records; set active for gameweek; COMMIT
        I->>I: invalidate caches, bump data_version
    end
```

### Project structure

```
app/
  main.py            FastAPI app, routes, background poller
  csv_io.py          CSV_Parser, CSV_Printer, schema
  importer.py        Data_Importer, gameweek assignment
  store.py           Snapshot_Store (SQLite)
  stats.py           Stats_Engine (chunks, overall, averages)
  predict.py         Prediction_Engine
  search.py          Name normalisation + search
config/gameweeks.json
static/
  index.html, app.js, comparison.js, styles.css, vendor/chart.umd.js
tests/               pytest + Hypothesis
tests_js/            node --test + fast-check
```

## Components and Interfaces

### CSV_Parser / CSV_Printer (`csv_io.py`)

```python
REQUIRED_COLUMNS = ["player_id", "player_name", "club_name", "position_name",
                    "extracted_at", "total_points", "event_points", "minutes"]
TEXT_COLUMNS = {"first_name", "second_name", "player_name", "club_name",
                "position_name", "extracted_at", "news",
                "corners_and_indirect_freekicks_text", "direct_freekicks_text",
                "penalties_text"}
# Every other *known* column is numeric (int if all values are integral, else float).
# Unknown columns are kept as text so nothing is lost.

def parse_csv(text: str) -> ParseResult: ...
    # raises MissingColumnsError(missing: list[str])        Req 1.5
    # collects RowError(row_number, column, value)          Req 1.6
def print_csv(result: ParseResult) -> str: ...              # Req 1.7
```

- Columns are looked up by header name through `csv.DictReader` (Req 1.2).
- Text is decoded as UTF-8 (BOM tolerated). Strings aren't transformed (Req 1.3).
- An empty numeric cell becomes `None` (Req 1.4).
- A row with a non-numeric value in a numeric column produces a `RowError`. Row numbers are 1-based data rows; the header is row 0. Row errors reject the whole file for import, so the store stays consistent (Req 2.4). The parser API still reports each row error.
- `extracted_at` is parsed with `datetime.fromisoformat` and printed back with `str(datetime)`, which gives the same `YYYY-MM-DD HH:MM:SS.ffffff+00:00` form.
- Floats are printed with `repr` so they round-trip exactly. Integers are printed without a decimal point.

### Data_Importer (`importer.py`)

```python
def check_and_import(path: Path, store: SnapshotStore, calendar: GameweekCalendar | None,
                     gameweek_override: int | None = None) -> ImportOutcome: ...
    # ImportOutcome = Imported(snapshot_id, gameweek) | Unchanged | Duplicate | Rejected(errors)
def assign_gameweek(extracted_at: datetime, records, calendar) -> int: ...
```

- Skips work when the file hash matches the last processed hash.
- `Duplicate` when `extracted_at` already exists (Req 2.3). Nothing is written.
- `Rejected` on any validation error. The error is logged to `logs/import.log` and the store isn't touched (Req 2.4).
- `Imported`: one SQLite transaction inserts the snapshot and its records, then marks it active for its gameweek (Req 2.5, 2.6).
- CLI: `python -m app.importer --file fpl_player_statistics.csv [--gameweek N]` for manual or first imports.

### Snapshot_Store (`store.py`)

```python
class SnapshotStore:
    def add_snapshot(self, snap: SnapshotMeta, records: list[PlayerRecord]) -> int
    def has_extracted_at(self, ts: datetime) -> bool
    def active_snapshots(self) -> list[SnapshotMeta]          # ordered by gameweek
    def records_for(self, snapshot_id: int) -> dict[int, PlayerRecord]
    def latest(self) -> SnapshotMeta | None
    def data_version(self) -> str
```

### Stats_Engine (`stats.py`)

```python
def weekly_chunks(player_id: int, active: list[tuple[SnapshotMeta, dict[int, PlayerRecord]]]
                  ) -> list[WeeklyChunk]: ...                   # Req 5.1–5.4
def overall_stats(latest_record: PlayerRecord) -> OverallStats   # Req 6.1
def average_stats(chunks: list[WeeklyChunk], overall: OverallStats) -> AverageStats | None  # Req 6.2, 6.3
def estimate_appearances(prev: PlayerRecord | None, cur: PlayerRecord, chunk_len: int) -> int
```

Chunk algorithm for one player. The active snapshots are ordered by gameweek, and the baseline is the "previous" value of zero:

```
prev_record = ZERO; prev_gw = 0
for (snap, records) in active:
    rec = records.get(player_id)
    if rec is None: emit NoData(snap.gameweek); continue
    emit WeeklyChunk(start_gw = prev_gw_present + 1, end_gw = snap.gameweek,
                     deltas = rec[stat] - prev_record[stat] for each tracked stat,
                     event_points_check = rec.event_points if chunk_len == 1)
    prev_record = rec; prev_gw_present = snap.gameweek
```

Tracked stats (Req 5.2): `total_points`→points, `minutes`, `goals_scored`, `assists`, `clean_sheets`, `bonus`, `expected_goals`, `expected_assists`. Null values are treated as 0 for differencing. Float deltas are rounded to 2 dp.

### Search (`search.py`)

```python
FOLD = {"ø": "o", "ß": "ss", "đ": "d", "ł": "l", "æ": "ae", "œ": "oe", "ı": "i", "þ": "th", "ð": "d"}
def normalise(s: str) -> str   # casefold → fold table → NFKD → drop combining marks
def search(query: str, players: list[PlayerRecord], club: set[str] | None,
           position: set[str] | None, limit: int = 20) -> list[SearchHit]
```

- Returns an empty list for queries shorter than 2 characters after trimming (Req 4.1).
- A player matches when `normalise(query)` is a substring of the normalised `player_name`, `first_name` or `second_name` (Req 4.2).
- Club and position filters are applied with AND between them and OR within each (Req 4.4).
- The index (the precomputed normalised names from the latest active snapshot) is built once per data version. That keeps searching about 800 players in memory well under 300 ms.

### Prediction_Engine (`predict.py`)

```python
MODEL_VERSION = "1.0.0"
def predict(player_id: int, horizon: int, history: PlayerHistory) -> Prediction
    # history = chunks + latest record + latest_gameweek; pure function, no I/O, no clock, no RNG
```

Per-player inputs (Req 8.6): Weekly_Stats chunks, Overall_Stats, `form`, `expected_goal_involvements` (plus the `expected_goals` / `expected_assists` split), `starts`, `minutes`, `news` and `position_name`.

Model (all constants are in `predict.py`):

1. Per-gameweek point series: each chunk contributes `points / chunk_len` for each gameweek it covers. A combined chunk is spread evenly and flagged as lower-information.
2. Form rate `F`: exponentially weighted mean of the series, with weight `0.7^age` (age 0 = latest gameweek). Blended with FPL `form` as `F = 0.7·F + 0.3·form` when `form` isn't null.
3. Underlying rate `U`, per expected appearance:
   `xG_per_app·goal_pts[pos] + xA_per_app·3 + cs_rate·cs_pts[pos] + appearance_pts + bonus_per_app`.
   Here `appearance_pts` = 2 if average minutes per appearance ≥ 60, else 1, and `cs_rate = clean_sheets / appearances`.
4. Play probability `p_play`: `starts / gameweeks_elapsed`, with a small bump for sub appearances from minutes, clamped to [0, 1].
5. Availability `a_g` per future gameweek g (1..H), from `news`:
   - empty news → 1.0
   - news containing `NN% chance` → NN/100 for g = 1, recovering linearly to 1.0 by g = 4
   - keywords `suspended`, `injur`, `unknown return`, `ruled out` without a percentage → 0 for g = 1–2, then 0.5 at g = 3, then 1.0
   - `left the club`, `loan`, `transferred` → 0 for all g
6. Blend and regression: `rate_g = a_g · p_play · (w_g·F' + (1 − w_g)·U)`, where `F'` is F per appearance. `w_g = w0 · 0.85^(g−1)` and `w0 = min(1, n_resolved_gws / 6) · 0.6`. Short-term forecasts lean on form; long-term ones regress toward underlying rates.
7. Uncertainty: `sd` is the standard deviation of the per-gameweek series, floored at a position minimum (GK/DEF 2.0, MID/FWD 2.5). `sd_g = sd · (1 + 0.05·(g−1))`, `lower_g = max(0, rate_g − 1.28·sd_g)` and `upper_g = rate_g + 1.28·sd_g` (about an 80% band).
8. Exactness: each `rate_g`, `lower_g` and `upper_g` is converted to integer centi-points (`round half-even`) before assembly. `total = sum(predicted_centi)`. Values are exposed as `Decimal` / 2-dp strings, so Req 8.3 holds exactly and results are bit-identical across runs (Req 8.7).

The service layer caches results keyed by `(data_version, player_id, horizon, MODEL_VERSION)`. Each player is predicted independently, so one failure doesn't block the others. A failed player returns an error entry (Req 8.9).

### HTTP API (`main.py`)

| Method & path | Purpose | Req |
|---|---|---|
| `GET /api/meta` | `{latest_extracted_at, latest_gameweek, data_version}` | 3.1–3.3 |
| `GET /api/players/search?q=&club=&position=` | Search hits | 4.1–4.4, 4.6 |
| `GET /api/players/{id}` | Overall, averages, news, weekly chunks | 5, 6 |
| `POST /api/predictions` `{player_ids:[1..5], horizon:1..20}` | Predictions | 8, 9 |

Input validation: `player_ids` must be 1–5 unique integers and `horizon` must be an integer from 1 to 20, otherwise the API returns 422. The app binds to `127.0.0.1` only and has no authentication, because it's a single-user local tool. If it's ever exposed on a network, authentication and rate limiting must be added.

### UI (`static/`)

- `comparison.js`: pure functions `add(list, player) -> {list, error?}`, `remove(list, id)`, `MAX = 5` (Req 7).
- `app.js`: search box (debounced 150 ms, ARIA combobox pattern), player view (tables, Chart.js bar chart with a visually hidden `<table>` alternative listing each gameweek's points (Req 5.5)), comparison panel, and prediction grid.
- Freshness header: `extracted_at` rendered with `Intl.DateTimeFormat` in the browser's time zone, plus the latest gameweek (Req 3.1, 3.2).
- Announcements (limit reached, no results, updated data, errors) use an `aria-live="polite"` region.
- Accessibility (Req 10): native `<button>`/`<input>`/`<select>` elements, visible focus styles, every control labelled, a palette checked at ≥ 4.5:1, and colour never used as the only signal (out-of-date and low-confidence states have text labels).
- Short term is a 1–6 slider and long term is 7–20. The horizon selector is a radio group plus a number input with min and max.

## Data Models

### Python domain types

```python
@dataclass(frozen=True)
class PlayerRecord:
    player_id: int
    values: dict[str, int | float | str | None]   # every column by header name
    # convenience properties: player_name, club_name, position_name, total_points, ...

@dataclass(frozen=True)
class ParseResult:
    header: list[str]               # original column order, reused by CSV_Printer
    records: list[PlayerRecord]
    row_errors: list[RowError]

@dataclass(frozen=True)
class SnapshotMeta:
    id: int; extracted_at: datetime; gameweek: int; imported_at: datetime
    source_sha256: str; is_active: bool

@dataclass(frozen=True)
class WeeklyChunk:
    start_gw: int; end_gw: int      # start_gw == end_gw for a single gameweek
    points: int; minutes: int; goals_scored: int; assists: int
    clean_sheets: int; bonus: int; expected_goals: float; expected_assists: float
    appearances: int                # 0..(end_gw - start_gw + 1)
    event_points_mismatch: bool
    label: str                      # "GW6" or "GW1–5 combined"

@dataclass(frozen=True)
class NoData:
    gameweek: int

@dataclass(frozen=True)
class AverageStats:                 # values rounded to 2 dp; None => "not available"
    points: Decimal; minutes: Decimal; goals_scored: Decimal; assists: Decimal; bonus: Decimal

@dataclass(frozen=True)
class GameweekPrediction:
    gameweek: int; predicted: Decimal; lower: Decimal; upper: Decimal

@dataclass(frozen=True)
class Prediction:
    player_id: int; horizon: int; gameweeks: list[GameweekPrediction]
    total: Decimal; based_on_extracted_at: datetime; data_version: str
    model_version: str; low_confidence: bool
```

### SQLite schema

```sql
CREATE TABLE snapshots (
  id INTEGER PRIMARY KEY,
  extracted_at TEXT NOT NULL UNIQUE,      -- ISO-8601 UTC; uniqueness enforces idempotence
  gameweek INTEGER NOT NULL CHECK (gameweek BETWEEN 1 AND 38),
  imported_at TEXT NOT NULL,
  source_sha256 TEXT NOT NULL,
  header_json TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX one_active_per_gw ON snapshots(gameweek) WHERE is_active = 1;

CREATE TABLE player_records (
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  player_id INTEGER NOT NULL,
  data_json TEXT NOT NULL,                -- full row, keyed by header
  PRIMARY KEY (snapshot_id, player_id)
);

CREATE TABLE import_state (key TEXT PRIMARY KEY, value TEXT);  -- last_file_sha256
```

### API payload examples

```json
{ "player_id": 124, "horizon": 3, "total": "18.42", "low_confidence": false,
  "based_on_extracted_at": "2026-09-28T14:56:10.205677+00:00", "data_version": "…",
  "gameweeks": [ { "gameweek": 6, "predicted": "6.51", "lower": "2.47", "upper": "10.55" } ] }
```

```json
{ "label": "GW1–5 combined", "start_gw": 1, "end_gw": 5, "points": 47, "minutes": 450,
  "appearances": 5, "event_points_mismatch": false }
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Property reflection: the round-trip property covers row count (1.1), header preservation (1.7), UTF-8 names (1.3) and null numerics (1.4). Retention (2.6) and gameweek replacement (2.5) are one model-based property. The weekly-sum invariant is stated once for all tracked stats (5.2 and 5.3). Coverage and "no data" (5.1 and 5.4) are one property. Search results, displayed fields and filters (4.1, 4.3, 4.4) are one model-based property. Non-negativity (8.4) and bound ordering (8.5) are the single chain `0 ≤ lower ≤ predicted ≤ upper`. Comparison-list add/remove semantics (7.1, 7.3, 7.4, 7.5) are one model-based property, separate from the size and uniqueness invariant.

### Property 1: CSV round trip

For any valid ParseResult (random header order containing the required columns, arbitrary Unicode names including "Ø", "ß" and combining marks, empty `news`, null numeric values, ints and floats), `parse_csv(print_csv(r))` produces the same header and the same list of Player_Records, with no row errors.

**Validates: Requirements 1.1, 1.3, 1.4, 1.7, 1.8**

### Property 2: Column order independence

For any valid Dataset_File and any permutation of its columns, parsing the permuted file produces the same Player_Records as parsing the original.

**Validates: Requirements 1.2**

### Property 3: Missing required columns are reported exactly

For any valid Dataset_File and any non-empty subset S of the required columns, removing S makes the parser raise `MissingColumnsError` whose missing set equals S.

**Validates: Requirements 1.5**

### Property 4: Bad numeric cells are located

For any valid Dataset_File, any data row i and any numeric column c, replacing cell (i, c) with a non-numeric string produces a `RowError` with row number i and column c.

**Validates: Requirements 1.6**

### Property 5: Gameweek assignment follows the calendar

For any gameweek calendar with strictly increasing deadlines and any `extracted_at` at or after GW1's deadline, the assigned gameweek is the largest g whose deadline ≤ `extracted_at`, and it lies in 1..38.

**Validates: Requirements 2.2**

### Property 6: Import is idempotent

For any store state and any valid Dataset_File, importing the file twice leaves the store identical to importing it once. This holds even when the second file has the same `extracted_at` but different row contents.

**Validates: Requirements 2.3**

### Property 7: Invalid files never change the store

For any store state and any invalid Dataset_File (missing columns, a bad numeric cell or mixed `extracted_at` values), the store contents are identical before and after the import attempt, and the outcome is `Rejected`.

**Validates: Requirements 2.4**

### Property 8: Snapshot retention and active selection

For any sequence of valid imports with distinct `extracted_at` values, the store holds every imported snapshot. For each gameweek, exactly one snapshot is active: the one with the latest `extracted_at` among that gameweek's snapshots.

**Validates: Requirements 2.5, 2.6**

### Property 9: Weekly totals sum to the latest cumulative values

For any sequence of active snapshots (baseline chunk, skipped gameweeks, players missing from some snapshots, players first appearing late) and any player in the latest snapshot, the sum of that player's chunk values for each tracked stat equals the value in their latest Player_Record. For points, this is the latest `total_points`. Float stats are compared within 0.01 × the number of chunks.

**Validates: Requirements 5.2, 5.3**

### Property 10: Every gameweek is covered exactly once

For any active snapshot sequence and any player, the chunks and NoData markers together cover each gameweek 1..latest exactly once, with no gaps or overlaps. Gameweek g is marked NoData exactly when the player is absent from g's active snapshot.

**Validates: Requirements 5.1, 5.4**

### Property 11: Averages match totals over appearances

For any player history, if total appearances A > 0, each Average_Stats field equals the corresponding Overall_Stats total divided by A, rounded half-even to 2 dp. If A = 0, `average_stats` returns None.

**Validates: Requirements 6.2, 6.3**

### Property 12: Search matches a reference model

For any list of players, any query of length ≥ 2 and any club and position filter sets, `search` returns exactly the players (up to the limit) whose normalised `player_name`, `first_name` or `second_name` contains the normalised query and who match the filters. Each hit carries `player_name`, `club_name`, `position_name` and `now_cost`.

**Validates: Requirements 4.1, 4.3, 4.4**

### Property 13: Search is case- and accent-insensitive

For any player name and any substring q of it, searching with q upper-cased, lower-cased, or with accents stripped or added (including fold-table letters such as Ø↔o and ß↔ss) returns that player.

**Validates: Requirements 4.2**

### Property 14: Comparison list stays within limits

For any sequence of add and remove operations from an empty Comparison_List, the list never contains more than 5 players and never contains duplicates.

**Validates: Requirements 7.2**

### Property 15: Comparison list operations match a set model

For any Comparison_List L and player p: adding a new p when |L| < 5 appends p; adding p when p ∈ L returns L unchanged; adding a new p when |L| = 5 returns L unchanged with a limit error; removing p returns L without p.

**Validates: Requirements 7.1, 7.3, 7.4, 7.5**

### Property 16: Prediction covers the requested horizon

For any player history with latest gameweek G and any horizon H in 1..20, the Prediction lists the consecutive gameweeks G+1..min(G+H, 38) in order.

**Validates: Requirements 8.2**

### Property 17: Prediction total equals the sum of per-gameweek values

For any player history and horizon, `total` equals the exact Decimal sum of all per-gameweek `predicted` values.

**Validates: Requirements 8.3**

### Property 18: Prediction bounds are ordered and non-negative

For any player history (including negative deltas from FPL corrections, zero minutes, null `form` and any `news` text) and any horizon, every gameweek satisfies 0 ≤ lower ≤ predicted ≤ upper.

**Validates: Requirements 8.4, 8.5**

### Property 19: Predictions are deterministic

For any player history and horizon, calling `predict` twice, including with the chunk and record inputs rebuilt from a shuffled snapshot insertion order, returns identical Predictions.

**Validates: Requirements 8.7**

### Property 20: Unavailability never increases the forecast

For any player history and horizon, replacing empty `news` with an unavailability message (a "ruled out" keyword or "NN% chance", with NN < 100) gives per-gameweek predicted values ≤ the values for empty news.

**Validates: Requirements 8.6**

### Property 21: Low-confidence flag matches history length

For any player history, `low_confidence` is true exactly when the player's present chunks cover fewer than 3 gameweeks.

**Validates: Requirements 8.8**

## Error Handling

| Situation | Behaviour | Req |
|---|---|---|
| Missing required columns | `MissingColumnsError` lists the columns; import rejected and logged; store unchanged | 1.5, 2.4 |
| Non-numeric cell | `RowError(row, column, value)` collected; file rejected; all errors logged (first 50) | 1.6, 2.4 |
| Mixed or unparseable `extracted_at` | Validation error; file rejected | 2.4 |
| Duplicate `extracted_at` | `Duplicate` outcome; info log; no write | 2.3 |
| CSV locked or partly written (common on Windows while a copy is in progress) | Read fails or the hash changes between reads, so the poller retries on the next tick; it gives up quietly after 3 tries until the file changes | 2.1 |
| No gameweek calendar | Fallback heuristic plus a warning log; `--gameweek` override available | 2.2 |
| DB error during import | Transaction rolled back; store unchanged | 2.4 |
| `event_points` ≠ delta | Delta kept; `event_points_mismatch` set; UI marker | 5.3 |
| Empty store | `/api/meta` returns `latest_gameweek: null`; UI shows "No data imported yet" | 3 |
| Unknown player id | 404 with a message | 4.5 |
| Invalid prediction request (0 or more than 5 ids, duplicates, horizon out of range) | 422 with field errors; UI keeps the list | 7.2, 8.9 |
| Prediction fails for one player | Per-player `{error}` entry; other players still returned; UI shows the error inline; Comparison_List unchanged | 8.9 |
| No remaining gameweeks | 422 with the message "season complete" | 8.2 |
| Network or API failure in the UI | `aria-live` error message; state untouched | 8.9 |

## Testing Strategy

A dual approach. Property-based tests check the universal properties above across generated inputs. Unit and example tests cover concrete scenarios, integration points and UI behaviour.

### Property-based tests

- Python: Hypothesis (pytest), for Properties 1–13 and 16–21. JS: fast-check with `node --test`, for Properties 14–15, which run against `static/comparison.js`. PBT isn't implemented from scratch.
- Each property is implemented by a single property-based test, with at least 100 iterations (`@settings(max_examples=100)` or `fc.assert(..., { numRuns: 100 })`).
- Each test carries a tag comment in this format:
  `# Feature: fpl-player-insights, Property 9: Weekly totals sum to the latest cumulative values`
- Shared generators in `tests/strategies.py`:
  - `player_records()`: Unicode names (with Ø, ß, č, combining marks), null numerics, empty `news`.
  - `snapshot_sequences()`: monotonic cumulative stats with occasional small negative corrections, skipped gameweeks, players dropping out or joining late.
  - `news_text()`: empty text, "NN% chance", keyword-based and arbitrary text.
  - `calendars()`: strictly increasing deadlines.
- Store properties (6–8) use a temporary SQLite file per example (`tmp_path`), so they work on Windows without cross-test locking.

### Unit and example tests

- Parsing the real `fpl_player_statistics.csv`: row count equals the number of data lines; "Pascal Groß" is preserved; `news` is empty → `""`/None.
- Baseline import of the real file with the `--gameweek 5` override: one chunk labelled "GW1–5 combined" per player; Groß's chunk has 47 points; his appearances estimate is 5.
- A second synthetic GW6 snapshot: GW6 chunk = delta, the `event_points` cross-check passes, and the mismatch flag is set when they differ.
- Poller: a new file is imported in one `check_and_import` call; the poll interval is ≤ 300 s (Req 2.1).
- API: `/api/meta` fields (Req 3.1–3.2); `data_version` changes after an import (Req 3.3, 9.4); search "no players found" (Req 4.6); player detail includes `news` when present (Req 6.4); predictions include `based_on_extracted_at` (Req 9.2); 5 players are predicted in well under 10 s (Req 8.1).
- UI (JS, jsdom or manual checklist): chart text alternative lists every chunk (Req 5.5); estimate disclaimer is present (Req 9.3); out-of-date marker (Req 9.4); limit message on the sixth add (Req 7.3).
- Accessibility: an automated axe-core scan for names and roles (Req 10.2), a scripted contrast check of palette tokens against 4.5:1 (Req 10.3), and a keyboard-only manual pass (Req 10.1). Full WCAG validation still needs manual testing with assistive technologies.

### Commands (Windows)

```powershell
py -m pip install fastapi==0.115.0 uvicorn==0.30.6 pytest==8.3.3 hypothesis==6.112.1
py -m pytest -q
npm install --save-dev fast-check@3.22.0
node --test tests_js
```
