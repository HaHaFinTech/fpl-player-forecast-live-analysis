"""Unit tests for weekly chunk construction in app.stats (task 6.1)."""

from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given, settings

from app.csv_io import PlayerRecord
from app.stats import FLOAT_STATS, INT_STATS, NoData, WeeklyChunk, weekly_chunks
from app.store import SnapshotMeta
from tests.strategies import sequence_player_ids, snapshot_sequences

BASE = datetime(2026, 9, 1, tzinfo=timezone.utc)


def _meta(gw: int) -> SnapshotMeta:
    ts = BASE + timedelta(days=7 * gw)
    return SnapshotMeta(id=gw, extracted_at=ts, gameweek=gw, imported_at=ts,
                        source_sha256="x", is_active=True)


def _rec(pid: int = 1, **stats) -> PlayerRecord:
    values = {"player_id": pid, "total_points": 0, "event_points": 0, "minutes": 0,
              "goals_scored": 0, "assists": 0, "clean_sheets": 0, "bonus": 0,
              "expected_goals": 0.0, "expected_assists": 0.0, "starts": 0}
    values.update(stats)
    return PlayerRecord(player_id=pid, values=values)


def _snap(gw: int, *records: PlayerRecord):
    return (_meta(gw), {r.player_id: r for r in records})


def test_baseline_chunk_is_combined_and_diffed_against_zero():
    rec = _rec(total_points=47, event_points=8, minutes=450, goals_scored=3,
               expected_goals=1.77, starts=5)
    [chunk] = weekly_chunks(1, [_snap(5, rec)])
    assert isinstance(chunk, WeeklyChunk)
    assert (chunk.start_gw, chunk.end_gw) == (1, 5)
    assert chunk.label == "GW1\u20135 combined"
    assert chunk.points == 47 and chunk.minutes == 450 and chunk.goals_scored == 3
    assert chunk.expected_goals == pytest.approx(1.77)
    assert chunk.event_points_mismatch is False  # not checked for combined chunks
    assert chunk.appearances == 5


def test_single_gameweek_delta():
    gw5 = _rec(total_points=47, minutes=450, bonus=4, expected_assists=0.9)
    gw6 = _rec(total_points=55, event_points=8, minutes=540, bonus=6,
               expected_assists=1.25)
    chunks = weekly_chunks(1, [_snap(5, gw5), _snap(6, gw6)])
    gw6_chunk = chunks[1]
    assert gw6_chunk.label == "GW6"
    assert (gw6_chunk.start_gw, gw6_chunk.end_gw) == (6, 6)
    assert gw6_chunk.points == 8 and gw6_chunk.minutes == 90 and gw6_chunk.bonus == 2
    assert gw6_chunk.expected_assists == 0.35  # rounded to 2 dp
    assert gw6_chunk.appearances == 1
    assert gw6_chunk.event_points_mismatch is False


def test_skipped_gameweeks_form_one_combined_chunk():
    chunks = weekly_chunks(1, [_snap(6, _rec(total_points=50)),
                               _snap(8, _rec(total_points=61))])
    assert [c.label for c in chunks] == ["GW1\u20136 combined", "GW7\u20138 combined"]
    assert chunks[1].points == 11


def test_missing_player_gets_no_data_and_next_chunk_covers_gap():
    chunks = weekly_chunks(1, [_snap(6, _rec(total_points=50)),
                               _snap(7, _rec(pid=2)),
                               _snap(8, _rec(total_points=58))])
    assert chunks[1] == NoData(7)
    last = chunks[2]
    assert (last.start_gw, last.end_gw, last.label) == (7, 8, "GW7\u20138 combined")
    assert last.points == 8
    assert sum(c.points for c in chunks if isinstance(c, WeeklyChunk)) == 58


def test_late_joiner_is_diffed_against_zero():
    chunks = weekly_chunks(1, [_snap(5, _rec(pid=2)),
                               _snap(6, _rec(pid=2)),
                               _snap(7, _rec(total_points=6, minutes=90))])
    assert chunks[:2] == [NoData(5), NoData(6)]
    assert (chunks[2].start_gw, chunks[2].end_gw) == (1, 7)
    assert chunks[2].points == 6


def test_nulls_are_treated_as_zero():
    gw5 = _rec(total_points=None, minutes=None, expected_goals=None)
    gw6 = _rec(total_points=5, minutes=None, expected_goals=0.4, event_points=5)
    chunks = weekly_chunks(1, [_snap(5, gw5), _snap(6, gw6)])
    assert chunks[0].points == 0 and chunks[0].minutes == 0
    assert chunks[0].expected_goals == 0.0
    assert chunks[1].points == 5 and chunks[1].minutes == 0
    assert chunks[1].expected_goals == 0.4
    assert chunks[1].appearances == 0


def test_event_points_mismatch_flag_on_single_gameweek():
    chunks = weekly_chunks(1, [_snap(5, _rec(total_points=40)),
                               _snap(6, _rec(total_points=47, event_points=6))])
    assert chunks[1].points == 7  # delta is the source of truth
    assert chunks[1].event_points_mismatch is True


def test_negative_correction_is_kept():
    chunks = weekly_chunks(1, [_snap(5, _rec(total_points=40)),
                               _snap(6, _rec(total_points=39, event_points=-1))])
    assert chunks[1].points == -1
    assert chunks[1].event_points_mismatch is False


def test_input_order_does_not_matter():
    snaps = [_snap(5, _rec(total_points=40)), _snap(6, _rec(total_points=47))]
    assert weekly_chunks(1, snaps) == weekly_chunks(1, list(reversed(snaps)))


def test_empty_active_list():
    assert weekly_chunks(1, []) == []


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------

def _cumulative(rec: PlayerRecord, column: str) -> int | float:
    """Latest cumulative value; nulls count as 0."""
    value = rec.get(column)
    return 0 if value is None else value


# Feature: fpl-player-insights, Property 9: Weekly totals sum to the latest cumulative values
@settings(max_examples=100)
@given(sequence=snapshot_sequences())
def test_weekly_totals_sum_to_latest_cumulative_values(sequence):
    """**Validates: Requirements 5.2, 5.3**

    For every player (in particular every player in the latest snapshot),
    the chunk sums of each tracked stat equal the player's latest
    Player_Record, i.e. the record from the last snapshot they appear in.
    """
    latest_gw_records = sequence[-1][1]
    for pid in sequence_player_ids(sequence):
        latest = next(recs[pid] for _, recs in reversed(sequence) if pid in recs)
        if pid in latest_gw_records:
            assert latest is latest_gw_records[pid]
        chunks = [c for c in weekly_chunks(pid, sequence) if isinstance(c, WeeklyChunk)]
        assert chunks, f"player {pid} is present but has no chunks"

        for field, column in INT_STATS.items():
            total = sum(getattr(c, field) for c in chunks)
            assert total == _cumulative(latest, column), (pid, field)

        tolerance = 0.01 * len(chunks) + 1e-9
        for field, column in FLOAT_STATS.items():
            total = sum(getattr(c, field) for c in chunks)
            assert abs(total - _cumulative(latest, column)) <= tolerance, (pid, field)


# Feature: fpl-player-insights, Property 10: Every gameweek is covered exactly once
@settings(max_examples=100)
@given(sequence=snapshot_sequences())
def test_every_gameweek_is_covered_exactly_once(sequence):
    """**Validates: Requirements 5.1, 5.4**

    Checked against the clarified semantics (design clarification 6): NoData
    is an annotation, and the next present chunk spans the missing gameweeks.

    * Chunk ranges partition GW1..last_present contiguously (no gaps, no
      overlaps, ordered), and each chunk ends on a present gameweek.
    * NoData markers occur exactly for the active-snapshot gameweeks the
      player is absent from; skipped gameweeks (no active snapshot) are
      folded into chunks and never get NoData.
    * Gameweeks after last_present lie in no chunk; the active ones among
      them are NoData markers.
    * The timeline is ordered by gameweek.
    """
    active_gws = [meta.gameweek for meta, _ in sequence]
    latest_gw = active_gws[-1]
    ids = sequence_player_ids(sequence)
    never_present = max(ids, default=0) + 1  # a player in no snapshot at all

    for pid in ids + [never_present]:
        timeline = weekly_chunks(pid, sequence)
        chunks = [c for c in timeline if isinstance(c, WeeklyChunk)]
        no_data = [m.gameweek for m in timeline if isinstance(m, NoData)]
        present = [meta.gameweek for meta, recs in sequence if pid in recs]
        absent = [meta.gameweek for meta, recs in sequence if pid not in recs]

        # Only chunks and NoData markers; NoData exactly on absent gameweeks.
        assert len(chunks) + len(no_data) == len(timeline)
        assert no_data == absent, pid

        # Chunk ranges: contiguous from GW1, non-overlapping, ending on
        # each present gameweek in turn.
        assert [c.end_gw for c in chunks] == present, pid
        expected_start = 1
        for c in chunks:
            assert c.start_gw == expected_start and c.start_gw <= c.end_gw, (pid, c)
            expected_start = c.end_gw + 1
        last_present = present[-1] if present else 0
        if pid in sequence[-1][1]:
            assert last_present == latest_gw

        # Each gameweek 1..latest is in exactly one chunk up to last_present
        # and in none after; trailing active gameweeks are NoData.
        for g in range(1, latest_gw + 1):
            containing = sum(1 for c in chunks if c.start_gw <= g <= c.end_gw)
            assert containing == (1 if g <= last_present else 0), (pid, g)
        trailing_active = [g for g in active_gws if g > last_present]
        assert [g for g in no_data if g > last_present] == trailing_active

        # Timeline ordered by gameweek (a chunk sorts by its end_gw).
        keys = [i.gameweek if isinstance(i, NoData) else i.end_gw for i in timeline]
        assert keys == sorted(keys) and len(set(keys)) == len(keys), pid
