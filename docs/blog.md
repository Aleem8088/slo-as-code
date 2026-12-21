# slo-as-code: one YAML file in, tested burn-rate alerts out

I write an SLO once, and a small CLI turns it into the Prometheus rules, alerts and Grafana dashboard that I would otherwise copy by hand and get wrong.

![How slo-as-code works](img/how-it-works.svg)

*The diagram is animated. A GIF of the same loop is in [`img/how-it-works.gif`](img/how-it-works.gif) for places that do not play SVG.*

## In one minute

- A spec is a short YAML file: service, objective (say 99.9), window (default 30d) and an SLI given as plain counter selectors or a histogram plus a threshold.
- `slo-as-code validate` checks it with pydantic models and a small PromQL selector parser. Errors name the field, for example `slos[0].windw: unknown field`.
- `slo-as-code generate` writes recording rules, multi-window multi-burn-rate alerts (the method from the Google SRE workbook) and a Grafana dashboard. `--check` fails when the committed files are stale.
- In CI, `promtool test rules` feeds synthetic series to the generated rules and asserts which alerts fire: a fast burn pages, a slow burn opens a ticket and never pages, a short outage stops paging once it is over.
- A compose demo loads everything into real Prometheus and Grafana, and a smoke test checks that every rule is healthy and every dashboard is provisioned.
- I built it from scratch. Every service, metric and number in `examples/` is sample data, and the demo runs on synthetic traffic.

## The problem

Burn-rate alerts are the right way to alert on an SLO. They are also tedious to write. One SLO with the workbook defaults needs error ratios over seven windows (5m, 30m, 1h, 2h, 6h, 1d, 3d), two alerts that each combine two window pairs, and thresholds like `14.4 * (1 - 0.999)`.

Picture a platform team with twenty services. Each one got its alert rules by copying the previous service's file and editing it. Somewhere in there is a `[1h]` where a `[6h]` should be, a threshold that still belongs to a 99.5% objective after someone tightened it to 99.9%, and an error counter like `http_requests_total{code=~"5.."}` that has no series at all until the first 500, so the SLI panel reads "No data" on the healthiest service in the fleet.

None of these mistakes shows up in review, and none of them shows up in production until the moment the alert should have fired. That is the worst time to find out.

So I wanted three things:

1. The generator owns the PromQL. Humans write intent (objective, window, which counters), not expressions.
2. The spec is validated with errors that point at the line to fix.
3. The alert behaviour is unit-tested against synthetic series in CI, against exactly the rules the generator emits today.

## How it works, step by step

The numbers match the diagram.

### 1. Write spec

A spec lives next to the service, for example [`examples/checkout-api.slo.yaml`](../examples/checkout-api.slo.yaml). It has a service name, optional labels, and one or more SLOs:

```yaml
slos:
  - name: availability
    description: Checkout requests that do not fail with a 5xx.
    objective: 99.9
    window: 30d
    sli:
      ratio:
        bad: http_requests_total{service="checkout-api",code=~"5.."}
        total: http_requests_total{service="checkout-api"}
```

Two SLI kinds exist. A **ratio** SLI takes `total` plus either `bad` or `good`. A **latency** SLI takes a classic histogram name and a threshold that must be one of its bucket boundaries. Alerting uses the workbook defaults unless the SLO overrides them; [`examples/payments-worker.slo.yaml`](../examples/payments-worker.slo.yaml) recalculates them for a 28 day window.

### 2. Validate

`slo-as-code validate examples` loads every `*.slo.yaml` file into pydantic models with `extra="forbid"`, so a typo in a key is an error rather than a silently ignored field. Selectors go through a deliberately small parser in `promql.py` that only accepts plain instant-vector selectors. Anything with `(`, `)`, `[` or `]` is rejected with a hint, because the generator adds `rate()` and the range itself.

A broken spec takes the failure path in the diagram: one line per problem, exit code 1, nothing generated.

```text
bad.slo.yaml: error: slos[0].sli.ratio.bad: 'rate(http_requests_total{code=~"5.."}[5m])': expected a plain selector such as 'http_requests_total{job="api",code=~"5.."}'; do not wrap it in rate() or sum() and do not add a [range], the generator does that
bad.slo.yaml: error: slos[0].windw: unknown field (check the spelling; see schema/slo-spec.v1.json)
```

Validation also catches things a schema alone cannot: a short window that is not shorter than its long window, a burn rate that would need an error ratio above 100%, a long window longer than the SLO window, reserved labels such as `severity`, and two specs that claim the same service. Warnings (for example, default burn rates on a non-30d window) can fail the run with `--strict`.

### 3. Prove in CI

`slo-as-code generate examples --out generated` writes one rule file and one dashboard per service. For `checkout-api` that is 32 rules (promtool counts them) and one dashboard. The generated files are committed, and CI runs:

- `generate --check`, which fails if any committed file differs from what the specs produce, or if a generated file no longer has a spec;
- `promtool check rules --lint=all --lint-fatal` over every generated rule file;
- `promtool test rules` over 11 test cases in [`tests/promtool/`](../tests/promtool), run against rules generated from a fixture spec that is itself drift-checked.

The same check is available as a composite GitHub Action and as pre-commit hooks for other repos.

### 4. Load rules

Prometheus reads the generated files through `rule_files`. In the compose demo, [`deploy/compose/prometheus/prometheus.yml`](../deploy/compose/prometheus/prometheus.yml) mounts them as `/etc/prometheus/rules/*.rules.yaml`. Each SLO becomes one rule group named `slo-<service>-<slo>`.

### 5. Scrape

Prometheus scrapes the service's counters. In the demo the "service" is a standard-library exporter that produces steady synthetic traffic for three example services and accepts `POST /incident` to raise the error ratio for a while. Recording rules then compute `slo:sli_error:ratio_rate<window>` for every window the alerts need, plus the period ratio, the objective, the error budget and the budget remaining.

### 6. Fire alert

Each severity gets one `ErrorBudgetBurn` alert that ORs its window pairs. Each pair needs both the long and the short window above the same threshold:

| severity | long window | short window | burn rate | at 99.9% fires above |
|---|---|---|---|---|
| page | 1h | 5m | 14.4x | 1.44% errors |
| page | 6h | 30m | 6x | 0.6% |
| ticket | 1d | 2h | 3x | 0.3% |
| ticket | 3d | 6h | 1x | 0.1% |

The long window decides how much budget must burn before anyone is told. The short window makes the alert stop quickly once the burn stops. In the diagram, each pair lights its short window first and the long one later. That order is real: in the demo, at 5% errors on a 99.9% SLO the 5m window crosses 1.44% within a few minutes, but the 1h window only gets there after roughly 17 minutes (0.0144 / 0.05 of an hour). That delay is the trade the method makes between detection time and precision.

### 7. Page

The `severity` label is how Alertmanager tells a page from a ticket. A fast burn goes down the page path. The promtool "fast burn" test proves it: after a clean day, 2% errors (about 20x the sustainable rate) does not page at 30 minutes, pages at 50 minutes, and has not opened a ticket yet.

I do not generate Alertmanager routing, and there is no Alertmanager in the demo (alerts show on the Prometheus alerts page). The rules carry `severity` and any labels you add, and routing stays in your own config. The diagram marks that card "routing is yours" for this reason.

### 8. Ticket

A slow burn goes down the other path. The "slow burn" test runs 0.2% errors (2x) from the start: a ticket fires, and a page never does. At 2x the whole 30 day budget would be gone in 15 days, which deserves attention during working hours, not at 3am.

### 9. Dashboard

Grafana queries Prometheus. The generated dashboard has a row per SLO: SLI over the window, objective, error budget remaining, current burn rate, burn rate by window with the alert thresholds drawn as dashed lines, the SLI over time and the budget over time.

The draining bar in the diagram uses the numbers from the `budget` command's README example: 0.2% errors on a 99.9% SLO is a 2x burn, so after 10 days 66.7% of the budget is consumed and 33.3% remains.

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
```

## Under the hood

### Selectors, not PromQL, in the spec

The spec takes plain counter selectors and the generator writes `sum(rate(...[w]))` itself. From [`src/slo_as_code/rules.py`](../src/slo_as_code/rules.py):

```python
    @staticmethod
    def _sum_rate(selector: Selector, window: str) -> str:
        return f"sum(rate({selector.render()}[{window}]))"
```

Because the spec never contains a range, nobody can hard-code `[5m]` into an expression that is reused for a 6h window, and nobody can `rate()` a gauge. Parsing the selectors (instead of pasting strings) also lets the latency SLI add `le="0.3"` safely and lets `validate` point at the exact problem.

The cost is flexibility. There is no way to express an SLI that needs `label_replace` or a join. I would rather add SLI kinds than accept free-form PromQL, because free-form PromQL brings back every mistake the tool exists to prevent.

### `or vector(0)` on bad counters, nothing on good counters

This is the decision I find most interesting, because the two halves look inconsistent until you think about what a missing series means. Also from `rules.py`:

```python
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
```

A missing *bad* series on a healthy service is normal, so it becomes zero. A missing *good* series is almost always a configuration mistake, and treating it as "every request failed" would page someone at night for a typo. Here it produces no SLI at all. Both behaviours have promtool tests: "missing bad-counter series means zero errors, not no data" and "missing good series gives no SLI rather than a false page". `SLODataMissing` covers the case where the total counter disappears.

The trade-off is a blind spot that the README admits: a latency threshold that is not a real bucket boundary gives an empty SLI, and `SLODataMissing` does not fire because the total still exists. Checking specs against a live Prometheus would close that gap; it is not done.

### Alert windows from raw counters, the SLO window from recorded 5m rates

The 30 minute to 3 day error ratios are computed from raw counters so the alerts are exact. The 30 day ratio is different:

```python
    # Traffic-weighted error ratio over the whole SLO window, computed from the
    # 5m recordings so Prometheus never has to rate() raw counters over 30 days.
    rules.append(
        {
            "record": PERIOD_RATIO,
            "expr": f"sum_over_time({BAD_RATE}{sel}[{slo.window}]) / sum_over_time({TOTAL_RATE}{sel}[{slo.window}])",
            "labels": labels,
        }
    )
```

`sum_over_time` of the recorded 5m rates is cheap and traffic-weighted, which is close enough for a dashboard and a budget number. It depends on the rule evaluation interval staying constant, and a quiet weekend weighs the same as a busy Monday in the `budget` command. The 3d alert window is still the expensive part on a big Prometheus; splitting long windows into a slower rule group would help and is not done.

### Exact decimals for thresholds

`14.4 * (1 - 0.999)` in floating point is `0.014400000000000013`. That is harmless to Prometheus but ugly in a diff, and the generated files are committed precisely so reviewers read them. The spec keeps the objective as a `Decimal`. From [`src/slo_as_code/spec.py`](../src/slo_as_code/spec.py):

```python
    @property
    def error_budget(self) -> Decimal:
        """Allowed error ratio, e.g. 0.001 for a 99.9% objective (exact decimal)."""
        return (Decimal(100) - Decimal(str(self.objective))) / 100
...
    def burn_threshold(self, burn_rate: float) -> Decimal:
        return Decimal(str(burn_rate)) * self.error_budget
```

So the generated page alert reads `> 0.0144`, and the alert description says "above 1.44% (14.4x burn rate)", which the promtool tests assert word for word.

## How I tested it

| Layer | What it checks | Where it runs |
|---|---|---|
| pytest | 166 tests: spec validation messages, selector parser, rule expressions, dashboard layout, budget maths, CLI exit codes, drift detection, committed schema and generated files are current. Coverage gate 95%; a local run reports 99.40%. | CI on Python 3.11, 3.12, 3.13, 3.14 and 3.15; locally with `make test` |
| `promtool check rules` | every generated rule file parses and passes `--lint=all --lint-fatal` (32 + 16 + 32 rules for the three examples, 47 for the fixture) | CI and `make promtool-check` |
| `promtool test rules` | 11 test cases of alert behaviour on synthetic series | CI and `make promtool-test` |
| action self-test | the composite action passes on the examples and fails on a broken spec | CI, job `action` |
| image | builds, validates, checks drift and runs `budget` inside the container; runs as UID 65532 | CI and `make image-test` |
| compose smoke test | Prometheus loads every generated group with all rules healthy, budget series are recorded, Grafana provisions every dashboard | CI and `make demo && make demo-test` |

The pytest count breaks down as 36 spec, 34 duration, 33 selector parser, 26 CLI, 19 budget, 11 rules and 7 dashboard tests.

The promtool scenarios are the part I trust most, because they test behaviour rather than strings:

- **Fast burn**: after a clean day, 2% errors. Nothing at 30 minutes, a page at 50 minutes, no ticket yet.
- **Slow burn**: 0.2% errors from the start. A ticket, and never a page.
- **Medium burn**: 0.7% (7x) stays under the 1h/5m threshold, and the page comes from the 6h/30m pair.
- **Short outage**: 5 minutes of 100% errors. It pages during the outage and is still paging 15 minutes later, because the 30m window still holds the spike. At 35 minutes the page has cleared but the ticket remains, because 300 failed requests are about 12% of the month's budget.
- **Healthy**: 0.05% for a day. Nothing fires, and the budget remaining reads 0.5.
- **No 5xx series at all**: the error ratio is 0, not "no data".
- **No SLI data**: `SLODataMissing` fires after 30 minutes.
- **Latency regression**: 25% of requests slower than 300 ms pages; all-fast traffic records exactly 0.
- **Good/total form**: 10% failed jobs on a 99.5% SLO pages.
- **Missing good series**: no SLI and no alert, rather than a false 100%-error page.

The short outage test is the one I would show anyone who doubts the method:

```yaml
      # 35 minutes after: both short windows are clean -> page resolved.
      - eval_time: 1d40m
        alertname: ErrorBudgetBurn
        exp_alerts:
          - exp_labels: *ticket
            exp_annotations: *ticket_annotations
```

Without the short window, a single-window 1h alert would keep paging for most of an hour after the outage ended.

## What broke along the way

The commit history of this repo is short, so I will not pretend there was a dramatic incident. The real traps are recorded in the code and the README, and each one has a guard:

- **Prometheus 3 rewrites `le` labels.** Classic histogram bucket labels are normalised on ingestion, so `le="1"` is stored as `le="1.0"`. A latency SLI with a threshold of `1` would select nothing. `le_label_value()` in `promql.py` renders thresholds the same way Prometheus 3 stores them.
- **Float noise in thresholds and test values.** The thresholds problem is above. The promtool tests hit the same issue in recorded ratios (`0.007000000000000037`), so those assertions use `round(..., 0.0001)`.
- **promtool rejects unknown top-level keys** in test files, so the expected page and ticket labels cannot be defined once in a `vars:` block. They are anchored where they first appear (`&page`, `&ticket`) and reused with YAML aliases.
- **promtool's duplicate-rule lint.** When several SLOs share a file, rules could collide. Every rule now carries the SLO's labels explicitly, even where the expression would keep them anyway, which keeps them unique.

## Limitations and what I'd do next

- SLIs are per service as a whole. There is no `by (route)` or per-tenant SLO in one spec.
- Only classic histograms. Native histograms would need `histogram_fraction()`, which is not implemented.
- `validate` checks the spec and the selector syntax, not that the metrics exist. Checking a spec against a live Prometheus would be my next step.
- The period ratio and the `budget` command assume steady traffic and a constant evaluation interval. `budget` is offline arithmetic and does not query Prometheus.
- Alertmanager routing is not generated, and the demo has no Alertmanager.
- The 3d window is evaluated every rule interval over raw counters. Moving long windows to a slower rule group would help.
- Nobody uses it in production. It is a portfolio project, tested as described above and nothing more.

## Try it yourself

Needs Python 3.11+. Docker is only needed for promtool and the demo.

```bash
git clone https://github.com/Aleem8088/slo-as-code && cd slo-as-code
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

slo-as-code validate examples
slo-as-code generate examples --out generated --check
```

To watch an alert fire against real Prometheus and Grafana:

```bash
make demo
curl -X POST "http://127.0.0.1:9101/incident?service=checkout-api&error_ratio=0.05&minutes=60"
```

Then open <http://127.0.0.1:9090/alerts> and <http://127.0.0.1:3000> (folder "SLOs"). `make demo-down` cleans up.

## Glossary

- **SLI (service level indicator)**: the measurement, here the share of good events, for example requests that did not return a 5xx.
- **SLO (service level objective)**: the target for the SLI over a window, for example 99.9% over 30 days.
- **Error budget**: the failures the SLO allows. At 99.9% it is 0.1% of events, about 43 minutes of full outage per 30 days.
- **Burn rate**: how fast the budget is being spent relative to the sustainable pace. 1x spends exactly the budget over the window; 14.4x spends 2% of a 30 day budget in an hour.
- **Multi-window alert**: an alert that needs a long window (enough budget burned) and a short window (still burning now) to both be above the threshold.
- **Recording rule**: a Prometheus rule that precomputes an expression and stores it as a new series, so alerts and dashboards read a cheap metric.
- **promtool**: the Prometheus command-line tool. `check rules` validates rule files; `test rules` runs unit tests with synthetic series and expected alerts.
- **Drift check**: `generate --check`, which fails when the committed generated files no longer match what the specs produce.
- **Classic histogram**: a Prometheus histogram stored as cumulative `_bucket` counters labelled with an upper bound `le`, plus `_count` and `_sum`.
- **Alertmanager**: the component that receives alerts from Prometheus and routes them to receivers such as a pager or a ticket queue, based on labels like `severity`.
