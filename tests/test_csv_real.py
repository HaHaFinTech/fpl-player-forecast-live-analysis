"""Example tests for the CSV_Parser against the real fpl_player_statistics.csv.

Validates: Requirements 1.1, 1.3, 1.4
"""
import csv
import io
from pathlib import Path

import pytest

from app.csv_io import parse_csv


@pytest.fixture
def real_text(real_csv_path: Path) -> str:
    return real_csv_path.read_text(encoding="utf-8-sig")


@pytest.fixture
def parsed(real_text: str):
    return parse_csv(real_text)


def _data_rows(text: str) -> list[list[str]]:
    """Data rows counted by csv.reader, so quoted newlines don't inflate the count."""
    rows = [r for r in csv.reader(io.StringIO(text, newline="")) if r]
    return rows[1:]


def test_no_row_errors(parsed):
    assert parsed.row_errors == []
    assert parsed.ok


def test_record_count_matches_data_lines(real_text, parsed):
    """Req 1.1: one Player_Record per data row."""
    assert len(parsed.records) == len(_data_rows(real_text))
    assert len({r.player_id for r in parsed.records}) == len(parsed.records)


def test_unicode_name_preserved(parsed):
    """Req 1.3: 'Pascal Groß' is kept exactly."""
    names = {r.player_name for r in parsed.records}
    assert "Pascal Groß" in names


def test_empty_news_parses_as_empty(real_text, parsed):
    """Req 1.4: an empty news cell parses as an empty string, not None."""
    header, *_ = list(csv.reader(io.StringIO(real_text, newline="")))
    news_idx = header.index("news")
    expected_empty = sum(1 for row in _data_rows(real_text) if row[news_idx] == "")
    assert expected_empty > 0, "real CSV should contain empty news cells"

    empty = [r for r in parsed.records if r.get("news") == ""]
    assert len(empty) == expected_empty
    assert all(r.news == "" for r in empty)


def test_single_extracted_at(parsed):
    assert len({r.extracted_at for r in parsed.records}) == 1
