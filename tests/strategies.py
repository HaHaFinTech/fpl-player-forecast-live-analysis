"""Hypothesis strategies (generators) for FPL Player Insights property tests.

Everything generated here is valid, round-trippable Dataset_File data:
``parse_csv(print_csv(r)) == r`` holds for every ``r`` drawn from
``parse_results()``.

``calendars()`` draws valid ``GameweekCalendar`` instances and
``timestamps_on_or_after_gw1()`` draws timestamps relative to one.

``snapshot_sequences()`` draws active-snapshot sequences in the shape
``app.stats.weekly_chunks`` consumes.

``news_text()`` / ``unavailability_news()`` draw ``news`` messages and
``player_histories()`` draws ``PlayerHistory`` inputs for the
Prediction_Engine; ``with_news()`` swaps the latest record's news.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

from hypothesis import assume
from hypothesis import strategies as st

from app.csv_io import (
    KNOWN_COLUMNS,
    NUMERIC_COLUMNS,
    REQUIRED_COLUMNS,
    CellValue,
    ParseResult,
    PlayerRecord,
)
from app.importer import MAX_GAMEWEEK, MIN_GAMEWEEK, GameweekCalendar
from app.predict import LAST_GAMEWEEK
from app.stats import PlayerHistory, player_history
from app.store import SnapshotMeta

# Known columns that may optionally appear in a header.
OPTIONAL_COLUMNS: list[str] = sorted(KNOWN_COLUMNS - set(REQUIRED_COLUMNS))

# Characters that exercise Req 1.3 (UTF-8 names) plus CSV-sensitive ones.
# U+0301 / U+030C / U+0308 are combining marks, so "e\u0301" stays decomposed.
SPECIAL_CHARS = "ØøßčČćšžđłæœÆŒıþðéüñ\u0301\u030c\u0308,\"' \n-."

# Any Unicode text the csv module round-trips exactly. Excluded:
# - Cs: lone surrogates can't be encoded and aren't valid text;
# - Cc: control characters, which covers NUL (rejected by csv) and a bare
#   "\r" (the reader treats it as a line break outside quotes). "\n" is
#   added back via SPECIAL_CHARS because the writer quotes it.
_TEXT_CHARS = st.one_of(
    st.sampled_from(SPECIAL_CHARS),
    st.characters(blacklist_categories=("Cs", "Cc")),
)


def text_cells(max_size: int = 30) -> st.SearchStrategy[str]:
    """Arbitrary text cell, possibly empty."""
    return st.text(alphabet=_TEXT_CHARS, max_size=max_size)


def unicode_names() -> st.SearchStrategy[str]:
    """Player / club names, biased towards real-looking non-ASCII names."""
    return st.one_of(
        st.sampled_from([
            "Pascal Groß", "Ødegaard", "Martin Ødegaard", "Luka Modrič",
            "Tomáš Souček", "Jose\u0301 Sa\u0301", "Mykhailo Mudryk",
        ]),
        text_cells(max_size=25),
    )


def news_cells() -> st.SearchStrategy[str]:
    """``news`` values; empty is the common case, as in the real file."""
    return st.one_of(
        st.just(""),
        st.sampled_from([
            "Knee injury - 75% chance of playing",
            "Suspended until 05 Oct",
            "Hamstring injury - Unknown return date",
        ]),
        text_cells(),
    )


def numeric_cells() -> st.SearchStrategy[int | float | None]:
    """Numeric cell values: None (empty), int, or finite float."""
    return st.one_of(
        st.none(),
        st.integers(min_value=-10**12, max_value=10**12),
        st.floats(allow_nan=False, allow_infinity=False),
        # Floats that look integral must stay float ("5.0" -> 5.0).
        st.integers(min_value=-1000, max_value=1000).map(float),
    )


def utc_offsets() -> st.SearchStrategy[timezone]:
    """Fixed-offset time zones, whole minutes in -23:59..+23:59 (incl. UTC)."""
    return st.one_of(
        st.just(timezone.utc),
        st.integers(min_value=-(23 * 60 + 59), max_value=23 * 60 + 59).map(
            lambda m: timezone(timedelta(minutes=m))
        ),
    )


def extracted_ats() -> st.SearchStrategy[datetime]:
    """Timezone-aware extraction timestamps with whole-minute offsets."""
    return st.builds(
        lambda naive, tz: naive.replace(tzinfo=tz),
        st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1)),
        utc_offsets(),
    )


# Gaps between consecutive deadlines: from 1 microsecond up to 4 weeks, with
# the tiny end over-represented so near-identical deadlines are exercised.
_MAX_DEADLINE_GAP = timedelta(weeks=4)
_deadline_gaps = st.one_of(
    st.just(timedelta(microseconds=1)),
    st.integers(min_value=1, max_value=10**6).map(lambda us: timedelta(microseconds=us)),
    st.timedeltas(min_value=timedelta(microseconds=1), max_value=_MAX_DEADLINE_GAP),
)


@st.composite
def calendars(
    draw: st.DrawFn, min_size: int = MIN_GAMEWEEK, max_size: int = MAX_GAMEWEEK
) -> GameweekCalendar:
    """A valid ``GameweekCalendar`` covering GW1..GWn, ``min_size <= n <= max_size``.

    Deadlines are strictly increasing instants, each expressed in a randomly
    chosen fixed offset so non-UTC input is normalised by the calendar.
    """
    if not MIN_GAMEWEEK <= min_size <= max_size <= MAX_GAMEWEEK:
        raise ValueError(f"need 1 <= min_size <= max_size <= 38, got {min_size}, {max_size}")
    size = draw(st.integers(min_value=min_size, max_value=max_size))
    # 38 gaps of <= 4 weeks span < 3 years, so every instant stays well within
    # datetime's range even after applying a ±23:59 offset.
    first = draw(st.datetimes(
        min_value=datetime(2000, 1, 1), max_value=datetime(2090, 1, 1),
        timezones=st.just(timezone.utc),
    ))
    gaps = draw(st.lists(_deadline_gaps, min_size=size - 1, max_size=size - 1))
    instants = [first]
    for gap in gaps:
        instants.append(instants[-1] + gap)
    deadlines = tuple(d.astimezone(draw(utc_offsets())) for d in instants)
    return GameweekCalendar(deadlines)


@st.composite
def timestamps_on_or_after_gw1(
    draw: st.DrawFn, calendar: GameweekCalendar
) -> datetime:
    """A tz-aware timestamp at or after ``calendar``'s GW1 deadline.

    Biased towards exact deadlines and the microsecond either side of them
    (never before GW1), and up to 4 weeks past the last deadline.
    """
    deadlines = calendar.deadlines
    first, last = deadlines[0], deadlines[-1]
    one_us = timedelta(microseconds=1)
    anchor = draw(st.sampled_from(deadlines))
    instant = draw(st.one_of(
        st.just(anchor),
        st.just(anchor + one_us),
        st.just(max(anchor - one_us, first)),
        st.datetimes(
            min_value=first.replace(tzinfo=None),
            max_value=(last + _MAX_DEADLINE_GAP).replace(tzinfo=None),
            timezones=st.just(timezone.utc),
        ),
    ))
    return instant.astimezone(draw(utc_offsets()))


# Unknown column names never collide with known ones ("x_" prefix).
_unknown_columns = st.from_regex(r"x_[a-z0-9_]{1,12}", fullmatch=True)


@st.composite
def headers(draw: st.DrawFn) -> list[str]:
    """Required columns + random known/unknown extras, in random order."""
    optional = draw(st.lists(st.sampled_from(OPTIONAL_COLUMNS), unique=True))
    unknown = draw(st.lists(_unknown_columns, unique=True, max_size=3))
    columns = list(REQUIRED_COLUMNS) + optional + unknown
    return list(draw(st.permutations(columns)))


def _cell_strategy(column: str) -> st.SearchStrategy[CellValue]:
    if column in NUMERIC_COLUMNS:
        return numeric_cells()
    if column == "news":
        return news_cells()
    if column in {"player_name", "first_name", "second_name", "club_name"}:
        return unicode_names()
    return text_cells()  # other text columns and unknown columns


@st.composite
def player_records(
    draw: st.DrawFn,
    header: list[str] | None = None,
    extracted_at: datetime | None = None,
    player_id: int | None = None,
) -> PlayerRecord:
    """A PlayerRecord whose ``values`` has exactly the header's keys."""
    if header is None:
        header = draw(headers())
    if extracted_at is None:
        extracted_at = draw(extracted_ats())
    if player_id is None:
        player_id = draw(st.integers(min_value=1, max_value=10**7))

    values: dict[str, CellValue] = {}
    for column in header:
        if column == "player_id":
            values[column] = player_id
        elif column == "extracted_at":
            values[column] = extracted_at
        else:
            values[column] = draw(_cell_strategy(column))
    return PlayerRecord(player_id=player_id, values=values)


@st.composite
def parse_results(
    draw: st.DrawFn, min_records: int = 0, max_records: int = 10
) -> ParseResult:
    """A valid ParseResult: one shared header and ``extracted_at``, unique
    player ids, no row errors."""
    header = draw(headers())
    extracted_at = draw(extracted_ats())
    ids = draw(st.lists(
        st.integers(min_value=1, max_value=10**7),
        unique=True, min_size=min_records, max_size=max_records,
    ))
    records = [
        draw(player_records(header=header, extracted_at=extracted_at, player_id=i))
        for i in ids
    ]
    return ParseResult(header=header, records=records)


# ---------------------------------------------------------------------------
# Snapshot sequences (Stats_Engine input)
# ---------------------------------------------------------------------------

POSITIONS: tuple[str, ...] = ("GK", "DEF", "MID", "FWD")

# Column order of every record produced by snapshot_sequences().
SEQUENCE_COLUMNS: tuple[str, ...] = (
    "player_id", "player_name", "club_name", "position_name", "extracted_at",
    "total_points", "event_points", "minutes", "goals_scored", "assists",
    "clean_sheets", "bonus", "expected_goals", "expected_assists", "starts",
    "points_per_game", "form", "news",
)

ActiveSnapshots = list[tuple[SnapshotMeta, dict[int, PlayerRecord]]]


def _rare(draw: st.DrawFn, one_in: int) -> bool:
    """True with probability ~1/one_in. Shrinks towards False."""
    return draw(st.integers(min_value=0, max_value=one_in - 1)) == one_in - 1


def _maybe_null(draw: st.DrawFn, value: int | float) -> int | float | None:
    """``value``, or occasionally None (an empty cell; the engine reads 0)."""
    return None if _rare(draw, 20) else value


class _PlayerState:
    """True cumulative season totals for one generated player."""

    def __init__(self) -> None:
        self.ints = {c: 0 for c in (
            "total_points", "minutes", "goals_scored", "assists",
            "clean_sheets", "bonus", "starts",
        )}
        self.xg_cents = 0  # floats tracked in hundredths to stay 2-dp exact
        self.xa_cents = 0
        self.appearances = 0
        self.last_points_delta = 0

    def advance(self, draw: st.DrawFn, n_gws: int) -> None:
        """Accumulate ``n_gws`` gameweeks of play, with rare corrections."""
        apps = draw(st.integers(min_value=0, max_value=n_gws))
        self.appearances += apps
        inc = self.ints
        inc["minutes"] += draw(st.integers(min_value=apps, max_value=90 * apps))
        inc["starts"] += draw(st.integers(min_value=0, max_value=apps))
        inc["goals_scored"] += draw(st.integers(min_value=0, max_value=2 * apps))
        inc["assists"] += draw(st.integers(min_value=0, max_value=2 * apps))
        inc["clean_sheets"] += draw(st.integers(min_value=0, max_value=apps))
        points = draw(st.integers(min_value=0, max_value=15 * apps))
        bonus = draw(st.integers(min_value=0, max_value=3 * apps))
        # Occasional small negative corrections (FPL revising data later).
        if _rare(draw, 10):
            points -= draw(st.integers(min_value=1, max_value=3))
        if _rare(draw, 10):
            bonus -= draw(st.integers(min_value=1, max_value=3))
        points = max(points, -inc["total_points"])
        bonus = max(bonus, -inc["bonus"])
        inc["total_points"] += points
        inc["bonus"] += bonus
        self.last_points_delta = points
        for attr in ("xg_cents", "xa_cents"):
            step = draw(st.integers(min_value=0, max_value=80 * apps))
            if _rare(draw, 10):
                step -= draw(st.integers(min_value=1, max_value=5))
            setattr(self, attr, max(0, getattr(self, attr) + step))

    def values(self, draw: st.DrawFn, player_id: int, identity: tuple[str, str, str],
               extracted_at: datetime, single_gw: bool) -> dict[str, CellValue]:
        name, club, position = identity
        ints = self.ints
        # event_points usually agrees with the points delta for a
        # single-gameweek step; sometimes it disagrees or is empty.
        if single_gw and not _rare(draw, 8):
            event_points: int | None = self.last_points_delta
        else:
            event_points = draw(st.one_of(st.none(), st.integers(0, 20)))
        ppg = round(ints["total_points"] / self.appearances, 1) if self.appearances else 0.0
        return {
            "player_id": player_id,
            "player_name": name,
            "club_name": club,
            "position_name": position,
            "extracted_at": extracted_at,
            "total_points": _maybe_null(draw, ints["total_points"]),
            "event_points": event_points,
            "minutes": _maybe_null(draw, ints["minutes"]),
            "goals_scored": _maybe_null(draw, ints["goals_scored"]),
            "assists": _maybe_null(draw, ints["assists"]),
            "clean_sheets": _maybe_null(draw, ints["clean_sheets"]),
            "bonus": _maybe_null(draw, ints["bonus"]),
            "expected_goals": _maybe_null(draw, round(self.xg_cents / 100, 2)),
            "expected_assists": _maybe_null(draw, round(self.xa_cents / 100, 2)),
            "starts": _maybe_null(draw, ints["starts"]),
            "points_per_game": _maybe_null(draw, ppg),
            "form": _maybe_null(draw, draw(st.integers(0, 150)) / 10),
            "news": draw(news_cells()),
        }


@st.composite
def snapshot_sequences(
    draw: st.DrawFn,
    min_snapshots: int = 1,
    max_snapshots: int = 10,
    min_players: int = 1,
    max_players: int = 6,
) -> ActiveSnapshots:
    """Active snapshots with records, ordered by gameweek, as consumed by
    ``app.stats.weekly_chunks``.

    * Distinct, strictly increasing gameweeks in 1..38 (gaps allowed, the
      first may be > 1 so the baseline chunk spans GW1..N).
    * Strictly increasing tz-aware ``extracted_at``; every meta is active.
    * A pool of ``min_players..max_players`` player ids. Each player's true
      cumulative stats advance for every gameweek step, mostly
      non-decreasing with rare small negative corrections on
      ``total_points``, ``bonus`` and xG/xA (2 dp). Stat cells are
      occasionally None.
    * Players are randomly absent from snapshots, which covers dropping out,
      joining late and one-off gaps. Absent players keep accumulating, as a
      real player would between snapshots that happen to omit them.

    Use ``sequence_player_ids()`` to recover the ids that appear anywhere.
    """
    if not 1 <= min_snapshots <= max_snapshots <= MAX_GAMEWEEK:
        raise ValueError("need 1 <= min_snapshots <= max_snapshots <= 38")
    if not 1 <= min_players <= max_players:
        raise ValueError("need 1 <= min_players <= max_players")

    gameweeks = sorted(draw(st.lists(
        st.integers(min_value=MIN_GAMEWEEK, max_value=MAX_GAMEWEEK),
        unique=True, min_size=min_snapshots, max_size=max_snapshots,
    )))
    pool = draw(st.lists(
        st.integers(min_value=1, max_value=10**6),
        unique=True, min_size=min_players, max_size=max_players,
    ))
    identities = {
        pid: (draw(unicode_names()), draw(unicode_names()), draw(st.sampled_from(POSITIONS)))
        for pid in pool
    }
    states = {pid: _PlayerState() for pid in pool}

    ts = draw(st.datetimes(
        min_value=datetime(2000, 1, 1), max_value=datetime(2090, 1, 1),
        timezones=st.just(timezone.utc),
    ))
    sequence: ActiveSnapshots = []
    prev_gw = 0
    for index, gw in enumerate(gameweeks):
        n_gws = gw - prev_gw
        ts = ts + timedelta(
            days=7 * n_gws - 3, seconds=draw(st.integers(0, 5 * 24 * 3600))
        )
        extracted_at = ts.astimezone(draw(utc_offsets()))
        records: dict[int, PlayerRecord] = {}
        for pid in pool:
            states[pid].advance(draw, n_gws)
            if _rare(draw, 4):
                continue  # absent from this snapshot
            values = states[pid].values(
                draw, pid, identities[pid], extracted_at, single_gw=n_gws == 1
            )
            records[pid] = PlayerRecord(player_id=pid, values=values)
        meta = SnapshotMeta(
            id=index + 1,
            extracted_at=extracted_at,
            gameweek=gw,
            imported_at=extracted_at + timedelta(minutes=draw(st.integers(0, 600))),
            source_sha256=f"{index + 1:064x}",
            is_active=True,
        )
        sequence.append((meta, records))
        prev_gw = gw
    return sequence


def sequence_player_ids(sequence: ActiveSnapshots) -> list[int]:
    """Sorted ids of every player present in at least one snapshot."""
    return sorted({pid for _, records in sequence for pid in records})


# ---------------------------------------------------------------------------
# News text and player histories (Prediction_Engine input)
# ---------------------------------------------------------------------------

_INJURIES = st.sampled_from(["Knee injury", "Hamstring injury", "Illness", "Ankle injury", "Knock"])

# Each message matches at least one keyword in app.predict's
# LEFT_CLUB_KEYWORDS or UNAVAILABLE_KEYWORDS, and none says "NN% chance".
_KEYWORD_MESSAGES = st.one_of(
    st.sampled_from([
        "Suspended until 05 Oct",
        "Suspended for 3 matches",
        "Hamstring injury - Unknown return date",
        "Injured - expected back mid-November",
        "Ruled out for the season",
        "Has left the club",
        "Joined Sevilla on loan",
        "Transferred to Juventus",
        "SUSPENDED",
    ]),
    _INJURIES.map(lambda s: f"{s} - Unknown return date"),
)


def _chance_messages(max_chance: int = 100) -> st.SearchStrategy[str]:
    """``"<reason> - NN% chance of playing"`` with ``0 <= NN <= max_chance``."""
    return st.builds(
        lambda reason, nn: f"{reason} - {nn}% chance of playing",
        _INJURIES, st.integers(min_value=0, max_value=max_chance),
    )


def news_text() -> st.SearchStrategy[str]:
    """``news`` for predictions: empty, "NN% chance" (NN 0..100),
    keyword-based (suspended / injury / unknown return / ruled out / left
    the club / loan / transferred) and arbitrary text."""
    return st.one_of(
        st.just(""),
        _chance_messages(),
        _KEYWORD_MESSAGES,
        text_cells(max_size=40),
    )


def unavailability_news() -> st.SearchStrategy[str]:
    """Only messages that reduce availability: a keyword message or
    "NN% chance" with NN < 100 (Property 20)."""
    return st.one_of(_KEYWORD_MESSAGES, _chance_messages(max_chance=99))


def with_news(history: PlayerHistory, news: str) -> PlayerHistory:
    """Copy of ``history`` with the latest record's ``news`` replaced."""
    record = history.latest_record
    new_record = PlayerRecord(
        player_id=record.player_id, values={**record.values, "news": news}
    )
    return dataclasses.replace(history, latest_record=new_record)


def _with_values(record: PlayerRecord, **overrides: CellValue) -> PlayerRecord:
    return PlayerRecord(player_id=record.player_id, values={**record.values, **overrides})


@st.composite
def player_histories(
    draw: st.DrawFn,
    max_latest_gameweek: int = LAST_GAMEWEEK - 1,
    max_snapshots: int = 10,
) -> PlayerHistory:
    """A ``PlayerHistory`` built from ``snapshot_sequences()`` for one player.

    * ``latest_gameweek <= max_latest_gameweek`` (default 37, so
      ``SeasonComplete`` is only reachable when 38 is requested).
    * Inherits negative corrections, gaps, NoData and null stats from
      ``snapshot_sequences()``.
    * The latest record's ``news`` comes from ``news_text()``; ``form`` is
      sometimes None, ``position_name`` sometimes "GKP" or unknown, and
      ``minutes`` is sometimes 0 in the latest record (a negative minutes
      delta) or in every record (a player who never played).
    """
    if not 1 <= max_latest_gameweek <= LAST_GAMEWEEK:
        raise ValueError("need 1 <= max_latest_gameweek <= 38")
    sequence = draw(snapshot_sequences(max_snapshots=max_snapshots))
    kept = [item for item in sequence if item[0].gameweek <= max_latest_gameweek]
    if not kept:
        # Only snapshots past the cap: relabel the first one.
        meta, records = sequence[0]
        gw = draw(st.integers(min_value=1, max_value=max_latest_gameweek))
        kept = [(dataclasses.replace(meta, gameweek=gw), records)]

    ids = sequence_player_ids(kept)
    assume(ids)
    player_id = draw(st.sampled_from(ids))

    minutes_mode = draw(st.sampled_from(["keep", "keep", "latest_zero", "all_zero"]))
    latest_index = max(i for i, (_, recs) in enumerate(kept) if player_id in recs)
    active = []
    for index, (meta, records) in enumerate(kept):
        records = dict(records)
        rec = records.get(player_id)
        if rec is not None:
            if minutes_mode == "all_zero" or (minutes_mode == "latest_zero" and index == latest_index):
                rec = _with_values(rec, minutes=0)
            if index == latest_index:
                overrides: dict[str, CellValue] = {"news": draw(news_text())}
                if _rare(draw, 4):
                    overrides["form"] = None
                if _rare(draw, 5):
                    overrides["position_name"] = draw(st.sampled_from(["GKP", "", "Coach", "gk"]))
                rec = _with_values(rec, **overrides)
            records[player_id] = rec
        active.append((meta, records))

    # player_history doesn't touch the store when ``active`` is given.
    history = player_history(None, player_id, active=active)  # type: ignore[arg-type]
    assert history is not None
    return history
