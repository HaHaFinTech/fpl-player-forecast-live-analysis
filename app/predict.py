"""Prediction_Engine: deterministic, fixture-agnostic points forecast.

``predict`` is a pure function of its inputs: no I/O, no clock, no RNG.
Float arithmetic is used for the model itself (identical inputs give
bit-identical floats); every per-gameweek value is then converted to
integer centi-points with round-half-even before assembly, so

* ``total`` is exactly the sum of the per-gameweek ``predicted`` values
  (Req 8.3), and
* ``0 <= lower <= predicted <= upper`` holds by construction (Req 8.4, 8.5):
  ``lower_c = max(0, pred_c - band_c)`` and ``upper_c = pred_c + band_c``
  with ``pred_c >= 0`` and ``band_c >= 0``.

Model steps (design "Prediction_Engine" 1–8):

1. Per-gameweek point series: each chunk spreads ``points / length`` evenly
   over the gameweeks it covers.
2. Form rate F: exponentially weighted mean (weight ``0.7 ** age``), blended
   with FPL ``form`` as ``0.7·F + 0.3·form`` when ``form`` is known.
3. Underlying rate U per appearance from xG, xA, clean sheets, appearance
   points and bonus, using position-specific FPL scoring.
4. Play probability from starts (plus a partial credit for sub appearances)
   over the gameweeks elapsed.
5. Availability a_g from ``news``.
6. ``rate_g = a_g · p_play · (w_g·F' + (1 − w_g)·U)`` with
   ``w_g = w0 · 0.85^(g−1)``, ``w0 = min(1, n_resolved / 6) · 0.6``.
7. 80% band from the series standard deviation (position floor), widening
   5% per gameweek ahead and scaled by availability.
8. Integer centi-point conversion (half-even); ``total = sum``.

Fixtures and opponent strength aren't in the CSV, so the model is
fixture-agnostic (design clarification 11).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from app.stats import PlayerHistory, WeeklyChunk

MODEL_VERSION = "1.0.0"

LAST_GAMEWEEK = 38
MIN_HORIZON = 1
MAX_HORIZON = 20

# --- FPL scoring constants -------------------------------------------------
# Source: fantasy.premierleague.com/help/rules. TODO: confirm against the
# 2026/27 rules before release (defensive-contribution points not modelled).
GOAL_POINTS = {"GK": 10, "DEF": 6, "MID": 5, "FWD": 4}
ASSIST_POINTS = 3
CLEAN_SHEET_POINTS = {"GK": 4, "DEF": 4, "MID": 1, "FWD": 0}
APPEARANCE_POINTS_LONG = 2  # 60+ minutes
APPEARANCE_POINTS_SHORT = 1  # under 60 minutes
LONG_APPEARANCE_MINUTES = 60

# --- Model constants -------------------------------------------------------
FORM_DECAY = 0.7  # weight 0.7 ** age in the form mean
FPL_FORM_WEIGHT = 0.3  # F = 0.7·F + 0.3·form
SUB_APPEARANCE_CREDIT = 0.5  # sub appearances count half towards p_play
FORM_WEIGHT_MAX = 0.6  # w0 = min(1, n_resolved / 6) · 0.6
FORM_WEIGHT_FULL_GWS = 6
FORM_WEIGHT_DECAY = 0.85  # w_g = w0 · 0.85^(g−1)
SD_FLOOR = {"GK": 2.0, "DEF": 2.0, "MID": 2.5, "FWD": 2.5}
SD_GROWTH = 0.05  # sd_g = sd · (1 + 0.05·(g−1))
BAND_Z = 1.28  # ~80% two-sided band
LOW_CONFIDENCE_GWS = 3
DEFAULT_POSITION = "MID"
POSITION_ALIASES = {"GK": "GK", "GKP": "GK", "DEF": "DEF", "MID": "MID", "FWD": "FWD"}

# --- News-based availability ----------------------------------------------
LEFT_CLUB_KEYWORDS = ("left the club", "loan", "transferred")
UNAVAILABLE_KEYWORDS = ("suspended", "injur", "unknown return", "ruled out")
UNAVAILABLE_PROFILE = (0.0, 0.0, 0.5)  # g = 1, 2, 3; then 1.0
CHANCE_RECOVERY_GWS = 3  # NN% at g=1, linear to 1.0 by g=4
_CHANCE_RE = re.compile(r"(\d{1,3})\s*%\s*chance", re.IGNORECASE)

_CENTI = Decimal("0.01")


class SeasonComplete(ValueError):
    """No gameweeks remain after the latest gameweek (clarification 10)."""


@dataclass(frozen=True)
class GameweekPrediction:
    gameweek: int
    predicted: Decimal
    lower: Decimal
    upper: Decimal

    def to_dict(self) -> dict[str, Any]:
        return {"gameweek": self.gameweek, "predicted": str(self.predicted),
                "lower": str(self.lower), "upper": str(self.upper)}


@dataclass(frozen=True)
class Prediction:
    player_id: int
    horizon: int  # as requested; ``gameweeks`` may be truncated at GW38
    gameweeks: list[GameweekPrediction]
    total: Decimal
    based_on_extracted_at: datetime
    data_version: str
    model_version: str
    low_confidence: bool
    method: str = "statistical"  # "claude" when app.llm_predict produced it
    reasoning: str = ""  # Claude's short explanation; "" for the statistical model

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form with 2-dp strings (API payload)."""
        return {
            "player_id": self.player_id,
            "horizon": self.horizon,
            "total": str(self.total),
            "low_confidence": self.low_confidence,
            "based_on_extracted_at": self.based_on_extracted_at.isoformat(),
            "data_version": self.data_version,
            "model_version": self.model_version,
            "method": self.method,
            "reasoning": self.reasoning,
            "gameweeks": [g.to_dict() for g in self.gameweeks],
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _f(value: object) -> float:
    """Finite float for a numeric value; None, text, bool, NaN/inf -> 0.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    x = float(value)
    return x if math.isfinite(x) else 0.0


def _opt(value: object) -> float | None:
    """Like ``_f`` but keeps "unknown" as None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    x = float(value)
    return x if math.isfinite(x) else None


def _position(value: object) -> str:
    key = value.strip().upper() if isinstance(value, str) else ""
    return POSITION_ALIASES.get(key, DEFAULT_POSITION)


def _to_centi(x: float) -> int:
    """Non-negative float -> integer centi-points, round half-even.

    ``Decimal(float)`` is exact, and rounding is monotonic, so a smaller
    input never yields a larger result.
    """
    if not math.isfinite(x) or x <= 0:
        return 0
    return int(Decimal(x).scaleb(2).to_integral_value(rounding=ROUND_HALF_EVEN))


def _from_centi(c: int) -> Decimal:
    return (Decimal(c) / 100).quantize(_CENTI)


def point_series(chunks: list[WeeklyChunk]) -> list[float]:
    """Step 1: per-gameweek points, oldest first (chunks spread evenly)."""
    series: list[float] = []
    for chunk in sorted(chunks, key=lambda c: (c.start_gw, c.end_gw)):
        length = chunk.length
        if length <= 0:
            continue
        per_gw = _f(chunk.points) / length
        series.extend([per_gw] * length)
    return series


def availability(news: object, g: int) -> float:
    """Step 5: availability in [0, 1] for the g-th future gameweek (1-based)."""
    text = news.strip().lower() if isinstance(news, str) else ""
    if not text:
        return 1.0
    if any(k in text for k in LEFT_CLUB_KEYWORDS):
        return 0.0
    match = _CHANCE_RE.search(text)
    if match:
        p = min(100, max(0, int(match.group(1)))) / 100
        if g > CHANCE_RECOVERY_GWS:
            return 1.0
        return min(1.0, p + (1.0 - p) * (g - 1) / CHANCE_RECOVERY_GWS)
    if any(k in text for k in UNAVAILABLE_KEYWORDS):
        return UNAVAILABLE_PROFILE[g - 1] if g <= len(UNAVAILABLE_PROFILE) else 1.0
    return 1.0


def _form_rate(series: list[float], fpl_form: float | None) -> float:
    """Step 2: exponentially weighted mean blended with FPL ``form``."""
    if series:
        weights = [FORM_DECAY ** age for age in range(len(series))]
        recent_first = list(reversed(series))
        rate = sum(w * x for w, x in zip(weights, recent_first)) / sum(weights)
        if fpl_form is not None:
            rate = (1 - FPL_FORM_WEIGHT) * rate + FPL_FORM_WEIGHT * fpl_form
        return rate
    return fpl_form if fpl_form is not None else 0.0


def _underlying_rate(history: PlayerHistory, position: str, appearances: int) -> float:
    """Step 3: expected points per appearance from underlying stats."""
    if appearances <= 0:
        return 0.0
    overall = history.overall
    per_app = lambda v: max(0.0, _f(v)) / appearances  # noqa: E731
    minutes_per_app = per_app(overall.minutes)
    appearance_pts = (APPEARANCE_POINTS_LONG if minutes_per_app >= LONG_APPEARANCE_MINUTES
                      else APPEARANCE_POINTS_SHORT)
    cs_rate = min(1.0, per_app(overall.clean_sheets))
    return (per_app(overall.expected_goals) * GOAL_POINTS[position]
            + per_app(overall.expected_assists) * ASSIST_POINTS
            + cs_rate * CLEAN_SHEET_POINTS[position]
            + appearance_pts
            + per_app(overall.bonus))


def _play_probability(starts: float, appearances: int, elapsed: int) -> float:
    """Step 4: starts over gameweeks elapsed, plus partial sub credit."""
    if elapsed <= 0:
        return 0.0
    starts = max(0.0, starts)
    subs = max(0.0, appearances - starts)
    p = (starts + SUB_APPEARANCE_CREDIT * subs) / elapsed
    return min(1.0, max(0.0, p))


def _std(series: list[float]) -> float:
    if len(series) < 2:
        return 0.0
    mean = sum(series) / len(series)
    return math.sqrt(sum((x - mean) ** 2 for x in series) / len(series))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def predict(player_id: int, horizon: int, history: PlayerHistory,
            data_version: str = "") -> Prediction:
    """Forecast points for GW G+1..min(G+horizon, 38), G = latest gameweek.

    Raises ValueError for a horizon outside 1..20 and SeasonComplete when no
    gameweeks remain.
    """
    if isinstance(horizon, bool) or not isinstance(horizon, int) \
            or not MIN_HORIZON <= horizon <= MAX_HORIZON:
        raise ValueError(f"horizon must be an integer from {MIN_HORIZON} to {MAX_HORIZON}")
    latest = history.latest_gameweek
    gameweeks = list(range(latest + 1, min(latest + horizon, LAST_GAMEWEEK) + 1))
    if not gameweeks:
        raise SeasonComplete(f"no gameweeks remain after GW{latest}")

    record = history.latest_record
    position = _position(record.get("position_name"))
    chunks = sorted(history.chunks, key=lambda c: (c.start_gw, c.end_gw))
    covered = sum(max(0, c.length) for c in chunks)
    appearances = sum(max(0, c.appearances) for c in chunks)
    n_resolved = sum(1 for c in chunks if c.length == 1)

    series = point_series(chunks)
    form_rate = _form_rate(series, _opt(record.get("form")))
    underlying = _underlying_rate(history, position, appearances)
    p_play = _play_probability(_f(record.get("starts")), appearances, covered)
    form_per_app = form_rate / p_play if p_play > 0 else 0.0
    w0 = min(1.0, n_resolved / FORM_WEIGHT_FULL_GWS) * FORM_WEIGHT_MAX
    sd = max(_std(series), SD_FLOOR[position])
    news = record.get("news")

    out: list[GameweekPrediction] = []
    total_c = 0
    for g, gw in enumerate(gameweeks, start=1):
        a_g = availability(news, g)
        w_g = w0 * FORM_WEIGHT_DECAY ** (g - 1)
        rate = a_g * p_play * (w_g * form_per_app + (1 - w_g) * underlying)
        rate = max(0.0, rate)
        band = max(0.0, a_g * BAND_Z * sd * (1 + SD_GROWTH * (g - 1)))
        pred_c = _to_centi(rate)
        band_c = _to_centi(band)
        lower_c = max(0, pred_c - band_c)
        upper_c = pred_c + band_c
        total_c += pred_c
        out.append(GameweekPrediction(gameweek=gw, predicted=_from_centi(pred_c),
                                      lower=_from_centi(lower_c), upper=_from_centi(upper_c)))

    return Prediction(
        player_id=player_id,
        horizon=horizon,
        gameweeks=out,
        total=_from_centi(total_c),
        based_on_extracted_at=history.based_on_extracted_at,
        data_version=data_version,
        model_version=MODEL_VERSION,
        low_confidence=covered < LOW_CONFIDENCE_GWS,
    )
