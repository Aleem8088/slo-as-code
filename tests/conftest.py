from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from slo_as_code.spec import Spec, parse_spec

REPO = Path(__file__).resolve().parent.parent


def minimal_spec_data(**slo_overrides: Any) -> dict[str, Any]:
    slo: dict[str, Any] = {
        "name": "availability",
        "description": "Requests that are not 5xx.",
        "objective": 99.9,
        "sli": {
            "ratio": {
                "bad": 'http_requests_total{job="api",code=~"5.."}',
                "total": 'http_requests_total{job="api"}',
            }
        },
    }
    slo.update(slo_overrides)
    return {"apiVersion": "slo-as-code/v1", "service": "api", "slos": [slo]}


@pytest.fixture
def spec_data() -> dict[str, Any]:
    return minimal_spec_data()


@pytest.fixture
def spec(spec_data: dict[str, Any]) -> Spec:
    return parse_spec(spec_data, Path("api.slo.yaml"))


@pytest.fixture
def repo() -> Path:
    return REPO
