from __future__ import annotations

import json
from pathlib import Path

from slo_as_code.dashboard import dashboard_uid, generate_dashboard
from slo_as_code.render import dashboard_json
from slo_as_code.spec import Spec, parse_spec

from .conftest import minimal_spec_data


def test_dashboard_structure(spec: Spec) -> None:
    dash = generate_dashboard(spec)
    assert dash["uid"] == "slo-api"
    assert dash["title"] == "SLOs / api"
    assert dash["templating"]["list"][0]["type"] == "datasource"
    panels = dash["panels"]
    assert [p["type"] for p in panels] == [
        "row",
        "stat",
        "stat",
        "stat",
        "stat",
        "timeseries",
        "timeseries",
        "timeseries",
    ]
    ids = [p["id"] for p in panels]
    assert len(ids) == len(set(ids))
    titles = [p["title"] for p in panels]
    assert "Error budget remaining" in titles
    assert "Burn rate by window" in titles


def test_panels_query_the_generated_series(spec: Spec) -> None:
    dash = generate_dashboard(spec)
    exprs = [t["expr"] for p in dash["panels"] for t in p.get("targets", [])]
    sel = '{service="api",slo="availability"}'
    assert f"slo:error_budget_remaining:ratio{sel}" in exprs
    assert f"1 - slo:sli_error:ratio_period{sel}" in exprs
    assert f"slo:sli_error:ratio_rate1h{sel} / 0.001" in exprs
    burn = next(p for p in dash["panels"] if p["title"] == "Burn rate by window")
    assert [t["legendFormat"] for t in burn["targets"]] == ["5m", "1h", "6h", "1d", "3d"]
    steps = burn["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert [s["value"] for s in steps] == [None, 1, 3, 6, 14.4]
    assert steps[-1]["color"] == "red"


def test_panels_do_not_overlap() -> None:
    data = minimal_spec_data()
    second = dict(data["slos"][0], name="second")
    data["slos"].append(second)
    dash = generate_dashboard(parse_spec(data, Path("x")))
    cells = set()
    for panel in dash["panels"]:
        pos = panel["gridPos"]
        for x in range(pos["x"], pos["x"] + pos["w"]):
            for y in range(pos["y"], pos["y"] + pos["h"]):
                assert (x, y) not in cells, panel["title"]
                cells.add((x, y))
    assert all(p["gridPos"]["x"] + p["gridPos"]["w"] <= 24 for p in dash["panels"])


def test_custom_windows_without_1h_fall_back() -> None:
    alerting = {"burn_alerts": [{"severity": "page", "windows": [{"long": "2h", "short": "10m", "burn_rate": 10}]}]}
    dash = generate_dashboard(parse_spec(minimal_spec_data(alerting=alerting), Path("x")))
    stat = next(p for p in dash["panels"] if p["title"] == "Burn rate (1h)")
    assert "ratio_rate5m" in stat["targets"][0]["expr"]
    burn = next(p for p in dash["panels"] if p["title"] == "Burn rate by window")
    assert [t["legendFormat"] for t in burn["targets"]] == ["5m"]


def test_alerting_disabled_dashboard() -> None:
    dash = generate_dashboard(parse_spec(minimal_spec_data(alerting={"enabled": False}), Path("x")))
    burn = next(p for p in dash["panels"] if p["title"] == "Burn rate by window")
    assert burn["fieldConfig"]["defaults"]["thresholds"]["steps"] == [{"color": "transparent", "value": None}]


def test_long_service_names_get_a_stable_short_uid() -> None:
    uid = dashboard_uid("a-very-long-service-name-that-goes-on-and-on")
    assert len(uid) <= 40
    assert uid == dashboard_uid("a-very-long-service-name-that-goes-on-and-on")
    assert uid != dashboard_uid("a-very-long-service-name-that-goes-on-and-on-2")


def test_json_rendering(spec: Spec) -> None:
    text = dashboard_json(generate_dashboard(spec))
    assert text.endswith("}\n")
    assert json.loads(text)["uid"] == "slo-api"
