from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from slo_as_code.render import rules_yaml
from slo_as_code.rules import generate_rules
from slo_as_code.spec import Spec, parse_spec

from .conftest import minimal_spec_data

SEL = '{service="api",slo="availability"}'


def by_name(rules: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out = {}
    for rule in rules:
        key = rule.get("record") or f"{rule['alert']}/{rule['labels']['severity']}"
        out[key] = rule
    return out


def test_ratio_bad_total_recording_rules(spec: Spec) -> None:
    (group,) = generate_rules(spec)["groups"]
    assert group["name"] == "slo-api-availability"
    rules = by_name(group["rules"])
    labels = {"service": "api", "slo": "availability"}

    assert rules["slo:sli_total:rate5m"] == {
        "record": "slo:sli_total:rate5m",
        "expr": 'sum(rate(http_requests_total{job="api"}[5m]))',
        "labels": labels,
    }
    # The bad counter falls back to 0 so a healthy service shows 0% errors, not "no data".
    assert rules["slo:sli_bad:rate5m"]["expr"] == (
        '(sum(rate(http_requests_total{job="api",code=~"5.."}[5m])) or vector(0))'
    )
    assert rules["slo:sli_error:ratio_rate5m"]["expr"] == f"slo:sli_bad:rate5m{SEL} / slo:sli_total:rate5m{SEL}"
    assert rules["slo:sli_error:ratio_rate1h"]["expr"] == (
        '(sum(rate(http_requests_total{job="api",code=~"5.."}[1h])) or vector(0)) / '
        'sum(rate(http_requests_total{job="api"}[1h]))'
    )
    assert rules["slo:sli_error:ratio_period"]["expr"] == (
        f"sum_over_time(slo:sli_bad:rate5m{SEL}[30d]) / sum_over_time(slo:sli_total:rate5m{SEL}[30d])"
    )
    assert rules["slo:objective:ratio"]["expr"] == "vector(0.999)"
    assert rules["slo:error_budget:ratio"]["expr"] == "vector(0.001)"
    assert rules["slo:error_budget_remaining:ratio"]["expr"] == f"1 - (slo:sli_error:ratio_period{SEL} / 0.001)"

    windows = [r["record"] for r in group["rules"] if r.get("record", "").startswith("slo:sli_error:ratio_rate")]
    assert windows == [f"slo:sli_error:ratio_rate{w}" for w in ("5m", "30m", "1h", "2h", "6h", "1d", "3d")]


def test_recording_rules_come_before_alerts_that_read_them(spec: Spec) -> None:
    (group,) = generate_rules(spec)["groups"]
    kinds = ["record" if "record" in r else "alert" for r in group["rules"]]
    assert kinds == sorted(kinds, key=lambda k: k == "alert")


def test_multiwindow_burn_alerts(spec: Spec) -> None:
    (group,) = generate_rules(spec)["groups"]
    rules = by_name(group["rules"])
    page = rules["ErrorBudgetBurn/page"]
    assert page["expr"] == (
        f"(slo:sli_error:ratio_rate1h{SEL} > 0.0144 and slo:sli_error:ratio_rate5m{SEL} > 0.0144)\n"
        "  or\n"
        f"(slo:sli_error:ratio_rate6h{SEL} > 0.006 and slo:sli_error:ratio_rate30m{SEL} > 0.006)"
    )
    assert "for" not in page
    assert page["labels"] == {"service": "api", "slo": "availability", "severity": "page"}
    assert page["annotations"] == {
        "summary": "api availability: error budget burn (page)",
        "description": (
            "Error ratio over 1h and 5m is above 1.44% (14.4x burn rate), "
            "or over 6h and 30m is above 0.6% (6x burn rate). Objective 99.9% over 30d."
        ),
    }
    ticket = rules["ErrorBudgetBurn/ticket"]
    assert "slo:sli_error:ratio_rate3d" in ticket["expr"]
    assert "> 0.003 " in ticket["expr"]
    assert "> 0.001 " in ticket["expr"]


def test_single_window_alert_has_no_or() -> None:
    alerting = {
        "labels": {"team": "sre"},
        "annotations": {"runbook_url": "https://example.com/rb"},
        "burn_alerts": [{"severity": "page", "for": "2m", "windows": [{"long": "1h", "short": "5m", "burn_rate": 10}]}],
        "no_data": None,
    }
    spec = parse_spec(minimal_spec_data(alerting=alerting), Path("x"))
    rules = by_name(generate_rules(spec)["groups"][0]["rules"])
    page = rules["ErrorBudgetBurn/page"]
    assert page["expr"] == f"slo:sli_error:ratio_rate1h{SEL} > 0.01 and slo:sli_error:ratio_rate5m{SEL} > 0.01"
    assert page["for"] == "2m"
    assert page["labels"] == {"team": "sre", "service": "api", "slo": "availability", "severity": "page"}
    assert page["annotations"]["runbook_url"] == "https://example.com/rb"
    assert not any(k.startswith("SLODataMissing") for k in rules)


def test_no_data_alert(spec: Spec) -> None:
    rules = by_name(generate_rules(spec)["groups"][0]["rules"])
    no_data = rules["SLODataMissing/ticket"]
    assert no_data["expr"] == f"absent(slo:sli_total:rate5m{SEL})"
    assert no_data["for"] == "30m"
    assert no_data["labels"] == {"service": "api", "slo": "availability", "severity": "ticket"}


def test_alerting_disabled_emits_no_alerts() -> None:
    spec = parse_spec(minimal_spec_data(alerting={"enabled": False}), Path("x"))
    rules = generate_rules(spec)["groups"][0]["rules"]
    assert all("record" in r for r in rules)


def test_good_total_ratio() -> None:
    sli = {"ratio": {"good": 'jobs_total{outcome="ok"}', "total": "jobs_total"}}
    spec = parse_spec(minimal_spec_data(sli=sli), Path("x"))
    rules = by_name(generate_rules(spec)["groups"][0]["rules"])
    assert rules["slo:sli_bad:rate5m"]["expr"] == (
        '(sum(rate(jobs_total[5m])) - sum(rate(jobs_total{outcome="ok"}[5m])))'
    )
    assert rules["slo:sli_error:ratio_rate1h"]["expr"] == (
        '(sum(rate(jobs_total[1h])) - sum(rate(jobs_total{outcome="ok"}[1h]))) / sum(rate(jobs_total[1h]))'
    )


def test_latency_histogram() -> None:
    sli = {"latency": {"histogram": "http_request_duration_seconds", "threshold": 1, "selector": 'job="api"'}}
    spec = parse_spec(minimal_spec_data(name="latency", objective=99, sli=sli), Path("x"))
    rules = by_name(generate_rules(spec)["groups"][0]["rules"])
    assert rules["slo:sli_total:rate5m"]["expr"] == 'sum(rate(http_request_duration_seconds_count{job="api"}[5m]))'
    # le="1.0", not "1": Prometheus 3 normalises classic histogram bucket labels.
    assert rules["slo:sli_bad:rate5m"]["expr"] == (
        '(sum(rate(http_request_duration_seconds_count{job="api"}[5m])) - '
        'sum(rate(http_request_duration_seconds_bucket{job="api",le="1.0"}[5m])))'
    )
    assert rules["slo:error_budget:ratio"]["expr"] == "vector(0.01)"


def test_latency_without_selector() -> None:
    sli = {"latency": {"histogram": "h_seconds", "threshold": 0.25}}
    spec = parse_spec(minimal_spec_data(sli=sli), Path("x"))
    rules = by_name(generate_rules(spec)["groups"][0]["rules"])
    assert rules["slo:sli_total:rate5m"]["expr"] == "sum(rate(h_seconds_count[5m]))"
    assert 'h_seconds_bucket{le="0.25"}' in rules["slo:sli_bad:rate5m"]["expr"]


def test_spec_and_slo_labels_merge_onto_series() -> None:
    data = minimal_spec_data(labels={"tier": "1"})
    data["labels"] = {"team": "payments", "tier": "2"}
    spec = parse_spec(data, Path("x"))
    rules = by_name(generate_rules(spec)["groups"][0]["rules"])
    assert rules["slo:sli_total:rate5m"]["labels"] == {
        "team": "payments",
        "tier": "1",
        "service": "api",
        "slo": "availability",
    }


def test_rendered_yaml_round_trips_and_uses_block_style(spec: Spec) -> None:
    rules = generate_rules(spec)
    text = rules_yaml(rules, "api.slo.yaml")
    assert text.startswith("# Generated by slo-as-code from api.slo.yaml.")
    assert "expr: |-\n" in text  # multi-line alert expressions are readable
    assert yaml.safe_load(text) == rules
