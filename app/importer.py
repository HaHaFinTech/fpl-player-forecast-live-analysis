"""Data_Importer: gameweek assignment (and, later, snapshot import).

Gameweek calendar format (``config/gameweeks.json``)
    A JSON object mapping gameweek numbers (as strings) to that gameweek's
    FPL deadline as an ISO-8601 timestamp with an explicit UTC offset::

        {
          "1": "2026-08-14T17:30:00Z",
          "2": "2026-08-22T10:00:00Z",
          "3": "2026-08-29T10:00:00+00:00"
        }

    Rules (violations raise ``CalendarError``):
    - keys are integers 1..38 and must be contiguous starting at 1 (a partial
      calendar such as GW1..10 is allowed, gaps are not);
    - every deadline must carry a UTC offset (``Z`` or ``+HH:MM``);
    - deadlines must be strictly increasing with the gameweek number.

    A missing file is not an error: ``GameweekCalendar.load`` returns ``None``
    and ``assign_gameweek`` uses the fallback heuristic.

Import (``check_and_import``, Req 2.1-2.6)
    1. ``stat`` + read the bytes + ``stat`` again. A read error (locked file,
       missing file) or a size/mtime change between the two stats (file still
       being written) gives ``Retry``; the next poll tick tries again.
    2. SHA-256 of the bytes equal to ``last_file_sha256`` -> ``Unchanged``.
    3. Decode (UTF-8, BOM tolerated) and parse. Missing columns, row errors,
       zero data rows, or mixed ``extracted_at`` values -> ``Rejected``; the
       first 50 errors are logged to ``logs/import.log``.
    4. ``extracted_at`` already stored -> ``Duplicate`` (nothing written).
    5. Otherwise gameweek = override > calendar > ``max(starts)`` fallback and
       the snapshot is added in one transaction -> ``Imported``.

    ``last_file_sha256`` is updated after Imported, Duplicate and Rejected so
    the same invalid file isn't re-parsed and re-logged on every tick. Snapshot
    data is only ever written for Imported. A DB error propagates without
    updating the hash, so the next tick retries.

    Retry bookkeeping lives in the store's ``import_state`` table (keys
    ``retry_fingerprint`` / ``retry_count``) rather than in process memory, so
    no extra object has to be threaded through the poller. The fingerprint is
    ``path|size|mtime_ns`` (or ``path|missing`` / ``path|stat-error``). After
    ``MAX_READ_ATTEMPTS`` consecutive failures with the same fingerprint the
    importer gives up quietly (no read, no log) until the fingerprint changes.

Assignment (Req 2.2, design clarification 2)
    With a calendar, a snapshot belongs to the largest gameweek whose
    deadline is at or before ``extracted_at``. If ``extracted_at`` is earlier
    than GW1's deadline, gameweek 1 is returned with a warning so the import
    still works. Without a calendar, the fallback is ``max(starts)`` across
    the snapshot's players, clamped to 1..38, with a warning.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import json
import logging
import math
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Union

from app.csv_io import MissingColumnsError, ParseResult, PlayerRecord, parse_csv
from app.store import (
    LAST_FILE_SHA256,
    DuplicateSnapshotError,
    SnapshotMeta,
    SnapshotStore,
    canonical_utc,
)

logger = logging.getLogger("app.importer")

MIN_GAMEWEEK = 1
MAX_GAMEWEEK = 38
DEFAULT_CALENDAR_PATH = Path("config") / "gameweeks.json"


class CalendarError(ValueError):
    """The gameweek calendar file exists but its content is invalid."""


def _as_utc(ts: datetime) -> datetime:
    """Aware UTC copy of ``ts``. Naive values are taken as UTC (as in the store)."""
    if ts.tzinfo is None or ts.utcoffset() is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


@dataclass(frozen=True)
class GameweekCalendar:
    """Gameweek deadlines in UTC; ``deadlines[i]`` is the deadline of GW i+1."""

    deadlines: tuple[datetime, ...]

    def __post_init__(self) -> None:
        if not self.deadlines:
            raise CalendarError("gameweek calendar is empty")
        if len(self.deadlines) > MAX_GAMEWEEK:
            raise CalendarError(
                f"gameweek calendar has {len(self.deadlines)} entries; "
                f"at most {MAX_GAMEWEEK} are allowed"
            )
        for d in self.deadlines:
            if d.tzinfo is None or d.utcoffset() is None:
                raise CalendarError(f"deadline {d.isoformat()} has no UTC offset")
        normalised = tuple(d.astimezone(timezone.utc) for d in self.deadlines)
        for gw in range(1, len(normalised)):
            if normalised[gw] <= normalised[gw - 1]:
                raise CalendarError(
                    f"deadlines must be strictly increasing: GW{gw + 1} "
                    f"({normalised[gw].isoformat()}) is not after GW{gw} "
                    f"({normalised[gw - 1].isoformat()})"
                )
        object.__setattr__(self, "deadlines", normalised)

    @classmethod
    def from_mapping(cls, data: object) -> GameweekCalendar:
        """Build a calendar from the decoded JSON object (see module docstring)."""
        if not isinstance(data, dict):
            raise CalendarError("gameweek calendar must be a JSON object")
        if not data:
            raise CalendarError("gameweek calendar is empty")
        parsed: dict[int, datetime] = {}
        for key, value in data.items():
            try:
                gw = int(key)
            except (TypeError, ValueError):
                raise CalendarError(f"gameweek key {key!r} is not an integer") from None
            if not MIN_GAMEWEEK <= gw <= MAX_GAMEWEEK:
                raise CalendarError(
                    f"gameweek {gw} is outside {MIN_GAMEWEEK}..{MAX_GAMEWEEK}"
                )
            if gw in parsed:
                raise CalendarError(f"gameweek {gw} is listed more than once")
            if not isinstance(value, str):
                raise CalendarError(f"deadline for GW{gw} must be a string")
            try:
                deadline = datetime.fromisoformat(value)
            except ValueError:
                raise CalendarError(
                    f"deadline for GW{gw} is not an ISO-8601 timestamp: {value!r}"
                ) from None
            if deadline.tzinfo is None or deadline.utcoffset() is None:
                raise CalendarError(
                    f"deadline for GW{gw} needs a UTC offset (e.g. 'Z'): {value!r}"
                )
            parsed[gw] = deadline
        expected = list(range(MIN_GAMEWEEK, len(parsed) + 1))
        if sorted(parsed) != expected:
            missing = sorted(set(range(1, max(parsed) + 1)) - set(parsed))
            raise CalendarError(
                "gameweeks must be contiguous from 1; missing: "
                + ", ".join(str(g) for g in missing)
            )
        return cls(tuple(parsed[gw] for gw in expected))

    @classmethod
    def load(cls, path: Path | str = DEFAULT_CALENDAR_PATH) -> GameweekCalendar | None:
        """Load the calendar from ``path``; ``None`` when the file doesn't exist.

        Raises ``CalendarError`` for malformed JSON or invalid content.
        """
        path = Path(path)
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CalendarError(f"{path}: invalid JSON: {exc}") from None
        try:
            return cls.from_mapping(data)
        except CalendarError as exc:
            raise CalendarError(f"{path}: {exc}") from None

    def deadline(self, gameweek: int) -> datetime:
        """UTC deadline of ``gameweek`` (1-based)."""
        return self.deadlines[gameweek - 1]

    def gameweek_at(self, ts: datetime) -> int | None:
        """Largest gameweek whose deadline ≤ ``ts``; ``None`` if before GW1."""
        count = bisect.bisect_right(self.deadlines, _as_utc(ts))
        return count if count > 0 else None


def assign_gameweek(
    extracted_at: datetime,
    records: Iterable[PlayerRecord],
    calendar: GameweekCalendar | None,
) -> int:
    """Gameweek (1..38) for a snapshot taken at ``extracted_at`` (Req 2.2)."""
    if calendar is not None:
        gw = calendar.gameweek_at(extracted_at)
        if gw is None:
            logger.warning(
                "extracted_at %s is before the GW1 deadline %s; assigning gameweek 1",
                extracted_at.isoformat(),
                calendar.deadline(1).isoformat(),
            )
            return MIN_GAMEWEEK
        return gw

    # Only real numbers count; None (empty cell) and non-numeric values are skipped.
    starts = (
        r.starts for r in records
        if isinstance(r.starts, (int, float))
        and not isinstance(r.starts, bool)
        and math.isfinite(r.starts)
    )
    highest = int(max(starts, default=0))
    gw = min(max(highest, MIN_GAMEWEEK), MAX_GAMEWEEK)
    logger.warning(
        "no gameweek calendar; assigning gameweek %d from max(starts)=%d. "
        "Supply %s or use --gameweek to override.",
        gw,
        highest,
        DEFAULT_CALENDAR_PATH.as_posix(),
    )
    return gw


# ---------------------------------------------------------------------------
# Snapshot import (task 4.4)
# ---------------------------------------------------------------------------

DEFAULT_LOG_PATH = Path("logs") / "import.log"
DEFAULT_DB_PATH = Path("data") / "fpl.db"
MAX_LOGGED_ERRORS = 50
MAX_READ_ATTEMPTS = 3

RETRY_FINGERPRINT = "retry_fingerprint"
RETRY_COUNT = "retry_count"


@dataclass(frozen=True)
class Imported:
    snapshot_id: int
    gameweek: int

    def __str__(self) -> str:
        return f"Imported snapshot {self.snapshot_id} as gameweek {self.gameweek}"


@dataclass(frozen=True)
class Unchanged:
    def __str__(self) -> str:
        return "Unchanged: file hash matches the last processed file"


@dataclass(frozen=True)
class Duplicate:
    extracted_at: datetime

    def __str__(self) -> str:
        return (
            f"Duplicate: a snapshot with extracted_at {self.extracted_at.isoformat()} "
            "is already stored"
        )


@dataclass(frozen=True)
class Rejected:
    errors: tuple[str, ...]

    def __str__(self) -> str:
        lines = [f"Rejected: {len(self.errors)} validation error(s)"]
        lines += [f"  {e}" for e in self.errors[:MAX_LOGGED_ERRORS]]
        if len(self.errors) > MAX_LOGGED_ERRORS:
            lines.append(f"  ... and {len(self.errors) - MAX_LOGGED_ERRORS} more")
        return "\n".join(lines)


@dataclass(frozen=True)
class Retry:
    """The file couldn't be read consistently (locked, missing or mid-write).

    ``attempts`` counts consecutive failures for the same file state;
    ``gave_up`` is True once ``MAX_READ_ATTEMPTS`` is reached, after which the
    importer stays quiet until the file changes.
    """

    reason: str
    attempts: int
    gave_up: bool = False

    def __str__(self) -> str:
        suffix = "; giving up until the file changes" if self.gave_up else "; will retry"
        return f"Retry: {self.reason} (attempt {self.attempts}){suffix}"


ImportOutcome = Union[Imported, Unchanged, Duplicate, Rejected, Retry]


def _fingerprint(path: Path) -> tuple[str, os.stat_result | None]:
    try:
        st = path.stat()
    except FileNotFoundError:
        return f"{path}|missing", None
    except OSError:
        return f"{path}|stat-error", None
    return f"{path}|{st.st_size}|{st.st_mtime_ns}", st


def _read_stable(path: Path) -> tuple[bytes | None, str, str | None]:
    """Read ``path`` and check it didn't change during the read.

    Returns ``(data, fingerprint, failure_reason)``; ``data`` is None on failure.
    """
    fp, before = _fingerprint(path)
    if before is None:
        return None, fp, "file not found" if fp.endswith("|missing") else "cannot stat file"
    try:
        data = path.read_bytes()
    except OSError as exc:
        return None, fp, f"read failed: {exc.strerror or exc}"
    fp_after, after = _fingerprint(path)
    if after is None or fp_after != fp or len(data) != before.st_size:
        return None, fp, "file changed while being read (still being written?)"
    return data, fp, None


def _record_failure(store: SnapshotStore, fp: str, reason: str) -> Retry:
    same = store.get_state(RETRY_FINGERPRINT) == fp
    count = (int(store.get_state(RETRY_COUNT) or 0) if same else 0) + 1
    store.set_state(RETRY_FINGERPRINT, fp)
    store.set_state(RETRY_COUNT, str(count))
    gave_up = count >= MAX_READ_ATTEMPTS
    logger.warning(
        "cannot read %s: %s (attempt %d of %d)%s",
        fp.split("|", 1)[0], reason, count, MAX_READ_ATTEMPTS,
        "; giving up until the file changes" if gave_up else "",
    )
    return Retry(reason, count, gave_up)


def _log_rejection(log_path: Path, source: Path, errors: list[str]) -> None:
    """Append a rejection entry to the import log and the module logger.

    Writes with a plain append-mode ``open`` (closed immediately) instead of a
    long-lived ``FileHandler``: no duplicate handlers accumulate and the file
    isn't held open, which matters for Windows file locking.
    """
    shown = errors[:MAX_LOGGED_ERRORS]
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [f"{stamp} REJECTED {source}: {len(errors)} validation error(s)"]
    lines += [f"    {e}" for e in shown]
    if len(errors) > len(shown):
        lines.append(f"    ... and {len(errors) - len(shown)} more")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError as exc:
        logger.error("cannot write import log %s: %s", log_path, exc)
    logger.warning("\n".join(lines))


def _validate(data: bytes) -> tuple[ParseResult | None, datetime | None, list[str]]:
    """Decode, parse and validate; returns ``(result, extracted_at, errors)``."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return None, None, [f"file is not valid UTF-8: {exc}"]
    if not text.strip():
        return None, None, ["file is empty"]
    try:
        result = parse_csv(text)
    except MissingColumnsError as exc:
        return None, None, [str(exc)]
    except csv.Error as exc:
        return None, None, [f"malformed CSV: {exc}"]
    if result.row_errors:
        return None, None, [str(e) for e in result.row_errors]
    if not result.records:
        return None, None, ["file has no data rows"]

    first = result.records[0].extracted_at
    first_key = canonical_utc(first)
    mixed = [
        f"Row {n}: extracted_at {r.extracted_at} differs from row 1 ({first})"
        for n, r in enumerate(result.records, start=1)
        if canonical_utc(r.extracted_at) != first_key
    ]
    if mixed:
        return None, None, ["file mixes several extracted_at values"] + mixed
    return result, first, []


def check_and_import(
    path: Path | str,
    store: SnapshotStore,
    calendar: GameweekCalendar | None,
    gameweek_override: int | None = None,
    *,
    log_path: Path | str = DEFAULT_LOG_PATH,
) -> ImportOutcome:
    """Import ``path`` as a new snapshot if it is new and valid (Req 2.1-2.6).

    See the module docstring for the full flow. Raises ``ValueError`` when
    ``gameweek_override`` is outside 1..38. Database errors propagate (the
    store's transaction has already been rolled back).
    """
    if gameweek_override is not None and not (
        isinstance(gameweek_override, int)
        and MIN_GAMEWEEK <= gameweek_override <= MAX_GAMEWEEK
    ):
        raise ValueError(
            f"gameweek override must be {MIN_GAMEWEEK}..{MAX_GAMEWEEK}, "
            f"got {gameweek_override!r}"
        )
    path = Path(path)
    log_path = Path(log_path)

    # Gave up on this exact file state already: stay quiet until it changes.
    fp, _ = _fingerprint(path)
    if store.get_state(RETRY_FINGERPRINT) == fp:
        count = int(store.get_state(RETRY_COUNT) or 0)
        if count >= MAX_READ_ATTEMPTS:
            return Retry("gave up on this file state", count, gave_up=True)

    data, fp, failure = _read_stable(path)
    if data is None:
        return _record_failure(store, fp, failure or "unknown read failure")
    if store.get_state(RETRY_FINGERPRINT) is not None:
        store.set_state(RETRY_FINGERPRINT, None)
        store.set_state(RETRY_COUNT, None)

    sha = hashlib.sha256(data).hexdigest()
    if store.get_state(LAST_FILE_SHA256) == sha:
        return Unchanged()

    result, extracted_at, errors = _validate(data)
    if errors:
        _log_rejection(log_path, path, errors)
        store.set_state(LAST_FILE_SHA256, sha)
        return Rejected(tuple(errors))
    assert result is not None and extracted_at is not None

    if store.has_extracted_at(extracted_at):
        logger.info("%s: extracted_at %s already stored; nothing written",
                    path, extracted_at.isoformat())
        store.set_state(LAST_FILE_SHA256, sha)
        return Duplicate(extracted_at)

    if gameweek_override is not None:
        gameweek = gameweek_override
        logger.info("using gameweek override %d for %s", gameweek, path)
    else:
        gameweek = assign_gameweek(extracted_at, result.records, calendar)

    meta = SnapshotMeta(
        id=None,
        extracted_at=extracted_at,
        gameweek=gameweek,
        imported_at=datetime.now(timezone.utc),
        source_sha256=sha,
    )
    try:
        snapshot_id = store.add_snapshot(meta, result.records, header=result.header)
    except DuplicateSnapshotError:
        store.set_state(LAST_FILE_SHA256, sha)
        return Duplicate(extracted_at)
    store.set_state(LAST_FILE_SHA256, sha)
    logger.info("imported %s as snapshot %d (gameweek %d, %d players)",
                path, snapshot_id, gameweek, len(result.records))
    return Imported(snapshot_id, gameweek)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _gameweek_arg(value: str) -> int:
    try:
        gw = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from None
    if not MIN_GAMEWEEK <= gw <= MAX_GAMEWEEK:
        raise argparse.ArgumentTypeError(
            f"must be between {MIN_GAMEWEEK} and {MAX_GAMEWEEK}"
        )
    return gw


def main(argv: list[str] | None = None) -> int:
    """``python -m app.importer --file F [--gameweek N] [--db D] [--calendar C]``.

    Exit codes: 0 Imported/Unchanged/Duplicate, 1 Rejected or unreadable file,
    2 bad calendar (argparse uses 2 for bad arguments as well).
    """
    parser = argparse.ArgumentParser(
        prog="python -m app.importer",
        description="Import an FPL player statistics CSV as a snapshot.",
    )
    parser.add_argument("--file", required=True, type=Path, help="CSV file to import")
    parser.add_argument("--gameweek", type=_gameweek_arg, default=None,
                        help="gameweek (1-38) to assign, overriding the calendar")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH,
                        help=f"SQLite database (default {DEFAULT_DB_PATH.as_posix()})")
    parser.add_argument("--calendar", type=Path, default=DEFAULT_CALENDAR_PATH,
                        help=f"gameweek calendar (default {DEFAULT_CALENDAR_PATH.as_posix()})")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG_PATH,
                        help=f"import log (default {DEFAULT_LOG_PATH.as_posix()})")
    args = parser.parse_args(argv)

    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    try:
        calendar = GameweekCalendar.load(args.calendar)
    except CalendarError as exc:
        print(f"Invalid gameweek calendar: {exc}", file=sys.stderr)
        return 2

    with SnapshotStore(args.db) as store:
        outcome = check_and_import(
            args.file, store, calendar, args.gameweek, log_path=args.log
        )
    print(outcome)
    return 0 if isinstance(outcome, (Imported, Unchanged, Duplicate)) else 1


if __name__ == "__main__":
    sys.exit(main())
