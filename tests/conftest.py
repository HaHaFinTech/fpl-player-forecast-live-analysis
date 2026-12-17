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
REAL_CSV = ROOT / "fpl_player_statistics.csv"


@pytest.fixture
def real_csv_path() -> Path:
    """Path to the real dataset file in the workspace root."""
    if not REAL_CSV.exists():
        pytest.skip("fpl_player_statistics.csv not found in workspace root")
    return REAL_CSV
