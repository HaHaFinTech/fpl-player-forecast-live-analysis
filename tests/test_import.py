"""Unit tests for check_and_import and the importer CLI (task 4.4, Req 2.1-2.6)."""
from __future__ import annotations

import logging
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.csv_io import NUMERIC_COLUMNS, REQUIRED_COLUMNS, ParseResult, PlayerRecord, print_csv
from app.importer import (
    MAX_READ_ATTEMPTS,
    Duplicate,
    GameweekCalendar,
    Imported,
    Rejected,
    Retry,
    Unchanged,
    check_and_import,
    main,
)
from app.store import LAST_FILE_SHA256, SnapshotStore, canonical_utc
from tests.strategies import calendars, extracted_ats, parse_results

UTC = timezone.utc
HEADER = "player_id,player_name,club_name,position_name,extracted_at,total_points,event_points,minutes,starts"
TS = "2026-09-28 10:00:00.000000+00:00"


def _csv(rows: list[str], header: str = HEADER) -> str:
    return "\r\n".join([header, *rows]) + "\r\n"


def _row(pid: int, ts: str = TS, points: str = "10", starts: str = "4") -> str:
    return f"{pid},Player {pid},Club,MID,{ts},{points},2,300,{starts}"


VALID = _csv([_row(1), _row(2)])


@pytest.fixture
def store(tmp_path: Path):
    s = SnapshotStore(tmp_path / "fpl.db")
    yield s
    s.close()


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "import.log"


def _write(path: Path, text: str) -> Path:
    path.write_bytes(text.encode("utf-8"))
    return path


def _state(store: SnapshotStore):
    return store.data_version(), [
        (m.id, m.gameweek, m.is_active) for m in store.all_snapshots()
    ]


def test_new_file_is_imported_once_then_unchanged(tmp_path, store, log_path):
    f = _write(tmp_path / "data.csv", VALID)
    out = check_and_import(f, store, None, log_path=log_path)
    assert isinstance(out, Imported)
    assert out.gameweek == 4  # fallback max(starts)
    assert set(store.records_for(out.snapshot_id)) == {1, 2}
    assert store.get_state(LAST_FILE_SHA256) is not None

    assert check_and_import(f, store, None, log_path=log_path) == Unchanged()
    assert len(store.all_snapshots()) == 1


def test_duplicate_extracted_at_leaves_store_unchanged(tmp_path, store, log_path):
    f = _write(tmp_path / "data.csv", VALID)
    first = check_and_import(f, store, None, log_path=log_path)
    before = _state(store)
    records_before = store.records_for(first.snapshot_id)

    _write(f, _csv([_row(1, points="99"), _row(3)]))
    out = check_and_import(f, store, None, log_path=log_path)
    assert isinstance(out, Duplicate)
    assert _state(store) == before
    assert store.records_for(first.snapshot_id) == records_before


@pytest.mark.parametrize(
    "text, fragment",
    [
        (_csv(["1,P,C,MID,2026-09-28 10:00:00+00:00,10,2"],
              header="player_id,player_name,club_name,position_name,extracted_at,total_points,event_points"),
         "minutes"),
        (_csv([_row(1), _row(2, points="abc")]), "Row 2: column 'total_points'"),
        (_csv([_row(1), _row(2, ts="2026-09-29 10:00:00+00:00")]), "mixes several extracted_at"),
        (_csv([_row(1, ts="not-a-date")]), "column 'extracted_at'"),
        (_csv([]), "no data rows"),
        ("", "file is empty"),
    ],
    ids=["missing-column", "bad-cell", "mixed-extracted-at", "bad-extracted-at", "no-rows", "empty"],
)
def test_invalid_files_are_rejected_and_logged(tmp_path, store, log_path, text, fragment):
    good = _write(tmp_path / "good.csv", VALID)
    check_and_import(good, store, None, log_path=log_path)
    before = _state(store)

    bad = _write(tmp_path / "bad.csv", text)
    out = check_and_import(bad, store, None, log_path=log_path)
    assert isinstance(out, Rejected)
    assert any(fragment in e for e in out.errors)
    assert _state(store) == before
    log = log_path.read_text(encoding="utf-8")
    assert "REJECTED" in log and fragment in log

    # The same invalid file isn't re-parsed or re-logged on the next tick.
    assert check_and_import(bad, store, None, log_path=log_path) == Unchanged()
    assert log_path.read_text(encoding="utf-8") == log


def test_rejection_log_is_capped_at_50_errors(tmp_path, store, log_path):
    rows = [_row(i, points="x") for i in range(1, 61)]
    out = check_and_import(_write(tmp_path / "bad.csv", _csv(rows)), store, None, log_path=log_path)
    assert isinstance(out, Rejected) and len(out.errors) == 60
    log = log_path.read_text(encoding="utf-8")
    assert "Row 50:" in log and "Row 51:" not in log and "and 10 more" in log


def test_override_beats_calendar_and_calendar_beats_fallback(tmp_path, store, log_path):
    gw1 = datetime(2026, 8, 14, 17, 30, tzinfo=UTC)
    cal = GameweekCalendar(tuple(gw1 + timedelta(days=7 * i) for i in range(10)))
    # 2026-09-28 is after the GW7 deadline (2026-09-25) and before GW8's.
    f = _write(tmp_path / "a.csv", VALID)
    assert check_and_import(f, store, cal, log_path=log_path).gameweek == 7

    _write(f, _csv([_row(1, ts="2026-09-28 11:00:00+00:00")]))
    assert check_and_import(f, store, cal, gameweek_override=2, log_path=log_path).gameweek == 2


def test_override_beats_fallback_without_calendar(tmp_path, store, log_path):
    # Fallback alone would give max(starts) = 4.
    f = _write(tmp_path / "a.csv", VALID)
    out = check_and_import(f, store, None, gameweek_override=9, log_path=log_path)
    assert isinstance(out, Imported) and out.gameweek == 9
    assert [m.gameweek for m in store.all_snapshots()] == [9]


def _fallback_warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records
            if r.name == "app.importer" and r.levelno == logging.WARNING
            and "no gameweek calendar" in r.getMessage()]


def test_missing_calendar_logs_warning_on_import(tmp_path, store, log_path, caplog):
    f = _write(tmp_path / "a.csv", VALID)
    with caplog.at_level(logging.WARNING, logger="app.importer"):
        out = check_and_import(f, store, None, log_path=log_path)
    assert isinstance(out, Imported) and out.gameweek == 4
    warnings = _fallback_warnings(caplog)
    assert len(warnings) == 1 and "max(starts)=4" in warnings[0].getMessage()


def test_cli_missing_calendar_file_uses_fallback_and_warns(tmp_path, capsys, caplog):
    f = _write(tmp_path / "data.csv", VALID)
    db = tmp_path / "fpl.db"
    with caplog.at_level(logging.WARNING, logger="app.importer"):
        code = main(["--file", str(f), "--db", str(db),
                     "--calendar", str(tmp_path / "absent.json"),
                     "--log", str(tmp_path / "import.log")])
    assert code == 0
    assert "Imported" in capsys.readouterr().out
    assert len(_fallback_warnings(caplog)) == 1
    with SnapshotStore(db) as s:
        assert [m.gameweek for m in s.all_snapshots()] == [4]


@pytest.mark.parametrize("bad", [0, 39, -1])
def test_override_out_of_range_raises(tmp_path, store, bad):
    with pytest.raises(ValueError):
        check_and_import(tmp_path / "x.csv", store, None, gameweek_override=bad)


def test_unreadable_file_retries_then_gives_up_until_it_changes(tmp_path, store, log_path):
    f = tmp_path / "later.csv"
    outcomes = [check_and_import(f, store, None, log_path=log_path) for _ in range(MAX_READ_ATTEMPTS + 2)]
    assert all(isinstance(o, Retry) for o in outcomes)
    assert [o.attempts for o in outcomes[:MAX_READ_ATTEMPTS]] == [1, 2, 3]
    assert not outcomes[0].gave_up and outcomes[MAX_READ_ATTEMPTS - 1].gave_up
    assert all(o.gave_up for o in outcomes[MAX_READ_ATTEMPTS:])
    assert store.all_snapshots() == []

    _write(f, VALID)  # the file appears / changes: importing resumes
    assert isinstance(check_and_import(f, store, None, log_path=log_path), Imported)


def test_cli_imports_real_csv_with_gameweek_override(tmp_path, real_csv_path, capsys):
    csv_copy = tmp_path / "fpl_player_statistics.csv"
    shutil.copyfile(real_csv_path, csv_copy)
    db = tmp_path / "fpl.db"
    args = ["--file", str(csv_copy), "--gameweek", "5", "--db", str(db),
            "--calendar", str(tmp_path / "missing.json"), "--log", str(tmp_path / "import.log")]

    assert main(args) == 0
    assert "Imported" in capsys.readouterr().out
    with SnapshotStore(db) as s:
        snaps = s.all_snapshots()
        assert len(snaps) == 1 and snaps[0].gameweek == 5 and snaps[0].is_active
        names = {r.player_name for r in s.records_for(snaps[0].id).values()}
        assert "Pascal Groß" in names

    assert main(args) == 0
    assert "Unchanged" in capsys.readouterr().out


def test_cli_rejected_file_exits_nonzero(tmp_path, capsys):
    bad = _write(tmp_path / "bad.csv", _csv([_row(1, points="abc")]))
    code = main(["--file", str(bad), "--db", str(tmp_path / "fpl.db"),
                 "--calendar", str(tmp_path / "none.json"), "--log", str(tmp_path / "import.log")])
    assert code == 1
    assert "Rejected" in capsys.readouterr().out


def test_cli_reports_invalid_calendar(tmp_path, capsys):
    cal = tmp_path / "gameweeks.json"
    cal.write_text("{not json", encoding="utf-8")
    f = _write(tmp_path / "data.csv", VALID)
    code = main(["--file", str(f), "--db", str(tmp_path / "fpl.db"), "--calendar", str(cal)])
    assert code == 2
    assert "Invalid gameweek calendar" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Property 6 (task 4.5)
# ---------------------------------------------------------------------------

def _with_extracted_at(result: ParseResult, ts: datetime) -> ParseResult:
    """Copy of ``result`` with every row's ``extracted_at`` set to ``ts``."""
    return ParseResult(
        header=result.header,
        records=[
            PlayerRecord(player_id=r.player_id, values={**r.values, "extracted_at": ts})
            for r in result.records
        ],
    )


def _full_state(store: SnapshotStore):
    """Everything observable about stored snapshots (import_state excluded:
    the file hash legitimately tracks the last file seen)."""
    snaps = store.all_snapshots()
    return (
        snaps,
        store.active_snapshots(),
        store.data_version(),
        {m.id: (store.header_for(m.id), store.records_for(m.id)) for m in snaps},
    )


@st.composite
def _import_scenarios(draw):
    prior = draw(st.lists(parse_results(min_records=1, max_records=4), max_size=2))
    first = draw(parse_results(min_records=1, max_records=5))
    ts = first.records[0].extracted_at
    if draw(st.booleans()):
        second = first  # the very same file again -> Unchanged
    else:
        # Same extracted_at, different rows -> different hash -> Duplicate
        second = _with_extracted_at(draw(parse_results(min_records=1, max_records=5)), ts)
    calendar = draw(st.one_of(st.none(), calendars()))
    return prior, first, second, calendar


# Feature: fpl-player-insights, Property 6: Import is idempotent
@settings(max_examples=100, deadline=None,
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(_import_scenarios())
def test_property_import_is_idempotent(scenario):
    """**Validates: Requirements 2.3**"""
    prior, first, second, calendar = scenario
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        log = tmp_dir / "import.log"
        store = SnapshotStore(tmp_dir / "fpl.db")
        try:
            for i, result in enumerate(prior):
                f = _write(tmp_dir / f"prior{i}.csv", print_csv(result))
                assert isinstance(check_and_import(f, store, calendar, log_path=log),
                                  (Imported, Duplicate, Unchanged))

            f = _write(tmp_dir / "data.csv", print_csv(first))
            once = check_and_import(f, store, calendar, log_path=log)
            # Unchanged when a prior file had byte-identical content.
            assert isinstance(once, (Imported, Duplicate, Unchanged))
            after_once = _full_state(store)

            second_text = print_csv(second)
            _write(f, second_text)
            twice = check_and_import(f, store, calendar, log_path=log)
            if second_text == print_csv(first):
                assert twice == Unchanged()
            else:
                assert isinstance(twice, Duplicate)
            assert _full_state(store) == after_once
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Property 7 (task 4.6)
# ---------------------------------------------------------------------------

def _float_like(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True


# Strings no numeric cell accepts. Anything float() takes ("nan", "inf",
# "1_000", non-ASCII digits) is excluded to stay on the safe side; control
# chars are excluded because the csv module can't round-trip a bare "\r"/NUL.
_non_numeric_strings = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=20
).filter(lambda s: s.strip() != "" and not _float_like(s))


@st.composite
def _invalid_files(draw) -> str:
    """Dataset_File text made invalid by exactly one kind of mutation."""
    kind = draw(st.sampled_from(["missing_columns", "bad_cell", "mixed_extracted_at"]))
    if kind == "missing_columns":
        result = draw(parse_results(min_records=0, max_records=5))
        dropped = set(draw(st.lists(st.sampled_from(REQUIRED_COLUMNS), min_size=1, unique=True)))
        header = [c for c in result.header if c not in dropped]
        return print_csv(ParseResult(header=header, records=result.records))

    if kind == "bad_cell":
        result = draw(parse_results(min_records=1, max_records=5))
        row = draw(st.integers(min_value=0, max_value=len(result.records) - 1))
        column = draw(st.sampled_from([c for c in result.header if c in NUMERIC_COLUMNS]))
        bad = draw(_non_numeric_strings)
        records = list(result.records)
        target = records[row]
        records[row] = PlayerRecord(player_id=target.player_id,
                                    values={**target.values, column: bad})
        return print_csv(ParseResult(header=result.header, records=records))

    result = draw(parse_results(min_records=2, max_records=5))
    base = canonical_utc(result.records[0].extracted_at)
    other = draw(extracted_ats().filter(lambda ts: canonical_utc(ts) != base))
    rows = draw(st.lists(st.integers(min_value=1, max_value=len(result.records) - 1),
                         min_size=1, unique=True))
    records = [
        PlayerRecord(player_id=r.player_id, values={**r.values, "extracted_at": other})
        if i in rows else r
        for i, r in enumerate(result.records)
    ]
    return print_csv(ParseResult(header=result.header, records=records))


# Feature: fpl-player-insights, Property 7: Invalid files never change the store
@settings(max_examples=100, deadline=None,
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(prior=st.lists(parse_results(min_records=1, max_records=4), max_size=2),
       invalid=_invalid_files(),
       calendar=st.one_of(st.none(), calendars()))
def test_property_invalid_files_never_change_the_store(prior, invalid, calendar):
    """**Validates: Requirements 2.4**"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        log = tmp_dir / "import.log"
        store = SnapshotStore(tmp_dir / "fpl.db")
        try:
            prior_texts = set()
            for i, result in enumerate(prior):
                text = print_csv(result)
                prior_texts.add(text)
                f = _write(tmp_dir / f"prior{i}.csv", text)
                assert isinstance(check_and_import(f, store, calendar, log_path=log),
                                  (Imported, Duplicate, Unchanged))
            # Prior files are valid, the invalid one can't be byte-identical,
            # so the SHA-256 skip can't turn the attempt into Unchanged.
            assert invalid not in prior_texts
            before = _full_state(store)

            bad = _write(tmp_dir / "bad.csv", invalid)
            outcome = check_and_import(bad, store, calendar, log_path=log)
            assert isinstance(outcome, Rejected), outcome
            assert _full_state(store) == before
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Property 8 (task 4.7)
# ---------------------------------------------------------------------------

@st.composite
def _retention_scenarios(draw):
    """Imports with distinct extracted_at, gameweeks drawn from a small pool
    (so gameweeks repeat), in a random order (so older snapshots are often
    imported after newer ones for the same gameweek)."""
    n = draw(st.integers(min_value=1, max_value=6))
    stamps = draw(st.lists(extracted_ats(), min_size=n, max_size=n, unique_by=canonical_utc))
    pool = draw(st.lists(st.integers(min_value=1, max_value=38), min_size=1, max_size=3,
                         unique=True))
    imports = [
        (_with_extracted_at(draw(parse_results(min_records=1, max_records=3)), ts),
         draw(st.sampled_from(pool)))
        for ts in stamps
    ]
    return draw(st.permutations(imports))


# Feature: fpl-player-insights, Property 8: Snapshot retention and active selection
@settings(max_examples=100, deadline=None,
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(_retention_scenarios())
def test_property_snapshot_retention_and_active_selection(imports):
    """**Validates: Requirements 2.5, 2.6**"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        log = tmp_dir / "import.log"
        store = SnapshotStore(tmp_dir / "fpl.db")
        try:
            latest_by_gw: dict[int, str] = {}
            for i, (result, gw) in enumerate(imports):
                f = _write(tmp_dir / f"data{i}.csv", print_csv(result))
                outcome = check_and_import(f, store, None, gameweek_override=gw, log_path=log)
                assert isinstance(outcome, Imported), outcome
                assert outcome.gameweek == gw
                key = canonical_utc(result.records[0].extracted_at)
                latest_by_gw[gw] = max(latest_by_gw.get(gw, key), key)

            # Req 2.6: every imported snapshot is retained.
            stored = store.all_snapshots()
            assert len(stored) == len(imports)
            assert {canonical_utc(m.extracted_at) for m in stored} == {
                canonical_utc(r.records[0].extracted_at) for r, _ in imports
            }

            # Req 2.5: exactly one active per imported gameweek, the latest one;
            # no active snapshot for gameweeks never imported.
            active = store.active_snapshots()
            assert [m.gameweek for m in active] == sorted(latest_by_gw)
            for m in active:
                assert m.is_active
                assert canonical_utc(m.extracted_at) == latest_by_gw[m.gameweek]
            assert sum(m.is_active for m in stored) == len(latest_by_gw)
        finally:
            store.close()
