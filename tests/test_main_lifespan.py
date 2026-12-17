"""Lifespan tests for app.main (task 13.1): startup import, poller, static mount.

Req 2.1, 2.2, 2.3, 3.3.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import (
    INITIAL_GAMEWEEK_FALLBACK,
    MAX_POLL_INTERVAL_SECONDS,
    POLL_INTERVAL_SECONDS,
    Settings,
    create_app,
)

REAL_TS = "2026-09-28 14:56:10.205677+00:00"
LATER_TS = "2026-10-05 10:00:00.000000+00:00"
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        csv_path=tmp_path / "fpl_player_statistics.csv",
        db_path=tmp_path / "data" / "fpl.db",
        calendar_path=tmp_path / "config" / "gameweeks.json",  # absent
        log_path=tmp_path / "logs" / "import.log",
        static_dir=tmp_path / "static",
    )
    values.update(overrides)
    return Settings(**values)


def test_poll_interval_is_within_five_minutes():
    assert 0 < POLL_INTERVAL_SECONDS <= 300
    assert MAX_POLL_INTERVAL_SECONDS == 300
    assert Settings().poll_interval <= 300
    for bad in (0, -1, 301):
        with pytest.raises(ValueError):
            Settings(poll_interval=bad)


def test_startup_imports_real_csv_as_gw5_without_calendar(tmp_path, real_csv_path):
    settings = _settings(tmp_path)
    settings.csv_path.write_bytes(real_csv_path.read_bytes())
    with TestClient(create_app(settings)) as client:
        meta = client.get("/api/meta").json()
        assert meta["latest_gameweek"] == INITIAL_GAMEWEEK_FALLBACK == 5
        assert meta["latest_extracted_at"] == "2026-09-28T14:56:10.205677+00:00"
        hits = client.get("/api/players/search", params={"q": "gross"}).json()["results"]
        pid = next(h["player_id"] for h in hits if h["player_name"] == "Pascal Groß")
        [chunk] = client.get(f"/api/players/{pid}").json()["weekly"]
        assert chunk["label"] == "GW1\u20135 combined"

    # Restart: the store is no longer empty and the file is unchanged.
    with TestClient(create_app(settings)) as client:
        service = client.app.state.service
        assert service.initial_gameweek_override() is None
        assert len(service.store.all_snapshots()) == 1


def test_no_override_when_calendar_file_exists(tmp_path):
    settings = _settings(tmp_path)
    settings.calendar_path.parent.mkdir(parents=True)
    settings.calendar_path.write_text("{}", encoding="utf-8")
    with TestClient(create_app(settings)) as client:
        assert client.app.state.service.initial_gameweek_override() is None


def test_startup_with_missing_csv_still_serves_meta(tmp_path):
    settings = _settings(tmp_path)
    assert not settings.csv_path.exists()
    with TestClient(create_app(settings)) as client:
        resp = client.get("/api/meta")
        assert resp.status_code == 200
        assert resp.json()["latest_gameweek"] is None


def test_startup_with_invalid_csv_still_starts(tmp_path):
    settings = _settings(tmp_path)
    settings.csv_path.write_text("not,a,valid,header\n1,2,3,4\n", encoding="utf-8")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/meta").json()["latest_gameweek"] is None


def test_root_serves_index_and_api_is_not_shadowed(tmp_path):
    settings = _settings(tmp_path, static_dir=STATIC_DIR)
    with TestClient(create_app(settings)) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "text/html" in root.headers["content-type"]
        assert root.content == (STATIC_DIR / "index.html").read_bytes()
        assert client.get("/app.js").status_code == 200
        assert client.get("/no-such-file.txt").status_code == 404

        meta = client.get("/api/meta")
        assert meta.status_code == 200 and "data_version" in meta.json()
        assert client.get("/api/players/999999").json() == {
            "detail": "Player 999999 not found"}


def test_missing_static_dir_does_not_break_api(tmp_path):
    settings = _settings(tmp_path)  # static dir absent
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/meta").status_code == 200
        assert client.get("/").status_code == 404


def test_poller_imports_a_new_file_and_changes_data_version(tmp_path, real_csv_path):
    settings = _settings(tmp_path, poll_interval=0.05)
    settings.csv_path.write_bytes(real_csv_path.read_bytes())
    with TestClient(create_app(settings)) as client:
        before = client.get("/api/meta").json()
        assert before["latest_gameweek"] == 5

        text = real_csv_path.read_text(encoding="utf-8-sig")
        assert REAL_TS in text
        settings.csv_path.write_text(text.replace(REAL_TS, LATER_TS), encoding="utf-8")

        deadline = time.monotonic() + 10
        after = before
        while time.monotonic() < deadline:
            after = client.get("/api/meta").json()
            if after["data_version"] != before["data_version"]:
                break
            time.sleep(0.05)
        assert after["data_version"] != before["data_version"]
        assert after["latest_extracted_at"] == "2026-10-05T10:00:00+00:00"
