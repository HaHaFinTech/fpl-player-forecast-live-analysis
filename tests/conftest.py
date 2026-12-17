"""Shared pytest fixtures for FPL Player Insights."""
import os
from pathlib import Path

import pytest
from hypothesis import settings

# Hypothesis profiles. "dev" (default) keeps local runs fast; "ci" meets the
# spec's >=100 iterations per property test. Select with HYPOTHESIS_PROFILE.
settings.register_profile("dev", max_examples=10, deadline=None)
settings.register_profile("ci", max_examples=100, deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))

# Workspace root (parent of the tests/ directory).
ROOT = Path(__file__).resolve().parent.parent
# A frozen copy of the original GW5 extract (2026-09-28). The workspace-root
# fpl_player_statistics.csv is replaced by `py -m app.fetch_fpl`, so tests use
# this fixture to keep their expected values stable.
REAL_CSV = ROOT / "tests" / "fixtures" / "fpl_player_statistics_gw5.csv"


@pytest.fixture
def real_csv_path() -> Path:
    """Path to the frozen real GW5 dataset file."""
    if not REAL_CSV.exists():
        pytest.skip(f"{REAL_CSV} not found")
    return REAL_CSV
