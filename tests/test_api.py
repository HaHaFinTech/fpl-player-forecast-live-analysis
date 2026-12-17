"""HTTP API tests with FastAPI's TestClient (tasks 10.2-10.5).

Req 3.1-3.3, 4.1, 4.3, 4.5, 4.6, 5.1, 6.1-6.4, 8.1, 8.2, 8.9, 9.2, 9.4.
"""
from __future__ import annotations

import csv
import io
import re
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.csv_io import parse_csv
from app.importer import Imported, check_and_import
from app.main import Settings, create_app
from app.predict import MODEL_VERSION
from app.store import SnapshotStore

REAL_TS = "2026-09-28 14:56:10.205677+00:00"
LATER_TS = "2026-10-05 10:00:00.000000+00:00"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        csv_path=tmp_path / "fpl_player_statistics.csv",
        db_path=tmp_path / "data" / "fpl.db",
        calendar_path=tmp_path / "config" / "gameweeks.json",  # absent
        log_path=tmp_path / "logs" / "import.log",
        static_dir=tmp_path / "static",
    )


def _import(settings: Settings, source: Path, gameweek: int) -> None:
    with SnapshotStore(settings.db_path) as store:
        out = check_and_import(source, store, None, gameweek, log_path=settings.log_path)
    assert isinstance(out, Imported), out


@pytest.fixture
def empty_client(tmp_path: Path):
    with TestClient(create_app(_settings(tmp_path))) as c:
        yield c


@pytest.fixture
def real_settings(tmp_path: Path, real_csv_path: Path) -> Settings:
    settings = _settings(tmp_path)
    settings.csv_path.write_bytes(real_csv_path.read_bytes())
    _import(settings, settings.csv_path, 5)
    return settings


@pytest.fixture
def client(real_settings: Settings):
    with TestClient(create_app(real_settings)) as c:
        yield c


def _gross_id(client: TestClient) -> int:
    hits = client.get("/api/players/search", params={"q": "gross"}).json()["results"]
    return next(h["player_id"] for h in hits if h["player_name"] == "Pascal Groß")


def test_meta_on_empty_store(empty_client):
    body = empty_client.get("/api/meta").json()
    assert body["latest_extracted_at"] is None
    assert body["latest_gameweek"] is None
    assert isinstance(body["data_version"], str)


def test_meta_after_import(client):
    body = client.get("/api/meta").json()
    assert body["latest_gameweek"] == 5
    assert body["latest_extracted_at"] == "2026-09-28T14:56:10.205677+00:00"
    assert datetime.fromisoformat(body["latest_extracted_at"]).tzinfo is not None
    assert body["data_version"]


def test_search_gross_finds_gross_with_filter_lists(client):
    body = client.get("/api/players/search", params={"q": "gross"}).json()
    names = [h["player_name"] for h in body["results"]]
    assert "Pascal Groß" in names
    hit = body["results"][names.index("Pascal Groß")]
    assert set(hit) == {"player_id", "player_name", "club_name", "position_name", "now_cost"}
    assert hit["club_name"] in body["clubs"]
    assert hit["position_name"] in body["positions"]

    filtered = client.get(
        "/api/players/search",
        params=[("q", "gross"), ("club", hit["club_name"]), ("position", hit["position_name"])],
    ).json()["results"]
    assert hit in filtered
    assert all(h["club_name"] == hit["club_name"] for h in filtered)


def test_search_no_match_and_query_too_long(client):
    body = client.get("/api/players/search", params={"q": "zzzzqqqq"}).json()
    assert body["results"] == []
    assert body["clubs"]  # filters still available
    assert client.get("/api/players/search", params={"q": "x" * 101}).status_code == 422


def test_search_repeatable_filters_are_ored_within_and_anded_between(client):
    body = client.get("/api/players/search", params={"q": "an", "limit": 50}).json()
    assert body["query"] == "an"
    assert body["positions"] == sorted(set(body["positions"]))
    two_clubs = body["clubs"][:2]
    pos = body["positions"][0]
    resp = client.get(
        "/api/players/search",
        params=[("q", "an"), ("club", two_clubs[0]), ("club", two_clubs[1]),
                ("position", pos), ("limit", 50)],
    )
    assert resp.status_code == 200
    hits = resp.json()["results"]
    assert hits
    assert {h["club_name"] for h in hits} <= set(two_clubs)
    assert all(h["position_name"] == pos for h in hits)


@pytest.mark.parametrize("q", ["", "a", " g "])
def test_search_short_query_returns_empty_list(client, q):
    resp = client.get("/api/players/search", params={"q": q})
    assert resp.status_code == 200
    body = resp.json()
    assert body["results"] == []
    assert body["clubs"] and body["positions"]


def test_search_limit_bounds(client):
    hits = client.get("/api/players/search", params={"q": "an", "limit": 3}).json()["results"]
    assert len(hits) == 3
    assert len(client.get("/api/players/search", params={"q": "an"}).json()["results"]) == 20
    for bad in (0, 51):
        assert client.get("/api/players/search", params={"q": "an", "limit": bad}).status_code == 422


def test_search_on_empty_store(empty_client):
    body = empty_client.get("/api/players/search", params={"q": "gross"}).json()
    assert body == {"query": "gross", "results": [], "clubs": [], "positions": []}


def _real_records(settings: Settings):
    return parse_csv(settings.csv_path.read_text(encoding="utf-8-sig")).records


def test_player_detail_for_gross(client):
    pid = _gross_id(client)
    resp = client.get(f"/api/players/{pid}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["player"]["player_id"] == pid
    assert body["player"]["player_name"] == "Pascal Groß"
    assert set(body["player"]) == {"player_id", "player_name", "first_name", "second_name",
                                   "club_name", "position_name", "now_cost"}
    assert body["latest_gameweek"] == 5
    assert body["based_on_extracted_at"] == "2026-09-28T14:56:10.205677+00:00"
    assert body["overall"]["total_points"] == 47
    assert set(body["overall"]) == {
        "total_points", "minutes", "goals_scored", "assists", "clean_sheets", "bonus",
        "expected_goals", "expected_assists", "form", "now_cost", "selected_by_percent"}
    assert body["averages"]["points"] == "9.40"  # 47 / 5 appearances
    assert set(body["averages"]) == {"points", "minutes", "goals_scored", "assists", "bonus"}
    assert isinstance(body["news"], str)
    [chunk] = body["weekly"]
    assert chunk["type"] == "chunk"
    assert chunk["label"] == "GW1\u20135 combined"
    assert (chunk["start_gw"], chunk["end_gw"], chunk["points"]) == (1, 5, 47)
    assert chunk["appearances"] == 5
    assert chunk["event_points_mismatch"] is False


def test_player_detail_includes_news(client, real_settings):
    rec = next(r for r in _real_records(real_settings) if r.news)
    body = client.get(f"/api/players/{rec.player_id}").json()
    assert body["news"] == rec.news


def test_player_detail_averages_null_for_zero_minutes(client, real_settings):
    rec = next(r for r in _real_records(real_settings) if not r.get("minutes"))
    body = client.get(f"/api/players/{rec.player_id}").json()
    assert body["averages"] is None  # "not available" (Req 6.3)
    assert body["weekly"][0]["appearances"] == 0


def test_player_absent_from_later_snapshot_shows_no_data(client, real_settings, tmp_path):
    gross = _gross_id(client)
    text = real_settings.csv_path.read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    pid_col = rows[0].index("player_id")
    ts_col = rows[0].index("extracted_at")
    kept = [rows[0]] + [r for r in rows[1:] if r and int(r[pid_col]) != gross]
    for r in kept[1:]:
        r[ts_col] = LATER_TS
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerows(kept)
    later = tmp_path / "later.csv"
    later.write_text(out.getvalue(), encoding="utf-8", newline="")

    assert isinstance(client.app.state.service.import_csv(later, gameweek_override=6), Imported)
    body = client.get(f"/api/players/{gross}").json()
    assert body["weekly"][0]["label"] == "GW1\u20135 combined"
    assert body["weekly"][1] == {"type": "no_data", "gameweek": 6, "label": "GW6"}
    assert body["latest_gameweek"] == 6
    assert body["overall"]["total_points"] == 47  # latest present record


def test_unknown_player_is_404(client):
    resp = client.get("/api/players/999999")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Player 999999 not found"


def test_player_detail_on_empty_store_is_404_and_bad_id_is_422(empty_client):
    assert empty_client.get("/api/players/1").status_code == 404
    assert empty_client.get("/api/players/abc").status_code == 422


def test_predictions_for_five_players(client):
    # `client` is a fresh app per test, so the prediction/history caches are
    # cold and the timing measures real work (Req 8.1).
    ids = [h["player_id"] for h in
           client.get("/api/players/search", params={"q": "an"}).json()["results"][:5]]
    assert len(ids) == 5
    start = time.perf_counter()
    resp = client.post("/api/predictions", json={"player_ids": ids, "horizon": 6})
    elapsed = time.perf_counter() - start
    assert resp.status_code == 200
    assert elapsed < 10
    body = resp.json()
    assert body["based_on_extracted_at"] == "2026-09-28T14:56:10.205677+00:00"
    assert [p["player_id"] for p in body["predictions"]] == ids
    for p in body["predictions"]:
        assert "error" not in p
        assert [g["gameweek"] for g in p["gameweeks"]] == list(range(6, 12))
        assert {"model_version", "low_confidence", "based_on_extracted_at", "data_version"} <= set(p)
        assert p["data_version"] == body["data_version"]


@pytest.mark.parametrize("payload", [
    {"player_ids": [], "horizon": 3},
    {"player_ids": [1, 2, 3, 4, 5, 6], "horizon": 3},
    {"player_ids": [1, 1], "horizon": 3},
    {"player_ids": [1], "horizon": 0},
    {"player_ids": [1], "horizon": 21},
])
def test_invalid_prediction_requests_are_422(client, payload):
    assert client.post("/api/predictions", json=payload).status_code == 422


def test_unknown_player_gets_per_player_error(client):
    pid = _gross_id(client)
    body = client.post("/api/predictions", json={"player_ids": [pid, 999999], "horizon": 2}).json()
    ok, bad = body["predictions"]
    assert ok["player_id"] == pid and "error" not in ok
    assert bad == {"player_id": 999999, "error": "Player 999999 not found"}


@pytest.mark.parametrize("payload", [
    {"player_ids": [1], "horizon": "3"},
    {"player_ids": [1], "horizon": 3.0},
    {"player_ids": [1], "horizon": True},
    {"player_ids": ["1"], "horizon": 3},
    {"player_ids": [True], "horizon": 3},
    {"player_ids": [1]},
    {"horizon": 3},
])
def test_non_integer_or_missing_prediction_fields_are_422(client, payload):
    assert client.post("/api/predictions", json=payload).status_code == 422


def test_prediction_values_are_2dp_strings_with_ordered_bounds(client):
    pid = _gross_id(client)
    body = client.post("/api/predictions", json={"player_ids": [pid], "horizon": 20}).json()
    [p] = body["predictions"]
    assert p["model_version"] == MODEL_VERSION
    assert isinstance(p["low_confidence"], bool)
    assert p["based_on_extracted_at"] == "2026-09-28T14:56:10.205677+00:00"
    assert p["horizon"] == 20
    assert [g["gameweek"] for g in p["gameweeks"]] == list(range(6, 26))
    two_dp = re.compile(r"^\d+\.\d{2}$")
    total = Decimal(0)
    for g in p["gameweeks"]:
        for key in ("predicted", "lower", "upper"):
            assert isinstance(g[key], str) and two_dp.match(g[key]), g
        lower, pred, upper = (Decimal(g[k]) for k in ("lower", "predicted", "upper"))
        assert 0 <= lower <= pred <= upper
        total += pred
    assert two_dp.match(p["total"])
    assert Decimal(p["total"]) == total


def test_mixed_success_and_unknown_ids_preserve_request_order(client):
    ids = [h["player_id"] for h in
           client.get("/api/players/search", params={"q": "an"}).json()["results"][:2]]
    order = [999998, ids[0], 999999, ids[1]]
    resp = client.post("/api/predictions", json={"player_ids": order, "horizon": 1})
    assert resp.status_code == 200
    entries = resp.json()["predictions"]
    assert [e["player_id"] for e in entries] == order
    assert ["error" in e for e in entries] == [True, False, True, False]


def test_season_complete_is_422(tmp_path, real_csv_path):
    settings = _settings(tmp_path)
    settings.csv_path.write_bytes(real_csv_path.read_bytes())
    _import(settings, settings.csv_path, 38)
    with TestClient(create_app(settings)) as c:
        pid = _gross_id(c)
        resp = c.post("/api/predictions", json={"player_ids": [pid], "horizon": 3})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "season complete"


def test_data_version_changes_after_second_import(client, real_settings, tmp_path):
    before = client.get("/api/meta").json()
    second = tmp_path / "second.csv"
    text = real_settings.csv_path.read_text(encoding="utf-8-sig")
    assert REAL_TS in text
    second.write_text(text.replace(REAL_TS, LATER_TS), encoding="utf-8")

    # Import through the running app's service so the store handle is shared.
    service = client.app.state.service
    assert isinstance(service.import_csv(second, gameweek_override=6), Imported)

    after = client.get("/api/meta").json()
    assert after["data_version"] != before["data_version"]
    assert after["latest_gameweek"] == 6
    pid = _gross_id(client)
    weekly = client.get(f"/api/players/{pid}").json()["weekly"]
    assert [w["label"] for w in weekly] == ["GW1\u20135 combined", "GW6"]


def test_model_failure_for_one_player_does_not_block_others(client, monkeypatch):
    import app.main as main_mod

    ids = [h["player_id"] for h in
           client.get("/api/players/search", params={"q": "an"}).json()["results"][:3]]
    bad = ids[1]
    real_predict = main_mod.predict

    def flaky(player_id, *args, **kwargs):
        if player_id == bad:
            raise RuntimeError("boom")
        return real_predict(player_id, *args, **kwargs)

    monkeypatch.setattr(main_mod, "predict", flaky)
    resp = client.post("/api/predictions", json={"player_ids": ids, "horizon": 2})
    assert resp.status_code == 200
    entries = resp.json()["predictions"]
    assert [e["player_id"] for e in entries] == ids
    assert entries[1] == {"player_id": bad, "error": "Prediction failed"}
    assert all("error" not in e and e["gameweeks"] for e in (entries[0], entries[2]))


def test_predictions_go_out_of_date_and_cache_refreshes_after_import(
        client, real_settings, tmp_path):
    pid = _gross_id(client)
    req = {"player_ids": [pid], "horizon": 3}
    [old] = client.post("/api/predictions", json=req).json()["predictions"]
    assert old["data_version"] == client.get("/api/meta").json()["data_version"]

    second = tmp_path / "second.csv"
    text = real_settings.csv_path.read_text(encoding="utf-8-sig")
    second.write_text(text.replace(REAL_TS, LATER_TS), encoding="utf-8")
    assert isinstance(client.app.state.service.import_csv(second, gameweek_override=6), Imported)

    # The UI compares these to mark the old prediction "Out of date" (Req 9.4).
    meta = client.get("/api/meta").json()
    assert old["data_version"] != meta["data_version"]

    # A new request must not be served from the stale cache.
    [new] = client.post("/api/predictions", json=req).json()["predictions"]
    assert new["data_version"] == meta["data_version"]
    assert new["based_on_extracted_at"] == "2026-10-05T10:00:00+00:00"
    assert [g["gameweek"] for g in new["gameweeks"]] == [7, 8, 9]
