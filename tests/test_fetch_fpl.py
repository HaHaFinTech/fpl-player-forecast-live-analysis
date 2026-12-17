"""Offline tests for app.fetch_fpl (no network)."""
from __future__ import annotations

from datetime import datetime, timezone

from app.csv_io import REQUIRED_COLUMNS, parse_csv
from app.fetch_fpl import CSV_COLUMNS, build_calendar, build_rows, rows_to_text
from app.importer import GameweekCalendar


def _payload() -> dict:
    element = {col: None for col in CSV_COLUMNS}
    element.update({
        "id": 124, "first_name": "Pascal", "second_name": "Groß",
        "team": 1, "element_type": 3,
        "total_points": 47, "event_points": 14, "now_cost": 58,
        "selected_by_percent": "28.7", "minutes": 450, "influence": "211.0",
        "form": "11.2", "cost_change_start": 3, "cost_change_start_fall": -3,
        "expected_goals": "1.77", "starts": 5, "news": "",
        "corners_and_indirect_freekicks_order": 1,
        "can_select": True, "photo": "124.jpg",  # extra API fields are ignored
    })
    return {
        "teams": [{"id": 1, "name": "Brighton"}],
        "element_types": [{"id": 3, "singular_name_short": "MID"}],
        "elements": [element],
        "events": [
            {"id": 2, "deadline_time": "2026-08-28T17:30:00Z", "is_current": True},
            {"id": 1, "deadline_time": "2026-08-21T17:30:00Z", "is_current": False},
        ],
    }


def test_rows_parse_with_app_parser_and_match_original_formats() -> None:
    when = datetime(2026, 12, 17, 16, 0, 0, 123456, tzinfo=timezone.utc)
    result = parse_csv(rows_to_text(build_rows(_payload(), when)))

    assert result.ok
    assert result.header == CSV_COLUMNS
    assert set(REQUIRED_COLUMNS) <= set(result.header)
    rec = result.records[0]
    assert rec.player_id == 124
    assert rec.player_name == "Pascal Groß"
    assert rec.club_name == "Brighton"
    assert rec.position_name == "MID"
    assert rec.extracted_at == when
    assert rec.now_cost == 5.8
    assert rec.get("cost_change_start") == 0.3
    assert rec.get("cost_change_start_fall") == -0.3
    assert rec.total_points == 47
    assert rec.get("influence") == 211.0
    assert rec.expected_goals == 1.77
    assert rec.get("penalties_order") is None
    assert "photo" not in rec.values


def test_calendar_is_ordered_and_loads_in_importer() -> None:
    cal = build_calendar(_payload())
    assert list(cal) == ["1", "2"]
    loaded = GameweekCalendar.from_mapping(cal)
    assert loaded.gameweek_at(datetime(2026, 8, 30, tzinfo=timezone.utc)) == 2
