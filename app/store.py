"""Snapshot_Store: SQLite persistence for imported Dataset_File snapshots.

Every imported snapshot is kept (Req 2.6). Each gameweek has at most one
active snapshot, the one with the latest ``extracted_at`` (Req 2.5). The
``extracted_at`` column is UNIQUE, which makes imports idempotent (Req 2.3).

Timestamps
    ``snapshots.extracted_at`` holds a canonical, fixed-width UTC ISO-8601
    string (``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``) so that string comparison
    and ``ORDER BY`` agree with chronological order across UTC offsets.
    ``snapshots.extracted_at_original`` keeps ``datetime.isoformat()`` of the
    value as given, so the original offset is recoverable exactly.

Records
    ``player_records.data_json`` is the full row keyed by header, encoded
    with a tagged JSON scheme so ``PlayerRecord`` equality survives a round
    trip: ints stay ints, floats stay floats (``repr``-exact), ``None`` is
    ``null``, strings are stored as-is (UTF-8, no escaping) and datetimes are
    ``{"$dt": "<isoformat>"}``. Cell values are never dicts, so the tag is
    unambiguous.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Iterable

from app.csv_io import CellValue, PlayerRecord

LAST_FILE_SHA256 = "last_file_sha256"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY,
  extracted_at TEXT NOT NULL UNIQUE,      -- canonical ISO-8601 UTC
  extracted_at_original TEXT NOT NULL,    -- isoformat() with original offset
  gameweek INTEGER NOT NULL CHECK (gameweek BETWEEN 1 AND 38),
  imported_at TEXT NOT NULL,
  source_sha256 TEXT NOT NULL,
  header_json TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_gw
  ON snapshots(gameweek) WHERE is_active = 1;

CREATE TABLE IF NOT EXISTS player_records (
  snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
  player_id INTEGER NOT NULL,
  data_json TEXT NOT NULL,                -- full row, keyed by header
  PRIMARY KEY (snapshot_id, player_id)
);

CREATE TABLE IF NOT EXISTS import_state (key TEXT PRIMARY KEY, value TEXT);
"""

_DT_TAG = "$dt"


class DuplicateSnapshotError(ValueError):
    """A snapshot with the same ``extracted_at`` instant is already stored."""


@dataclass(frozen=True)
class SnapshotMeta:
    """Metadata for one stored snapshot.

    When passed to ``add_snapshot``, ``id`` and ``is_active`` are ignored:
    the store assigns the id and decides which snapshot is active.
    """

    id: int | None
    extracted_at: datetime
    gameweek: int
    imported_at: datetime
    source_sha256: str
    is_active: bool = False


# ---------------------------------------------------------------------------
# Encoding helpers
# ---------------------------------------------------------------------------

def canonical_utc(ts: datetime) -> str:
    """Sortable canonical UTC form of ``ts``. Naive values are taken as UTC."""
    if ts.tzinfo is None or ts.utcoffset() is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _encode_cell(value: CellValue) -> object:
    if value is None or isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, datetime):
        return {_DT_TAG: value.isoformat()}
    raise TypeError(f"Unsupported cell value type: {type(value).__name__}")


def _decode_cell(value: object) -> CellValue:
    if isinstance(value, dict):
        return datetime.fromisoformat(value[_DT_TAG])
    return value  # type: ignore[return-value]


def encode_values(values: dict[str, CellValue]) -> str:
    """Tagged JSON for a record's ``values`` (key order preserved)."""
    return json.dumps(
        {k: _encode_cell(v) for k, v in values.items()}, ensure_ascii=False
    )


def decode_values(data_json: str) -> dict[str, CellValue]:
    """Inverse of ``encode_values``."""
    return {k: _decode_cell(v) for k, v in json.loads(data_json).items()}


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class SnapshotStore:
    """SQLite-backed snapshot store. Use as a context manager or call close()."""

    def __init__(self, db_path: str | Path) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: transactions are managed explicitly below.
        # check_same_thread=False + a lock lets the background poller thread
        # and request handlers share the connection safely.
        self._conn = sqlite3.connect(
            str(db_path), isolation_level=None, check_same_thread=False
        )
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA)

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SnapshotStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # -- writes ------------------------------------------------------------

    def add_snapshot(
        self,
        snap: SnapshotMeta,
        records: Iterable[PlayerRecord],
        header: list[str] | None = None,
    ) -> int:
        """Insert a snapshot and its records in one transaction; return its id.

        The new snapshot becomes active for its gameweek only if that
        gameweek has no active snapshot or the new ``extracted_at`` is later
        than the active one's. The previous active snapshot stays stored.
        ``header`` defaults to the first record's column order.

        Raises ``DuplicateSnapshotError`` if ``extracted_at`` already exists.
        Any error rolls the whole transaction back.
        """
        records = list(records)
        if header is None:
            header = list(records[0].values) if records else []
        key = canonical_utc(snap.extracted_at)

        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                if conn.execute(
                    "SELECT 1 FROM snapshots WHERE extracted_at = ?", (key,)
                ).fetchone():
                    raise DuplicateSnapshotError(
                        f"Snapshot with extracted_at {key} already stored"
                    )
                cur = conn.execute(
                    "INSERT INTO snapshots (extracted_at, extracted_at_original,"
                    " gameweek, imported_at, source_sha256, header_json, is_active)"
                    " VALUES (?, ?, ?, ?, ?, ?, 0)",
                    (
                        key,
                        snap.extracted_at.isoformat(),
                        snap.gameweek,
                        snap.imported_at.isoformat(),
                        snap.source_sha256,
                        json.dumps(header, ensure_ascii=False),
                    ),
                )
                snapshot_id = int(cur.lastrowid)  # type: ignore[arg-type]
                conn.executemany(
                    "INSERT INTO player_records (snapshot_id, player_id, data_json)"
                    " VALUES (?, ?, ?)",
                    [
                        (snapshot_id, r.player_id, encode_values(r.values))
                        for r in records
                    ],
                )
                active = conn.execute(
                    "SELECT id, extracted_at FROM snapshots"
                    " WHERE gameweek = ? AND is_active = 1",
                    (snap.gameweek,),
                ).fetchone()
                if active is None or key > active[1]:
                    if active is not None:
                        conn.execute(
                            "UPDATE snapshots SET is_active = 0 WHERE id = ?",
                            (active[0],),
                        )
                    conn.execute(
                        "UPDATE snapshots SET is_active = 1 WHERE id = ?",
                        (snapshot_id,),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return snapshot_id

    def set_state(self, key: str, value: str | None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO import_state (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # -- reads -------------------------------------------------------------

    def get_state(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM import_state WHERE key = ?", (key,)
            ).fetchone()
        return default if row is None else row[0]

    def has_extracted_at(self, ts: datetime) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM snapshots WHERE extracted_at = ?", (canonical_utc(ts),)
            ).fetchone()
        return row is not None

    _META_COLUMNS = (
        "id, extracted_at_original, gameweek, imported_at, source_sha256, is_active"
    )

    @staticmethod
    def _meta(row: tuple) -> SnapshotMeta:
        return SnapshotMeta(
            id=row[0],
            extracted_at=datetime.fromisoformat(row[1]),
            gameweek=row[2],
            imported_at=datetime.fromisoformat(row[3]),
            source_sha256=row[4],
            is_active=bool(row[5]),
        )

    def _query_meta(self, where_order: str) -> list[SnapshotMeta]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._META_COLUMNS} FROM snapshots {where_order}"
            ).fetchall()
        return [self._meta(r) for r in rows]

    def active_snapshots(self) -> list[SnapshotMeta]:
        """Active snapshots, one per gameweek, ordered by gameweek."""
        return self._query_meta("WHERE is_active = 1 ORDER BY gameweek")

    def all_snapshots(self) -> list[SnapshotMeta]:
        """Every stored snapshot, ordered by ``extracted_at``."""
        return self._query_meta("ORDER BY extracted_at, id")

    def latest(self) -> SnapshotMeta | None:
        """Active snapshot with the highest gameweek (ties: latest extracted_at)."""
        rows = self._query_meta(
            "WHERE is_active = 1 ORDER BY gameweek DESC, extracted_at DESC LIMIT 1"
        )
        return rows[0] if rows else None

    def header_for(self, snapshot_id: int) -> list[str]:
        """Original column order of a snapshot's Dataset_File."""
        with self._lock:
            row = self._conn.execute(
                "SELECT header_json FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        if row is None:
            raise KeyError(snapshot_id)
        return json.loads(row[0])

    def records_for(self, snapshot_id: int) -> dict[int, PlayerRecord]:
        """Player_Records of a snapshot keyed by ``player_id`` (insertion order)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT player_id, data_json FROM player_records"
                " WHERE snapshot_id = ? ORDER BY rowid",
                (snapshot_id,),
            ).fetchall()
        return {
            pid: PlayerRecord(player_id=pid, values=decode_values(data))
            for pid, data in rows
        }

    def data_version(self) -> str:
        """Changes whenever a snapshot is added or the active set's latest
        ``extracted_at`` changes: ``"<latest active extracted_at>|<count>"``."""
        with self._lock:
            latest, count = self._conn.execute(
                "SELECT (SELECT MAX(extracted_at) FROM snapshots WHERE is_active = 1),"
                " (SELECT COUNT(*) FROM snapshots)"
            ).fetchone()
        return f"{latest or 'empty'}|{count}"
