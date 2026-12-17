"""Offline tests for app.llm_predict using a fake Anthropic client."""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from app.llm_predict import TOOL_NAME, ClaudePredictor, build_prompt
from app.predict import predict
from tests.test_predict import _check_bounds, _gross


class FakeMessages:
    def __init__(self, reply=None, error: Exception | None = None) -> None:
        self.reply, self.error, self.calls = reply, error, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name=TOOL_NAME,
                                                        input=self.reply)])


def _predictor(reply=None, error=None) -> tuple[ClaudePredictor, FakeMessages]:
    messages = FakeMessages(reply, error)
    return ClaudePredictor("test-key", "test-model",
                           client=SimpleNamespace(messages=messages)), messages


def test_claude_reply_is_used_and_normalised() -> None:
    history = _gross()  # latest gameweek 5
    reply = {
        "gameweeks": [
            {"gameweek": 6, "predicted": 5.556, "lower": 2, "upper": 9},
            # out of order bounds and a negative value get clamped
            {"gameweek": 7, "predicted": 4.2, "lower": 6, "upper": 3},
            {"gameweek": 8, "predicted": -1, "lower": -2, "upper": 40},
        ],
        "reasoning": "  Strong underlying numbers.  ",
    }
    predictor, messages = _predictor(reply)
    pred = predictor.predict(1, 3, history, data_version="v1")

    assert pred.method == "claude"
    assert pred.model_version == "claude:test-model"
    assert pred.reasoning == "Strong underlying numbers."
    assert [g.gameweek for g in pred.gameweeks] == [6, 7, 8]
    assert [g.predicted for g in pred.gameweeks] == [Decimal("5.56"), Decimal("4.20"), Decimal("0.00")]
    assert pred.gameweeks[1].lower == Decimal("4.20") and pred.gameweeks[1].upper == Decimal("4.20")
    assert pred.gameweeks[2].upper == Decimal("30.00")
    assert pred.total == sum(g.predicted for g in pred.gameweeks)
    _check_bounds(pred)
    assert pred.to_dict()["method"] == "claude"
    # The tool is offered, and the prompt carries the statistical baseline.
    call = messages.calls[0]
    assert [t["name"] for t in call["tools"]] == [TOOL_NAME]
    assert "statistical_baseline" in call["messages"][0]["content"]


def test_wrong_gameweeks_fall_back_to_statistical() -> None:
    history = _gross()
    reply = {"gameweeks": [{"gameweek": 9, "predicted": 5, "lower": 1, "upper": 9}],
             "reasoning": "x"}
    predictor, _ = _predictor(reply)
    pred = predictor.predict(1, 1, history)
    baseline = predict(1, 1, history)
    assert pred.method == "statistical"
    assert pred.gameweeks == baseline.gameweeks
    assert pred.reasoning  # tells the user Claude was unavailable


def test_api_error_falls_back_to_statistical() -> None:
    predictor, _ = _predictor(error=RuntimeError("network down"))
    pred = predictor.predict(1, 2, _gross())
    assert pred.method == "statistical"
    assert pred.total == predict(1, 2, _gross()).total


def test_prompt_lists_requested_gameweeks() -> None:
    history = _gross()
    text = build_prompt(history, predict(1, 2, history))
    assert "gameweeks 6, 7" in text
