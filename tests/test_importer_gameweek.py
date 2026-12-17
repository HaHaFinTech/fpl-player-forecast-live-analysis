"""Unit tests for gameweek assignment (task 4.1, Req 2.2)."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.csv_io import PlayerRecord
from app.importer import CalendarError, GameweekCalendar, assign_gameweek
from tests.strategies import calendars, timestamps_on_or_after_gw1

UTC = timezone.utc
GW1 = datetime(2026, 8, 14, 17, 30, tzinfo=UTC)


def _calendar(n: int = 5) -> GameweekCalendar:
    return GameweekCalendar(tuple(GW1 + timedelta(days=7 * i) for i in range(n)))


def _rec(pid: int, starts) -> PlayerRecord:
    return PlayerRecord(pid, {"player_id": pid, "starts": starts})


def _write(tmp_path: Path, data) -> Path:
    p = tmp_path / "gameweeks.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return p


# --- assignment with a calendar -------------------------------------------

def test_exact_deadline_belongs_to_that_gameweek():
    cal = _calendar()
    assert assign_gameweek(cal.deadline(3), [], cal) == 3


def test_between_deadlines_uses_largest_passed():
    cal = _calendar()
    ts = cal.deadline(3) + timedelta(days=2)
    assert assign_gameweek(ts, [], cal) == 3
    assert assign_gameweek(cal.deadline(4) - timedelta(microseconds=1), [], cal) == 3


def test_after_last_deadline_uses_last_gameweek():
    cal = _calendar(5)
    assert assign_gameweek(cal.deadline(5) + timedelta(days=30), [], cal) == 5


def test_non_utc_offset_is_compared_as_instant():
    cal = _calendar()
    # 18:00 at +02:00 is 16:00 UTC, before GW2's 17:30 UTC deadline.
    ts = datetime(2026, 8, 21, 18, 0, tzinfo=timezone(timedelta(hours=2)))
    assert assign_gameweek(ts, [], cal) == 1


def test_before_gw1_returns_1_with_warning(caplog):
    cal = _calendar()
    with caplog.at_level(logging.WARNING, logger="app.importer"):
        assert assign_gameweek(GW1 - timedelta(days=1), [], cal) == 1
    assert any("before the GW1 deadline" in r.message for r in caplog.records)


def test_calendar_ignores_starts():
    cal = _calendar()
    assert assign_gameweek(cal.deadline(2), [_rec(1, 30)], cal) == 2


# --- fallback without a calendar -------------------------------------------

def test_fallback_uses_max_starts_with_warning(caplog):
    records = [_rec(1, 3), _rec(2, None), _rec(3, 5), _rec(4, 0)]
    with caplog.at_level(logging.WARNING, logger="app.importer"):
        assert assign_gameweek(GW1, records, None) == 5
    assert [r.name for r in caplog.records] == ["app.importer"]
    assert "no gameweek calendar" in caplog.records[0].message


@pytest.mark.parametrize(
    "starts, expected",
    [([0, 0], 1), ([None], 1), ([], 1), ([45, 2], 38), ([4.0], 4)],
)
def test_fallback_is_clamped(starts, expected):
    records = [_rec(i, s) for i, s in enumerate(starts)]
    assert assign_gameweek(GW1, records, None) == expected


# --- loading -----------------------------------------------------------------

def test_load_missing_file_returns_none(tmp_path):
    assert GameweekCalendar.load(tmp_path / "absent.json") is None


def test_load_valid_file(tmp_path):
    path = _write(tmp_path, {
        "2": "2026-08-22T10:00:00+01:00",
        "1": "2026-08-14T17:30:00Z",
    })
    cal = GameweekCalendar.load(path)
    assert cal is not None
    assert cal.deadlines == (GW1, datetime(2026, 8, 22, 9, 0, tzinfo=UTC))


def test_example_calendar_is_valid():
    path = Path(__file__).resolve().parent.parent / "config" / "gameweeks.example.json"
    assert GameweekCalendar.load(path) is not None


@pytest.mark.parametrize(
    "content, message",
    [
        ("{not json", "invalid JSON"),
        (["2026-08-14T17:30:00Z"], "JSON object"),
        ({}, "empty"),
        ({"0": "2026-08-14T17:30:00Z"}, "outside 1..38"),
        ({"39": "2026-08-14T17:30:00Z"}, "outside 1..38"),
        ({"one": "2026-08-14T17:30:00Z"}, "not an integer"),
        ({"1": "2026-08-14T17:30:00Z", "3": "2026-08-29T10:00:00Z"}, "missing: 2"),
        ({"1": "2026-08-14T17:30:00"}, "UTC offset"),
        ({"1": "yesterday"}, "not an ISO-8601"),
        ({"1": 12345}, "must be a string"),
        ({"1": "2026-08-22T10:00:00Z", "2": "2026-08-14T17:30:00Z"}, "strictly increasing"),
        ({"1": "2026-08-14T17:30:00Z", "2": "2026-08-14T17:30:00Z"}, "strictly increasing"),
    ],
)
def test_load_rejects_malformed_content(tmp_path, content, message):
    path = _write(tmp_path, content)
    with pytest.raises(CalendarError, match=message):
        GameweekCalendar.load(path)


# --- property ------------------------------------------------------------------

@st.composite
def _calendar_and_timestamp(draw):
    cal = draw(calendars())
    return cal, draw(timestamps_on_or_after_gw1(cal))


# Feature: fpl-player-insights, Property 5: Gameweek assignment follows the calendar
@settings(max_examples=100)
@given(_calendar_and_timestamp())
def test_property_gameweek_assignment_follows_calendar(case):
    """**Validates: Requirements 2.2**"""
    cal, ts = case
    # Reference: aware datetimes compare as instants, whatever their offsets.
    expected = max(g for g, d in enumerate(cal.deadlines, start=1) if d <= ts)
    gw = assign_gameweek(ts, [], cal)
    assert gw == expected
    assert 1 <= gw <= 38
    # The next deadline (if any) hasn't passed yet.
    assert gw == len(cal.deadlines) or ts < cal.deadline(gw + 1)
