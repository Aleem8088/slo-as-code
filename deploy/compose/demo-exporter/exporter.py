"""Synthetic traffic for the compose demo. Standard library only.

Exposes the metrics the example specs select on:

  http_requests_total{service, route, code}
  http_request_duration_seconds_bucket/_count/_sum{service, route, le}
  jobs_processed_total{service, outcome}

Traffic is random but steady. To watch a burn-rate alert fire, start an incident:

  curl -X POST "http://127.0.0.1:9101/incident?service=checkout-api&error_ratio=0.05&minutes=60"
  curl -X POST "http://127.0.0.1:9101/incident?service=search-api&slow_ratio=0.2&minutes=60"

This is demo data, not a load generator; nothing here is measured.
"""

from __future__ import annotations

import json
import math
import os
import random
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BUCKETS = (0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0)


@dataclass
class HttpService:
    name: str
    routes: tuple[str, ...]
    rps: float
    error_ratio: float
    median_latency: float
    slow_ratio: float = 0.0
    error_codes: tuple[str, ...] = ("500", "502", "503")
    requests: dict[tuple[str, str], float] = field(default_factory=dict)
    buckets: dict[tuple[str, float], int] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    sums: dict[str, float] = field(default_factory=dict)
    incident_until: float = 0.0
    incident_error_ratio: float = 0.0
    incident_slow_ratio: float = 0.0


@dataclass
class Worker:
    name: str
    jobs_per_second: float
    failure_ratio: float
    jobs: dict[str, int] = field(default_factory=dict)
    incident_until: float = 0.0
    incident_error_ratio: float = 0.0


LOCK = threading.Lock()
HTTP_SERVICES = {
    "checkout-api": HttpService(
        "checkout-api", ("/cart", "/checkout", "/healthz"), rps=40, error_ratio=0.0004, median_latency=0.08
    ),
    "search-api": HttpService(
        "search-api",
        ("/search", "/suggest"),
        rps=80,
        error_ratio=0.0002,
        median_latency=0.12,
        error_codes=("500", "429"),
    ),
}
WORKERS = {"payments-worker": Worker("payments-worker", jobs_per_second=5, failure_ratio=0.002)}


def _poisson(lam: float) -> int:
    # Knuth's method is fine for the small rates used here.
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= random.random()  # noqa: S311 - demo data, not security sensitive
        if p <= limit:
            return k
        k += 1


def tick() -> None:
    now = time.time()
    with LOCK:
        for svc in HTTP_SERVICES.values():
            in_incident = now < svc.incident_until
            err = svc.incident_error_ratio if in_incident else svc.error_ratio
            slow = svc.incident_slow_ratio if in_incident else svc.slow_ratio
            for _ in range(_poisson(svc.rps)):
                route = random.choice(svc.routes)  # noqa: S311
                failed = random.random() < err  # noqa: S311
                code = random.choice(svc.error_codes) if failed else "200"  # noqa: S311
                key = (route, code)
                svc.requests[key] = svc.requests.get(key, 0) + 1
                if random.random() < slow:  # noqa: S311
                    latency = random.uniform(0.6, 2.0)  # noqa: S311
                else:
                    latency = random.lognormvariate(math.log(svc.median_latency), 0.5)
                for le in BUCKETS:
                    if latency <= le:
                        svc.buckets[(route, le)] = svc.buckets.get((route, le), 0) + 1
                svc.counts[route] = svc.counts.get(route, 0) + 1
                svc.sums[route] = svc.sums.get(route, 0.0) + latency
        for worker in WORKERS.values():
            failure = worker.incident_error_ratio if now < worker.incident_until else worker.failure_ratio
            for _ in range(_poisson(worker.jobs_per_second)):
                outcome = "failure" if random.random() < failure else "success"  # noqa: S311
                worker.jobs[outcome] = worker.jobs.get(outcome, 0) + 1


def render_metrics() -> str:
    lines = [
        "# HELP http_requests_total Synthetic HTTP requests.",
        "# TYPE http_requests_total counter",
    ]
    with LOCK:
        for svc in HTTP_SERVICES.values():
            for (route, code), value in sorted(svc.requests.items()):
                lines.append(f'http_requests_total{{service="{svc.name}",route="{route}",code="{code}"}} {value}')
        lines += [
            "# HELP http_request_duration_seconds Synthetic request latency.",
            "# TYPE http_request_duration_seconds histogram",
        ]
        for svc in HTTP_SERVICES.values():
            for route in svc.routes:
                labels = f'service="{svc.name}",route="{route}"'
                for le in BUCKETS:
                    value = svc.buckets.get((route, le), 0)
                    lines.append(f'http_request_duration_seconds_bucket{{{labels},le="{le!r}"}} {value}')
                count = svc.counts.get(route, 0)
                lines.append(f'http_request_duration_seconds_bucket{{{labels},le="+Inf"}} {count}')
                lines.append(f"http_request_duration_seconds_count{{{labels}}} {count}")
                lines.append(f"http_request_duration_seconds_sum{{{labels}}} {svc.sums.get(route, 0.0):.6f}")
        lines += ["# HELP jobs_processed_total Synthetic background jobs.", "# TYPE jobs_processed_total counter"]
        for worker in WORKERS.values():
            for outcome in ("success", "failure"):
                lines.append(
                    f'jobs_processed_total{{service="{worker.name}",outcome="{outcome}"}} {worker.jobs.get(outcome, 0)}'
                )
    return "\n".join(lines) + "\n"


def start_incident(query: dict[str, list[str]]) -> tuple[int, dict[str, object]]:
    name = query.get("service", [""])[0]
    try:
        minutes = float(query.get("minutes", ["30"])[0])
        error_ratio = float(query.get("error_ratio", ["0"])[0])
        slow_ratio = float(query.get("slow_ratio", ["0"])[0])
    except ValueError:
        return 400, {"error": "minutes, error_ratio and slow_ratio must be numbers"}
    if not (0 < minutes <= 24 * 60 and 0 <= error_ratio <= 1 and 0 <= slow_ratio <= 1):
        return 400, {"error": "minutes must be in (0, 1440]; ratios in [0, 1]"}
    until = time.time() + minutes * 60
    with LOCK:
        if name in HTTP_SERVICES:
            svc = HTTP_SERVICES[name]
            svc.incident_until, svc.incident_error_ratio, svc.incident_slow_ratio = until, error_ratio, slow_ratio
        elif name in WORKERS:
            worker = WORKERS[name]
            worker.incident_until, worker.incident_error_ratio = until, error_ratio
        else:
            return 404, {"error": f"unknown service {name!r}", "services": [*HTTP_SERVICES, *WORKERS]}
    return 200, {"service": name, "minutes": minutes, "error_ratio": error_ratio, "slow_ratio": slow_ratio}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, content_type: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/metrics":
            self._send(200, render_metrics(), "text/plain; version=0.0.4")
        elif path == "/healthz":
            self._send(200, "ok\n", "text/plain")
        else:
            self._send(404, "not found\n", "text/plain")

    def do_POST(self) -> None:
        url = urlparse(self.path)
        if url.path != "/incident":
            self._send(404, "not found\n", "text/plain")
            return
        status, payload = start_incident(parse_qs(url.query))
        self._send(status, json.dumps(payload) + "\n", "application/json")

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    port = int(os.environ.get("PORT", "9101"))

    def loop() -> None:
        while True:
            tick()
            time.sleep(1)

    threading.Thread(target=loop, daemon=True).start()
    # Listens on all interfaces inside the container; compose publishes it on 127.0.0.1 only.
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104
    print(f"demo exporter listening on :{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
