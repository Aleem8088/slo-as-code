from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from slo_as_code.spec import SpecError, json_schema, lint_spec, load_spec, parse_spec

from .conftest import minimal_spec_data


def problems(data: Any) -> list[str]:
    with pytest.raises(SpecError) as info:
        parse_spec(data, Path("x.slo.yaml"))
    return info.value.problems


def test_minimal_spec_gets_defaults(spec_data: dict[str, Any]) -> None:
    spec = parse_spec(spec_data, Path("x"))
    slo = spec.slos[0]
    assert slo.window == "30d"
    assert [a.severity for a in slo.alerting.burn_alerts] == ["page", "ticket"]
    assert [(w.long, w.short, w.burn_rate) for w in slo.alerting.burn_alerts[0].windows] == [
        ("1h", "5m", 14.4),
        ("6h", "30m", 6),
    ]
    assert slo.alerting.no_data is not None
    assert slo.error_budget == Decimal("0.001")
    assert slo.objective_ratio == Decimal("0.999")
    assert slo.burn_threshold(14.4) == Decimal("0.0144")
    assert slo.rate_windows() == ["5m", "30m", "1h", "2h", "6h", "1d", "3d"]


def test_exact_decimal_budget_for_awkward_objectives() -> None:
    spec = parse_spec(minimal_spec_data(objective=99.95), Path("x"))
    assert spec.slos[0].error_budget == Decimal("0.0005")


def test_durations_are_normalised() -> None:
    data = minimal_spec_data(window="720h")
    spec = parse_spec(data, Path("x"))
    assert spec.slos[0].window == "30d"


def test_not_a_mapping() -> None:
    assert problems(["a"]) == ["(top level): expected a mapping with apiVersion, service and slos"]


def test_wrong_api_version() -> None:
    data = minimal_spec_data()
    data["apiVersion"] = "v2"
    assert problems(data) == ["apiVersion: Input should be 'slo-as-code/v1'"]


def test_unknown_field_is_named_with_its_path() -> None:
    data = minimal_spec_data(objectve=99.9)
    assert problems(data) == ["slos[0].objectve: unknown field (check the spelling; see schema/slo-spec.v1.json)"]


def test_missing_field() -> None:
    data = minimal_spec_data()
    del data["slos"][0]["sli"]
    assert problems(data) == ["slos[0].sli: required field is missing"]


@pytest.mark.parametrize("objective", [0, 100, 150, -1])
def test_objective_range(objective: float) -> None:
    (problem,) = problems(minimal_spec_data(objective=objective))
    assert problem.startswith("slos[0].objective: Input should be")


def test_bad_duration_message() -> None:
    (problem,) = problems(minimal_spec_data(window="1 month"))
    assert problem.startswith("slos[0].window: invalid duration '1 month'")


def test_ratio_needs_exactly_one_of_good_bad() -> None:
    both = minimal_spec_data(sli={"ratio": {"good": "a_total", "bad": "b_total", "total": "c_total"}})
    neither = minimal_spec_data(sli={"ratio": {"total": "c_total"}})
    expected = ["slos[0].sli.ratio: ratio SLI needs exactly one of 'bad' or 'good' next to 'total'"]
    assert problems(both) == expected
    assert problems(neither) == expected


def test_sli_needs_exactly_one_kind() -> None:
    (problem,) = problems(minimal_spec_data(sli={}))
    assert problem == "slos[0].sli: sli needs exactly one of 'ratio' or 'latency'"


def test_selector_errors_surface_with_hint() -> None:
    data = minimal_spec_data(
        sli={"ratio": {"bad": 'sum(rate(errors_total{job="api"}[5m]))', "total": "requests_total"}}
    )
    (problem,) = problems(data)
    assert problem.startswith("slos[0].sli.ratio.bad: ")
    assert "do not wrap it in rate() or sum()" in problem


def test_latency_rejects_suffixed_histogram_and_le_matcher() -> None:
    suffixed = minimal_spec_data(sli={"latency": {"histogram": "h_seconds_bucket", "threshold": 0.3}})
    assert problems(suffixed) == [
        "slos[0].sli.latency.histogram: give the histogram base name without the '_bucket' suffix "
        "(for example 'h_seconds')"
    ]
    le = minimal_spec_data(sli={"latency": {"histogram": "h_seconds", "threshold": 0.3, "selector": '{le="0.3"}'}})
    assert problems(le) == ["slos[0].sli.latency.selector: do not add an 'le' matcher, it is derived from 'threshold'"]
    bad_name = minimal_spec_data(sli={"latency": {"histogram": "9h", "threshold": 0.3}})
    assert problems(bad_name) == ["slos[0].sli.latency.histogram: '9h' is not a valid Prometheus metric name"]
    bad_selector = minimal_spec_data(sli={"latency": {"histogram": "h", "threshold": 0.3, "selector": "{job=}"}})
    assert "missing value" in problems(bad_selector)[0] or "quoted" in problems(bad_selector)[0]


@pytest.mark.parametrize(
    ("labels", "fragment"),
    [
        ({"slo": "x"}, "label 'slo' is reserved"),
        ({"__meta": "x"}, "'__meta' is not a valid label name"),
        ({"bad-label": "x"}, "'bad-label' is not a valid label name"),
    ],
)
def test_label_validation(labels: dict[str, str], fragment: str) -> None:
    data = minimal_spec_data()
    data["labels"] = labels
    (problem,) = problems(data)
    assert problem.startswith("labels: ")
    assert fragment in problem


@pytest.mark.parametrize("name", ["Checkout", "a b", "-x", "x-", "a" * 64])
def test_names(name: str) -> None:
    data = minimal_spec_data()
    data["service"] = name
    (problem,) = problems(data)
    assert problem.startswith("service: ")


def test_duplicate_slo_names() -> None:
    data = minimal_spec_data()
    data["slos"].append(dict(data["slos"][0]))
    assert problems(data) == ["(top level): duplicate SLO name(s): availability"]


def test_burn_rate_that_can_never_fire() -> None:
    (problem,) = problems(minimal_spec_data(objective=90))
    assert "burn rate 14.4x on a 90.0% objective means an error ratio above 144" in problem
    assert "can never happen" in problem


def test_long_window_longer_than_slo_window() -> None:
    alerting = {"burn_alerts": [{"severity": "page", "windows": [{"long": "3d", "short": "1h", "burn_rate": 2}]}]}
    (problem,) = problems(minimal_spec_data(window="1d", alerting=alerting))
    assert problem == "slos[0]: long window 3d is longer than the SLO window 1d"


def test_short_window_must_be_shorter() -> None:
    alerting = {"burn_alerts": [{"severity": "page", "windows": [{"long": "1h", "short": "1h", "burn_rate": 2}]}]}
    (problem,) = problems(minimal_spec_data(alerting=alerting))
    assert problem == "slos[0].alerting.burn_alerts[0].windows[0]: short window 1h must be shorter than long window 1h"


def test_duplicate_severity() -> None:
    window = {"long": "1h", "short": "5m", "burn_rate": 14.4}
    alerting = {"burn_alerts": [{"severity": "page", "windows": [window]}, {"severity": "page", "windows": [window]}]}
    (problem,) = problems(minimal_spec_data(alerting=alerting))
    assert "severity page is used by more than one burn alert" in problem


@pytest.mark.parametrize(
    ("annotations", "fragment"),
    [({"summary": "x"}, "is generated"), ({"bad key": "x"}, "not a valid annotation name")],
)
def test_annotation_validation(annotations: dict[str, str], fragment: str) -> None:
    (problem,) = problems(minimal_spec_data(alerting={"annotations": annotations}))
    assert fragment in problem


def test_alerting_disabled_only_records_5m() -> None:
    spec = parse_spec(minimal_spec_data(alerting={"enabled": False}), Path("x"))
    assert spec.slos[0].rate_windows() == ["5m"]


def test_load_spec_yaml_error_has_line(tmp_path: Path) -> None:
    path = tmp_path / "broken.slo.yaml"
    path.write_text("apiVersion: slo-as-code/v1\nservice: [unclosed\n", encoding="utf-8")
    with pytest.raises(SpecError) as info:
        load_spec(path)
    assert info.value.problems[0].startswith("invalid YAML: line 3, column 1:")


def test_load_spec_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SpecError) as info:
        load_spec(tmp_path / "nope.slo.yaml")
    assert info.value.problems[0].startswith("cannot read file")
    assert "nope.slo.yaml" in str(info.value)


def test_lint_warnings() -> None:
    quiet = parse_spec(minimal_spec_data(), Path("x"))
    assert lint_spec(quiet) == []
    noisy = parse_spec(minimal_spec_data(window="7d", objective=99.99, description=""), Path("x"))
    warnings = lint_spec(noisy)
    assert len(warnings) == 3
    assert "tuned for a 30d window but this SLO uses 7d" in warnings[0]
    assert "leaves 0.01% budget" in warnings[1]
    assert "no description" in warnings[2]


def test_json_schema_shape() -> None:
    schema = json_schema()
    assert schema["$schema"].endswith("2020-12/schema")
    assert set(schema["required"]) == {"apiVersion", "service", "slos"}
    assert "for" in schema["$defs"]["BurnAlert"]["properties"]
