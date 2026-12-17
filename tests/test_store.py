"""Focused unit tests for app.store.SnapshotStore."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given

from app.csv_io import PlayerRecord
from app.store import (
    LAST_FILE_SHA256,
    DuplicateSnapshotError,
    SnapshotMeta,
    SnapshotStore,
    canonical_utc,
    decode_values,
    encode_values,
)
from tests.strategies import player_records

UTC = timezone.utc
IMPORTED = datetime(2026, 10, 1, tzinfo=UTC)


def _meta(ts: datetime, gw: int) -> SnapshotMeta:
    return SnapshotMeta(
        id=None, extracted_at=ts, gameweek=gw, imported_at=IMPORTED, source_sha256="abc"
    )


def _record(pid: int, ts: datetime, **extra) -> PlayerRecord:
    values = {
        "player_id": pid, "player_name": "Pascal Groß", "club_name": "Brighton",
        "position_name": "MID", "extracted_at": ts, "total_points": 47,
        "event_points": 5, "minutes": 450, "form": 5.0, "news": "",
        "expected_goals": None,
    }
    values.update(extra)
    return PlayerRecord(player_id=pid, values=values)


@pytest.fixture
def store(tmp_path):
    s = SnapshotStore(tmp_path / "fpl.db")
    yield s
    s.close()


def test_schema_created(store, tmp_path):
    conn = sqlite3.connect(tmp_path / "fpl.db")
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert {"snapshots", "player_records", "import_state", "one_active_per_gw"} <= names
    assert store._conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_empty_store(store):
    assert store.latest() is None
    assert store.active_snapshots() == []
    assert store.all_snapshots() == []
    assert store.data_version() == "empty|0"


def test_add_and_read_back(store):
    ts = datetime(2026, 9, 28, 14, 56, 10, 205677, tzinfo=UTC)
    recs = [_record(1, ts), _record(2, ts, player_name="Martin Ødegaard", news="75% chance")]
    header = ["player_id", "player_name", "club_name", "position_name", "extracted_at",
              "total_points", "event_points", "minutes", "form", "news", "expected_goals"]
    sid = store.add_snapshot(_meta(ts, 5), recs, header=header)

    assert store.has_extracted_at(ts)
    assert store.records_for(sid) == {1: recs[0], 2: recs[1]}
    assert store.header_for(sid) == header
    latest = store.latest()
    assert latest is not None and latest.id == sid and latest.is_active
    assert latest.extracted_at == ts and latest.gameweek == 5


def test_duplicate_extracted_at_rejected_and_rolled_back(store):
    ts = datetime(2026, 9, 28, 14, 0, tzinfo=UTC)
    store.add_snapshot(_meta(ts, 5), [_record(1, ts)])
    version = store.data_version()
    # Same instant expressed with a different offset is still a duplicate.
    same = ts.astimezone(timezone(timedelta(hours=2)))
    assert store.has_extracted_at(same)
    with pytest.raises(DuplicateSnapshotError):
        store.add_snapshot(_meta(same, 6), [_record(9, same)])
    assert store.data_version() == version
    assert len(store.all_snapshots()) == 1


def test_failed_insert_rolls_back(store):
    ts = datetime(2026, 9, 28, tzinfo=UTC)
    # Duplicate player ids violate the primary key mid-transaction.
    with pytest.raises(sqlite3.IntegrityError):
        store.add_snapshot(_meta(ts, 5), [_record(1, ts), _record(1, ts)])
    assert store.all_snapshots() == []
    assert not store.has_extracted_at(ts)


def test_schema_enforces_unique_extracted_at_and_one_active_per_gw(store):
    ts = datetime(2026, 9, 28, tzinfo=UTC)
    store.add_snapshot(_meta(ts, 5), [])
    store.add_snapshot(_meta(ts - timedelta(hours=1), 5), [])  # archived
    conn = store._conn
    # UNIQUE(extracted_at) at the database level, bypassing add_snapshot.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO snapshots (extracted_at, extracted_at_original, gameweek,"
            " imported_at, source_sha256, header_json) VALUES (?, ?, 6, ?, 'x', '[]')",
            (canonical_utc(ts), ts.isoformat(), IMPORTED.isoformat()),
        )
    # Partial unique index: a second active snapshot for gameweek 5 is refused.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE snapshots SET is_active = 1 WHERE gameweek = 5")
    assert conn.execute(
        "SELECT COUNT(*) FROM snapshots WHERE gameweek = 5 AND is_active = 1"
    ).fetchone()[0] == 1


def _store_state(store: SnapshotStore):
    conn = store._conn
    return (
        store.all_snapshots(),
        store.active_snapshots(),
        store.data_version(),
        conn.execute("SELECT * FROM player_records ORDER BY rowid").fetchall(),
    )


def test_failed_insert_leaves_populated_store_unchanged(store):
    t0 = datetime(2026, 9, 28, tzinfo=UTC)
    store.add_snapshot(_meta(t0, 5), [_record(1, t0), _record(2, t0)])
    store.add_snapshot(_meta(t0 + timedelta(days=7), 6), [_record(1, t0)])
    before = _store_state(store)

    # A later GW5 snapshot would normally become active; the duplicate
    # player id fails the records insert mid-transaction instead.
    later = t0 + timedelta(hours=1)
    with pytest.raises(sqlite3.IntegrityError):
        store.add_snapshot(_meta(later, 5), [_record(3, later), _record(3, later)])

    assert _store_state(store) == before
    assert not store.has_extracted_at(later)
    # The store is still usable after the rollback.
    sid = store.add_snapshot(_meta(later, 5), [_record(3, later)])
    assert [(s.gameweek, s.id) for s in store.active_snapshots()][0] == (5, sid)


class _FailOnActivate:
    """Connection proxy that fails the final activation UPDATE, i.e. after the
    previous active snapshot has already been deactivated."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, *args):
        if sql.startswith("UPDATE snapshots SET is_active = 1"):
            raise sqlite3.OperationalError("simulated failure")
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_failure_after_deactivation_rolls_back(store):
    t0 = datetime(2026, 9, 28, tzinfo=UTC)
    old = store.add_snapshot(_meta(t0, 5), [_record(1, t0)])
    before = _store_state(store)

    real = store._conn
    store._conn = _FailOnActivate(real)
    try:
        later = t0 + timedelta(hours=1)
        with pytest.raises(sqlite3.OperationalError):
            store.add_snapshot(_meta(later, 5), [_record(1, later)])
    finally:
        store._conn = real

    assert _store_state(store) == before
    assert [s.id for s in store.active_snapshots()] == [old]


def test_active_selection_keeps_all(store):
    t0 = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    early = store.add_snapshot(_meta(t0, 5), [_record(1, t0)])
    # Later instant written with a negative offset (string would sort earlier).
    later_ts = (t0 + timedelta(hours=1)).astimezone(timezone(timedelta(hours=-5)))
    later = store.add_snapshot(_meta(later_ts, 5), [_record(1, later_ts)])
    # An older snapshot for the same gameweek arrives last: must not activate.
    older_ts = t0 - timedelta(hours=1)
    older = store.add_snapshot(_meta(older_ts, 5), [_record(1, older_ts)])
    gw6_ts = t0 + timedelta(days=7)
    gw6 = store.add_snapshot(_meta(gw6_ts, 6), [_record(1, gw6_ts)])

    assert [s.id for s in store.all_snapshots()] == [older, early, later, gw6]
    assert [(s.gameweek, s.id) for s in store.active_snapshots()] == [(5, later), (6, gw6)]
    assert store.latest().id == gw6
    # Original offset is recoverable.
    active5 = store.active_snapshots()[0]
    assert active5.extracted_at.utcoffset() == timedelta(hours=-5)


def test_latest_uses_highest_gameweek(store):
    t0 = datetime(2026, 9, 28, tzinfo=UTC)
    gw6 = store.add_snapshot(_meta(t0, 6), [])
    store.add_snapshot(_meta(t0 + timedelta(days=1), 5), [])  # later ts, lower gw
    assert store.latest().id == gw6


def test_data_version_changes(store):
    t0 = datetime(2026, 9, 28, tzinfo=UTC)
    v0 = store.data_version()
    store.add_snapshot(_meta(t0, 5), [])
    v1 = store.data_version()
    store.add_snapshot(_meta(t0 - timedelta(hours=1), 5), [])  # archived only
    v2 = store.data_version()
    assert len({v0, v1, v2}) == 3
    assert v1.startswith(canonical_utc(t0))


def test_state_roundtrip(store):
    assert store.get_state(LAST_FILE_SHA256) is None
    store.set_state(LAST_FILE_SHA256, "aa")
    store.set_state(LAST_FILE_SHA256, "bb")
    assert store.get_state(LAST_FILE_SHA256) == "bb"


def test_persists_across_reopen(tmp_path):
    ts = datetime(2026, 9, 28, tzinfo=UTC)
    with SnapshotStore(tmp_path / "db.sqlite") as s:
        sid = s.add_snapshot(_meta(ts, 5), [_record(1, ts)])
    with SnapshotStore(tmp_path / "db.sqlite") as s:
        assert s.records_for(sid)[1] == _record(1, ts)
    (tmp_path / "db.sqlite").unlink()  # file lock released after close()


@given(player_records())
def test_values_encoding_roundtrip(record):
    decoded = decode_values(encode_values(record.values))
    assert decoded == record.values
    assert list(decoded) == list(record.values)
    for k, v in record.values.items():
        assert type(decoded[k]) is type(v)
