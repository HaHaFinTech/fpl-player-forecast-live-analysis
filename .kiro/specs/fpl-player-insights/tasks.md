# Implementation Plan: FPL Player Insights

## Overview

Build the local Python 3.12 FastAPI app bottom-up: CSV parsing, SQLite snapshot store, importer, stats engine, search, prediction engine, then the HTTP API and static accessible UI. Each layer gets its property-based tests (Hypothesis for Properties 1–13 and 16–21, fast-check for Properties 14–15) and example tests next to it. The final tasks wire the background poller and first-run import so `uvicorn app.main:app` serves a populated app at http://127.0.0.1:8000 from the real `fpl_player_statistics.csv`.

Every property test is a single PBT with at least 100 iterations and a tag comment in the form `# Feature: fpl-player-insights, Property N: <title>`.

## Tasks

- [x] 1. Set up project structure and tooling
  - Create `app/__init__.py`, `tests/__init__.py`, `tests/conftest.py`, `tests_js/`, `static/`, `static/vendor/`, `config/`, `data/` and `logs/` (add `data/` and `logs/` contents to `.gitignore`)
  - Add `requirements.txt` with pinned versions: `fastapi==0.115.0`, `uvicorn==0.30.6`, `pytest==8.3.3`, `hypothesis==6.112.1`, `httpx==0.27.2` (for FastAPI `TestClient`)
  - Add `package.json` (`"type": "module"`) with pinned dev dependency `fast-check@3.22.0` and a `test` script `node --test tests_js`
  - Add `pytest.ini` / `pyproject.toml` pytest config (`testpaths = tests`)
  - Create `tests/strategies.py` as an empty module with a docstring; generators are added in later tasks
  - _Requirements: 1.1, 2.1_

- [x] 2. Implement CSV_Parser and CSV_Printer
  - [x] 2.1 Implement domain types and schema in `app/csv_io.py`
    - Define `REQUIRED_COLUMNS`, `TEXT_COLUMNS`, the known numeric column set, and frozen dataclasses `PlayerRecord` (with convenience properties), `ParseResult`, `RowError`, and exception `MissingColumnsError(missing: list[str])`
    - _Requirements: 1.1, 1.2, 1.5_
  - [x] 2.2 Implement `parse_csv(text)` and `print_csv(result)`
    - Map columns by header via `csv.DictReader`; tolerate a UTF-8 BOM; keep strings untouched; unknown columns kept as text
    - Empty numeric cell → `None`; integral values → `int`, otherwise `float`; non-numeric cells → `RowError(row_number, column, value)` with 1-based data row numbers
    - Raise `MissingColumnsError` listing every missing required column
    - Parse `extracted_at` with `datetime.fromisoformat`; print back with `str(datetime)`; print floats with `repr`, ints without a decimal point; write with `newline=""` semantics (`lineterminator="\r\n"` or `"\n"` consistently)
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7_
  - [x] 2.3 Add `player_records()` and `parse_results()` generators to `tests/strategies.py`
    - Unicode names including Ø, ß, č and combining marks; null numerics; empty `news`; random header order containing all required columns; ints and floats
    - _Requirements: 1.1, 1.3, 1.4_
  - [x] 2.4 Write property test for CSV round trip
    - **Property 1: CSV round trip**
    - **Validates: Requirements 1.1, 1.3, 1.4, 1.7, 1.8**
  - [x] 2.5 Write property test for column order independence
    - **Property 2: Column order independence**
    - **Validates: Requirements 1.2**
  - [x] 2.6 Write property test for missing required columns
    - **Property 3: Missing required columns are reported exactly**
    - **Validates: Requirements 1.5**
  - [x] 2.7 Write property test for bad numeric cells
    - **Property 4: Bad numeric cells are located**
    - **Validates: Requirements 1.6**
  - [x] 2.8 Write example tests against the real CSV in `tests/test_csv_real.py`
    - Parse `fpl_player_statistics.csv` from the workspace root (read as `utf-8-sig`): record count equals the number of data lines, "Pascal Groß" is preserved exactly, empty `news` parses as empty, no row errors, single `extracted_at` value
    - _Requirements: 1.1, 1.3, 1.4_

- [x] 3. Implement Snapshot_Store
  - [x] 3.1 Implement `SnapshotStore` in `app/store.py`
    - Create the SQLite schema from the design (`snapshots`, partial unique index `one_active_per_gw`, `player_records`, `import_state`) on open; enable foreign keys
    - Define `SnapshotMeta`; implement `add_snapshot` (single transaction: insert snapshot + records, deactivate the gameweek's older active snapshot only if the new `extracted_at` is later, activate the latest), `has_extracted_at`, `active_snapshots` (ordered by gameweek), `all_snapshots`, `records_for`, `latest`, `data_version` (latest active `extracted_at` + snapshot count), and `get_state` / `set_state` for `last_file_sha256`
    - Accept a DB path so tests can use `tmp_path`; close connections explicitly (Windows file locking)
    - _Requirements: 2.3, 2.5, 2.6_
  - [x] 3.2 Write unit tests for `SnapshotStore`
    - Schema creation, uniqueness of `extracted_at`, one active snapshot per gameweek, rollback leaves the store unchanged
    - _Requirements: 2.4, 2.5, 2.6_

- [x] 4. Implement Data_Importer
  - [x] 4.1 Implement gameweek assignment in `app/importer.py`
    - `GameweekCalendar` loaded from `config/gameweeks.json` (gameweek → UTC deadline); `assign_gameweek(extracted_at, records, calendar)` returns the largest gameweek whose deadline ≤ `extracted_at`; fallback `max(starts)` clamped to 1..38 with a logged warning when the calendar is missing
    - _Requirements: 2.2_
  - [x] 4.2 Add `calendars()` generator to `tests/strategies.py`
    - Strictly increasing deadlines for gameweeks 1..38
    - _Requirements: 2.2_
  - [x] 4.3 Write property test for gameweek assignment
    - **Property 5: Gameweek assignment follows the calendar**
    - **Validates: Requirements 2.2**
  - [x] 4.4 Implement `check_and_import(path, store, calendar, gameweek_override=None)`
    - Return `Imported(snapshot_id, gameweek) | Unchanged | Duplicate | Rejected(errors)`
    - Skip when the SHA-256 matches `last_file_sha256`; reject missing columns, row errors, and mixed or unparseable `extracted_at`; log rejections (first 50 errors) to `logs/import.log`; `Duplicate` when `extracted_at` already exists; otherwise assign the gameweek (override > calendar > fallback) and call `add_snapshot`
    - Handle locked or partly written files: detect read failure or hash change between reads, retry on the next tick, give up quietly after 3 tries until the file changes
    - Add CLI `python -m app.importer --file fpl_player_statistics.csv [--gameweek N] [--db data/fpl.db]`
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6_
  - [x] 4.5 Write property test for idempotent import
    - **Property 6: Import is idempotent**
    - Use a fresh temporary SQLite file per example
    - **Validates: Requirements 2.3**
  - [x] 4.6 Write property test for invalid files
    - **Property 7: Invalid files never change the store**
    - **Validates: Requirements 2.4**
  - [x] 4.7 Write property test for snapshot retention and active selection
    - **Property 8: Snapshot retention and active selection**
    - **Validates: Requirements 2.5, 2.6**
  - [x] 4.8 Write unit tests for the importer
    - A new file is imported in one `check_and_import` call; unchanged hash returns `Unchanged`; `--gameweek` override wins over calendar and fallback; missing calendar logs a warning
    - _Requirements: 2.1, 2.2_

- [x] 5. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.


- [x] 6. Implement Stats_Engine
  - [x] 6.1 Implement weekly chunks in `app/stats.py`
    - Define `WeeklyChunk` and `NoData`; implement `weekly_chunks(player_id, active)` per the design algorithm: baseline diffed against zero, skipped gameweeks and missing players folded into combined chunks, late joiners diffed against zero, nulls treated as 0, float deltas rounded to 2 dp
    - Labels "GW6" or "GW1–5 combined"; set `event_points_mismatch` for single-gameweek chunks where the `total_points` delta ≠ `event_points`
    - _Requirements: 5.1, 5.2, 5.3, 5.4_
  - [x] 6.2 Add `snapshot_sequences()` generator to `tests/strategies.py`
    - Monotonic cumulative stats with occasional small negative corrections, skipped gameweeks, players dropping out or joining late
    - _Requirements: 5.1, 5.3, 5.4_
  - [x] 6.3 Write property test for weekly totals
    - **Property 9: Weekly totals sum to the latest cumulative values**
    - **Validates: Requirements 5.2, 5.3**
  - [x] 6.4 Write property test for gameweek coverage
    - **Property 10: Every gameweek is covered exactly once**
    - **Validates: Requirements 5.1, 5.4**
  - [x] 6.5 Implement `estimate_appearances`, `overall_stats` and `average_stats`
    - Appearances: single-gameweek chunk → `minutes` delta > 0; combined chunk → differenced `round(total_points / points_per_game)`, fallback `max(starts, ceil(minutes / 90))`, clamped to [1 if minutes > 0 else 0, chunk length]
    - `overall_stats` returns the Req 6.1 fields from the latest record; `average_stats` divides totals by total appearances, rounded half-even to 2 dp as `Decimal`, returning `None` when appearances = 0
    - Add a `player_history(store, player_id)` helper that assembles chunks, latest record and latest gameweek for the API and Prediction_Engine
    - _Requirements: 6.1, 6.2, 6.3_
  - [x] 6.6 Write property test for averages
    - **Property 11: Averages match totals over appearances**
    - **Validates: Requirements 6.2, 6.3**
  - [x] 6.7 Write example tests for stats in `tests/test_stats_examples.py`
    - Import the real CSV with gameweek override 5: one "GW1–5 combined" chunk per player; Groß's chunk has 47 points and an appearances estimate of 5
    - Add a synthetic GW6 snapshot: GW6 chunk equals the delta; `event_points` cross-check passes; mismatch flag is set when they differ
    - _Requirements: 5.1, 5.2, 5.3, 6.2_

- [x] 7. Implement player search
  - [x] 7.1 Implement `normalise` and `search` in `app/search.py`
    - `normalise`: casefold → fold table (ø, ß, đ, ł, æ, œ, ı, þ, ð) → NFKD → drop combining marks
    - `search(query, players, club, position, limit=20)`: empty for trimmed queries shorter than 2 characters; substring match on normalised `player_name`, `first_name`, `second_name`; AND between club and position filters, OR within each; hits carry `player_id`, `player_name`, `club_name`, `position_name`, `now_cost`
    - Add a `SearchIndex` built once per `data_version` from the latest active snapshot
    - _Requirements: 4.1, 4.2, 4.3, 4.4_
  - [x] 7.2 Write property test for search against a reference model
    - **Property 12: Search matches a reference model**
    - **Validates: Requirements 4.1, 4.3, 4.4**
  - [x] 7.3 Write property test for case and accent insensitivity
    - **Property 13: Search is case- and accent-insensitive**
    - **Validates: Requirements 4.2**
  - [x] 7.4 Write unit tests for search
    - "odegaard" matches "Ødegaard", "gross" matches "Groß", queries under 2 characters return nothing, a search across the real CSV finishes well under 300 ms
    - _Requirements: 4.1, 4.2_

- [x] 8. Implement Prediction_Engine
  - [x] 8.1 Implement the model in `app/predict.py`
    - Define `MODEL_VERSION`, model constants, `GameweekPrediction` and `Prediction`
    - Implement pure `predict(player_id, horizon, history)` following design steps 1–8: per-gameweek series, form rate blended with FPL `form`, underlying rate, play probability, news-based availability, form/underlying blend with regression, uncertainty bands, integer centi-point conversion (half-even) with `total = sum`
    - Truncate the horizon at GW38; raise a `SeasonComplete` error when no gameweeks remain; set `low_confidence` when present chunks cover fewer than 3 gameweeks
    - No I/O, clock or RNG
    - _Requirements: 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 8.8_
  - [x] 8.2 Add `news_text()` and `player_histories()` generators to `tests/strategies.py`
    - Empty text, "NN% chance", keyword-based and arbitrary text; histories with negative deltas, zero minutes and null `form`
    - _Requirements: 8.4, 8.5, 8.6_
  - [x] 8.3 Write property test for horizon coverage
    - **Property 16: Prediction covers the requested horizon**
    - **Validates: Requirements 8.2**
  - [x] 8.4 Write property test for total equals sum
    - **Property 17: Prediction total equals the sum of per-gameweek values**
    - **Validates: Requirements 8.3**
  - [x] 8.5 Write property test for ordered, non-negative bounds
    - **Property 18: Prediction bounds are ordered and non-negative**
    - **Validates: Requirements 8.4, 8.5**
  - [x] 8.6 Write property test for determinism
    - **Property 19: Predictions are deterministic**
    - **Validates: Requirements 8.7**
  - [x] 8.7 Write property test for unavailability
    - **Property 20: Unavailability never increases the forecast**
    - **Validates: Requirements 8.6**
  - [x] 8.8 Write property test for the low-confidence flag
    - **Property 21: Low-confidence flag matches history length**
    - **Validates: Requirements 8.8**

- [x] 9. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 10. Implement the HTTP API
  - [x] 10.1 Create the FastAPI app and service layer in `app/main.py`
    - Service object holding the `SnapshotStore` (`data/fpl.db`), cached search index and stats keyed by `data_version`, and a prediction cache keyed by `(data_version, player_id, horizon, MODEL_VERSION)`
    - Configurable paths (CSV, DB, calendar, static dir) via environment variables with defaults, so tests can point at `tmp_path`
    - _Requirements: 2.1, 3.3, 8.7_
  - [x] 10.2 Implement `GET /api/meta` and `GET /api/players/search`
    - `/api/meta` returns `latest_extracted_at` (ISO-8601 with offset), `latest_gameweek` (null when empty) and `data_version`
    - Search accepts `q` and repeatable `club` / `position` params and returns hits plus the available club and position values for the filters
    - _Requirements: 3.1, 3.2, 3.3, 4.1, 4.3, 4.4, 4.6_
  - [x] 10.3 Implement `GET /api/players/{id}`
    - Returns overall stats, averages (or `null` for "not available"), `news`, weekly chunks and NoData markers with labels and mismatch flags; 404 for unknown ids
    - _Requirements: 4.5, 5.1, 5.4, 6.1, 6.2, 6.3, 6.4_
  - [x] 10.4 Implement `POST /api/predictions`
    - Pydantic model: `player_ids` 1–5 unique ints, `horizon` 1–20, else 422; per-player error entries so one failure doesn't block others; 422 "season complete" when no gameweeks remain; each prediction includes `based_on_extracted_at`, `data_version`, `model_version`, `low_confidence`, and 2-dp string values
    - _Requirements: 7.2, 8.1, 8.2, 8.3, 8.5, 8.8, 8.9, 9.2_
  - [x] 10.5 Write API tests in `tests/test_api.py` with `TestClient`
    - `/api/meta` fields; `data_version` changes after an import; search returns an empty list for no match; player detail includes `news` when present; unknown id → 404; invalid prediction requests → 422; predictions include `based_on_extracted_at`; 5 players predicted in well under 10 s
    - _Requirements: 3.1, 3.2, 3.3, 4.6, 6.4, 8.1, 8.9, 9.2, 9.4_

- [x] 11. Implement the comparison list module
  - [x] 11.1 Implement `static/comparison.js`
    - Pure ES module exporting `MAX = 5`, `add(list, player) -> {list, error?}` (duplicate → unchanged, sixth → unchanged with limit error), `remove(list, id)`; never mutates the input
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5_
  - [x] 11.2 Write property test for comparison list limits in `tests_js/comparison.test.js`
    - **Property 14: Comparison list stays within limits**
    - Tag comment `// Feature: fpl-player-insights, Property 14: Comparison list stays within limits`, `numRuns: 100`
    - **Validates: Requirements 7.2**
  - [x] 11.3 Write property test for comparison list set model
    - **Property 15: Comparison list operations match a set model**
    - **Validates: Requirements 7.1, 7.3, 7.4, 7.5**


- [x] 12. Build the static UI
  - [x] 12.1 Create `static/index.html` and `static/styles.css`
    - Landmarks (`header`, `main`), freshness header (extracted_at + latest gameweek), `aria-live="polite"` announcement region, search section with labelled input and club/position `<select>` filters, player view section, comparison panel, prediction section with the estimate/fixture-agnostic disclaimer
    - Palette tokens as CSS custom properties chosen for ≥ 4.5:1 text contrast; visible `:focus-visible` styles; `.visually-hidden` utility
    - Vendor Chart.js UMD build at `static/vendor/chart.umd.js` (pinned version); load it with a plain `<script>` tag and `app.js` as `type="module"`
    - _Requirements: 3.1, 3.2, 9.3, 10.1, 10.2, 10.3_
  - [x] 12.2 Implement freshness, update banner and search in `static/app.js`
    - Render `extracted_at` with `Intl.DateTimeFormat` in the browser time zone and the latest gameweek; poll `/api/meta` every 60 s and announce "Updated data available" with a reload button when `data_version` changes
    - Search: debounced 150 ms, fires at ≥ 2 characters, ARIA combobox/listbox pattern with arrow/Enter/Escape keyboard support; results show name, club, position and cost (`now_cost` as £m; the CSV already stores £m, e.g. 5.8); "No players found" message; selecting a result opens the player view
    - _Requirements: 3.1, 3.2, 3.3, 4.1, 4.3, 4.4, 4.5, 4.6, 10.1, 10.2_
  - [x] 12.3 Implement the player performance view in `static/app.js`
    - Overall stats table, averages table (or "Not available"), `news` notice when present, weekly table with "no data" rows and a text "points adjusted by FPL" marker, Chart.js bar chart of points per chunk with a visually hidden `<table>` alternative listing every chunk's points; if Chart.js fails to load, show the table only
    - "Add to comparison" button wired to `comparison.js`
    - _Requirements: 5.1, 5.4, 5.5, 6.1, 6.2, 6.3, 6.4, 7.1_
  - [x] 12.4 Implement the comparison panel and predictions grid in `static/app.js`
    - Show the Comparison_List with labelled remove buttons; announce the 5-player limit on a sixth add; horizon selector as a short/long radio group plus a number input (1–6 / 7–20)
    - "Get predictions" posts to `/api/predictions`; render players side by side with per-gameweek predicted, lower, upper and total; show `based_on_extracted_at`, a text low-confidence notice, per-player errors inline; on request failure announce an error and leave the list unchanged
    - Mark predictions "Out of date" (text label) when `/api/meta` returns a newer `data_version`
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 8.1, 8.8, 8.9, 9.1, 9.2, 9.3, 9.4, 10.1, 10.2_
  - [x] 12.5 Write a contrast check test in `tests_js/contrast.test.js`
    - Parse palette tokens from `static/styles.css` and assert each text/background pair meets 4.5:1 using the WCAG relative luminance formula
    - _Requirements: 10.3_

- [x] 13. Wire everything together for a runnable app
  - [x] 13.1 Add startup import and the background poller in `app/main.py`
    - FastAPI lifespan: open the store, run `check_and_import` on the workspace-root `fpl_player_statistics.csv`; when the store is empty and `config/gameweeks.json` is absent, apply gameweek override 5 for the initial import (logged) so the real CSV loads as "GW1–5 combined"
    - Start an asyncio task that runs `check_and_import` every 60 s (≤ 300 s) via `asyncio.to_thread`, rebuilding caches when `data_version` changes; cancel it cleanly on shutdown
    - Mount `static/` at `/` with `index.html` as the default page, after the `/api` routes
    - Add a `__main__` entry or documented command that binds to `127.0.0.1:8000` only; note in a code comment that there is no authentication because the app is local-only
    - _Requirements: 2.1, 2.2, 2.3, 3.3_
  - [x] 13.2 Write integration tests in `tests/test_integration.py`
    - With a temp DB and a copy of the real CSV: app startup imports it as gameweek 5 without a calendar; `GET /` returns `index.html`; search "gross" finds Groß; player detail returns one "GW1–5 combined" chunk; predictions for 5 players succeed; replacing the CSV with a synthetic newer snapshot and invoking one poll tick changes `data_version`
    - Assert the poll interval constant is ≤ 300 s
    - _Requirements: 2.1, 3.3, 4.1, 5.1, 8.1, 9.4_

- [x] 14. Final checkpoint - Ensure all tests pass and the app runs
  - Ensure all tests pass (`py -m pytest -q` and `node --test tests_js`), ask the user if questions arise.
  - Run instructions (Windows, from the workspace root):
    - `py -m pip install -r requirements.txt` and `npm install`
    - `py -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
    - Open http://127.0.0.1:8000; the app imports `fpl_player_statistics.csv` on first start (as GW5 if `config/gameweeks.json` is absent) and shows the freshness header, search, player views and predictions
    - Optional manual import: `py -m app.importer --file fpl_player_statistics.csv --gameweek 5`
  - Do a keyboard-only pass over search, player view, comparison and predictions (Req 10.1); full WCAG validation still needs manual testing with assistive technologies
  - _Requirements: 2.1, 3.1, 10.1_

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP
- Each task references specific requirements for traceability
- Property tests use Hypothesis (`@settings(max_examples=100)`) and fast-check (`numRuns: 100`), one test per property, each tagged `Feature: fpl-player-insights, Property N: <title>`
- Store-related property tests use a fresh temporary SQLite file per example to avoid Windows file locking
- Clarifications 2 (calendar) and 8 (low-confidence counting) in the design remain open; the implementation uses the design's defaults
