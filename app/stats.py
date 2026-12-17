"""Stats_Engine: weekly chunks built by differencing active snapshots.

The CSV has no gameweek column, so weekly history comes from diffing a
player's cumulative stats between successive active snapshots (one active
snapshot per gameweek, ordered by gameweek).

Timeline rules (design clarifications 1, 3, 5 and 6):

* The first snapshot a player appears in is diffed against zero, so the
  baseline chunk covers GW1..N ("GW1–5 combined"). A late joiner is handled
  the same way: their first chunk covers GW1..m.
* A gap between active snapshots (GW k then GW m > k+1) produces one combined
  chunk covering GW(k+1)..m.
* If the player is absent from a gameweek's active snapshot, a ``NoData``
  marker is emitted for that gameweek and the player's next present snapshot
  is diffed against their last present one. The next chunk therefore starts
  at ``prev_gw_present + 1`` and its range includes the NoData gameweek(s).

Coverage semantics (resolves a wording conflict with design Property 10):
``NoData`` is an *annotation*, not a separate slice of the season. Chunk
ranges alone partition GW1..(last present gameweek) contiguously with no gaps
or overlaps, which is what keeps the sum invariant (Property 9 / Req 5.3)
exact. A NoData gameweek normally also lies inside the following chunk's
range; only trailing NoData gameweeks (player absent from every snapshot
after their last appearance) sit outside all chunks. So every gameweek
1..latest is covered by exactly one chunk *or* is a trailing NoData marker,
and gameweek g is marked NoData exactly when the player is absent from g's
active snapshot.

Differencing: null values count as 0; integer stats are subtracted exactly;
float stats (expected goals/assists) are ``round(cur - prev, 2)``. Deltas can
be negative when FPL corrects data after the fact.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Union

from app.csv_io import PlayerRecord
from app.store import SnapshotMeta, SnapshotStore

ActiveSnapshots = list[tuple[SnapshotMeta, dict[int, PlayerRecord]]]

# Tracked stats (Req 5.2): WeeklyChunk field -> CSV column.
INT_STATS: dict[str, str] = {
    "points": "total_points",
    "minutes": "minutes",
    "goals_scored": "goals_scored",
    "assists": "assists",
    "clean_sheets": "clean_sheets",
    "bonus": "bonus",
}
FLOAT_STATS: dict[str, str] = {
    "expected_goals": "expected_goals",
    "expected_assists": "expected_assists",
}


@dataclass(frozen=True)
class WeeklyChunk:
    start_gw: int
    end_gw: int  # start_gw == end_gw for a single gameweek
    points: int
    minutes: int
    goals_scored: int
    assists: int
    clean_sheets: int
    bonus: int
    expected_goals: float
    expected_assists: float
    appearances: int  # 0..(end_gw - start_gw + 1)
    event_points_mismatch: bool
    label: str  # "GW6" or "GW1–5 combined"

    @property
    def length(self) -> int:
        return self.end_gw - self.start_gw + 1


@dataclass(frozen=True)
class NoData:
    gameweek: int


TimelineItem = Union[WeeklyChunk, NoData]


def _num(rec: PlayerRecord | None, column: str) -> int | float:
    """Value of a numeric column, with absent records / nulls / text as 0."""
    if rec is None:
        return 0
    value = rec.get(column)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value


def _delta(prev: PlayerRecord | None, cur: PlayerRecord, column: str) -> int | float:
    diff = _num(cur, column) - _num(prev, column)
    return diff if isinstance(diff, int) else round(diff, 2)


def _label(start_gw: int, end_gw: int) -> str:
    if start_gw == end_gw:
        return f"GW{end_gw}"
    return f"GW{start_gw}\u2013{end_gw} combined"


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _ppg_appearances(rec: PlayerRecord | None) -> int | None:
    """FPL's own appearance count, ``round(total_points / points_per_game)``.

    ``None`` (the all-zero baseline) counts as 0 appearances. Returns None
    when the record's ``points_per_game`` is not a positive number or
    ``total_points`` is not numeric. Python's ``round`` is half-even.
    """
    if rec is None:
        return 0
    ppg = rec.get("points_per_game")
    total = rec.get("total_points")
    if not _is_number(ppg) or ppg <= 0 or not _is_number(total):
        return None
    return round(total / ppg)


def estimate_appearances(prev: PlayerRecord | None, cur: PlayerRecord,
                         chunk_len: int) -> int:
    """Appearances inside the chunk ``prev -> cur`` (design clarification 7).

    * ``minutes`` delta <= 0 -> 0.
    * Single gameweek -> 1 (the minutes delta is > 0).
    * Combined chunk -> ``apps(cur) - apps(prev)`` with
      ``apps = round(total_points / points_per_game)``; if either side can't
      be computed, ``max(starts delta, ceil(minutes delta / 90))``.
      The result is clamped to [1, chunk_len].
    """
    minutes = _delta(prev, cur, "minutes")
    if minutes <= 0:
        return 0
    if chunk_len == 1:
        return 1
    cur_apps = _ppg_appearances(cur)
    prev_apps = _ppg_appearances(prev)
    if cur_apps is not None and prev_apps is not None:
        estimate = cur_apps - prev_apps
    else:
        starts = _delta(prev, cur, "starts")
        estimate = max(int(starts), math.ceil(minutes / 90))
    return max(1, min(chunk_len, estimate))



def _make_chunk(prev: PlayerRecord | None, cur: PlayerRecord,
                start_gw: int, end_gw: int) -> WeeklyChunk:
    chunk_len = end_gw - start_gw + 1
    ints = {name: _delta(prev, cur, col) for name, col in INT_STATS.items()}
    floats = {name: float(_delta(prev, cur, col)) for name, col in FLOAT_STATS.items()}
    mismatch = False
    if chunk_len == 1 and isinstance(cur.event_points, (int, float)):
        # Cross-check only; the total_points delta stays the source of truth.
        mismatch = ints["points"] != cur.event_points
    return WeeklyChunk(
        start_gw=start_gw,
        end_gw=end_gw,
        **ints,
        **floats,
        appearances=estimate_appearances(prev, cur, chunk_len),
        event_points_mismatch=mismatch,
        label=_label(start_gw, end_gw),
    )


def weekly_chunks(
    player_id: int,
    active: list[tuple[SnapshotMeta, dict[int, PlayerRecord]]],
) -> list[TimelineItem]:
    """Ordered timeline of WeeklyChunk and NoData items for one player.

    ``active`` is the active snapshots with their records, ordered by
    gameweek. Items are ordered by gameweek (a chunk sorts by its end_gw,
    after any NoData markers inside its range). Req 5.1–5.4.
    """
    timeline: list[TimelineItem] = []
    prev_record: PlayerRecord | None = None  # None == all-zero baseline
    prev_gw_present = 0
    for snap, records in sorted(active, key=lambda item: item[0].gameweek):
        rec = records.get(player_id)
        if rec is None:
            timeline.append(NoData(snap.gameweek))
            continue
        timeline.append(_make_chunk(prev_record, rec, prev_gw_present + 1, snap.gameweek))
        prev_record = rec
        prev_gw_present = snap.gameweek
    return timeline


# ---------------------------------------------------------------------------
# Overall and average stats (Req 6.1–6.3)
# ---------------------------------------------------------------------------

Number = Union[int, float]

_TWO_DP = Decimal("0.01")


@dataclass(frozen=True)
class OverallStats:
    """Req 6.1 fields from the player's latest record (None when absent)."""

    total_points: Number | None
    minutes: Number | None
    goals_scored: Number | None
    assists: Number | None
    clean_sheets: Number | None
    bonus: Number | None
    expected_goals: Number | None
    expected_assists: Number | None
    form: Number | None
    now_cost: Number | None
    selected_by_percent: Number | None


@dataclass(frozen=True)
class AverageStats:
    """Per-appearance averages, rounded half-even to 2 dp (Req 6.2)."""

    points: Decimal
    minutes: Decimal
    goals_scored: Decimal
    assists: Decimal
    bonus: Decimal


def _num_or_none(rec: PlayerRecord, column: str) -> Number | None:
    value = rec.get(column)
    return value if _is_number(value) else None  # type: ignore[return-value]


def overall_stats(latest_record: PlayerRecord) -> OverallStats:
    """Overall_Stats from the player's latest Player_Record (Req 6.1)."""
    return OverallStats(
        total_points=_num_or_none(latest_record, "total_points"),
        minutes=_num_or_none(latest_record, "minutes"),
        goals_scored=_num_or_none(latest_record, "goals_scored"),
        assists=_num_or_none(latest_record, "assists"),
        clean_sheets=_num_or_none(latest_record, "clean_sheets"),
        bonus=_num_or_none(latest_record, "bonus"),
        expected_goals=_num_or_none(latest_record, "expected_goals"),
        expected_assists=_num_or_none(latest_record, "expected_assists"),
        form=_num_or_none(latest_record, "form"),
        now_cost=_num_or_none(latest_record, "now_cost"),
        selected_by_percent=_num_or_none(latest_record, "selected_by_percent"),
    )


def _to_decimal(value: Number | None) -> Decimal:
    if value is None:
        return Decimal(0)
    # str() avoids binary float noise (0.1 -> Decimal("0.1")).
    return Decimal(str(value)) if isinstance(value, float) else Decimal(value)


def average_stats(chunks: list[TimelineItem], overall: OverallStats) -> AverageStats | None:
    """Season totals divided by total appearances (Req 6.2, 6.3).

    Appearances are summed over WeeklyChunk items (NoData markers ignored).
    Returns None ("not available") when the player has no appearances.
    """
    appearances = sum(c.appearances for c in chunks if isinstance(c, WeeklyChunk))
    if appearances <= 0:
        return None

    def avg(total: Number | None) -> Decimal:
        return (_to_decimal(total) / appearances).quantize(_TWO_DP, rounding=ROUND_HALF_EVEN)

    return AverageStats(
        points=avg(overall.total_points),
        minutes=avg(overall.minutes),
        goals_scored=avg(overall.goals_scored),
        assists=avg(overall.assists),
        bonus=avg(overall.bonus),
    )


# ---------------------------------------------------------------------------
# Player history (used by the API and Prediction_Engine)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlayerHistory:
    player_id: int
    timeline: list[TimelineItem]
    chunks: list[WeeklyChunk]
    latest_record: PlayerRecord  # from the player's latest present active snapshot
    latest_gameweek: int  # the store's latest active gameweek
    based_on_extracted_at: datetime  # extracted_at of the latest active snapshot
    overall: OverallStats
    averages: AverageStats | None


def load_active(store: SnapshotStore) -> ActiveSnapshots:
    """Active snapshots with their records, ordered by gameweek."""
    return [(meta, store.records_for(meta.id)) for meta in store.active_snapshots()]  # type: ignore[arg-type]


def player_history(store: SnapshotStore, player_id: int,
                   active: ActiveSnapshots | None = None) -> PlayerHistory | None:
    """Assemble a player's timeline, latest record and stats.

    ``active`` may be passed preloaded (see ``load_active``) so callers can
    cache it. Returns None when the player is in no active snapshot.
    """
    if active is None:
        active = load_active(store)
    ordered = sorted(active, key=lambda item: item[0].gameweek)
    latest_record: PlayerRecord | None = None
    for _meta, records in reversed(ordered):
        latest_record = records.get(player_id)
        if latest_record is not None:
            break
    if latest_record is None:
        return None

    latest_meta = max((m for m, _ in ordered),
                      key=lambda m: (m.gameweek, m.extracted_at))
    timeline = weekly_chunks(player_id, ordered)
    chunks = [c for c in timeline if isinstance(c, WeeklyChunk)]
    overall = overall_stats(latest_record)
    return PlayerHistory(
        player_id=player_id,
        timeline=timeline,
        chunks=chunks,
        latest_record=latest_record,
        latest_gameweek=latest_meta.gameweek,
        based_on_extracted_at=latest_meta.extracted_at,
        overall=overall,
        averages=average_stats(chunks, overall),
    )
