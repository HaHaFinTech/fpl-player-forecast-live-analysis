"""Unit tests for appearances, overall/average stats and player_history (task 6.5)."""

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.csv_io import PlayerRecord
from app.stats import (
    AverageStats,
    NoData,
    OverallStats,
    WeeklyChunk,
    average_stats,
    estimate_appearances,
    overall_stats,
    player_history,
    weekly_chunks,
)
from app.store import SnapshotMeta, SnapshotStore
from tests.strategies import sequence_player_ids, snapshot_sequences

BASE = datetime(2026, 9, 1, tzinfo=timezone.utc)


def _rec(pid: int = 1, **stats) -> PlayerRecord:
    values = {"player_id": pid, "total_points": 0, "minutes": 0, "goals_scored": 0,
              "assists": 0, "clean_sheets": 0, "bonus": 0, "expected_goals": 0.0,
              "expected_assists": 0.0, "starts": 0}
    values.update(stats)
    return PlayerRecord(player_id=pid, values=values)


def _chunk(appearances: int) -> WeeklyChunk:
    return WeeklyChunk(start_gw=1, end_gw=5, points=0, minutes=0, goals_scored=0,
                       assists=0, clean_sheets=0, bonus=0, expected_goals=0.0,
                       expected_assists=0.0, appearances=appearances,
                       event_points_mismatch=False, label="GW1\u20135 combined")


def _overall(**kw) -> OverallStats:
    fields = dict.fromkeys(OverallStats.__dataclass_fields__)
    fields.update(kw)
    return OverallStats(**fields)


# -- estimate_appearances ---------------------------------------------------

def test_ppg_estimate_for_combined_baseline_chunk():
    # Groß-like: 47 pts / ppg 9.4 = 5 apps, though starts/minutes would say 4.
    cur = _rec(total_points=47, points_per_game=9.4, minutes=330, starts=3)
    assert estimate_appearances(None, cur, 5) == 5


def test_ppg_estimate_is_differenced_across_chunk():
    prev = _rec(total_points=30, points_per_game=6.0, minutes=400)   # 5 apps
    cur = _rec(total_points=44, points_per_game=5.5, minutes=560)    # 8 apps
    assert estimate_appearances(prev, cur, 4) == 3


@pytest.mark.parametrize("ppg", [0, 0.0, None, "n/a"])
def test_fallback_when_ppg_unusable(ppg):
    cur = _rec(total_points=20, points_per_game=ppg, minutes=200, starts=2)
    assert estimate_appearances(None, cur, 5) == 3  # ceil(200 / 90)
    cur = _rec(total_points=20, points_per_game=ppg, minutes=200, starts=4)
    assert estimate_appearances(None, cur, 5) == 4  # starts


def test_fallback_when_prev_ppg_unusable_uses_deltas():
    prev = _rec(total_points=10, points_per_game=None, minutes=180, starts=2)
    cur = _rec(total_points=25, points_per_game=5.0, minutes=300, starts=3)
    assert estimate_appearances(prev, cur, 3) == 2  # max(1, ceil(120 / 90))


def test_clamped_to_chunk_length_and_at_least_one():
    cur = _rec(total_points=100, points_per_game=1.0, minutes=900)  # 100 apps
    assert estimate_appearances(None, cur, 5) == 5
    prev = _rec(total_points=40, points_per_game=8.0, minutes=400)  # 5 apps
    cur = _rec(total_points=41, points_per_game=8.2, minutes=410)   # 5 apps
    assert estimate_appearances(prev, cur, 2) == 1


def test_zero_or_negative_minutes_delta_gives_zero():
    cur = _rec(total_points=47, points_per_game=9.4, minutes=0)
    assert estimate_appearances(None, cur, 5) == 0
    prev = _rec(minutes=500)
    assert estimate_appearances(prev, _rec(minutes=490), 1) == 0


def test_single_gameweek_rule():
    prev = _rec(minutes=450)
    assert estimate_appearances(prev, _rec(minutes=451), 1) == 1
    assert estimate_appearances(prev, _rec(minutes=450), 1) == 0


def test_weekly_chunks_use_ppg_estimate():
    meta = SnapshotMeta(id=5, extracted_at=BASE, gameweek=5, imported_at=BASE,
                        source_sha256="x", is_active=True)
    cur = _rec(total_points=47, points_per_game=9.4, minutes=330, starts=3)
    [chunk] = weekly_chunks(1, [(meta, {1: cur})])
    assert chunk.appearances == 5


# -- overall_stats / average_stats -----------------------------------------

def test_overall_stats_fields_from_latest_record():
    rec = _rec(total_points=47, minutes=450, goals_scored=3, assists=2,
               clean_sheets=1, bonus=4, expected_goals=1.77, expected_assists=0.9,
               form=7.5, now_cost=75, selected_by_percent=12.3)
    assert overall_stats(rec) == OverallStats(
        total_points=47, minutes=450, goals_scored=3, assists=2, clean_sheets=1,
        bonus=4, expected_goals=1.77, expected_assists=0.9, form=7.5,
        now_cost=75, selected_by_percent=12.3)


def test_overall_stats_missing_values_are_none():
    rec = PlayerRecord(player_id=1, values={"player_id": 1, "total_points": None})
    assert overall_stats(rec) == _overall()


def test_average_stats_rounds_half_even_to_two_dp():
    overall = _overall(total_points=47, minutes=450, goals_scored=3, assists=None,
                       bonus=1)
    avg = average_stats([_chunk(5), NoData(6), _chunk(3)], overall)
    # 47/8 = 5.875 -> 5.88; 450/8 = 56.25; 3/8 = 0.375 -> 0.38; 1/8 = 0.125 -> 0.12
    assert avg == AverageStats(points=Decimal("5.88"), minutes=Decimal("56.25"),
                               goals_scored=Decimal("0.38"), assists=Decimal("0.00"),
                               bonus=Decimal("0.12"))


def test_average_stats_none_without_appearances():
    assert average_stats([_chunk(0), NoData(6)], _overall(total_points=2)) is None
    assert average_stats([], _overall()) is None


# -- player_history --------------------------------------------------------

def _add(store: SnapshotStore, gw: int, *records: PlayerRecord) -> None:
    ts = BASE + timedelta(days=7 * gw)
    store.add_snapshot(SnapshotMeta(id=None, extracted_at=ts, gameweek=gw,
                                    imported_at=ts, source_sha256="x"), records)


def test_player_history_assembles_chunks_and_latest(tmp_path):
    with SnapshotStore(tmp_path / "db.sqlite") as store:
        _add(store, 5, _rec(1, total_points=47, points_per_game=9.4, minutes=450),
             _rec(2, total_points=10, minutes=90))
        _add(store, 6, _rec(1, total_points=55, points_per_game=9.2, minutes=540))

        hist = player_history(store, 1)
        assert hist is not None
        assert [c.label for c in hist.chunks] == ["GW1\u20135 combined", "GW6"]
        assert [c.appearances for c in hist.chunks] == [5, 1]
        assert hist.latest_record.total_points == 55
        assert hist.latest_gameweek == 6
        assert hist.based_on_extracted_at == BASE + timedelta(days=42)
        assert hist.overall.total_points == 55
        assert hist.averages is not None and hist.averages.points == Decimal("9.17")

        # Player 2 is absent from GW6: latest record comes from GW5.
        hist2 = player_history(store, 2)
        assert hist2 is not None
        assert hist2.timeline[-1] == NoData(6)
        assert hist2.latest_record.total_points == 10
        assert hist2.latest_gameweek == 6

        assert player_history(store, 99) is None


def test_player_history_empty_store(tmp_path):
    with SnapshotStore(tmp_path / "db.sqlite") as store:
        assert player_history(store, 1) is None


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------

# Average_Stats field -> Overall_Stats field (Req 6.2).
_AVERAGE_FIELDS = {
    "points": "total_points",
    "minutes": "minutes",
    "goals_scored": "goals_scored",
    "assists": "assists",
    "bonus": "bonus",
}


def _expected_average(total, appearances: int) -> Decimal:
    """Reference: total / A, rounded half-even to 2 dp; a null total reads 0."""
    total = 0 if total is None else total
    return (Decimal(str(total)) / Decimal(appearances)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def _check_averages(chunks, overall: OverallStats) -> None:
    appearances = sum(c.appearances for c in chunks if isinstance(c, WeeklyChunk))
    result = average_stats(chunks, overall)
    if appearances == 0:
        assert result is None
        return
    assert isinstance(result, AverageStats)
    for avg_field, total_field in _AVERAGE_FIELDS.items():
        value = getattr(result, avg_field)
        assert isinstance(value, Decimal)
        assert value == _expected_average(getattr(overall, total_field), appearances), avg_field
        assert value.as_tuple().exponent == -2, (avg_field, value)


# Feature: fpl-player-insights, Property 11: Averages match totals over appearances
@settings(max_examples=100)
@given(sequence=snapshot_sequences())
def test_averages_match_totals_over_appearances(sequence):
    """**Validates: Requirements 6.2, 6.3**

    Real histories: chunks from ``weekly_chunks``, Overall_Stats from each
    player's latest present record.
    """
    for pid in sequence_player_ids(sequence):
        latest = next(recs[pid] for _, recs in reversed(sequence) if pid in recs)
        _check_averages(weekly_chunks(pid, sequence), overall_stats(latest))


_totals = st.one_of(
    st.none(),
    st.integers(min_value=-1000, max_value=10**6),
    st.integers(min_value=-10**5, max_value=10**6).map(lambda c: c / 100),
)


@st.composite
def _chunk_lists(draw):
    items = []
    for gw in range(1, draw(st.integers(0, 8)) + 1):
        if draw(st.booleans()) and draw(st.booleans()):
            items.append(NoData(gw))
        else:
            # Zero appearances are over-represented so A = 0 is hit often.
            apps = draw(st.one_of(st.just(0), st.integers(0, 5)))
            items.append(dataclasses.replace(_chunk(apps), start_gw=gw, end_gw=gw))
    return items


# Feature: fpl-player-insights, Property 11: Averages match totals over appearances
@settings(max_examples=100)
@given(chunks=_chunk_lists(),
       totals=st.fixed_dictionaries({f: _totals for f in _AVERAGE_FIELDS.values()}))
def test_averages_match_totals_over_arbitrary_chunks(chunks, totals):
    """**Validates: Requirements 6.2, 6.3**

    Arbitrary chunk lists (often with A = 0) and totals, including nulls
    and 2-dp floats, exercise both the None branch and the rounding.
    """
    _check_averages(chunks, _overall(**totals))
