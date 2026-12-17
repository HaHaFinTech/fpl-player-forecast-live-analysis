"""CSV_Parser, CSV_Printer and the Dataset_File schema.

This module defines the schema constants and domain types for
``fpl_player_statistics.csv``. Columns are always addressed by header name
(Req 1.2), never by position.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Union

# A single parsed cell value. Numeric columns hold int/float (or None when
# empty), text columns hold str, and ``extracted_at`` holds a datetime.
CellValue = Union[int, float, str, datetime, None]

# Columns that must be present in every Dataset_File (Req 1.5).
REQUIRED_COLUMNS: list[str] = [
    "player_id",
    "player_name",
    "club_name",
    "position_name",
    "extracted_at",
    "total_points",
    "event_points",
    "minutes",
]

# Known columns whose values are kept as text (strings are never transformed).
# ``extracted_at`` is listed here because it is not numeric; the parser turns
# it into a datetime.
TEXT_COLUMNS: frozenset[str] = frozenset({
    "first_name",
    "second_name",
    "player_name",
    "club_name",
    "position_name",
    "extracted_at",
    "news",
    "corners_and_indirect_freekicks_text",
    "direct_freekicks_text",
    "penalties_text",
})

# Every known numeric column, taken from the header of the current
# fpl_player_statistics.csv extract. Values are int when integral, else float,
# and None when the cell is empty. Columns not listed here or in TEXT_COLUMNS
# are unknown and are kept as text so nothing is lost.
NUMERIC_COLUMNS: frozenset[str] = frozenset({
    "player_id",
    "total_points",
    "event_points",
    "now_cost",
    "selected_by_percent",
    "minutes",
    "goals_scored",
    "assists",
    "clean_sheets",
    "goals_conceded",
    "own_goals",
    "penalties_saved",
    "penalties_missed",
    "yellow_cards",
    "red_cards",
    "saves",
    "bonus",
    "bps",
    "influence",
    "creativity",
    "threat",
    "ict_index",
    "form",
    "dreamteam_count",
    "value_form",
    "value_season",
    "points_per_game",
    "transfers_in",
    "transfers_out",
    "transfers_in_event",
    "transfers_out_event",
    "cost_change_start",
    "cost_change_start_fall",
    "cost_change_event",
    "cost_change_event_fall",
    "expected_assists",
    "expected_goals",
    "expected_goal_involvements",
    "expected_goals_conceded",
    "starts",
    "tackles",
    "clearances_blocks_interceptions",
    "recoveries",
    "defensive_contribution",
    "defensive_contribution_per_90",
    "influence_rank",
    "influence_rank_type",
    "creativity_rank",
    "creativity_rank_type",
    "threat_rank",
    "threat_rank_type",
    "ict_index_rank",
    "ict_index_rank_type",
    "corners_and_indirect_freekicks_order",
    "direct_freekicks_order",
    "penalties_order",
    "expected_goals_per_90",
    "saves_per_90",
    "expected_assists_per_90",
    "expected_goal_involvements_per_90",
    "expected_goals_conceded_per_90",
    "goals_conceded_per_90",
    "now_cost_rank",
    "now_cost_rank_type",
    "form_rank",
    "form_rank_type",
    "points_per_game_rank",
    "points_per_game_rank_type",
    "selected_rank",
    "selected_rank_type",
    "starts_per_90",
    "clean_sheets_per_90",
})

KNOWN_COLUMNS: frozenset[str] = TEXT_COLUMNS | NUMERIC_COLUMNS


def is_numeric_column(column: str) -> bool:
    """True when ``column`` is a known numeric column."""
    return column in NUMERIC_COLUMNS


class MissingColumnsError(ValueError):
    """Raised when a Dataset_File lacks one or more required columns (Req 1.5)."""

    def __init__(self, missing: list[str]) -> None:
        self.missing: list[str] = list(missing)
        super().__init__(
            "Dataset file is missing required columns: " + ", ".join(self.missing)
        )


@dataclass(frozen=True)
class RowError:
    """A non-numeric value found in a numeric column (Req 1.6).

    ``row_number`` is the 1-based data row number (the header is row 0).
    """

    row_number: int
    column: str
    value: str

    def __str__(self) -> str:
        return (
            f"Row {self.row_number}: column '{self.column}' has non-numeric "
            f"value {self.value!r}"
        )


@dataclass(frozen=True)
class PlayerRecord:
    """One player's data from a single Dataset_File row, keyed by ``player_id``.

    ``values`` holds every column by header name, including unknown columns.
    Records compare by value; they are not hashable because ``values`` is a dict.
    """

    player_id: int
    values: dict[str, CellValue] = field(default_factory=dict)

    def get(self, column: str, default: CellValue = None) -> CellValue:
        """Value for ``column`` by header name, or ``default`` if absent."""
        return self.values.get(column, default)

    # Text fields
    @property
    def first_name(self) -> str | None:
        return self.values.get("first_name")  # type: ignore[return-value]

    @property
    def second_name(self) -> str | None:
        return self.values.get("second_name")  # type: ignore[return-value]

    @property
    def player_name(self) -> str:
        return self.values["player_name"]  # type: ignore[return-value]

    @property
    def club_name(self) -> str:
        return self.values["club_name"]  # type: ignore[return-value]

    @property
    def position_name(self) -> str:
        return self.values["position_name"]  # type: ignore[return-value]

    @property
    def extracted_at(self) -> datetime:
        return self.values["extracted_at"]  # type: ignore[return-value]

    @property
    def news(self) -> str:
        return self.values.get("news") or ""  # type: ignore[return-value]

    # Numeric fields (None when the cell was empty or the column is absent)
    @property
    def total_points(self) -> int | float | None:
        return self.values.get("total_points")  # type: ignore[return-value]

    @property
    def event_points(self) -> int | float | None:
        return self.values.get("event_points")  # type: ignore[return-value]

    @property
    def minutes(self) -> int | float | None:
        return self.values.get("minutes")  # type: ignore[return-value]

    @property
    def now_cost(self) -> int | float | None:
        return self.values.get("now_cost")  # type: ignore[return-value]

    @property
    def selected_by_percent(self) -> int | float | None:
        return self.values.get("selected_by_percent")  # type: ignore[return-value]

    @property
    def goals_scored(self) -> int | float | None:
        return self.values.get("goals_scored")  # type: ignore[return-value]

    @property
    def assists(self) -> int | float | None:
        return self.values.get("assists")  # type: ignore[return-value]

    @property
    def clean_sheets(self) -> int | float | None:
        return self.values.get("clean_sheets")  # type: ignore[return-value]

    @property
    def bonus(self) -> int | float | None:
        return self.values.get("bonus")  # type: ignore[return-value]

    @property
    def form(self) -> int | float | None:
        return self.values.get("form")  # type: ignore[return-value]

    @property
    def points_per_game(self) -> int | float | None:
        return self.values.get("points_per_game")  # type: ignore[return-value]

    @property
    def expected_goals(self) -> int | float | None:
        return self.values.get("expected_goals")  # type: ignore[return-value]

    @property
    def expected_assists(self) -> int | float | None:
        return self.values.get("expected_assists")  # type: ignore[return-value]

    @property
    def expected_goal_involvements(self) -> int | float | None:
        return self.values.get("expected_goal_involvements")  # type: ignore[return-value]

    @property
    def starts(self) -> int | float | None:
        return self.values.get("starts")  # type: ignore[return-value]


@dataclass(frozen=True)
class ParseResult:
    """Output of the CSV_Parser; also the input of the CSV_Printer."""

    header: list[str]  # original column order, reused by the CSV_Printer
    records: list[PlayerRecord]
    row_errors: list[RowError] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when no row errors were found."""
        return not self.row_errors


def _parse_number(raw: str) -> int | float | None:
    """Parse a numeric cell. Returns None for an empty cell.

    Integral text ("5", "-3") becomes int; any other finite decimal or
    exponent form ("5.0", "0.25", "1e-05") becomes float. That keeps 5 and
    5.0 distinguishable, so print_csv -> parse_csv round-trips exactly.
    Raises ValueError for anything else, including nan/inf and forms that
    Python's int()/float() accept loosely (e.g. "1_000").
    """
    s = raw.strip()
    if s == "":
        return None
    if _INT_RE.fullmatch(s):
        return int(s)
    if _FLOAT_RE.fullmatch(s):
        return float(s)
    raise ValueError(raw)


_INT_RE = re.compile(r"[+-]?\d+", re.ASCII)
_FLOAT_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", re.ASCII)

# Column name used in a RowError when a row has more cells than the header.
EXTRA_FIELDS_COLUMN = "(extra fields)"


def parse_csv(text: str) -> ParseResult:
    """Parse Dataset_File text into a ParseResult.

    - Columns are mapped by header name via ``csv.DictReader`` (Req 1.2).
    - A leading UTF-8 BOM is ignored; text cells are kept exactly (Req 1.3).
    - Empty numeric cells become None (Req 1.4); unknown columns stay text.
    - Raises MissingColumnsError naming every missing required column (Req 1.5).
    - Each bad cell yields RowError(row_number, column, value) with 1-based
      data row numbers (Req 1.6). A row with any error is left out of
      ``records``; callers must reject the file when ``row_errors`` is non-empty.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text, newline=""), restval="")
    header = list(reader.fieldnames or [])

    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise MissingColumnsError(missing)

    records: list[PlayerRecord] = []
    row_errors: list[RowError] = []

    for row_number, row in enumerate(reader, start=1):
        errors: list[RowError] = []
        extra = row.pop(None, None)  # type: ignore[call-overload]
        if extra:
            errors.append(RowError(row_number, EXTRA_FIELDS_COLUMN, ",".join(extra)))

        values: dict[str, CellValue] = {}
        for column in header:
            raw = row[column]
            if column == "extracted_at":
                try:
                    values[column] = datetime.fromisoformat(raw)
                except ValueError:
                    errors.append(RowError(row_number, column, raw))
            elif column in NUMERIC_COLUMNS:
                try:
                    values[column] = _parse_number(raw)
                except ValueError:
                    errors.append(RowError(row_number, column, raw))
            else:
                values[column] = raw  # text or unknown column, untouched

        player_id = values.get("player_id")
        if "player_id" in values and not isinstance(player_id, int):
            # Empty or non-integral ids can't key a Player_Record.
            errors.append(RowError(row_number, "player_id", row["player_id"]))

        if errors:
            row_errors.extend(errors)
        else:
            records.append(PlayerRecord(player_id=player_id, values=values))  # type: ignore[arg-type]

    return ParseResult(header=header, records=records, row_errors=row_errors)


def _format_cell(value: CellValue) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return str(value)  # "YYYY-MM-DD HH:MM:SS[.ffffff][+HH:MM]"
    if isinstance(value, bool):  # guard: bool is an int subclass
        return str(int(value))
    if isinstance(value, float):
        return repr(value)  # shortest exact form, always has "." or "e"
    if isinstance(value, int):
        return str(value)
    return value


def print_csv(result: ParseResult) -> str:
    """Format a ParseResult as Dataset_File text (Req 1.7).

    Writes ``result.header`` in its original order, then one row per record.
    Columns absent from a record are written empty. Lines end with "\\r\\n"
    (the csv module default); write the output to disk with ``newline=""``.
    """
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(result.header)
    for record in result.records:
        writer.writerow([_format_cell(record.values.get(c)) for c in result.header])
    return buf.getvalue()

