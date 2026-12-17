"""End-to-end user journey over the real dataset (task 13.2).

One module-scoped app (temp DB, tmp copy of the real CSV, real ``static/``
dir, no gameweek calendar) walked through startup, UI, search, player
detail, predictions and one poll tick that imports a newer snapshot.

Req 2.1, 3.3, 4.1, 5.1, 8.1, 9.4.
"""
from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.csv_io import ParseResult, PlayerRecord, parse_csv, print_csv
from app.importer import Imported
from app.main import (
    MAX_POLL_INTERVAL_SECONDS,
    POLL_INTERVAL_SECONDS,
    Settings,
    create_app,
)

ROOT = Path(__file__).resolve().parent.parent
REAL_CSV = ROOT / "fpl_player_statistics.csv"
STATIC_DIR = ROOT / "static"
REAL_TS_ISO = "2026-09-28T14:56:10.205677+00:00"
GROSS = "Pascal Groß"
STATIC_ASSETS = ("/app.js", "/comparison.js", "/format.js", "/styles.css",
                 "/vendor/chart.umd.js")


@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    """``(client, settings)`` for one app whose lifespan runs for the module."""
    if not REAL_CSV.exists():
        pytest.skip("fpl_player_statistics.csv not found in workspace root")
    tmp = tmp_path_factory.mktemp("integration")
    settings = Settings(
        csv_path=tmp / "fpl_player_statistics.csv",
        db_path=tmp / "data" / "fpl.db",
        calendar_path=tmp / "config" / "gameweeks.json",  # never created
        log_path=tmp / "logs" / "import.log",
        static_dir=STATIC_DIR,
        # The maximum allowed interval: the background poller won't fire
        # during the test, so the test drives the one poll tick itself.
        poll_interval=MAX_POLL_INTERVAL_SECONDS,
    )
    settings.csv_path.write_bytes(REAL_CSV.read_bytes())
    # The context manager runs the lifespan (startup import + poller) and on
    # exit cancels the poller and closes the store, releasing the SQLite
    # file before tmp cleanup on Windows.
    with TestClient(create_app(settings)) as client:
        yield client, settings


def _newer_snapshot(real: ParseResult, gross_id: int) -> str:
    """The real CSV one week later, with Groß having played one more match.

    Groß gains 6 points (event_points 6), 90 minutes and one start. Without a
    calendar and with a non-empty store, the importer assigns the gameweek
    from max(starts) (``importer.assign_gameweek``). The real file's
    max(starts) is 5, so bumping Groß's starts to 6 makes the fallback yield
    gameweek 6; otherwise the new snapshot would replace GW5 instead.
    """
    records = []
    for rec in real.records:
        values = dict(rec.values)
        values["extracted_at"] = rec.extracted_at + timedelta(days=7)
        if rec.player_id == gross_id:
            values["total_points"] = rec.total_points + 6
            values["event_points"] = 6
            values["minutes"] = rec.minutes + 90
            values["starts"] = rec.starts + 1
        records.append(PlayerRecord(player_id=rec.player_id, values=values))
    return print_csv(ParseResult(header=real.header, records=records))


def _gross_id(client: TestClient) -> int:
    resp = client.get("/api/players/search", params={"q": "gross"})
    assert resp.status_code == 200
    ids = [h["player_id"] for h in resp.json()["results"] if h["player_name"] == GROSS]
    assert len(ids) == 1, resp.json()["results"]
    return ids[0]


def _chunks(client: TestClient, player_id: int) -> list[dict]:
    resp = client.get(f"/api/players/{player_id}")
    assert resp.status_code == 200
    return resp.json()["weekly"]


def test_user_journey(journey):
    client, settings = journey
    real = parse_csv(REAL_CSV.read_text(encoding="utf-8-sig"))

    # 1. Startup: first run without a calendar imports the real CSV as GW5.
    meta = client.get("/api/meta").json()
    assert meta["latest_gameweek"] == 5
    assert meta["latest_extracted_at"] == REAL_TS_ISO

    # 2. The UI is served from static/ at "/".
    root = client.get("/")
    assert root.status_code == 200
    assert "text/html" in root.headers["content-type"]
    assert root.content == (STATIC_DIR / "index.html").read_bytes()
    for asset in STATIC_ASSETS:
        assert client.get(asset).status_code == 200, asset

    # 3. Accent-insensitive search (Req 4.1).
    gross_id = _gross_id(client)

    # 4. Player detail: one combined GW1-5 chunk (Req 5.1).
    [chunk] = _chunks(client, gross_id)
    assert chunk["type"] == "chunk"
    assert chunk["label"] == "GW1\u20135 combined"
    assert (chunk["start_gw"], chunk["end_gw"]) == (1, 5)
    assert chunk["points"] == 47

    # 5. Predictions for 5 players within 10 s (Req 8.1).
    ids = [gross_id] + [r.player_id for r in real.records if r.player_id != gross_id][:4]
    assert len(set(ids)) == 5
    started = time.perf_counter()
    resp = client.post("/api/predictions", json={"player_ids": ids, "horizon": 6})
    elapsed = time.perf_counter() - started
    assert resp.status_code == 200
    assert elapsed < 10
    body = resp.json()
    assert [p["player_id"] for p in body["predictions"]] == ids
    for pred in body["predictions"]:
        assert "error" not in pred, pred
        assert [g["gameweek"] for g in pred["gameweeks"]] == list(range(6, 12))
        assert pred["data_version"] == body["data_version"] == meta["data_version"]
    old_prediction_version = body["data_version"]

    # 6. A newer snapshot lands on disk; run ONE poll tick. service.import_csv()
    #    is exactly what _poll_loop runs each tick (Req 2.1).
    settings.csv_path.write_text(_newer_snapshot(real, gross_id), encoding="utf-8",
                                 newline="")
    outcome = client.app.state.service.import_csv()
    assert isinstance(outcome, Imported), outcome
    assert outcome.gameweek == 6

    # 7. Freshness changes and old predictions are recognisably stale (Req 3.3, 9.4).
    after = client.get("/api/meta").json()
    assert after["data_version"] != meta["data_version"]
    assert after["latest_extracted_at"] == "2026-10-05T14:56:10.205677+00:00"
    assert after["latest_gameweek"] == 6
    assert old_prediction_version != after["data_version"]

    combined, gw6 = _chunks(client, gross_id)
    assert (combined["label"], combined["points"]) == ("GW1\u20135 combined", 47)
    assert (gw6["type"], gw6["label"], gw6["points"]) == ("chunk", "GW6", 6)
    assert gw6["minutes"] == 90
    assert not combined["event_points_mismatch"]
    assert not gw6["event_points_mismatch"]

    # 8. Poll interval never exceeds 5 minutes (Req 2.1).
    assert 0 < POLL_INTERVAL_SECONDS <= 300
    assert MAX_POLL_INTERVAL_SECONDS == 300
    assert settings.poll_interval <= 300
    assert client.app.state.service.settings.poll_interval <= 300
