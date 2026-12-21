# slo-as-code

[![ci](https://github.com/Aleem8088/slo-as-code/actions/workflows/ci.yml/badge.svg)](https://github.com/Aleem8088/slo-as-code/actions/workflows/ci.yml)

I write an SLO once, in a small YAML file, and a CLI turns it into everything
Prometheus and Grafana need: recording rules, multi-window multi-burn-rate
alerts (the method from the Google SRE workbook), and a dashboard. Then I
prove the alerts behave with `promtool test rules`: a fast burn pages, a slow
burn opens a ticket and does not page, and a short outage stops paging once
it is over.

I built it from scratch. Every service, metric and number in `examples/` is
sample data, and the compose demo runs on synthetic traffic.

![How slo-as-code works: animated data flow](docs/img/how-it-works.svg)

[Read the full write-up](docs/blog.md) for a step-by-step walkthrough. A GIF of
the same animation for sharing is in [`docs/img/how-it-works.gif`](docs/img/how-it-works.gif).

## The problem

Burn-rate alerts are the right way to alert on SLOs, but writing them by hand
is error-prone. One SLO needs seven error-ratio windows, two alerts that
combine four window pairs, and thresholds like `14.4 * (1 - 0.999)`. Copy that
for every service and somebody eventually has a `[1h]` where a `[6h]` should
be, a threshold for the wrong objective, or an error counter that does not
exist until the first 500, so the SLI reads "No data" on a healthy service.

None of those mistakes shows up until the alert should have fired. So the
generator owns the PromQL, the spec is validated with errors that point at
the line to fix, and the alert behaviour is unit-tested against synthetic
series in CI.

## How it fits together

```mermaid
flowchart LR
    spec["*.slo.yaml<br/>(service, objective,<br/>SLI selectors)"] --> validate["slo-as-code validate<br/>pydantic schema +<br/>selector parser"]
    validate --> generate["slo-as-code generate"]
    generate --> rules["generated/rules/*.rules.yaml<br/>recording rules +<br/>burn-rate alerts"]
    generate --> dash["generated/dashboards/*.json<br/>Grafana dashboard"]
    rules --> promtool["CI: promtool check rules<br/>promtool test rules"]
    rules --> prom["Prometheus"]
    dash --> grafana["Grafana"]
    prom --> grafana
    prom --> am["Alertmanager<br/>(page / ticket by severity)"]
    spec --> budget["slo-as-code budget<br/>remaining budget,<br/>time to exhaustion"]
```

## A spec

```yaml
apiVersion: slo-as-code/v1
service: checkout-api
labels:
  team: payments
slos:
  - name: availability
    description: Checkout requests that do not fail with a 5xx.
    objective: 99.9
    window: 30d
    sli:
      ratio:
        bad: http_requests_total{service="checkout-api",code=~"5.."}
        total: http_requests_total{service="checkout-api"}

  - name: latency
    description: Checkout requests served in under 300 ms (health checks excluded).
    objective: 99
    sli:
      latency:
        histogram: http_request_duration_seconds
        threshold: 0.3
        selector: '{service="checkout-api",route!="/healthz"}'
```

Two SLI kinds are supported:

- **ratio**: `total` plus either `bad` or `good`, each a plain counter selector.
- **latency**: a classic Prometheus histogram and a threshold that must be one
  of its bucket boundaries. Good events are the `le` bucket, total is `_count`.

Alerting defaults to the workbook's four windows for a 30 day SLO and can be
changed per SLO (see [`examples/payments-worker.slo.yaml`](examples/payments-worker.slo.yaml),
which recalculates them for a 28 day window):

| severity | long window | short window | burn rate | at 99.9% fires above |
|---|---|---|---|---|
| page | 1h | 5m | 14.4x | 1.44% errors |
| page | 6h | 30m | 6x | 0.6% |
| ticket | 1d | 2h | 3x | 0.3% |
| ticket | 3d | 6h | 1x | 0.1% |

The full schema is [`schema/slo-spec.v1.json`](schema/slo-spec.v1.json)
(generated from the pydantic models; the example specs point editors at it).

## What gets generated

For each SLO, one rule group with:

- `slo:sli_total:rate5m` and `slo:sli_bad:rate5m`
- `slo:sli_error:ratio_rate<window>` for every window the alerts use (5m, 30m, 1h, 2h, 6h, 1d, 3d by default)
- `slo:sli_error:ratio_period`: traffic-weighted error ratio over the whole SLO window
- `slo:objective:ratio`, `slo:error_budget:ratio`, `slo:error_budget_remaining:ratio`
- an `ErrorBudgetBurn` alert per severity, each OR-ing its window pairs
- an `SLODataMissing` alert when the SLI's total counter disappears

A generated page alert ([`generated/rules/checkout-api.rules.yaml`](generated/rules/checkout-api.rules.yaml)):

```yaml
- alert: ErrorBudgetBurn
  expr: |-
    (slo:sli_error:ratio_rate1h{service="checkout-api",slo="availability"} > 0.0144 and slo:sli_error:ratio_rate5m{service="checkout-api",slo="availability"} > 0.0144)
      or
    (slo:sli_error:ratio_rate6h{service="checkout-api",slo="availability"} > 0.006 and slo:sli_error:ratio_rate30m{service="checkout-api",slo="availability"} > 0.006)
  labels:
    team: payments
    service: checkout-api
    slo: availability
    severity: page
```

The Grafana dashboard has a row per SLO: SLI over the window, objective, error
budget remaining, current burn rate, burn rate by window with the alert
thresholds drawn as dashed lines, the SLI over time, and the budget over time.

## Quickstart

Needs Python 3.11+. Docker is only needed for promtool and the demo.

```bash
git clone https://github.com/Aleem8088/slo-as-code && cd slo-as-code
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

slo-as-code validate examples
slo-as-code generate examples --out generated
slo-as-code generate examples --out generated --check   # exit 1 if committed files are stale
```

A spec with mistakes gets one line per problem, with the path to the field:

```text
$ slo-as-code validate bad.slo.yaml
bad.slo.yaml: error: slos[0].sli.ratio.bad: 'rate(http_requests_total{code=~"5.."}[5m])': expected a plain selector such as 'http_requests_total{job="api",code=~"5.."}'; do not wrap it in rate() or sum() and do not add a [range], the generator does that
bad.slo.yaml: error: slos[0].windw: unknown field (check the spelling; see schema/slo-spec.v1.json)
```

### Error budget arithmetic

`budget` answers "we have seen X% errors over the last N days, how much budget
is left and when does it run out?". It reads the objective, window and alert
thresholds from a spec, or takes `--objective`/`--window` directly:

```text
$ slo-as-code budget --spec examples/checkout-api.slo.yaml --slo availability --error-ratio 0.2% --elapsed 10d
Objective                 99.9% over 30d
Error budget              0.1% of events (= 43m12s of full outage per 30d)
Observed error ratio      0.2% over the last 10d
Burn rate                 2.00x
Budget consumed           66.7%
Budget remaining          33.3%
Time to exhaustion        5d (before the window ends in 20d)
Burn alerts at this rate  ticket (3d/6h at 1x)

Assumes evenly spread traffic over the window; bursty traffic skews these numbers.
```

`--forecast-error-ratio` projects forward with a different (say, last hour's)
error ratio, and `--format json` is there for scripts.

### See it running

```bash
make demo          # or: docker compose -f deploy/compose/docker-compose.yml up -d --wait
```

- Grafana: <http://127.0.0.1:3000> (anonymous viewer, folder "SLOs")
- Prometheus alerts: <http://127.0.0.1:9090/alerts>

The demo exporter produces steady synthetic traffic for the three example
services. To watch a burn-rate alert fire, start an incident:

```bash
curl -X POST "http://127.0.0.1:9101/incident?service=checkout-api&error_ratio=0.05&minutes=60"
curl -X POST "http://127.0.0.1:9101/incident?service=search-api&slow_ratio=0.2&minutes=60"
```

At 5% errors on a 99.9% SLO the 5m window crosses 1.44% within a few minutes,
but the 1h window only gets there after roughly 17 minutes (0.0144 / 0.05 of an
hour), so that is when the page fires. That delay is how the method trades
detection time for precision. `make demo-down` cleans up.

### Container image and container usage

```bash
docker build -t slo-as-code .
docker run --rm -v "$PWD:/work" slo-as-code generate examples --out generated
```

The image is multi-stage, runs as UID 65532, and contains only the venv on a
digest-pinned `python:3.15-slim`. Tagged releases are pushed to
`ghcr.io/aleem8088/slo-as-code` by [`release.yml`](.github/workflows/release.yml)
with an SBOM and a build provenance attestation.

### Use it from another repo

GitHub Action (pin it to a commit SHA, as with any action):

```yaml
- uses: Aleem8088/slo-as-code@<commit-sha>
  with:
    paths: slos/
    generated-dir: generated/   # optional: also fail on stale generated files
    strict: "true"              # optional: warnings fail too
```

Errors show up as file annotations on the pull request.

pre-commit:

```yaml
- repo: https://github.com/Aleem8088/slo-as-code
  rev: <commit-sha>
  hooks:
    - id: slo-validate
    - id: slo-generate-check
      args: [slos/, --out, generated/]
```

## How it is tested

| Layer | What it checks | Where |
|---|---|---|
| pytest | spec validation messages, selector parser, rule expressions, dashboard layout, budget maths, CLI exit codes, drift detection, that the committed schema and generated files are current. Coverage gate at 95%. | [`tests/`](tests) |
| `promtool check rules` | every generated rule file parses and is valid PromQL | `make promtool-check` |
| `promtool test rules` | alert behaviour on synthetic series (below) | [`tests/promtool/`](tests/promtool) |
| action self-test | the composite action passes on the examples and fails on a broken spec | `ci.yml`, job `action` |
| image | builds, validates, checks drift and runs `budget` inside the container, runs as non-root | `make image-test` |
| compose smoke test | Prometheus loads every generated group with all rules healthy, budget series are recorded, Grafana provisions every dashboard | [`deploy/compose/smoke_test.py`](deploy/compose/smoke_test.py) |

The promtool tests run against rules generated from
[`tests/promtool/fixture.slo.yaml`](tests/promtool/fixture.slo.yaml), and CI
fails if those rules are stale, so the tests always exercise what the
generator emits today. The scenarios:

- **Fast burn**: after a clean day, 2% errors (about 20x). Nothing at 30
  minutes, a page at 50 minutes, and no ticket yet.
- **Slow burn**: 0.2% errors (2x) from the start. A ticket, and never a page.
- **Medium burn**: 0.7% (7x) stays under the 1h/5m threshold, and the page
  comes from the 6h/30m pair.
- **Short outage**: 5 minutes of 100% errors. It pages during the outage and
  is still paging 15 minutes later (the 30m window holds the spike). At 35
  minutes the page has cleared but the ticket remains, because 300 failed
  requests are about 12% of the month's budget.
- **Healthy**: 0.05% (0.5x) for a day. Nothing fires, and the budget remaining reads 0.5.
- **No 5xx series at all**: the error ratio is 0, not "no data".
- **No SLI data**: `SLODataMissing` fires after 30 minutes.
- **Latency regression**: 25% of requests slower than 300 ms pages; all-fast traffic records exactly 0.
- **Good/total form**: 10% failed jobs on a 99.5% SLO pages.
- **Missing good series** (typo, or a threshold that is not a bucket): no SLI and no alert, rather than a false 100%-error page.

Everything runs locally with `make ci` (lint, tests, drift check, promtool) and
`make image-test` / `make demo && make demo-test`.

## Design decisions and trade-offs

- **Selectors, not PromQL, in the spec.** The spec takes plain counter
  selectors and the generator writes `sum(rate(...[w]))` itself. That rules out
  a whole class of mistakes (a hard-coded `[5m]`, a `rate` of a gauge) and lets
  `validate` parse the selector and point at the error. The cost is
  flexibility: there is no way to express an SLI that needs `label_replace` or
  a join. I would rather add SLI kinds than accept free-form PromQL.
- **`or vector(0)` on bad counters, nothing on good counters.** Error counters
  often have no series until the first error. Without the fallback a healthy
  service shows "No data". A missing *good* series is different: it usually
  means a typo or a latency threshold that is not a bucket boundary, and
  treating that as 100% errors would page someone for a config mistake. Here
  it produces no SLI, and `SLODataMissing` covers a missing total.
- **Alert windows from raw counters, the SLO window from recorded 5m rates.**
  The 1h to 3d error ratios are computed from the raw counters so the alerts
  are exact. The 30 day ratio is `sum_over_time` of the recorded 5m rates
  instead, so Prometheus never runs `rate()` over 30 days of raw samples. It is
  traffic-weighted and close enough for a dashboard and a budget number, but it
  depends on the rule evaluation interval staying constant.
- **One alert per severity, OR-ing window pairs.** This follows the workbook:
  a single `ErrorBudgetBurn{severity="page"}` instead of one alert per window
  pair, so Alertmanager sees one incident. The description lists every window
  and threshold, so the reader does not have to work out which pair fired.
- **No `for:` by default.** The short window already stops one bad scrape from
  paging. `for` can still be set per severity.
- **Exact decimals for thresholds.** `14.4 * (1 - 0.999)` in floats is
  `0.014400000000000013`. Thresholds are computed with `Decimal` so the rules
  read `> 0.0144`.
- **Generated files are committed.** Reviewers see the PromQL diff in the pull
  request, and `generate --check` (in CI, the action and the pre-commit hook)
  fails when a spec changes without regenerating.
- **Prometheus 3 `le` labels.** Prometheus 3 normalises classic histogram
  bucket labels (`le="1"` is stored as `le="1.0"`), so thresholds are rendered
  the same way.

## Limitations and what is not done

- SLIs are per service as a whole. There is no `by (route)` or per-tenant SLO
  in one spec.
- Only classic histograms. Native histograms would need
  `histogram_fraction()`; that is not implemented.
- `validate` checks the spec and the selector syntax, but not that the metrics
  exist. A threshold that is not a real bucket boundary is only caught at
  runtime (the SLI is empty and `SLODataMissing` does not fire because the
  total exists). Checking against a live Prometheus would be the next step.
- The period ratio and the `budget` command assume steady traffic and a
  constant evaluation interval. A quiet weekend and a busy Monday weigh the
  same in the budget command.
- `budget` is offline arithmetic. It does not query Prometheus.
- Alert routing (Alertmanager config) is not generated. The rules only carry
  `severity` and the labels you add.
- No Alertmanager in the demo. Alerts are visible on the Prometheus alerts page.
- The 3d window is evaluated every rule interval over raw counters, which is
  the expensive part on a large Prometheus. Splitting long windows into a
  slower rule group would help and is not done.
- Not used by anyone in production. It is a portfolio project, tested as
  described above and nothing more.

## Repo layout

```text
src/slo_as_code/       CLI and library
  spec.py              pydantic models, validation rules, YAML loading
  promql.py            small parser for instant-vector selectors
  rules.py             recording rules and burn-rate alerts
  dashboard.py         Grafana dashboard JSON
  budget.py            error budget arithmetic
  cli.py               validate / generate / budget / schema
examples/              three sample services (*.slo.yaml)
generated/             rules and dashboards generated from examples/ (committed)
schema/                JSON Schema for the spec, generated from the models
tests/                 pytest suite
tests/promtool/        promtool unit tests and the fixture spec they run against
deploy/compose/        Prometheus + Grafana + synthetic exporter demo, smoke test
action.yml             reusable GitHub Action
.pre-commit-hooks.yaml pre-commit hooks for other repos
Dockerfile             container image
.github/workflows/     ci.yml (every push and PR), release.yml (tags)
```

## License

MIT. See [LICENSE](LICENSE).
