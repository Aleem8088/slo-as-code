"""Generate a Grafana dashboard (JSON model) for one service's SLOs."""

from __future__ import annotations

import hashlib
from typing import Any

from .rules import (
    BUDGET_REMAINING,
    PERIOD_RATIO,
    dec,
    error_ratio_metric,
    own_selector,
)
from .spec import SLO, Spec

DATASOURCE = {"type": "prometheus", "uid": "${datasource}"}

_BURN_WINDOWS_SHOWN = ("5m", "1h", "6h", "1d", "3d")


def dashboard_uid(service: str) -> str:
    uid = f"slo-{service}"
    if len(uid) <= 40:
        return uid
    digest = hashlib.sha256(service.encode()).hexdigest()[:8]
    return f"{uid[:31]}-{digest}"


class _Ids:
    def __init__(self) -> None:
        self.value = 0

    def next(self) -> int:
        self.value += 1
        return self.value


def _target(expr: str, legend: str, ref: str) -> dict[str, Any]:
    return {"datasource": DATASOURCE, "expr": expr, "legendFormat": legend, "refId": ref, "range": True}


def _stat(
    ids: _Ids,
    title: str,
    expr: str,
    x: int,
    y: int,
    *,
    steps: list[dict[str, Any]],
    decimals: int,
    description: str,
    unit: str = "percentunit",
) -> dict[str, Any]:
    return {
        "id": ids.next(),
        "type": "stat",
        "title": title,
        "description": description,
        "datasource": DATASOURCE,
        "gridPos": {"h": 4, "w": 6, "x": x, "y": y},
        "targets": [_target(expr, title, "A")],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "decimals": decimals,
                "thresholds": {"mode": "absolute", "steps": steps},
                "color": {"mode": "thresholds"},
            },
            "overrides": [],
        },
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": "background",
            "graphMode": "none",
            "textMode": "value",
            "justifyMode": "center",
            "orientation": "auto",
        },
    }


def _timeseries(
    ids: _Ids,
    title: str,
    targets: list[dict[str, Any]],
    x: int,
    y: int,
    *,
    unit: str,
    description: str,
    steps: list[dict[str, Any]] | None = None,
    soft_min: float | None = None,
    soft_max: float | None = None,
) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "unit": unit,
        "custom": {
            "drawStyle": "line",
            "lineWidth": 1,
            "fillOpacity": 0,
            "showPoints": "never",
            "spanNulls": False,
        },
        "color": {"mode": "palette-classic"},
    }
    if steps is not None:
        defaults["thresholds"] = {"mode": "absolute", "steps": steps}
        defaults["custom"]["thresholdsStyle"] = {"mode": "dashed"}
    if soft_min is not None:
        defaults["custom"]["axisSoftMin"] = soft_min
    if soft_max is not None:
        defaults["custom"]["axisSoftMax"] = soft_max
    return {
        "id": ids.next(),
        "type": "timeseries",
        "title": title,
        "description": description,
        "datasource": DATASOURCE,
        "gridPos": {"h": 8, "w": 8, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "none"},
        },
    }


def _slo_panels(spec: Spec, slo: SLO, ids: _Ids, y: int) -> tuple[list[dict[str, Any]], int]:
    sel = own_selector(spec, slo)
    budget = dec(slo.error_budget)
    objective = float(slo.objective_ratio)
    windows = [w for w in slo.rate_windows() if w in _BURN_WINDOWS_SHOWN] or slo.rate_windows()
    burn_rates = (
        sorted({w.burn_rate for a in slo.alerting.burn_alerts for w in a.windows}) if slo.alerting.enabled else []
    )

    kind = "latency" if slo.sli.latency is not None else "ratio"
    row = {
        "id": ids.next(),
        "type": "row",
        "title": f"{slo.name}: {slo.objective}% over {slo.window} ({kind} SLI)",
        "collapsed": False,
        "gridPos": {"h": 1, "w": 24, "x": 0, "y": y},
        "panels": [],
    }
    y += 1
    panels: list[dict[str, Any]] = [row]
    panels.append(
        _stat(
            ids,
            f"SLI over {slo.window}",
            f"1 - {PERIOD_RATIO}{sel}",
            0,
            y,
            decimals=3,
            description=slo.description or "Share of good events over the SLO window.",
            steps=[{"color": "red", "value": None}, {"color": "green", "value": objective}],
        )
    )
    panels.append(
        _stat(
            ids,
            "Objective",
            f"vector({dec(slo.objective_ratio)})",
            6,
            y,
            decimals=3,
            description="Target from the spec.",
            steps=[{"color": "blue", "value": None}],
        )
    )
    panels.append(
        _stat(
            ids,
            "Error budget remaining",
            f"{BUDGET_REMAINING}{sel}",
            12,
            y,
            decimals=1,
            description="1 - (error ratio over the SLO window / error budget). Negative means the SLO is breached.",
            steps=[{"color": "red", "value": None}, {"color": "orange", "value": 0}, {"color": "green", "value": 0.25}],
        )
    )
    panels.append(
        _stat(
            ids,
            "Burn rate (1h)",
            f"{error_ratio_metric('1h')}{sel} / {budget}"
            if "1h" in slo.rate_windows()
            else f"{error_ratio_metric('5m')}{sel} / {budget}",
            18,
            y,
            decimals=2,
            unit="suffix:x",
            description="How fast the budget is being spent. 1x spends exactly the budget over the window.",
            steps=[
                {"color": "green", "value": None},
                {"color": "orange", "value": 1},
                {"color": "red", "value": max(burn_rates) if burn_rates else 10},
            ],
        )
    )
    y += 4

    burn_targets = [
        _target(f"{error_ratio_metric(w)}{sel} / {budget}", w, chr(ord("A") + i)) for i, w in enumerate(windows)
    ]
    burn_steps = [{"color": "transparent", "value": None}] + [
        {"color": "red" if r == max(burn_rates) else "orange", "value": r} for r in burn_rates
    ]
    panels.append(
        _timeseries(
            ids,
            "Burn rate by window",
            burn_targets,
            0,
            y,
            unit="suffix:x",
            steps=burn_steps,
            soft_min=0,
            description="Error ratio divided by the error budget. Dashed lines are the alert thresholds.",
        )
    )
    panels.append(
        _timeseries(
            ids,
            "SLI",
            [
                _target(f"1 - {error_ratio_metric('5m')}{sel}", "5m", "A"),
                _target(f"1 - {PERIOD_RATIO}{sel}", slo.window, "B"),
            ],
            8,
            y,
            unit="percentunit",
            soft_max=1,
            steps=[{"color": "transparent", "value": None}, {"color": "red", "value": objective}],
            description="Share of good events. The dashed line is the objective.",
        )
    )
    panels.append(
        _timeseries(
            ids,
            "Error budget remaining",
            [_target(f"{BUDGET_REMAINING}{sel}", "remaining", "A")],
            16,
            y,
            unit="percentunit",
            soft_min=0,
            soft_max=1,
            steps=[{"color": "transparent", "value": None}, {"color": "red", "value": 0}],
            description="Over the rolling SLO window. Below 0 the SLO is breached.",
        )
    )
    y += 8
    return panels, y


def generate_dashboard(spec: Spec) -> dict[str, Any]:
    ids = _Ids()
    panels: list[dict[str, Any]] = []
    y = 0
    for slo in spec.slos:
        slo_panels, y = _slo_panels(spec, slo, ids, y)
        panels.extend(slo_panels)
    return {
        "uid": dashboard_uid(spec.service),
        "title": f"SLOs / {spec.service}",
        "tags": ["slo", "slo-as-code", spec.service],
        "description": "Generated by slo-as-code. Edit the spec, not this file.",
        "editable": False,
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "1m",
        "time": {"from": "now-24h", "to": "now"},
        "graphTooltip": 1,
        "templating": {
            "list": [
                {
                    "name": "datasource",
                    "label": "Prometheus",
                    "type": "datasource",
                    "query": "prometheus",
                    "current": {},
                    "hide": 0,
                    "refresh": 1,
                    "options": [],
                }
            ]
        },
        "annotations": {"list": []},
        "links": [],
        "panels": panels,
    }
