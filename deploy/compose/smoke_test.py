"""Smoke test for the compose demo (standard library only).

Checks that Prometheus loaded every generated rule group without evaluation
errors, that the recorded SLO series exist, and that Grafana provisioned one
dashboard per service. Used by CI and `make demo-test`.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PROMETHEUS = "http://127.0.0.1:9090"
GRAFANA = "http://127.0.0.1:3000"
REPO = Path(__file__).resolve().parents[2]


def get(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - fixed localhost URLs
        return json.load(resp)


def wait_for(description: str, check: Any, timeout: float = 180) -> Any:
    deadline = time.monotonic() + timeout
    last_error = "no attempt yet"
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                print(f"ok: {description}")
                return result
            last_error = "condition not met"
        except Exception as exc:
            last_error = repr(exc)
        time.sleep(5)
    sys.exit(f"FAILED: {description} ({last_error})")


def expected_groups() -> set[str]:
    groups = set()
    for path in (REPO / "generated" / "rules").glob("*.rules.yaml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("- name: "):
                groups.add(line.removeprefix("- name: ").strip())
    return groups


def rules_healthy() -> bool:
    data = get(f"{PROMETHEUS}/api/v1/rules")
    groups = {g["name"]: g for g in data["data"]["groups"]}
    missing = expected_groups() - set(groups)
    if missing:
        raise RuntimeError(f"rule groups not loaded: {sorted(missing)}")
    for group in groups.values():
        for rule in group["rules"]:
            if rule.get("health") != "ok":
                raise RuntimeError(
                    f"{group['name']}: {rule.get('name')} health={rule.get('health')} {rule.get('lastError')}"
                )
    return True


def budget_series_present() -> bool:
    query = urllib.parse.quote("count(slo:error_budget_remaining:ratio)")
    result = get(f"{PROMETHEUS}/api/v1/query?query={query}")["data"]["result"]
    return bool(result) and int(float(result[0]["value"][1])) == len(expected_groups())


def dashboards_provisioned() -> bool:
    found = {d["uid"] for d in get(f"{GRAFANA}/api/search?type=dash-db") if d.get("uid", "").startswith("slo-")}
    wanted = {"slo-" + p.stem for p in (REPO / "generated" / "dashboards").glob("*.json")}
    if not wanted <= found:
        raise RuntimeError(f"missing dashboards: {sorted(wanted - found)}")
    return True


def main() -> None:
    print(f"expecting {len(expected_groups())} rule groups")
    wait_for("Prometheus loaded all generated rule groups and every rule is healthy", rules_healthy)
    wait_for("error budget series are being recorded for every SLO", budget_series_present)
    wait_for("Grafana provisioned a dashboard per service", dashboards_provisioned)


if __name__ == "__main__":
    main()
