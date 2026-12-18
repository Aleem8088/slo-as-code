from __future__ import annotations

import math
import re

import pytest

from slo_as_code.budget import BudgetInputError, compute_budget, parse_ratio
from slo_as_code.spec import default_burn_alerts

DAY = 86400


@pytest.mark.parametrize(("text", "value"), [("0.002", 0.002), ("0.2%", 0.002), (" 1 ", 1.0), ("0", 0.0)])
def test_parse_ratio(text: str, value: float) -> None:
    assert parse_ratio(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["abc", "1.5", "-0.1", "150%", "nan", "inf"])
def test_parse_ratio_rejects(text: str) -> None:
    with pytest.raises(BudgetInputError):
        parse_ratio(text)


def test_full_window_at_double_burn() -> None:
    r = compute_budget(objective_percent=99.9, window_seconds=30 * DAY, error_ratio=0.002)
    assert r.burn_rate == pytest.approx(2.0)
    assert r.budget_consumed == pytest.approx(2.0)
    assert r.budget_remaining == pytest.approx(-1.0)
    assert r.time_to_exhaustion_seconds == 0
    assert r.exhausted_before_window_end


def test_partial_window_projection() -> None:
    # 10 of 30 days at 2x burn -> 2/3 of the budget is gone; the remaining third
    # lasts 1/3 * 30d / 2 = 5 days at the same rate, before the window ends.
    r = compute_budget(objective_percent=99.9, window_seconds=30 * DAY, error_ratio=0.002, elapsed_seconds=10 * DAY)
    assert r.budget_consumed == pytest.approx(2 / 3)
    assert r.budget_remaining == pytest.approx(1 / 3)
    assert r.time_to_exhaustion_seconds == pytest.approx(5 * DAY)
    assert r.exhausted_before_window_end


def test_forecast_with_a_different_ratio() -> None:
    r = compute_budget(
        objective_percent=99.9,
        window_seconds=30 * DAY,
        error_ratio=0.0005,
        elapsed_seconds=15 * DAY,
        forecast_error_ratio=0.0001,
    )
    assert r.budget_remaining == pytest.approx(0.75)
    assert r.forecast_burn_rate == pytest.approx(0.1)
    assert r.time_to_exhaustion_seconds == pytest.approx(225 * DAY)
    assert not r.exhausted_before_window_end


def test_no_errors_never_exhausts() -> None:
    r = compute_budget(objective_percent=99, window_seconds=7 * DAY, error_ratio=0)
    assert math.isinf(r.time_to_exhaustion_seconds)
    assert r.to_dict()["time_to_exhaustion_seconds"] is None
    assert "never at this error ratio" in r.render_text()


def test_triggered_alerts_use_burn_thresholds() -> None:
    r = compute_budget(
        objective_percent=99.9, window_seconds=30 * DAY, error_ratio=0.007, burn_alerts=default_burn_alerts()
    )
    assert [(a.severity, a.long, a.burn_rate) for a in r.triggered_alerts] == [
        ("page", "6h", 6),
        ("ticket", "1d", 3),
        ("ticket", "3d", 1),
    ]
    assert "page (6h/30m at 6x)" in r.render_text()


def test_render_text_mentions_assumption_and_window_end() -> None:
    r = compute_budget(objective_percent=99.9, window_seconds=30 * DAY, error_ratio=0.0005, elapsed_seconds=10 * DAY)
    text = r.render_text()
    assert re.search(r"^Burn rate\s+0\.50x$", text, re.MULTILINE)
    assert "(after the window ends in 20d)" in text
    assert "43m12s of full outage per 30d" in text
    assert "Burn alerts at this rate  none" in text
    assert "evenly spread traffic" in text


def test_render_text_exhausted() -> None:
    r = compute_budget(objective_percent=99.9, window_seconds=30 * DAY, error_ratio=0.01)
    assert "already exhausted" in r.render_text()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"objective_percent": 100}, "objective must be between"),
        ({"elapsed_seconds": 31 * DAY}, "elapsed time cannot be longer"),
    ],
)
def test_input_errors(kwargs: dict[str, float], message: str) -> None:
    args = {"objective_percent": 99.9, "window_seconds": 30 * DAY, "error_ratio": 0.001, **kwargs}
    with pytest.raises(BudgetInputError, match=message):
        compute_budget(**args)  # type: ignore[arg-type]
