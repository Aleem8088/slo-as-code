"""Generate Prometheus recording and alerting rules from a spec."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .promql import Matcher, Selector, le_label_value, parse_selector
from .spec import SLO, BurnAlert, Spec

BURN_ALERT_NAME = "ErrorBudgetBurn"
NO_DATA_ALERT_NAME = "SLODataMissing"

# Recorded metric names. Kept in one place because the dashboard and the
# promtool tests depend on them.
TOTAL_RATE = "slo:sli_total:rate5m"
BAD_RATE = "slo:sli_bad:rate5m"
PERIOD_RATIO = "slo:sli_error:ratio_period"
OBJECTIVE = "slo:objective:ratio"
ERROR_BUDGET = "slo:error_budget:ratio"
BUDGET_REMAINING = "slo:error_budget_remaining:ratio"


def error_ratio_metric(window: str) -> str:
    return f"slo:sli_error:ratio_rate{window}"


def dec(value: Decimal) -> str:
    """Render an exact decimal without exponent or trailing zeros."""
    text = format(value.normalize(), "f")
    return text


def pct(value: Decimal) -> str:
    return dec(value * 100) + "%"


def series_labels(spec: Spec, slo: SLO) -> dict[str, str]:
    labels = {**spec.labels, **slo.labels}
    labels["service"] = spec.service
    labels["slo"] = slo.name
    return labels


def own_selector(spec: Spec, slo: SLO) -> str:
    """Selector matching the series this SLO's rules record."""
    return f'{{service="{spec.service}",slo="{slo.name}"}}'


class _SLIQueries:
    """Builds ``sum(rate(...[w]))`` expressions for one SLI."""

    def __init__(self, slo: SLO) -> None:
        sli = slo.sli
        self.bad: Selector | None = None
        self.good: Selector | None = None
        if sli.ratio is not None:
            self.total = parse_selector(sli.ratio.total)
            if sli.ratio.bad is not None:
                self.bad = parse_selector(sli.ratio.bad)
            else:
                assert sli.ratio.good is not None
                self.good = parse_selector(sli.ratio.good)
        else:
            assert sli.latency is not None
            lat = sli.latency
            base = parse_selector(lat.selector, allow_metric=False)
            self.total = base.with_metric(f"{lat.histogram}_count")
            self.good = base.with_metric(f"{lat.histogram}_bucket").with_matchers(
                Matcher("le", "=", le_label_value(lat.threshold))
            )

    @staticmethod
    def _sum_rate(selector: Selector, window: str) -> str:
        return f"sum(rate({selector.render()}[{window}]))"

    def total_rate(self, window: str) -> str:
        return self._sum_rate(self.total, window)

    def bad_rate(self, window: str) -> str:
        if self.bad is not None:
            # A "bad" counter often has no series at all until the first error
            # (code=~"5.." on a healthy service). Without the fallback the
            # ratio would be absent instead of 0 and dashboards show "No data".
            return f"({self._sum_rate(self.bad, window)} or vector(0))"
        assert self.good is not None
        # No fallback for "good": a missing good series usually means a typo or
        # a threshold that is not a bucket boundary, and turning that into a
        # 100% error ratio would page someone for a config mistake.
        return f"({self.total_rate(window)} - {self._sum_rate(self.good, window)})"

    def error_ratio(self, window: str) -> str:
        return f"{self.bad_rate(window)} / {self.total_rate(window)}"


def _describe_windows(slo: SLO, alert: BurnAlert) -> str:
    parts = []
    for w in alert.windows:
        parts.append(
            f"over {w.long} and {w.short} is above {pct(slo.burn_threshold(w.burn_rate))} "
            f"({dec(Decimal(str(w.burn_rate)))}x burn rate)"
        )
    return ", or ".join(parts)


def _burn_expr(slo: SLO, alert: BurnAlert, sel: str) -> str:
    clauses = []
    for w in alert.windows:
        threshold = dec(slo.burn_threshold(w.burn_rate))
        clauses.append(
            f"({error_ratio_metric(w.long)}{sel} > {threshold} and {error_ratio_metric(w.short)}{sel} > {threshold})"
        )
    return "\n  or\n".join(clauses) if len(clauses) > 1 else clauses[0][1:-1]


def slo_rule_group(spec: Spec, slo: SLO) -> dict[str, Any]:
    queries = _SLIQueries(slo)
    labels = series_labels(spec, slo)
    sel = own_selector(spec, slo)
    budget = slo.error_budget
    # Every rule carries the SLO's labels explicitly, even where the expression
    # would keep them anyway: it keeps rules unique per SLO when several SLOs
    # share a file, which promtool's duplicate-rule lint checks.
    rules: list[dict[str, Any]] = [
        {"record": TOTAL_RATE, "expr": queries.total_rate("5m"), "labels": labels},
        {"record": BAD_RATE, "expr": queries.bad_rate("5m"), "labels": labels},
    ]
    for window in slo.rate_windows():
        # The 5m ratio reuses the two 5m recordings above.
        expr = f"{BAD_RATE}{sel} / {TOTAL_RATE}{sel}" if window == "5m" else queries.error_ratio(window)
        rules.append({"record": error_ratio_metric(window), "expr": expr, "labels": labels})

    # Traffic-weighted error ratio over the whole SLO window, computed from the
    # 5m recordings so Prometheus never has to rate() raw counters over 30 days.
    rules.append(
        {
            "record": PERIOD_RATIO,
            "expr": f"sum_over_time({BAD_RATE}{sel}[{slo.window}]) / sum_over_time({TOTAL_RATE}{sel}[{slo.window}])",
            "labels": labels,
        }
    )
    rules.append({"record": OBJECTIVE, "expr": f"vector({dec(slo.objective_ratio)})", "labels": labels})
    rules.append({"record": ERROR_BUDGET, "expr": f"vector({dec(budget)})", "labels": labels})
    rules.append({"record": BUDGET_REMAINING, "expr": f"1 - ({PERIOD_RATIO}{sel} / {dec(budget)})", "labels": labels})

    alerting = slo.alerting
    if alerting.enabled:
        for alert in alerting.burn_alerts:
            rule: dict[str, Any] = {"alert": BURN_ALERT_NAME, "expr": _burn_expr(slo, alert, sel)}
            if alert.for_ is not None:
                rule["for"] = alert.for_
            rule["labels"] = {**alerting.labels, "service": spec.service, "slo": slo.name, "severity": alert.severity}
            rule["annotations"] = {
                "summary": f"{spec.service} {slo.name}: error budget burn ({alert.severity})",
                "description": (
                    f"Error ratio {_describe_windows(slo, alert)}. "
                    f"Objective {pct(slo.objective_ratio)} over {slo.window}."
                ),
                **alerting.annotations,
            }
            rules.append(rule)
        if alerting.no_data is not None:
            rules.append(
                {
                    "alert": NO_DATA_ALERT_NAME,
                    "expr": f"absent({TOTAL_RATE}{sel})",
                    "for": alerting.no_data.for_,
                    "labels": {**labels, **alerting.labels, "severity": alerting.no_data.severity},
                    "annotations": {
                        "summary": f"{spec.service} {slo.name}: SLI has no data",
                        "description": (
                            f"No series match the SLI's total counter for {alerting.no_data.for_}. "
                            "Burn-rate alerts cannot fire while this is true."
                        ),
                        **alerting.annotations,
                    },
                }
            )
    return {"name": f"slo-{spec.service}-{slo.name}", "rules": rules}


def generate_rules(spec: Spec) -> dict[str, Any]:
    return {"groups": [slo_rule_group(spec, slo) for slo in spec.slos]}
