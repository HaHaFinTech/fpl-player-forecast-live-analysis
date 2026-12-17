"""Example tests for the Stats_Engine against the real CSV (task 6.7).

Req 5.1, 5.2, 5.3, 6.2.
"""
from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from app.csv_io import ParseResult, PlayerRecord, parse_csv, print_csv
from app.importer import Imported, check_and_import
from app.stats import INT_STATS, WeeklyChunk, load_active, player_history, weekly_chunks
from app.store import SnapshotStore

COMBINED_LABEL = "GW1\u20135 combined"


@pytest.fixture
def csv_copy(tmp_path: Path, real_csv_path: Path) -> Path:
    dest = tmp_path / "fpl_player_statistics.csv"
    shutil.copyfile(real_csv_path, dest)
    return dest


@pytest.fixture
def store(tmp_path: Path, csv_copy: Path):
    s = SnapshotStore(tmp_path / "fpl.db")
    try:
        outcome = check_and_import(csv_copy, s, None, gameweek_override=5,
                                   log_path=tmp_path / "import.log")
        assert isinstance(outcome, Imported) and outcome.gameweek == 5
        yield s
    finally:
        s.close()


def _gross_id(records: dict[int, PlayerRecord]) -> int:
    [pid] = [pid for pid, r in records.items() if r.player_name == "Pascal Groß"]
    return pid


def test_real_csv_gives_one_combined_chunk_per_player(store):
    active = load_active(store)
    assert len(active) == 1
    _meta, records = active[0]
    for pid, rec in records.items():
        timeline = weekly_chunks(pid, active)
        assert len(timeline) == 1
        [chunk] = timeline
        assert isinstance(chunk, WeeklyChunk)
        assert (chunk.start_gw, chunk.end_gw, chunk.label) == (1, 5, COMBINED_LABEL)
        assert chunk.event_points_mismatch is False
        assert chunk.points == (rec.total_points or 0)


def test_gross_combined_chunk(store):
    active = load_active(store)
    gross = _gross_id(active[0][1])
    history = player_history(store, gross, active)
    assert history is not None
    [chunk] = history.chunks
    assert chunk.label == COMBINED_LABEL
    assert chunk.points == 47
    assert chunk.appearances == 5
    # Req 6.2: 47 points over 5 appearances
    assert str(history.averages.points) == "9.40"


def _bump(rec: PlayerRecord, extracted_at, event_points: int, **deltas) -> PlayerRecord:
    values = dict(rec.values)
    values["extracted_at"] = extracted_at
    values["event_points"] = event_points
    for column, delta in deltas.items():
        values[column] = (values.get(column) or 0) + delta
    return PlayerRecord(player_id=rec.player_id, values=values)


def test_synthetic_gw6_snapshot(store, csv_copy, tmp_path):
    parsed = parse_csv(csv_copy.read_text(encoding="utf-8-sig"))
    assert parsed.ok
    gw5 = {r.player_id: r for r in parsed.records}
    gross = _gross_id(gw5)
    other = next(pid for pid, r in gw5.items()
                 if pid != gross and isinstance(r.total_points, int))
    new_ts = parsed.records[0].extracted_at + timedelta(days=7)

    bumps = {
        gross: dict(event_points=8, total_points=8, minutes=90, goals_scored=1, bonus=2),
        other: dict(event_points=6, total_points=7, minutes=45, assists=1),
    }
    new_records = []
    for rec in parsed.records:
        b = dict(bumps.get(rec.player_id, {}))
        # Unchanged players scored 0 this gameweek.
        ep = b.pop("event_points", 0)
        new_records.append(_bump(rec, new_ts, ep, **b))
    gw6_result = ParseResult(header=parsed.header, records=new_records)
    csv_copy.write_text(print_csv(gw6_result), encoding="utf-8", newline="")

    outcome = check_and_import(csv_copy, store, None, gameweek_override=6,
                               log_path=tmp_path / "import.log")
    assert isinstance(outcome, Imported) and outcome.gameweek == 6

    active = load_active(store)
    assert [m.gameweek for m, _ in active] == [5, 6]

    # Groß: GW6 chunk equals the delta; event_points cross-check passes.
    g = player_history(store, gross, active)
    assert [c.label for c in g.chunks] == [COMBINED_LABEL, "GW6"]
    gw6 = g.chunks[1]
    assert (gw6.start_gw, gw6.end_gw) == (6, 6)
    assert (gw6.points, gw6.minutes, gw6.goals_scored, gw6.bonus) == (8, 90, 1, 2)
    assert gw6.assists == 0 and gw6.appearances == 1
    assert gw6.event_points_mismatch is False

    # Other player: total_points delta 7 but event_points 6 -> flagged.
    o = player_history(store, other, active)
    ogw6 = o.chunks[1]
    assert ogw6.label == "GW6"
    assert (ogw6.points, ogw6.minutes, ogw6.assists) == (7, 45, 1)
    assert ogw6.event_points_mismatch is True

    # Req 5.3: chunk sums equal the latest cumulative values for every player.
    latest = active[-1][1]
    for pid, rec in latest.items():
        chunks = [c for c in weekly_chunks(pid, active) if isinstance(c, WeeklyChunk)]
        for field, column in INT_STATS.items():
            assert sum(getattr(c, field) for c in chunks) == (rec.get(column) or 0), (pid, field)
