"""Unit tests for the Prediction_Engine model (task 8.1)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.csv_io import PlayerRecord
from app.predict import MODEL_VERSION, Prediction, SeasonComplete, availability, predict
from app.stats import PlayerHistory, WeeklyChunk, overall_stats, weekly_chunks
from app.store import SnapshotMeta

BASE = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _meta(gw: int) -> SnapshotMeta:
    ts = BASE + timedelta(days=7 * gw)
    return SnapshotMeta(id=gw, extracted_at=ts, gameweek=gw, imported_at=ts,
                        source_sha256="x", is_active=True)


def _rec(pid: int = 1, **stats) -> PlayerRecord:
    values = {"player_id": pid, "player_name": "Test", "position_name": "MID",
              "total_points": 0, "event_points": 0, "minutes": 0, "goals_scored": 0,
              "assists": 0, "clean_sheets": 0, "bonus": 0, "expected_goals": 0.0,
              "expected_assists": 0.0, "starts": 0, "form": 0.0, "news": "",
              "points_per_game": 0.0}
    values.update(stats)
    return PlayerRecord(player_id=pid, values=values)


def _history(*snaps: tuple[int, PlayerRecord]) -> PlayerHistory:
    """Build a PlayerHistory from (gameweek, record) pairs without a store."""
    active = [(_meta(gw), {rec.player_id: rec}) for gw, rec in snaps]
    timeline = weekly_chunks(1, active)
    chunks = [c for c in timeline if isinstance(c, WeeklyChunk)]
    latest_gw, latest_rec = max(snaps, key=lambda s: s[0])
    return PlayerHistory(player_id=1, timeline=timeline, chunks=chunks,
                         latest_record=latest_rec, latest_gameweek=latest_gw,
                         based_on_extracted_at=_meta(latest_gw).extracted_at,
                         overall=overall_stats(latest_rec), averages=None)


GROSS = _rec(position_name="MID", total_points=47, minutes=450, starts=5, form=11.2,
             points_per_game=9.4, expected_goals=1.77, expected_assists=0.86,
             clean_sheets=3, bonus=9, goals_scored=2, assists=3, event_points=14)


def _gross(news: str = "", gw: int = 5) -> PlayerHistory:
    return _history((gw, _rec(**{**GROSS.values, "news": news})))


def _check_bounds(pred: Prediction) -> None:
    for g in pred.gameweeks:
        assert Decimal(0) <= g.lower <= g.predicted <= g.upper
        for v in (g.predicted, g.lower, g.upper):
            assert v == v.quantize(Decimal("0.01"))
    assert pred.total == sum((g.predicted for g in pred.gameweeks), Decimal(0))


def test_horizon_lists_consecutive_gameweeks():
    pred = predict(1, 4, _gross())
    assert [g.gameweek for g in pred.gameweeks] == [6, 7, 8, 9]
    assert pred.horizon == 4 and pred.model_version == MODEL_VERSION
    _check_bounds(pred)


def test_horizon_truncated_at_gw38():
    pred = predict(1, 20, _gross(gw=35))
    assert [g.gameweek for g in pred.gameweeks] == [36, 37, 38]


def test_season_complete_raises():
    with pytest.raises(SeasonComplete):
        predict(1, 1, _gross(gw=38))


@pytest.mark.parametrize("horizon", [0, 21, -1, True, 2.0])
def test_invalid_horizon_rejected(horizon):
    with pytest.raises(ValueError):
        predict(1, horizon, _gross())


def test_gross_baseline_is_reasonable():
    pred = predict(1, 6, _gross(), data_version="v1")
    first = pred.gameweeks[0].predicted
    assert Decimal(2) < first < Decimal(12)
    assert pred.low_confidence is False
    assert pred.data_version == "v1"
    assert pred.to_dict()["total"] == str(pred.total)
    assert pred.to_dict()["gameweeks"][0]["predicted"] == str(first)


def test_deterministic():
    h = _history((5, GROSS), (6, _rec(**{**GROSS.values, "total_points": 55,
                                         "minutes": 540, "starts": 6})))
    assert predict(1, 20, h) == predict(1, 20, h)


def test_edge_histories_keep_bounds_ordered():
    zero_minutes = _history((3, _rec(form=None, starts=None, minutes=0)))
    negative = _history((5, GROSS), (6, _rec(**{**GROSS.values, "total_points": 44,
                                                "bonus": 7, "minutes": 450,
                                                "expected_goals": 1.5})))
    weird = _history((4, _rec(position_name="XYZ", form=None, total_points=None,
                              minutes=None, news=None, expected_goals=None)))
    gk = _history((5, _rec(position_name="GKP", total_points=20, minutes=450,
                           starts=5, clean_sheets=2, points_per_game=4.0)))
    for h in (zero_minutes, negative, weird, gk):
        for horizon in (1, 7, 20):
            _check_bounds(predict(1, horizon, h))
    assert all(g.predicted == 0 for g in predict(1, 5, zero_minutes).gameweeks)


@pytest.mark.parametrize("news", [
    "Knee injury - Expected back 12 Oct",
    "Suspended until 10 Oct",
    "Hamstring injury - 25% chance of playing",
    "Ruled out for the season",
])
def test_news_never_increases_prediction(news):
    base = predict(1, 6, _gross())
    hurt = predict(1, 6, _gross(news))
    for b, h in zip(base.gameweeks, hurt.gameweeks):
        assert h.predicted <= b.predicted
    assert hurt.gameweeks[0].predicted < base.gameweeks[0].predicted
    _check_bounds(hurt)


def test_ruled_out_is_zero_for_first_two_gameweeks():
    pred = predict(1, 4, _gross("Ruled out"))
    assert [g.predicted for g in pred.gameweeks[:2]] == [Decimal("0.00")] * 2
    assert pred.gameweeks[3].predicted > 0


def test_left_the_club_is_all_zero():
    pred = predict(1, 10, _gross("Has left the club"))
    assert all(g.predicted == 0 for g in pred.gameweeks)
    assert pred.total == Decimal("0.00")


def test_chance_availability_recovers():
    assert availability("25% chance of playing", 1) == 0.25
    assert availability("25% chance of playing", 4) == 1.0
    assert availability("250% chance", 1) == 1.0  # clamped to 100
    assert availability("", 1) == 1.0
    assert availability(None, 1) == 1.0


def test_low_confidence_flag():
    assert predict(1, 3, _history((2, _rec(minutes=180, starts=2)))).low_confidence is True
    assert predict(1, 3, _history((3, _rec(minutes=270, starts=3)))).low_confidence is False
    # Absent from GW1: the GW2 record is diffed against zero, so the chunk
    # covers GW1..2 (2 gameweeks) -> still low confidence.
    late = _history((1, _rec(pid=2)), (2, _rec(minutes=90, starts=1)))
    assert late.chunks[0].start_gw == 1 and predict(1, 3, late).low_confidence is True


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from app.predict import LAST_GAMEWEEK, MAX_HORIZON, MIN_HORIZON  # noqa: E402
from tests.strategies import player_histories  # noqa: E402


# Feature: fpl-player-insights, Property 16: Prediction covers the requested horizon
@settings(max_examples=100)
@given(history=player_histories(max_latest_gameweek=LAST_GAMEWEEK),
       horizon=st.integers(min_value=MIN_HORIZON, max_value=MAX_HORIZON))
def test_property_16_prediction_covers_requested_horizon(history, horizon):
    """**Validates: Requirements 8.2**"""
    g = history.latest_gameweek
    if g >= LAST_GAMEWEEK:
        # No gameweeks remain: the request is rejected (clarification 10).
        with pytest.raises(SeasonComplete):
            predict(history.player_id, horizon, history)
        return
    pred = predict(history.player_id, horizon, history)
    expected = list(range(g + 1, min(g + horizon, LAST_GAMEWEEK) + 1))
    assert [gp.gameweek for gp in pred.gameweeks] == expected
    # ``horizon`` echoes the request even when gameweeks are truncated at GW38.
    assert pred.horizon == horizon
    assert pred.player_id == history.player_id


# Feature: fpl-player-insights, Property 17: Prediction total equals the sum of per-gameweek values
@settings(max_examples=100)
@given(history=player_histories(),
       horizon=st.integers(min_value=MIN_HORIZON, max_value=MAX_HORIZON))
def test_property_17_total_equals_sum_of_gameweeks(history, horizon):
    """**Validates: Requirements 8.3**"""
    pred = predict(history.player_id, horizon, history)
    assert pred.total == sum((g.predicted for g in pred.gameweeks), Decimal(0))
    # The equality also survives serialisation to 2-dp strings.
    payload = pred.to_dict()
    values = [payload["total"]] + [g["predicted"] for g in payload["gameweeks"]]
    for v in values:
        assert Decimal(v).as_tuple().exponent == -2, v
    assert Decimal(payload["total"]) == sum(
        (Decimal(g["predicted"]) for g in payload["gameweeks"]), Decimal(0))


# Feature: fpl-player-insights, Property 18: Prediction bounds are ordered and non-negative
@settings(max_examples=100)
@given(history=player_histories(),
       horizon=st.integers(min_value=MIN_HORIZON, max_value=MAX_HORIZON))
def test_property_18_bounds_ordered_and_non_negative(history, horizon):
    """**Validates: Requirements 8.4, 8.5**"""
    pred = predict(history.player_id, horizon, history)
    assert pred.gameweeks
    for g in pred.gameweeks:
        assert Decimal(0) <= g.lower <= g.predicted <= g.upper, g
        for v in (g.predicted, g.lower, g.upper):
            assert v.as_tuple().exponent == -2, v


from app.stats import player_history  # noqa: E402
from app.store import SnapshotStore  # noqa: E402
from tests.strategies import sequence_player_ids, snapshot_sequences  # noqa: E402
from hypothesis import HealthCheck, assume  # noqa: E402


def _history_from_store(sequence, order, player_id):
    """Insert ``sequence`` into a fresh store in ``order`` and rebuild the
    player's history from what the store returns."""
    store = SnapshotStore(":memory:")
    try:
        for i in order:
            meta, records = sequence[i]
            store.add_snapshot(meta, list(records.values()))
        return player_history(store, player_id)
    finally:
        store.close()


# Feature: fpl-player-insights, Property 19: Predictions are deterministic
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(data=st.data(),
       history=player_histories(),
       sequence=snapshot_sequences(),
       horizon=st.integers(min_value=MIN_HORIZON, max_value=MAX_HORIZON))
def test_property_19_predictions_are_deterministic(data, history, sequence, horizon):
    """**Validates: Requirements 8.7**"""
    # 1. Same history object, called twice.
    first = predict(history.player_id, horizon, history, data_version="v")
    second = predict(history.player_id, horizon, history, data_version="v")
    assert first == second
    assert first.to_dict() == second.to_dict()

    # 2. History rebuilt from stores filled in different insertion orders.
    ids = sequence_player_ids(sequence)
    assume(ids)
    player_id = data.draw(st.sampled_from(ids), label="player_id")
    order = list(range(len(sequence)))
    shuffled = data.draw(st.permutations(order), label="insertion_order")
    h_orig = _history_from_store(sequence, order, player_id)
    h_shuf = _history_from_store(sequence, shuffled, player_id)
    assert h_orig is not None and h_shuf is not None
    if h_orig.latest_gameweek >= LAST_GAMEWEEK:
        with pytest.raises(SeasonComplete):
            predict(player_id, horizon, h_shuf)
        return
    p_orig = predict(player_id, horizon, h_orig, data_version="v")
    p_shuf = predict(player_id, horizon, h_shuf, data_version="v")
    assert p_orig == p_shuf
    assert p_orig.to_dict() == p_shuf.to_dict()


from app.predict import UNAVAILABLE_KEYWORDS  # noqa: E402
from tests.strategies import unavailability_news, with_news  # noqa: E402

# Surrounding text without digits or '%', so it can't add another "NN% chance".
_SAFE_TEXT = st.text(alphabet="abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ-.,",
                     max_size=15)


@st.composite
def _embedded_unavailability(draw) -> str:
    """A ruled-out keyword or "NN% chance" (NN < 100) inside random text."""
    core = draw(st.one_of(
        st.sampled_from(UNAVAILABLE_KEYWORDS),
        st.integers(min_value=0, max_value=99).map(lambda nn: f"{nn}% chance of playing"),
    ))
    return f"{draw(_SAFE_TEXT)} {core} {draw(_SAFE_TEXT)}"


# Feature: fpl-player-insights, Property 20: Unavailability never increases the forecast
@settings(max_examples=100)
@given(history=player_histories(),
       news=st.one_of(unavailability_news(), _embedded_unavailability()),
       horizon=st.integers(min_value=MIN_HORIZON, max_value=MAX_HORIZON))
def test_property_20_unavailability_never_increases_forecast(history, news, horizon):
    """**Validates: Requirements 8.6**"""
    base_history = with_news(history, "")
    hurt_history = with_news(history, news)
    base = predict(history.player_id, horizon, base_history)
    hurt = predict(history.player_id, horizon, hurt_history)
    assert [g.gameweek for g in hurt.gameweeks] == [g.gameweek for g in base.gameweeks]
    for b, h in zip(base.gameweeks, hurt.gameweeks):
        assert h.predicted <= b.predicted, (news, b, h)
    assert hurt.total <= base.total


import dataclasses  # noqa: E402

from app.predict import LOW_CONFIDENCE_GWS  # noqa: E402

# Small caps on the latest gameweek make covered < 3 common; the full range
# keeps long histories (and gap-shortened ones) in the mix.
_LOW_CONF_HISTORIES = st.one_of(
    st.integers(min_value=1, max_value=4).flatmap(
        lambda cap: player_histories(max_latest_gameweek=cap)),
    player_histories(),
)


# Feature: fpl-player-insights, Property 21: Low-confidence flag matches history length
@settings(max_examples=100)
@given(history=_LOW_CONF_HISTORIES,
       horizon=st.integers(min_value=MIN_HORIZON, max_value=MAX_HORIZON),
       drop_chunks=st.booleans())
def test_property_21_low_confidence_matches_history_length(history, horizon, drop_chunks):
    """**Validates: Requirements 8.8**"""
    if drop_chunks:
        # A player with no present chunks at all (covered = 0).
        history = dataclasses.replace(history, chunks=[])
    covered = sum(c.end_gw - c.start_gw + 1 for c in history.chunks
                  if isinstance(c, WeeklyChunk))
    pred = predict(history.player_id, horizon, history)
    assert pred.low_confidence is (covered < LOW_CONFIDENCE_GWS), covered
    assert LOW_CONFIDENCE_GWS == 3
