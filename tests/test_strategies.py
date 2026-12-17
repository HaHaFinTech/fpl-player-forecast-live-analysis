"""Sanity checks that the shared generators produce valid Dataset_File data.

This is not the Property 1 test (task 2.4); it only proves the generators
are usable.
"""
from datetime import datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from app.csv_io import REQUIRED_COLUMNS, parse_csv, print_csv
from app.importer import MAX_GAMEWEEK, MIN_GAMEWEEK, GameweekCalendar
from app.predict import availability, predict
from app.stats import NoData, PlayerHistory, WeeklyChunk, weekly_chunks
from tests.strategies import (
    POSITIONS,
    calendars,
    news_text,
    parse_results,
    player_histories,
    player_records,
    sequence_player_ids,
    snapshot_sequences,
    timestamps_on_or_after_gw1,
    unavailability_news,
    with_news,
)


@given(parse_results())
def test_generated_parse_results_round_trip(result):
    assert set(REQUIRED_COLUMNS) <= set(result.header)
    assert len(set(result.header)) == len(result.header)
    assert len({r.player_id for r in result.records}) == len(result.records)
    assert len({r.extracted_at for r in result.records}) <= 1
    assert parse_csv(print_csv(result)) == result


@given(player_records())
def test_generated_player_record_is_well_formed(record):
    assert isinstance(record.player_id, int)
    assert record.values["player_id"] == record.player_id
    assert set(REQUIRED_COLUMNS) <= set(record.values)
    assert isinstance(record.extracted_at, datetime)
    assert record.extracted_at.tzinfo is not None


@given(calendars())
def test_generated_calendar_is_valid(calendar):
    assert MIN_GAMEWEEK <= len(calendar.deadlines) <= MAX_GAMEWEEK
    assert all(d.utcoffset() == timedelta(0) for d in calendar.deadlines)
    assert all(a < b for a, b in zip(calendar.deadlines, calendar.deadlines[1:]))
    # Re-validating the same instants must succeed.
    assert GameweekCalendar(calendar.deadlines) == calendar


@given(st.data())
def test_calendar_size_bounds_and_timestamps(data):
    lo = data.draw(st.integers(min_value=1, max_value=38))
    hi = data.draw(st.integers(min_value=lo, max_value=38))
    calendar = data.draw(calendars(min_size=lo, max_size=hi))
    assert lo <= len(calendar.deadlines) <= hi
    ts = data.draw(timestamps_on_or_after_gw1(calendar))
    assert ts.tzinfo is not None
    assert ts >= calendar.deadline(1)


@given(snapshot_sequences())
def test_generated_snapshot_sequence_is_well_formed(sequence):
    gameweeks = [meta.gameweek for meta, _ in sequence]
    assert all(MIN_GAMEWEEK <= gw <= MAX_GAMEWEEK for gw in gameweeks)
    assert all(a < b for a, b in zip(gameweeks, gameweeks[1:]))
    times = [meta.extracted_at for meta, _ in sequence]
    assert all(a < b for a, b in zip(times, times[1:]))
    assert all(meta.is_active for meta, _ in sequence)

    for meta, records in sequence:
        for pid, record in records.items():
            assert record.player_id == pid == record.values["player_id"]
            assert set(REQUIRED_COLUMNS) <= set(record.values)
            assert record.position_name in POSITIONS
            assert record.extracted_at == meta.extracted_at

    ids = sequence_player_ids(sequence)
    assert len(ids) <= 6
    for pid in ids:
        timeline = weekly_chunks(pid, sequence)
        assert all(isinstance(item, (WeeklyChunk, NoData)) for item in timeline)
        assert len(timeline) == len(sequence)


@given(player_histories(), st.integers(min_value=1, max_value=20))
def test_generated_player_history_is_predictable(history, horizon):
    assert isinstance(history, PlayerHistory)
    assert 1 <= history.latest_gameweek <= 37
    assert history.latest_record.player_id == history.player_id
    prediction = predict(history.player_id, horizon, history)
    assert prediction.gameweeks


@given(player_histories(), unavailability_news())
def test_with_news_and_unavailability_news(history, news):
    assert availability(news, 1) < 1.0
    swapped = with_news(history, news)
    assert swapped.latest_record.get("news") == news
    assert swapped.chunks == history.chunks
    assert swapped.latest_record.player_id == history.player_id


@given(news_text())
def test_news_text_is_a_string(news):
    assert isinstance(news, str)
    assert 0.0 <= availability(news, 1) <= 1.0
