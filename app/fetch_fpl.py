"""Fetch a fresh Dataset_File from the official FPL API.

Downloads ``https://fantasy.premierleague.com/api/bootstrap-static/`` and
writes:

- ``fpl_player_statistics.csv``: one row per player, same columns and value
  formats as the original extract (club and position names resolved, costs in
  millions, ``extracted_at`` set to the fetch time in UTC).
- ``config/gameweeks.json``: every gameweek's deadline, so the importer assigns
  the snapshot to the right gameweek.

The running app's poller picks up the new CSV within a minute. Usage::

    py -m app.fetch_fpl
    py -m app.fetch_fpl --csv other.csv --calendar other.json

The previous CSV is copied to ``data/csv_backups/`` before it is replaced.
Both files are written to a temp file first and then moved into place, so the
poller never reads a half-written file.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.csv_io import parse_csv
from app.importer import DEFAULT_CALENDAR_PATH

API_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
DEFAULT_CSV_PATH = Path("fpl_player_statistics.csv")
BACKUP_DIR = Path("data") / "csv_backups"

# Column order of the original extract. Kept explicit so the output never
# depends on the order of fields in the API response.
CSV_COLUMNS: list[str] = [
    "player_id", "first_name", "second_name", "player_name", "club_name",
    "position_name", "extracted_at", "total_points", "event_points", "now_cost",
    "selected_by_percent", "minutes", "goals_scored", "assists", "clean_sheets",
    "goals_conceded", "own_goals", "penalties_saved", "penalties_missed",
    "yellow_cards", "red_cards", "saves", "bonus", "bps", "influence",
    "creativity", "threat", "ict_index", "form", "dreamteam_count",
    "value_form", "value_season", "points_per_game", "transfers_in",
    "transfers_out", "transfers_in_event", "transfers_out_event",
    "cost_change_start", "cost_change_start_fall", "cost_change_event",
    "cost_change_event_fall", "expected_assists", "expected_goals",
    "expected_goal_involvements", "expected_goals_conceded", "starts",
    "tackles", "clearances_blocks_interceptions", "recoveries",
    "defensive_contribution", "defensive_contribution_per_90", "news",
    "influence_rank", "influence_rank_type", "creativity_rank",
    "creativity_rank_type", "threat_rank", "threat_rank_type",
    "ict_index_rank", "ict_index_rank_type",
    "corners_and_indirect_freekicks_order", "corners_and_indirect_freekicks_text",
    "direct_freekicks_order", "direct_freekicks_text", "penalties_order",
    "penalties_text", "expected_goals_per_90", "saves_per_90",
    "expected_assists_per_90", "expected_goal_involvements_per_90",
    "expected_goals_conceded_per_90", "goals_conceded_per_90", "now_cost_rank",
    "now_cost_rank_type", "form_rank", "form_rank_type", "points_per_game_rank",
    "points_per_game_rank_type", "selected_rank", "selected_rank_type",
    "starts_per_90", "clean_sheets_per_90",
]

# The API gives these in tenths of a million (58 -> 5.8).
TENTHS_COLUMNS = frozenset({
    "now_cost", "cost_change_start", "cost_change_start_fall",
    "cost_change_event", "cost_change_event_fall",
})

# Output columns that are computed here rather than copied from the API.
DERIVED_COLUMNS = frozenset({
    "player_id", "player_name", "club_name", "position_name", "extracted_at",
})


def fetch_bootstrap(url: str = API_URL, timeout: float = 30.0) -> dict[str, Any]:
    """Download and decode the bootstrap-static JSON."""
    req = urllib.request.Request(url, headers={"User-Agent": "fpl-player-insights/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https URL)
        return json.loads(resp.read().decode("utf-8"))


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(int(value))
    return str(value)


def _tenths(value: Any) -> str:
    if value is None or value == "":
        return ""
    return repr(round(int(value) / 10, 1))


def build_rows(data: dict[str, Any], extracted_at: datetime) -> list[list[str]]:
    """Turn a bootstrap-static payload into CSV rows (header first)."""
    teams = {t["id"]: t["name"] for t in data["teams"]}
    positions = {p["id"]: p["singular_name_short"] for p in data["element_types"]}
    stamp = str(extracted_at.astimezone(timezone.utc))

    rows: list[list[str]] = [list(CSV_COLUMNS)]
    for el in data["elements"]:
        derived = {
            "player_id": str(el["id"]),
            "player_name": f"{el['first_name']} {el['second_name']}",
            "club_name": teams[el["team"]],
            "position_name": positions[el["element_type"]],
            "extracted_at": stamp,
        }
        row = []
        for col in CSV_COLUMNS:
            if col in DERIVED_COLUMNS:
                row.append(derived[col])
            elif col in TENTHS_COLUMNS:
                row.append(_tenths(el.get(col)))
            else:
                row.append(_cell(el.get(col)))
        rows.append(row)
    return rows


def build_calendar(data: dict[str, Any]) -> dict[str, str]:
    """Gameweek number -> deadline (ISO-8601, UTC) for every event."""
    return {str(ev["id"]): ev["deadline_time"] for ev in sorted(data["events"], key=lambda e: e["id"])}


def current_gameweek(data: dict[str, Any]) -> int | None:
    for ev in data["events"]:
        if ev.get("is_current"):
            return int(ev["id"])
    return None


def rows_to_text(rows: list[list[str]]) -> str:
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fetch the latest FPL player data.")
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH)
    ap.add_argument("--calendar", type=Path, default=DEFAULT_CALENDAR_PATH)
    args = ap.parse_args(argv)

    data = fetch_bootstrap()
    now = datetime.now(timezone.utc)
    text = rows_to_text(build_rows(data, now))

    # Validate with the app's own parser before touching any file.
    result = parse_csv(text)
    if result.row_errors:
        for err in result.row_errors[:10]:
            print(f"error: {err}", file=sys.stderr)
        print("Fetched data failed validation; nothing was written.", file=sys.stderr)
        return 1

    if args.csv.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup = BACKUP_DIR / f"{args.csv.stem}.{datetime.fromtimestamp(args.csv.stat().st_mtime, timezone.utc):%Y%m%dT%H%M%SZ}.csv"
        shutil.copy2(args.csv, backup)
        print(f"Backed up previous CSV to {backup}")

    _atomic_write(args.calendar, json.dumps(build_calendar(data), indent=2) + "\n")
    _atomic_write(args.csv, text)

    gw = current_gameweek(data)
    print(f"Wrote {len(result.records)} players to {args.csv} (extracted {now:%Y-%m-%d %H:%M} UTC, current gameweek {gw}).")
    print(f"Wrote {len(data['events'])} gameweek deadlines to {args.calendar}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
