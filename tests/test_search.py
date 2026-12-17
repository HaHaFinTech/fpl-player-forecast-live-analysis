"""Unit tests for app.search (task 7.1)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from app.csv_io import PlayerRecord, parse_csv
from app.search import SearchHit, SearchIndex, normalise, search
from app.store import SnapshotMeta, SnapshotStore

UTC = timezone.utc


def _p(pid, name, first=None, second=None, club="Brighton", pos="MID", cost=65):
    values = {"player_id": pid, "player_name": name, "first_name": first,
              "second_name": second, "club_name": club, "position_name": pos,
              "now_cost": cost}
    return PlayerRecord(player_id=pid, values=values)


PLAYERS = [
    _p(1, "Groß", "Pascal", "Groß", "Brighton", "MID", 65),
    _p(2, "Ødegaard", "Martin", "Ødegaard", "Arsenal", "MID", 85),
    _p(3, "Đurić", "Luka", "Đurić", "Arsenal", "FWD", 50),
    _p(4, "Vušković", "Mario", "Vušković", "Spurs", "DEF", 45),
    _p(5, "Tarkowski", "James", "Tarkowski", "Everton", "DEF", 55),
    _p(6, "Gross-Smith", "Ann", "Gross-Smith", "Everton", "GKP", 40),
    _p(7, "Ágross", "Béla", "Ágross", "Spurs", "FWD", 60),
]


def _ids(hits):
    return [h.player_id for h in hits]


@pytest.mark.parametrize("raw, expected", [
    ("Ødegaard", "odegaard"), ("Groß", "gross"), ("GROSS", "gross"),
    ("ẞ", "ss"), ("Đurić", "duric"), ("Łukasz", "lukasz"), ("Æsir", "aesir"),
    ("Œuvre", "oeuvre"), ("ıi", "ii"), ("Þór", "thor"), ("Ðan", "dan"),
    ("İlkay", "ilkay"), ("Vušković", "vuskovic"), ("gróß", "gross"),
])
def test_normalise(raw, expected):
    assert normalise(raw) == expected


def test_normalise_idempotent_on_examples():
    for raw in ["Ødegaard", "Groß", "İlkay", "ǿ", "ℌ", "ﬁ"]:
        once = normalise(raw)
        assert normalise(once) == once


@pytest.mark.parametrize("query, pid", [
    ("odegaard", 2), ("ØDEGAARD", 2), ("martin", 2),
    ("gross", 1), ("GROSS", 1), ("gróß", 1), ("Groß", 1), ("pascal", 1),
    ("duric", 3), ("vuskovic", 4),
])
def test_case_and_accent_insensitive(query, pid):
    assert pid in _ids(search(query, PLAYERS))


@pytest.mark.parametrize("query", ["", " ", "g", "  g  ", "ø", "\u0301g"])
def test_short_queries_return_nothing(query):
    assert search(query, PLAYERS) == []


def test_query_trimmed():
    assert _ids(search("  tark  ", PLAYERS)) == [5]


def test_ordering_is_deterministic():
    # 1 (Groß) and 6 (Gross-Smith) are name prefixes; 7 (Ágross) is mid-word.
    assert _ids(search("gross", PLAYERS)) == [1, 6, 7]
    assert _ids(search("gross", list(reversed(PLAYERS)))) == [1, 6, 7]


def test_ties_broken_by_player_id():
    twins = [_p(9, "Smith"), _p(8, "Smith")]
    assert _ids(search("smith", twins)) == [8, 9]


def test_filters_and_between_or_within():
    hits = search("ar", PLAYERS)  # Ødegaard/Martin, Mario, Tarkowski
    assert set(_ids(hits)) == {2, 4, 5}
    assert set(_ids(search("ar", PLAYERS, club={"Arsenal", "Spurs"}))) == {2, 4}
    assert set(_ids(search("ar", PLAYERS, position={"DEF"}))) == {4, 5}
    assert _ids(search("ar", PLAYERS, club={"Arsenal", "Spurs"},
                       position={"DEF"})) == [4]
    assert search("ar", PLAYERS, club={"Arsenal"}, position={"DEF"}) == []
    # None / empty set means no filter
    assert search("ar", PLAYERS, club=set(), position=None) == hits
    # exact comparison
    assert search("ar", PLAYERS, club={"arsenal"}) == []


def test_hit_fields():
    [hit] = search("odegaard", PLAYERS)
    assert hit == SearchHit(player_id=2, player_name="Ødegaard", club_name="Arsenal",
                            position_name="MID", now_cost=85)
    with pytest.raises(AttributeError):
        hit.player_name = "x"  # frozen


def test_limit():
    many = [_p(i, f"Player {i:03d}") for i in range(50)]
    assert len(search("player", many)) == 20
    assert _ids(search("player", many, limit=3)) == [0, 1, 2]
    assert search("player", many, limit=0) == []


def test_missing_first_and_second_names():
    p = _p(1, "Solo")
    del p.values["first_name"], p.values["second_name"]
    assert _ids(search("sol", [p])) == [1]


def test_index_matches_module_search():
    index = SearchIndex.build(PLAYERS, "v1")
    assert index.data_version == "v1"
    assert len(index) == len(PLAYERS)
    cases = [("gross", None, None), ("ar", {"Arsenal"}, None),
             ("ar", None, {"DEF", "MID"}), ("x", None, None), ("odegaard", None, None)]
    for q, club, pos in cases:
        for limit in (1, 20):
            assert index.search(q, club, pos, limit) == search(q, PLAYERS, club, pos, limit)
    assert index.clubs() == ["Arsenal", "Brighton", "Everton", "Spurs"]
    assert index.positions() == ["DEF", "FWD", "GKP", "MID"]


def _meta(ts, gw):
    return SnapshotMeta(id=None, extracted_at=ts, gameweek=gw, imported_at=ts,
                        source_sha256="x")


def _with_ts(rec: PlayerRecord, ts) -> PlayerRecord:
    return PlayerRecord(player_id=rec.player_id,
                        values={**rec.values, "extracted_at": ts})


def test_from_store_uses_latest_active_snapshot(tmp_path):
    t5 = datetime(2026, 9, 28, tzinfo=UTC)
    t6 = t5 + timedelta(days=7)
    with SnapshotStore(tmp_path / "fpl.db") as store:
        empty = SearchIndex.from_store(store)
        assert len(empty) == 0 and empty.search("gross") == []
        store.add_snapshot(_meta(t5, 5), [_with_ts(p, t5) for p in PLAYERS])
        store.add_snapshot(_meta(t6, 6), [_with_ts(PLAYERS[1], t6)])
        index = SearchIndex.from_store(store)
        assert index.data_version == store.data_version()
        assert _ids(index.search("odegaard")) == [2]
        assert index.search("gross") == []  # not in the latest snapshot


_REAL_RECORDS: dict = {}


def _real_records(path):
    if path not in _REAL_RECORDS:
        _REAL_RECORDS[path] = parse_csv(path.read_text(encoding="utf-8-sig")).records
    return _REAL_RECORDS[path]


def _best_time(fn, runs=5):
    best = float("inf")
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - start)
    return best


def test_real_csv_accent_insensitive_matches(real_csv_path):
    records = _real_records(real_csv_path)
    index = SearchIndex.build(records, "real")
    hits = index.search("gross", limit=1000)
    assert "Pascal Groß" in [h.player_name for h in hits]
    assert hits == search("gross", records, limit=1000)

    # Ødegaard: only asserted if the dataset contains him (by normalised name).
    odegaard_ids = {
        r.player_id for r in records
        if any("odegaard" in normalise(t or "")
               for t in (r.get("player_name"), r.first_name, r.second_name))
    }
    if odegaard_ids:
        assert {h.player_id for h in index.search("odegaard", limit=1000)} == odegaard_ids
        assert {h.player_id for h in index.search("ØDEGAARD", limit=1000)} == odegaard_ids


@pytest.mark.parametrize("query", ["g", " ", "", "ø"])
def test_real_csv_short_queries_return_nothing(real_csv_path, query):
    records = _real_records(real_csv_path)
    assert SearchIndex.build(records, "real").search(query) == []
    assert search(query, records) == []


def test_real_csv_search_is_fast(real_csv_path):
    records = _real_records(real_csv_path)
    index = SearchIndex.build(records, "real")
    assert _best_time(lambda: index.search("gross")) < 0.3
    assert _best_time(lambda: index.search("an")) < 0.3  # broad query, many hits
    assert _best_time(lambda: search("gross", records)) < 0.3


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------
import unicodedata  # noqa: E402

from hypothesis import assume, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from app.search import FOLD  # noqa: E402

# Small alphabet with case variants, accents, fold-table letters and word
# separators, so generated queries match generated names often.
_NAME_ALPHABET = "aAoOsSlLeEøØßłŁéÉóđæ -'"
_CLUB_POOL = ["Arsenal", "Brighton", "Everton", "Spurs"]
_POSITION_POOL = ["GKP", "DEF", "MID", "FWD"]
_SEPARATORS = " -'’."

_names = st.text(alphabet=_NAME_ALPHABET, min_size=0, max_size=8)


@st.composite
def _search_players(draw):
    ids = draw(st.lists(st.integers(1, 10_000), unique=True, max_size=12))
    players = []
    for pid in ids:
        players.append(_p(
            pid,
            draw(_names),
            draw(st.none() | _names),
            draw(st.none() | _names),
            draw(st.sampled_from(_CLUB_POOL)),
            draw(st.sampled_from(_POSITION_POOL)),
            draw(st.none() | st.integers(35, 150)),
        ))
    return players


@st.composite
def _search_cases(draw):
    players = draw(_search_players())
    texts = [t for p in players
             for t in (p.get("player_name"), p.first_name, p.second_name) if t]
    if texts and draw(st.booleans()):
        text = draw(st.sampled_from(texts))
        i = draw(st.integers(0, len(text)))
        j = draw(st.integers(i, len(text)))
        query = text[i:j]
    else:
        query = draw(st.text(alphabet=_NAME_ALPHABET, max_size=4))
    if draw(st.booleans()):
        query = f"  {query} "  # queries are trimmed
    filter_sets = lambda pool: st.none() | st.sets(st.sampled_from(pool), max_size=3)
    club = draw(filter_sets(_CLUB_POOL + ["Nowhere"]))
    position = draw(filter_sets(_POSITION_POOL))
    limit = draw(st.sampled_from([20]) | st.integers(0, 5))
    return players, query, club, position, limit


def _reference_search(query, players, club, position, limit):
    """Independent model of Player_Search matching, filtering, order and limit."""
    q = normalise(query.strip()).strip()
    if len(q) < 2:
        return []
    rows = []
    for p in players:
        name = p.get("player_name") or ""
        club_name = p.get("club_name") or ""
        position_name = p.get("position_name") or ""
        # AND between filters, OR within each; None / empty = no filter.
        if club and club_name not in club:
            continue
        if position and position_name not in position:
            continue
        fields = [normalise(t) for t in (name, p.first_name or "", p.second_name or "")]
        # Every occurrence of q in every field, scored: 0 prefix, 1 word start, 2 other.
        scores = [
            0 if k == 0 else (1 if f[k - 1] in _SEPARATORS else 2)
            for f in fields
            for k in range(len(f) - len(q) + 1)
            if f[k:k + len(q)] == q
        ]
        if not scores:
            continue
        hit = SearchHit(player_id=p.player_id, player_name=name, club_name=club_name,
                        position_name=position_name, now_cost=p.now_cost)
        rows.append(((min(scores), fields[0], p.player_id), hit))
    rows.sort(key=lambda r: r[0])
    return [hit for _, hit in rows][:max(limit, 0)]


# Feature: fpl-player-insights, Property 12: Search matches a reference model
@settings(max_examples=100)
@given(_search_cases())
def test_search_matches_reference_model(case):
    """**Validates: Requirements 4.1, 4.3, 4.4**"""
    players, query, club, position, limit = case
    expected = _reference_search(query, players, club, position, limit)
    assert search(query, players, club, position, limit) == expected
    assert SearchIndex.build(players, "v").search(query, club, position, limit) == expected
    by_id = {p.player_id: p for p in players}
    for hit in expected:
        p = by_id[hit.player_id]
        assert (hit.player_name, hit.club_name, hit.position_name, hit.now_cost) == (
            p.get("player_name"), p.get("club_name"), p.get("position_name"), p.now_cost)


# Letters only (no separators), precomposed accented forms and fold-table
# letters, so normalise() maps each character independently and any
# character-boundary substring of a name normalises to a substring of the
# normalised name.
_LETTERS = "aAbBdDeEiIlLnNoOsSuU" "éÉóÓüÜñçøØßłŁđĐæÆœı"
_COMBINING_MARKS = "\u0301\u0300\u0308\u0302\u030c\u0327"
_ADD_FOLD = {"o": "ø", "O": "Ø", "d": "đ", "D": "Đ", "l": "ł", "L": "Ł"}


def _strip_accents(s: str) -> str:
    """Remove combining marks and replace fold-table letters by their ASCII form."""
    decomposed = unicodedata.normalize("NFKD", s)
    out = []
    for c in decomposed:
        if unicodedata.combining(c):
            continue
        folded = FOLD.get(c.lower())
        if folded is None:
            out.append(c)
        else:
            out.append(folded.upper() if c.isupper() else folded)
    return "".join(out)


def _add_accents(data, s: str) -> str:
    """Add combining marks to ASCII letters, or swap in fold-table letters."""
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if s[i:i + 2] == "ss" and data.draw(st.booleans()):
            out.append("ß")
            i += 2
            continue
        choice = data.draw(st.sampled_from(["keep", "mark", "fold"])) \
            if c.isascii() and c.isalpha() else "keep"
        if choice == "fold" and c in _ADD_FOLD:
            out.append(_ADD_FOLD[c])
        elif choice == "mark":
            out.append(c + data.draw(st.sampled_from(_COMBINING_MARKS)))
        else:
            out.append(c)
        i += 1
    result = "".join(out)
    if data.draw(st.booleans()):
        result = unicodedata.normalize("NFC", result)  # precomposed form, e.g. "é"
    return result


# Feature: fpl-player-insights, Property 13: Search is case- and accent-insensitive
@settings(max_examples=100)
@given(name=st.text(alphabet=_LETTERS, min_size=2, max_size=10), data=st.data())
def test_search_is_case_and_accent_insensitive(name, data):
    """**Validates: Requirements 4.2**"""
    i = data.draw(st.integers(0, len(name) - 1))
    j = data.draw(st.integers(i + 1, len(name)))
    q = name[i:j]
    assume(len(normalise(q)) >= 2)
    transform = data.draw(st.sampled_from(["upper", "lower", "strip", "add"]))
    if transform == "upper":
        variant = q.upper()
    elif transform == "lower":
        variant = q.lower()
    elif transform == "strip":
        variant = _strip_accents(q)
    else:
        variant = _add_accents(data, _strip_accents(q) if data.draw(st.booleans()) else q)
    # Generator sanity: the variant denotes the same letters as q.
    assert normalise(variant) == normalise(q)
    assert normalise(q) in normalise(name)

    player = _p(1, name)
    assert _ids(search(variant, [player], limit=1000)) == [1]
    assert _ids(SearchIndex.build([player], "v").search(variant, limit=1000)) == [1]
