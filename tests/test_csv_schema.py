"""Unit tests for the csv_io schema constants and domain types (task 2.1)."""
import csv
import dataclasses
from datetime import datetime, timezone

import pytest

from app.csv_io import (
    KNOWN_COLUMNS,
    NUMERIC_COLUMNS,
    REQUIRED_COLUMNS,
    TEXT_COLUMNS,
    MissingColumnsError,
    ParseResult,
    PlayerRecord,
    RowError,
)


def test_required_columns_match_req_1_5():
    assert REQUIRED_COLUMNS == [
        "player_id", "player_name", "club_name", "position_name",
        "extracted_at", "total_points", "event_points", "minutes",
    ]
    assert set(REQUIRED_COLUMNS) <= KNOWN_COLUMNS


def test_text_and_numeric_sets_are_disjoint():
    assert not (TEXT_COLUMNS & NUMERIC_COLUMNS)


def test_schema_covers_real_csv_header(real_csv_path):
    with real_csv_path.open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f))
    assert set(header) == KNOWN_COLUMNS


def test_missing_columns_error_names_columns():
    err = MissingColumnsError(["minutes", "club_name"])
    assert err.missing == ["minutes", "club_name"]
    assert "minutes" in str(err) and "club_name" in str(err)
    assert isinstance(err, ValueError)


def test_row_error_is_frozen_and_describes_location():
    e = RowError(row_number=3, column="minutes", value="abc")
    assert "3" in str(e) and "minutes" in str(e)
    with pytest.raises(dataclasses.FrozenInstanceError):
        e.row_number = 4  # type: ignore[misc]


def test_player_record_properties_and_equality():
    ts = datetime(2026, 9, 28, 14, 56, 10, 205677, tzinfo=timezone.utc)
    values = {
        "player_id": 124, "first_name": "Pascal", "second_name": "Groß",
        "player_name": "Pascal Groß", "club_name": "Brighton",
        "position_name": "MID", "extracted_at": ts, "total_points": 47,
        "event_points": 14, "minutes": 450, "news": "", "form": None,
        "expected_goals": 1.77, "unknown_col": "kept",
    }
    rec = PlayerRecord(player_id=124, values=values)
    assert rec.player_name == "Pascal Groß"
    assert rec.second_name == "Groß"
    assert rec.extracted_at == ts
    assert rec.total_points == 47
    assert rec.form is None
    assert rec.expected_goals == 1.77
    assert rec.news == ""
    assert rec.now_cost is None  # absent column
    assert rec.get("unknown_col") == "kept"
    assert rec == PlayerRecord(player_id=124, values=dict(values))
    with pytest.raises(dataclasses.FrozenInstanceError):
        rec.player_id = 1  # type: ignore[misc]


def test_parse_result_ok_flag():
    assert ParseResult(header=["player_id"], records=[]).ok
    bad = ParseResult(header=["player_id"], records=[],
                      row_errors=[RowError(1, "player_id", "x")])
    assert not bad.ok
