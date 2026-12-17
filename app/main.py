"""FastAPI app and service layer for FPL Player Insights (tasks 10.1-10.4, 13.1).

SECURITY: this is a local, single-user tool meant to be bound to 127.0.0.1
only. There is NO authentication and NO rate limiting. Both must be added
before the app is exposed on any network.

Run (Windows, from the workspace root)::

    py -m uvicorn app.main:app --host 127.0.0.1 --port 8000
    # or
    py -m app.main

The default paths (``fpl_player_statistics.csv``, ``data/fpl.db``,
``config/gameweeks.json``, ``logs/import.log``, ``static/``) are relative,
so the module-level ``app`` assumes the working directory is the workspace
root. Override them with ``FPL_CSV_PATH``, ``FPL_DB_PATH``,
``FPL_CALENDAR_PATH``, ``FPL_LOG_PATH``, ``FPL_STATIC_DIR`` and the poll
interval with ``FPL_POLL_INTERVAL`` (seconds, 0 < n <= 300).

Layout
    ``Settings``        paths, from environment variables with defaults
    ``InsightsService`` owns the SnapshotStore and the per-``data_version``
                        caches (active snapshots, search index, player
                        histories, predictions)
    ``create_app``      app factory; tests build isolated apps with tmp paths

Lifecycle
    The lifespan hook opens the store, runs a startup import of the CSV in a
    worker thread (with gameweek override 5 on a first run without a
    calendar), then starts a poller task that re-runs the import every
    ``poll_interval`` seconds (Req 2.1). The SHA-256 skip keeps ticks on an
    unchanged file cheap; a successful import changes ``data_version`` and
    the caches are rebuilt (Req 3.3). On shutdown the poller is cancelled
    before the store is closed, so the SQLite file isn't left locked on
    Windows. ``static/`` is mounted at ``/`` after the ``/api`` routes.

Thread safety
    FastAPI runs the sync endpoints in a threadpool and the poller runs
    imports in another worker thread, all sharing one SQLite connection.
    ``SnapshotStore`` opens it with ``check_same_thread=False`` and guards
    every statement/transaction with its own lock. On top of that the
    service's ``RLock`` serialises whole imports (hash check, insert, state
    update, cache rebuild) against cache rebuilds and history lookups, so a
    request never builds a view from a half-finished import. After
    ``close()`` the service refuses to reopen the store implicitly, so a
    poll tick still running in a worker thread at shutdown can't resurrect
    the connection.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt, field_validator

from app.importer import (
    DEFAULT_CALENDAR_PATH,
    DEFAULT_DB_PATH,
    DEFAULT_LOG_PATH,
    CalendarError,
    GameweekCalendar,
    Imported,
    ImportOutcome,
    Rejected,
    Retry,
    check_and_import,
)
from app.llm_predict import DEFAULT_CLAUDE_MODEL, ClaudePredictor
from app.predict import MAX_HORIZON, MIN_HORIZON, MODEL_VERSION, Prediction, SeasonComplete, predict
from app.search import DEFAULT_LIMIT, SearchIndex, SearchHit
from app.stats import ActiveSnapshots, NoData, PlayerHistory, WeeklyChunk, load_active, player_history
from app.store import SnapshotStore

logger = logging.getLogger(__name__)

MAX_QUERY_LENGTH = 100
MAX_FILTER_VALUES = 50
MAX_SEARCH_LIMIT = 50
MAX_PLAYERS_PER_PREDICTION = 5
SEASON_COMPLETE_DETAIL = "season complete"

# Req 2.1: a new Dataset_File must be imported within 5 minutes, so the poll
# interval must never exceed 300 s.
MAX_POLL_INTERVAL_SECONDS = 300.0
POLL_INTERVAL_SECONDS = 60.0
assert 0 < POLL_INTERVAL_SECONDS <= MAX_POLL_INTERVAL_SECONDS

# First run with an empty store and no config/gameweeks.json: the real CSV is
# a GW5 extract, so import it as gameweek 5 ("GW1–5 combined").
INITIAL_GAMEWEEK_FALLBACK = 5


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    csv_path: Path = Path("fpl_player_statistics.csv")
    db_path: Path = DEFAULT_DB_PATH
    calendar_path: Path = DEFAULT_CALENDAR_PATH
    log_path: Path = DEFAULT_LOG_PATH
    static_dir: Path = Path("static")
    poll_interval: float = POLL_INTERVAL_SECONDS
    # Claude predictions are on only when a key is set (ANTHROPIC_API_KEY via
    # from_env). repr=False keeps the key out of logs and tracebacks.
    anthropic_api_key: str | None = field(default=None, repr=False)
    claude_model: str = DEFAULT_CLAUDE_MODEL

    def __post_init__(self) -> None:
        if not 0 < self.poll_interval <= MAX_POLL_INTERVAL_SECONDS:
            raise ValueError(
                f"poll_interval must be in (0, {MAX_POLL_INTERVAL_SECONDS:g}] seconds, "
                f"got {self.poll_interval!r}"
            )

    @classmethod
    def from_env(cls) -> Settings:
        """Read ``FPL_*_PATH`` / ``FPL_STATIC_DIR`` / ``FPL_POLL_INTERVAL``
        overrides from the environment."""
        d = cls()
        env = os.environ.get
        return cls(
            csv_path=Path(env("FPL_CSV_PATH", str(d.csv_path))),
            db_path=Path(env("FPL_DB_PATH", str(d.db_path))),
            calendar_path=Path(env("FPL_CALENDAR_PATH", str(d.calendar_path))),
            log_path=Path(env("FPL_LOG_PATH", str(d.log_path))),
            static_dir=Path(env("FPL_STATIC_DIR", str(d.static_dir))),
            poll_interval=float(env("FPL_POLL_INTERVAL", str(d.poll_interval))),
            anthropic_api_key=env("ANTHROPIC_API_KEY") or None,
            claude_model=env("FPL_CLAUDE_MODEL", d.claude_model),
        )


# ---------------------------------------------------------------------------
# Service layer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DataView:
    """Consistent, immutable view of the store for one ``data_version``."""

    data_version: str
    active: ActiveSnapshots
    index: SearchIndex


class InsightsService:
    """Holds the store and the caches keyed by ``data_version``."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._store: SnapshotStore | None = None
        # Serialises imports, cache rebuilds and history lookups across the
        # request threadpool and the poller's worker thread (see module doc).
        self._lock = threading.RLock()
        self._closed = False
        self._view: DataView | None = None
        self._histories: dict[tuple[str, int], PlayerHistory | None] = {}
        self._predictions: dict[tuple[str, int, int, str], Prediction] = {}
        self._claude: ClaudePredictor | None = None
        if settings.anthropic_api_key:
            try:
                self._claude = ClaudePredictor(settings.anthropic_api_key, settings.claude_model)
                logger.info("predictions use Claude (%s)", settings.claude_model)
            except Exception as exc:  # e.g. SDK not installed
                logger.error("Claude predictor unavailable (%s); using statistical model",
                             type(exc).__name__)

    # -- lifecycle ---------------------------------------------------------

    def open(self) -> SnapshotStore:
        with self._lock:
            self._closed = False
            if self._store is None:
                self._store = SnapshotStore(self.settings.db_path)
            return self._store

    def close(self) -> None:
        # Taking the lock waits for an in-flight import in a worker thread.
        with self._lock:
            self._closed = True
            if self._store is not None:
                self._store.close()
                self._store = None
            self._view = None
            self._histories.clear()
            self._predictions.clear()

    @property
    def store(self) -> SnapshotStore:
        """The open store (opened lazily if the lifespan hook didn't run).

        Raises ``RuntimeError`` after ``close()`` so a late worker thread
        can't silently reopen the database during shutdown.
        """
        with self._lock:
            if self._store is not None:
                return self._store
            if self._closed:
                raise RuntimeError("InsightsService is closed")
            return self.open()

    # -- caches ------------------------------------------------------------

    def refresh(self) -> DataView:
        """Current view; rebuilds caches when ``store.data_version()`` changes."""
        with self._lock:
            version = self.store.data_version()
            if self._view is None or self._view.data_version != version:
                self._view = DataView(
                    data_version=version,
                    active=load_active(self.store),
                    index=SearchIndex.from_store(self.store),
                )
                # Entries are keyed by data_version; drop the stale ones.
                self._histories.clear()
                self._predictions.clear()
            return self._view

    def history(self, view: DataView, player_id: int) -> PlayerHistory | None:
        key = (view.data_version, player_id)
        with self._lock:
            if key not in self._histories:
                self._histories[key] = player_history(self.store, player_id, view.active)
            return self._histories[key]

    def prediction(self, view: DataView, player_id: int, horizon: int,
                   history: PlayerHistory) -> Prediction:
        version = self._claude.version if self._claude else MODEL_VERSION
        key = (view.data_version, player_id, horizon, version)
        with self._lock:
            cached = self._predictions.get(key)
        if cached is not None:
            return cached
        if self._claude is not None:
            result = self._claude.predict(player_id, horizon, history,
                                          data_version=view.data_version)
        else:
            result = predict(player_id, horizon, history, data_version=view.data_version)
        # Don't cache a fallback, so the next request tries Claude again.
        if self._claude is None or result.method == "claude":
            with self._lock:
                self._predictions[key] = result
        return result

    # -- imports (used by task 13.1's startup import and poller) -----------

    def load_calendar(self) -> GameweekCalendar | None:
        try:
            return GameweekCalendar.load(self.settings.calendar_path)
        except CalendarError as exc:
            logger.error("ignoring invalid gameweek calendar: %s", exc)
            return None

    def import_csv(self, path: Path | str | None = None,
                   gameweek_override: int | None = None) -> ImportOutcome:
        """Run ``check_and_import`` against the service's store.

        Holds the service lock for the whole import and cache rebuild, so
        concurrent requests see either the old or the new ``DataView``.
        """
        calendar = self.load_calendar()
        with self._lock:
            outcome = check_and_import(
                Path(path) if path is not None else self.settings.csv_path,
                self.store,
                calendar,
                gameweek_override,
                log_path=self.settings.log_path,
            )
            self.refresh()
        return outcome

    def initial_gameweek_override(self) -> int | None:
        """``INITIAL_GAMEWEEK_FALLBACK`` for a first run without a calendar.

        Returns 5 when the store holds no snapshots and the calendar file
        doesn't exist, so the real CSV loads as "GW1–5 combined"; otherwise
        ``None`` (calendar or fallback heuristic decide).
        """
        with self._lock:
            empty = not self.store.all_snapshots()
        if empty and not self.settings.calendar_path.exists():
            return INITIAL_GAMEWEEK_FALLBACK
        return None

    def startup_import(self) -> ImportOutcome | None:
        """Initial import at app start; never raises (logs instead)."""
        try:
            override = self.initial_gameweek_override()
            if override is not None:
                logger.warning(
                    "empty store and no gameweek calendar at %s: importing %s as "
                    "gameweek %d", self.settings.calendar_path, self.settings.csv_path,
                    override)
            outcome = self.import_csv(gameweek_override=override)
        except Exception:
            logger.exception("startup import of %s failed", self.settings.csv_path)
            return None
        _log_outcome(outcome, self.settings.csv_path, startup=True)
        return outcome


def _log_outcome(outcome: ImportOutcome, path: Path, *, startup: bool = False) -> None:
    if isinstance(outcome, Imported):
        logger.info("imported %s: %s", path, outcome)
    elif isinstance(outcome, Rejected):
        logger.error("rejected %s: %s", path, outcome)
    elif isinstance(outcome, Retry):
        # A missing CSV at startup is normal (e.g. before the first extract).
        level = logging.INFO if startup or outcome.gave_up else logging.WARNING
        logger.log(level, "%s: %s", path, outcome)
    else:
        logger.debug("%s: %s", path, outcome)


async def _poll_loop(service: InsightsService, interval: float) -> None:
    """Re-run the import every ``interval`` seconds until cancelled (Req 2.1).

    ``import_csv`` rebuilds the caches when ``data_version`` changes. Errors
    are logged per tick and never stop the loop.
    """
    while True:
        await asyncio.sleep(interval)
        try:
            outcome = await asyncio.to_thread(service.import_csv)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("poll import of %s failed", service.settings.csv_path)
            continue
        _log_outcome(outcome, service.settings.csv_path)


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------

def _hit_dict(hit: SearchHit) -> dict[str, Any]:
    return asdict(hit)


def _timeline_item(item: WeeklyChunk | NoData) -> dict[str, Any]:
    if isinstance(item, NoData):
        return {"type": "no_data", "gameweek": item.gameweek, "label": f"GW{item.gameweek}"}
    return {
        "type": "chunk",
        "label": item.label,
        "start_gw": item.start_gw,
        "end_gw": item.end_gw,
        "points": item.points,
        "minutes": item.minutes,
        "goals_scored": item.goals_scored,
        "assists": item.assists,
        "clean_sheets": item.clean_sheets,
        "bonus": item.bonus,
        "expected_goals": item.expected_goals,
        "expected_assists": item.expected_assists,
        "appearances": item.appearances,
        "event_points_mismatch": item.event_points_mismatch,
    }


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _player_detail(history: PlayerHistory, data_version: str) -> dict[str, Any]:
    rec = history.latest_record
    averages = None
    if history.averages is not None:
        # Decimals already quantized to 2 dp -> "9.40" (same format as predictions).
        averages = {k: str(v) for k, v in asdict(history.averages).items()}
    return {
        "player": {
            "player_id": history.player_id,
            "player_name": _text(rec.get("player_name")),
            "first_name": _text(rec.get("first_name")),
            "second_name": _text(rec.get("second_name")),
            "club_name": _text(rec.get("club_name")),
            "position_name": _text(rec.get("position_name")),
            "now_cost": rec.now_cost,
        },
        "news": rec.news,  # "" when none (Req 6.4)
        "latest_gameweek": history.latest_gameweek,
        "based_on_extracted_at": history.based_on_extracted_at.isoformat(),
        "data_version": data_version,
        "overall": asdict(history.overall),
        "averages": averages,  # None => "not available" (Req 6.3)
        "weekly": [_timeline_item(i) for i in history.timeline],
    }


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class PredictionRequest(BaseModel):
    player_ids: list[StrictInt] = Field(min_length=1, max_length=MAX_PLAYERS_PER_PREDICTION)
    horizon: StrictInt = Field(ge=MIN_HORIZON, le=MAX_HORIZON)

    @field_validator("player_ids")
    @classmethod
    def _unique(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError("player_ids must be unique")
        return ids


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def _service(request: Request) -> InsightsService:
    return request.app.state.service


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    service = InsightsService(settings)

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        service.open()
        poller: asyncio.Task[None] | None = None
        try:
            # In a worker thread so startup doesn't block the event loop;
            # startup_import logs and swallows errors, so a bad or missing
            # CSV never prevents the app from starting.
            await asyncio.to_thread(service.startup_import)
            poller = asyncio.create_task(
                _poll_loop(service, settings.poll_interval), name="fpl-csv-poller")
            yield
        finally:
            if poller is not None:
                poller.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await poller
            service.close()

    app = FastAPI(title="FPL Player Insights", lifespan=_lifespan)
    app.state.service = service

    @app.get("/api/meta")
    def meta(request: Request) -> dict[str, Any]:
        """Dataset freshness (Req 3.1-3.3).

        ``{"latest_extracted_at": ISO-8601 with offset | null,
           "latest_gameweek": int | null, "data_version": str}``; both
        ``latest_*`` fields are null on an empty store. The UI polls this and
        shows "updated data available" when ``data_version`` changes.
        """
        svc = _service(request)
        view = svc.refresh()
        latest = svc.store.latest()
        return {
            "latest_extracted_at": latest.extracted_at.isoformat() if latest else None,
            "latest_gameweek": latest.gameweek if latest else None,
            "data_version": view.data_version,
        }

    @app.get("/api/players/search")
    def search_players(
        request: Request,
        q: Annotated[str, Query(max_length=MAX_QUERY_LENGTH)] = "",
        club: Annotated[list[str] | None, Query()] = None,
        position: Annotated[list[str] | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_SEARCH_LIMIT)] = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Search players by name (Req 4.1-4.4, 4.6).

        Params: ``q`` (<= 100 chars), repeatable ``club`` / ``position``
        (OR within a filter, AND between filters), ``limit`` 1..50 (default 20).

        Response::

            {"query": q,
             "results": [{player_id, player_name, club_name, position_name, now_cost}],
             "clubs": [sorted distinct club names],
             "positions": [sorted distinct position names]}

        ``results`` is ``[]`` for no match or a query shorter than 2
        characters (not an error); the UI shows "No players found".
        ``clubs`` / ``positions`` come from the latest snapshot and feed the
        filter controls.
        """
        club, position = club or [], position or []
        for name, values in (("club", club), ("position", position)):
            if len(values) > MAX_FILTER_VALUES or any(
                    len(v) > MAX_QUERY_LENGTH for v in values):
                raise HTTPException(status_code=422, detail=f"too many or too long {name} values")
        view = _service(request).refresh()
        hits = view.index.search(q, set(club) or None, set(position) or None, limit)
        return {
            "query": q,
            "results": [_hit_dict(h) for h in hits],  # [] => "No players found"
            "clubs": view.index.clubs(),
            "positions": view.index.positions(),
        }

    @app.get("/api/players/{player_id}")
    def player_detail(request: Request, player_id: int) -> dict[str, Any]:
        """Player performance view (Req 4.5, 5.1, 5.4, 6.1-6.4).

        404 ``{"detail": "Player <id> not found"}`` when the id is in no
        active snapshot (including an empty store); a non-integer id is 422.

        Response::

            {"player": {player_id, player_name, first_name, second_name,
                        club_name, position_name, now_cost},
             "news": str,                      # "" when none
             "latest_gameweek": int,
             "based_on_extracted_at": ISO-8601 with offset,
             "data_version": str,
             "overall": {total_points, minutes, goals_scored, assists,
                         clean_sheets, bonus, expected_goals,
                         expected_assists, form, now_cost,
                         selected_by_percent},   # numbers or null
             "averages": {points, minutes, goals_scored, assists, bonus}
                         as 2-dp strings | null, # null => "not available"
             "weekly": [                         # ordered by gameweek
                 {"type": "chunk", label, start_gw, end_gw, points, minutes,
                  goals_scored, assists, clean_sheets, bonus,
                  expected_goals, expected_assists, appearances,
                  event_points_mismatch}
               | {"type": "no_data", "gameweek": g, "label": "GWg"}]}
        """
        svc = _service(request)
        view = svc.refresh()
        history = svc.history(view, player_id)
        if history is None:
            raise HTTPException(status_code=404, detail=f"Player {player_id} not found")
        return _player_detail(history, view.data_version)

    @app.post("/api/predictions")
    def predictions(request: Request, body: PredictionRequest) -> dict[str, Any]:
        """Predictions for 1-5 players (Req 7.2, 8.1-8.3, 8.5, 8.8, 8.9, 9.2).

        Request: ``{"player_ids": [1..5 unique ints], "horizon": int 1..20}``.
        Strict ints: bools, floats and numeric strings are rejected. Any
        invalid body is 422 (FastAPI validation error).

        Response (200)::

            {"predictions": [                  # same order as player_ids
                 {player_id, horizon,
                  "gameweeks": [{gameweek, predicted, lower, upper}],
                  "total": str,                # == sum of predicted
                  low_confidence: bool,        # < 3 gameweeks of history
                  based_on_extracted_at: ISO-8601 with offset,
                  data_version: str, model_version: str,
                  method: "claude" | "statistical",
                  reasoning: str}              # Claude's explanation or ""
               | {"player_id": id, "error": str}],   # per-player failure
             "based_on_extracted_at": ISO-8601 with offset | null,
             "data_version": str}

        All numbers in ``gameweeks`` and ``total`` are 2-dp strings with
        ``0 <= lower <= predicted <= upper``; ``gameweeks`` stops at GW38.

        Errors are per player so one failure doesn't block the others:
        unknown ids get ``"Player <id> not found"`` (not a 404), a model
        failure gets ``"Prediction failed"`` and a player with no gameweeks
        left gets ``"season complete"``. Only when no player succeeds and at
        least one hit the end of the season does the whole request return
        422 ``{"detail": "season complete"}``; a mix of successes and
        season-complete errors stays a 200 with per-player entries.
        """
        svc = _service(request)
        view = svc.refresh()
        latest = svc.store.latest()
        histories = {pid: svc.history(view, pid) for pid in body.player_ids}
        found = [pid for pid, h in histories.items() if h is not None]
        # Claude calls take seconds each, so players run in parallel. The
        # statistical model is fast; the pool costs little either way.
        with ThreadPoolExecutor(max_workers=max(1, len(found))) as pool:
            futures = {pid: pool.submit(svc.prediction, view, pid, body.horizon,
                                        histories[pid]) for pid in found}
        entries: list[dict[str, Any]] = []
        succeeded = 0
        season_complete = 0
        for pid in body.player_ids:
            if histories[pid] is None:
                entries.append({"player_id": pid, "error": f"Player {pid} not found"})
                continue
            try:
                result = futures[pid].result()
            except SeasonComplete:
                season_complete += 1
                entries.append({"player_id": pid, "error": SEASON_COMPLETE_DETAIL})
                continue
            except Exception:  # one failure must not block the others (Req 8.9)
                logger.exception("prediction failed for player %d", pid)
                entries.append({"player_id": pid, "error": "Prediction failed"})
                continue
            succeeded += 1
            entries.append(result.to_dict())
        if season_complete and not succeeded:
            raise HTTPException(status_code=422, detail=SEASON_COMPLETE_DETAIL)
        return {
            "predictions": entries,
            "based_on_extracted_at": latest.extracted_at.isoformat() if latest else None,
            "data_version": view.data_version,
        }

    # Mounted last so the /api routes above take precedence. html=True serves
    # index.html for "/"; missing files are 404. Starlette's check_dir=False
    # only defers the directory check to the first request (which then fails
    # with a 500), so a missing static dir skips the mount instead: the API
    # still works and "/" is a plain 404.
    if settings.static_dir.is_dir():
        app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="static")
    else:
        logger.warning("static dir %s not found; UI not served (run from the workspace "
                       "root or set FPL_STATIC_DIR)", settings.static_dir)
    return app


# Module-level app for ``uvicorn app.main:app --host 127.0.0.1 --port 8000``
# (run from the workspace root; the default paths are relative).
app = create_app()


if __name__ == "__main__":
    import uvicorn

    # SECURITY: there is no authentication, because this is a local-only,
    # single-user tool. Bind to the loopback interface only; never use
    # 0.0.0.0 or expose this port without adding auth first.
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
