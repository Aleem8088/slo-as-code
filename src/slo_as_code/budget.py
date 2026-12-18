"""Error budget arithmetic for the ``budget`` subcommand.

Assumes traffic is spread evenly over time, which is what makes "error ratio
over the elapsed part of the window" convertible into "share of the budget
spent". The report says so, because bursty traffic breaks that assumption.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from .durations import format_duration, humanize
from .spec import BurnAlert


class BudgetInputError(ValueError):
    pass


def _pct(ratio: float) -> str:
    return f"{ratio * 100:.4g}%"


def parse_ratio(text: str) -> float:
    """Accept ``0.002`` or ``0.2%``."""
    raw = text.strip()
    try:
        value = float(raw[:-1]) / 100 if raw.endswith("%") else float(raw)
    except ValueError:
        raise BudgetInputError(f"{text!r} is not a ratio; use a number like 0.002 or a percentage like 0.2%") from None
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise BudgetInputError(f"{text!r} must be between 0 and 1 (or 0% and 100%)")
    return value


@dataclass
class TriggeredAlert:
    severity: str
    long: str
    short: str
    burn_rate: float


@dataclass
class BudgetReport:
    objective_percent: float
    window_seconds: int
    elapsed_seconds: int
    error_ratio: float
    forecast_error_ratio: float
    error_budget_ratio: float
    burn_rate: float
    forecast_burn_rate: float
    budget_consumed: float
    budget_remaining: float
    time_to_exhaustion_seconds: float
    exhausted_before_window_end: bool
    triggered_alerts: list[TriggeredAlert] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if math.isinf(self.time_to_exhaustion_seconds):
            data["time_to_exhaustion_seconds"] = None
        return data

    def render_text(self) -> str:
        window = format_duration(self.window_seconds)
        elapsed = format_duration(self.elapsed_seconds)
        downtime_equivalent = self.error_budget_ratio * self.window_seconds
        lines = [
            ("Objective", f"{self.objective_percent:g}% over {window}"),
            (
                "Error budget",
                f"{_pct(self.error_budget_ratio)} of events "
                f"(= {humanize(downtime_equivalent)} of full outage per {window})",
            ),
            ("Observed error ratio", f"{_pct(self.error_ratio)} over the last {elapsed}"),
            ("Burn rate", f"{self.burn_rate:.2f}x"),
            ("Budget consumed", f"{self.budget_consumed:.1%}"),
            ("Budget remaining", f"{self.budget_remaining:.1%}"),
        ]
        if self.forecast_error_ratio != self.error_ratio:
            lines.append(
                ("Forecast error ratio", f"{_pct(self.forecast_error_ratio)} ({self.forecast_burn_rate:.2f}x burn)")
            )
        if self.budget_remaining <= 0:
            tte = "already exhausted"
        elif math.isinf(self.time_to_exhaustion_seconds):
            tte = "never at this error ratio"
        else:
            tte = humanize(self.time_to_exhaustion_seconds)
            left = self.window_seconds - self.elapsed_seconds
            if left > 0:
                verdict = "before" if self.exhausted_before_window_end else "after"
                tte += f" ({verdict} the window ends in {humanize(left)})"
        lines.append(("Time to exhaustion", tte))
        if self.triggered_alerts:
            alerts = ", ".join(f"{a.severity} ({a.long}/{a.short} at {a.burn_rate:g}x)" for a in self.triggered_alerts)
        else:
            alerts = "none"
        lines.append(("Burn alerts at this rate", alerts))
        width = max(len(k) for k, _ in lines)
        body = "\n".join(f"{k.ljust(width)}  {v}" for k, v in lines)
        return body + "\n\nAssumes evenly spread traffic over the window; bursty traffic skews these numbers."


def compute_budget(
    *,
    objective_percent: float,
    window_seconds: int,
    error_ratio: float,
    elapsed_seconds: int | None = None,
    forecast_error_ratio: float | None = None,
    burn_alerts: list[BurnAlert] | None = None,
) -> BudgetReport:
    if not 0 < objective_percent < 100:
        raise BudgetInputError("objective must be between 0 and 100 (exclusive), e.g. 99.9")
    elapsed = window_seconds if elapsed_seconds is None else elapsed_seconds
    if elapsed > window_seconds:
        raise BudgetInputError("elapsed time cannot be longer than the SLO window")
    forecast = error_ratio if forecast_error_ratio is None else forecast_error_ratio

    budget = (100 - objective_percent) / 100
    burn = error_ratio / budget
    forecast_burn = forecast / budget
    consumed = burn * elapsed / window_seconds
    remaining = 1 - consumed

    if remaining <= 0:
        tte = 0.0
    elif forecast_burn == 0:
        tte = math.inf
    else:
        # Remaining budget, in "seconds of 1x burn", spent at forecast_burn per second.
        tte = remaining * window_seconds / forecast_burn

    triggered = []
    for alert in burn_alerts or []:
        for w in alert.windows:
            # Steady-state check: a constant error ratio fills both windows alike.
            if forecast_burn > w.burn_rate:
                triggered.append(TriggeredAlert(alert.severity, w.long, w.short, w.burn_rate))

    return BudgetReport(
        objective_percent=objective_percent,
        window_seconds=window_seconds,
        elapsed_seconds=elapsed,
        error_ratio=error_ratio,
        forecast_error_ratio=forecast,
        error_budget_ratio=budget,
        burn_rate=burn,
        forecast_burn_rate=forecast_burn,
        budget_consumed=consumed,
        budget_remaining=remaining,
        time_to_exhaustion_seconds=tte,
        # Small tolerance so float noise does not turn "exactly at the end" into "before".
        exhausted_before_window_end=remaining <= 0 or tte < (window_seconds - elapsed) * (1 - 1e-9),
        triggered_alerts=triggered,
    )
