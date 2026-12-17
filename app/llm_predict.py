"""Claude-backed Prediction_Engine.

``ClaudePredictor.predict`` sends Claude one player's stats, weekly history,
news and the statistical model's forecast (``app.predict``), and asks for a
per-gameweek forecast through a tool call so the reply is structured JSON.
(Newer models reject forced tool choice, so the tool is offered with
``tool_choice="auto"`` and the system prompt requires it.) The reply is
validated and normalised so the API invariants still hold:

* exactly the requested gameweeks, in order;
* ``0 <= lower <= predicted <= upper`` (values clamped, capped at
  ``MAX_POINTS``);
* ``total`` is exactly the sum of the 2-dp ``predicted`` values.

Any failure (network, API error, bad reply) falls back to the statistical
forecast with ``method="statistical"``, so predictions never stop working.

The API key comes from ``ANTHROPIC_API_KEY`` and is never logged.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import replace
from typing import Any

from app.predict import (
    GameweekPrediction,
    Prediction,
    _from_centi,
    _to_centi,
    predict as statistical_predict,
)
from app.stats import PlayerHistory

logger = logging.getLogger(__name__)

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
REQUEST_TIMEOUT_SECONDS = 60.0
MAX_RETRIES = 2
MAX_TOKENS = 2000
MAX_POINTS = 30.0  # no realistic single-gameweek FPL haul exceeds this
MAX_REASONING_CHARS = 600

TOOL_NAME = "submit_prediction"
TOOL = {
    "name": TOOL_NAME,
    "description": "Submit the per-gameweek FPL points forecast for the player.",
    "input_schema": {
        "type": "object",
        "properties": {
            "gameweeks": {
                "type": "array",
                "description": "One entry per requested gameweek, in order.",
                "items": {
                    "type": "object",
                    "properties": {
                        "gameweek": {"type": "integer"},
                        "predicted": {"type": "number", "description": "Expected FPL points"},
                        "lower": {"type": "number", "description": "10th percentile"},
                        "upper": {"type": "number", "description": "90th percentile"},
                    },
                    "required": ["gameweek", "predicted", "lower", "upper"],
                },
            },
            "reasoning": {
                "type": "string",
                "description": "Two or three plain sentences on the main factors.",
            },
        },
        "required": ["gameweeks", "reasoning"],
    },
}

SYSTEM_PROMPT = """You are an analyst forecasting Fantasy Premier League (FPL) points.
Use the player's season stats, weekly history, minutes and starts, underlying
numbers (xG, xA), FPL form and injury or suspension news. A statistical
baseline forecast is included; use it as an anchor and move away from it only
when the data gives a clear reason. Fixtures and opponents are not provided,
so do not assume any. Give expected points (not the best case) for each
gameweek, with an 80% range (lower = 10th percentile, upper = 90th
percentile). A player unlikely to play should be forecast near 0.
Always answer by calling the submit_prediction tool."""


class InvalidReply(ValueError):
    """Claude's reply did not match the expected shape."""


def _num(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidReply(f"not a number: {value!r}")
    x = float(value)
    if not math.isfinite(x):
        raise InvalidReply(f"not finite: {value!r}")
    return min(MAX_POINTS, max(0.0, x))


def build_prompt(history: PlayerHistory, baseline: Prediction) -> str:
    """User message: the player's data as JSON plus the task."""
    rec = history.latest_record
    o = history.overall
    keys = ("player_name", "club_name", "position_name", "now_cost", "news",
            "form", "points_per_game", "selected_by_percent", "starts",
            "expected_goals_per_90", "expected_assists_per_90",
            "chance_of_playing_next_round")
    player = {k: rec.get(k) for k in keys if rec.get(k) not in (None, "")}
    overall = {k: getattr(o, k, None) for k in (
        "total_points", "minutes", "goals_scored", "assists", "clean_sheets",
        "bonus", "expected_goals", "expected_assists")}
    weekly = [{
        "gameweeks": f"{c.start_gw}-{c.end_gw}" if c.length > 1 else str(c.start_gw),
        "points": c.points, "minutes": c.minutes, "appearances": c.appearances,
        "goals": c.goals_scored, "assists": c.assists, "bonus": c.bonus,
    } for c in sorted(history.chunks, key=lambda c: (c.start_gw, c.end_gw))]
    data = {
        "latest_completed_gameweek": history.latest_gameweek,
        "player": player,
        "season_totals": overall,
        "history": weekly,
        "statistical_baseline": [g.to_dict() for g in baseline.gameweeks],
    }
    gws = ", ".join(str(g.gameweek) for g in baseline.gameweeks)
    return (f"Forecast FPL points for gameweeks {gws}.\n\n"
            f"Player data (JSON):\n{json.dumps(data, default=str, ensure_ascii=False)}")


def parse_reply(tool_input: Any, baseline: Prediction, model: str) -> Prediction:
    """Validate Claude's tool input and build a Prediction from it."""
    if not isinstance(tool_input, dict):
        raise InvalidReply("tool input is not an object")
    items = tool_input.get("gameweeks")
    expected = [g.gameweek for g in baseline.gameweeks]
    if not isinstance(items, list) or [i.get("gameweek") if isinstance(i, dict) else None
                                       for i in items] != expected:
        raise InvalidReply(f"gameweeks do not match {expected}")

    out: list[GameweekPrediction] = []
    total_c = 0
    for item in items:
        pred_c = _to_centi(_num(item["predicted"]))
        lower_c = min(_to_centi(_num(item["lower"])), pred_c)
        upper_c = max(_to_centi(_num(item["upper"])), pred_c)
        total_c += pred_c
        out.append(GameweekPrediction(gameweek=item["gameweek"],
                                      predicted=_from_centi(pred_c),
                                      lower=_from_centi(lower_c),
                                      upper=_from_centi(upper_c)))

    reasoning = tool_input.get("reasoning")
    reasoning = reasoning.strip()[:MAX_REASONING_CHARS] if isinstance(reasoning, str) else ""
    return replace(baseline, gameweeks=out, total=_from_centi(total_c),
                   model_version=f"claude:{model}", method="claude", reasoning=reasoning)


class ClaudePredictor:
    """Forecasts with Claude; falls back to the statistical model on failure."""

    def __init__(self, api_key: str, model: str = DEFAULT_CLAUDE_MODEL,
                 client: Any | None = None) -> None:
        if client is None:
            import anthropic  # imported lazily so the app runs without the SDK
            client = anthropic.Anthropic(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS,
                                         max_retries=MAX_RETRIES)
        self._client = client
        self.model = model

    @property
    def version(self) -> str:
        return f"claude:{self.model}"

    def predict(self, player_id: int, horizon: int, history: PlayerHistory,
                data_version: str = "") -> Prediction:
        # Raises ValueError / SeasonComplete for bad input, as before.
        baseline = statistical_predict(player_id, horizon, history, data_version=data_version)
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                tools=[TOOL],
                # Newer models reject forced tool choice ("tool"/"any"); the
                # system prompt requires the tool, and a reply without it
                # falls back below.
                tool_choice={"type": "auto"},
                messages=[{"role": "user", "content": build_prompt(history, baseline)}],
            )
            block = next((b for b in response.content
                          if getattr(b, "type", None) == "tool_use"
                          and getattr(b, "name", None) == TOOL_NAME), None)
            if block is None:
                raise InvalidReply("no tool_use block in reply")
            return parse_reply(block.input, baseline, self.model)
        except Exception as exc:  # noqa: BLE001 - any failure falls back
            logger.warning("Claude prediction failed for player %d (%s: %s); "
                           "using statistical model", player_id, type(exc).__name__, exc)
            return replace(baseline, method="statistical",
                           reasoning="Claude was unavailable, so this is the statistical model's forecast.")
