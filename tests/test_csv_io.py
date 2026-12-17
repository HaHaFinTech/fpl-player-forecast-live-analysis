"""Unit tests for parse_csv / print_csv (task 2.2)."""
from datetime import datetime, timezone

import pytest

from app.csv_io import (
    REQUIRED_COLUMNS,
    MissingColumnsError,
    ParseResult,
    RowError,
    parse_csv,
    print_csv,
)

HEADER = ("player_id,first_name,second_name,player_name,club_name,position_name,"
          "extracted_at,total_points,event_points,minutes,expected_goals,news,"
          "penalties_order,influence_rank_type,mystery_col")
ROW1 = ("124,Pascal,Groß,Pascal Groß,Brighton,MID,2026-09-28 14:56:10.205677+00:00,"
        "47,14,450,1.77,,,3,keep me")
ROW2 = ('7,Martin,Ødegaard,Ødegaard,Arsenal,MID,2026-09-28 14:56:10.205677+00:00,'
        '30,5,400,5.0,"Knee injury, 75% chance",1,2,')


def _csv(*rows: str, header: str = HEADER) -> str:
    return "\r\n".join((header, *rows)) + "\r\n"


def test_parses_rows_by_header_with_types():
    result = parse_csv(_csv(ROW1, ROW2))
    assert result.ok
    assert result.header == HEADER.split(",")
    assert len(result.records) == 2
    gross, ode = result.records
    assert gross.player_id == 124
    assert gross.second_name == "Groß"
    assert ode.second_name == "Ødegaard"
    assert gross.extracted_at == datetime(2026, 9, 28, 14, 56, 10, 205677,
                                          tzinfo=timezone.utc)
    assert gross.total_points == 47 and isinstance(gross.total_points, int)
    assert gross.expected_goals == 1.77
    # "5.0" stays a float so it prints back as "5.0"
    assert isinstance(ode.expected_goals, float) and ode.expected_goals == 5.0
    assert gross.get("penalties_order") is None  # empty numeric -> None
    assert ode.get("penalties_order") == 1
    assert gross.get("influence_rank_type") == 3
    assert gross.news == "" and gross.get("news") == ""
    assert ode.news == "Knee injury, 75% chance"
    assert gross.get("mystery_col") == "keep me"  # unknown column kept as text


def test_tolerates_bom_and_lf_line_endings():
    text = "\ufeff" + "\n".join((HEADER, ROW1)) + "\n"
    result = parse_csv(text)
    assert result.header[0] == "player_id"
    assert result.records[0].player_id == 124


def test_column_order_does_not_matter():
    cols = HEADER.split(",")
    cells = ROW1.split(",")
    order = list(reversed(range(len(cols))))
    permuted = _csv(",".join(cells[i] for i in order),
                    header=",".join(cols[i] for i in order))
    assert parse_csv(permuted).records == parse_csv(_csv(ROW1)).records


def test_missing_required_columns_are_all_listed():
    header = "player_id,player_name,extracted_at,total_points"
    with pytest.raises(MissingColumnsError) as exc:
        parse_csv(header + "\r\n")
    assert exc.value.missing == ["club_name", "position_name",
                                 "event_points", "minutes"]


def test_non_numeric_cells_give_row_errors():
    bad = ROW2.replace(",30,5,400,", ",30,five,400,")
    result = parse_csv(_csv(ROW1, bad))
    assert not result.ok
    assert [(e.row_number, e.column, e.value) for e in result.row_errors] == [
        (2, "event_points", "five")]
    assert [r.player_id for r in result.records] == [124]


def test_unparseable_extracted_at_is_a_row_error():
    bad = ROW1.replace("2026-09-28 14:56:10.205677+00:00", "yesterday")
    result = parse_csv(_csv(bad))
    assert [(e.row_number, e.column, e.value) for e in result.row_errors] == [
        (1, "extracted_at", "yesterday")]


def test_print_formats_values_and_round_trips():
    parsed = parse_csv(_csv(ROW1, ROW2))
    text = print_csv(parsed)
    lines = text.split("\r\n")
    assert lines[0] == HEADER
    assert lines[1] == ROW1  # ints without ".", floats via repr, None -> ""
    assert ",5.0," in lines[2]
    assert text.endswith("\r\n") and "\r\r\n" not in text
    assert parse_csv(text) == parsed


def test_print_empty_result_writes_header_only():
    result = ParseResult(header=["player_id", "minutes"], records=[])
    assert print_csv(result) == "player_id,minutes\r\n"


def test_real_csv_round_trips(real_csv_path):
    text = real_csv_path.read_text(encoding="utf-8-sig")
    parsed = parse_csv(text)
    assert parsed.ok
    assert parse_csv(print_csv(parsed)) == parsed


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------
from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from tests.strategies import parse_results  # noqa: E402


# Feature: fpl-player-insights, Property 1: CSV round trip
@settings(max_examples=100)
@given(result=parse_results())
def test_property_csv_round_trip(result: ParseResult):
    """**Validates: Requirements 1.1, 1.3, 1.4, 1.7, 1.8**"""
    reparsed = parse_csv(print_csv(result))
    assert reparsed.row_errors == []
    assert reparsed.header == result.header
    assert len(reparsed.records) == len(result.records)  # one record per row
    assert reparsed.records == result.records


# Feature: fpl-player-insights, Property 2: Column order independence
@settings(max_examples=100)
@given(data=st.data(), result=parse_results())
def test_property_column_order_independence(data, result: ParseResult):
    """**Validates: Requirements 1.2**"""
    permuted_header = list(data.draw(st.permutations(result.header), label="header"))
    permuted = ParseResult(header=permuted_header, records=result.records)

    original_parsed = parse_csv(print_csv(result))
    permuted_parsed = parse_csv(print_csv(permuted))

    assert permuted_parsed.row_errors == []
    assert permuted_parsed.header == permuted_header
    assert permuted_parsed.records == original_parsed.records


# Feature: fpl-player-insights, Property 3: Missing required columns are reported exactly
@settings(max_examples=100)
@given(data=st.data(), result=parse_results())
def test_property_missing_required_columns_reported_exactly(data, result: ParseResult):
    """**Validates: Requirements 1.5**"""
    removed = set(data.draw(
        st.lists(st.sampled_from(REQUIRED_COLUMNS), unique=True, min_size=1),
        label="removed",
    ))
    reduced_header = [c for c in result.header if c not in removed]
    reduced = ParseResult(header=reduced_header, records=result.records)

    with pytest.raises(MissingColumnsError) as exc:
        parse_csv(print_csv(reduced))

    assert set(exc.value.missing) == removed
    assert len(exc.value.missing) == len(removed)  # each reported once


def _is_float_like(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True


# Non-empty, non-blank strings that float() rejects (so never "nan", "inf",
# "1e5", "1_000", ...). Control chars are excluded as the csv module can't
# round-trip a bare "\r" or NUL.
_non_numeric_strings = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=20
).filter(lambda s: s.strip() != "" and not _is_float_like(s))


# Feature: fpl-player-insights, Property 4: Bad numeric cells are located
@settings(max_examples=100)
@given(data=st.data(), result=parse_results(min_records=1),
       bad=_non_numeric_strings)
def test_property_bad_numeric_cells_are_located(data, result: ParseResult, bad: str):
    """**Validates: Requirements 1.6**"""
    import csv
    import io

    from app.csv_io import NUMERIC_COLUMNS

    rows = list(csv.reader(io.StringIO(print_csv(result), newline="")))
    header, body = rows[0], rows[1:]
    row_number = data.draw(st.integers(min_value=1, max_value=len(body)), label="row")
    column = data.draw(
        st.sampled_from([c for c in header if c in NUMERIC_COLUMNS]), label="column"
    )
    body[row_number - 1][header.index(column)] = bad

    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows([header, *body])
    parsed = parse_csv(buf.getvalue())

    assert RowError(row_number, column, bad) in parsed.row_errors
    assert not parsed.ok
