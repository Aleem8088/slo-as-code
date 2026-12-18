"""The SLO spec: pydantic models, validation rules and loading from YAML."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .durations import DurationError, format_duration, parse_duration
from .promql import LABEL_NAME_RE, METRIC_NAME_RE, SelectorError, parse_selector

API_VERSION = "slo-as-code/v1"

# Labels the generator sets itself. Letting users override them would break the
# selectors the generated rules use to find their own series.
RESERVED_LABELS = frozenset({"service", "slo", "severity", "alertname", "le"})

_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9_-]{0,61}[a-z0-9])?$")


def _pct(ratio: Decimal) -> str:
    return format((ratio * 100).normalize(), "f") + "%"


def _check_duration(value: str) -> str:
    try:
        return format_duration(parse_duration(value))
    except DurationError as exc:
        raise ValueError(str(exc)) from None


def _check_selector(value: str) -> str:
    try:
        parse_selector(value, require_metric=True)
    except SelectorError as exc:
        raise ValueError(str(exc)) from None
    return value.strip()


def _check_matchers(value: str) -> str:
    try:
        selector = parse_selector(value, allow_metric=False)
    except SelectorError as exc:
        raise ValueError(str(exc)) from None
    if "le" in selector.label_names():
        raise ValueError("do not add an 'le' matcher, it is derived from 'threshold'")
    return value.strip()


def _check_metric_name(value: str) -> str:
    if not METRIC_NAME_RE.match(value):
        raise ValueError(f"{value!r} is not a valid Prometheus metric name")
    for suffix in ("_bucket", "_count", "_sum"):
        if value.endswith(suffix):
            raise ValueError(
                f"give the histogram base name without the {suffix!r} suffix (for example {value[: -len(suffix)]!r})"
            )
    return value


def _check_name(value: str) -> str:
    if not _NAME_RE.match(value):
        raise ValueError(
            f"{value!r} must be 1-63 characters of lowercase letters, digits, '-' or '_', "
            "starting and ending with a letter or digit"
        )
    return value


def _check_labels(value: dict[str, str]) -> dict[str, str]:
    for key in value:
        if not LABEL_NAME_RE.match(key) or key.startswith("__"):
            raise ValueError(f"{key!r} is not a valid label name")
        if key in RESERVED_LABELS:
            raise ValueError(
                f"label {key!r} is reserved, the generator sets it (reserved: {', '.join(sorted(RESERVED_LABELS))})"
            )
    return value


Duration = Annotated[str, AfterValidator(_check_duration)]
SelectorText = Annotated[str, AfterValidator(_check_selector)]
MatchersText = Annotated[str, AfterValidator(_check_matchers)]
MetricName = Annotated[str, AfterValidator(_check_metric_name)]
Name = Annotated[str, AfterValidator(_check_name)]
Labels = Annotated[dict[str, str], AfterValidator(_check_labels)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class RatioSLI(_Strict):
    """Error ratio from two counters: ``bad/total`` or ``1 - good/total``."""

    total: SelectorText = Field(description='Counter selector for all events, e.g. http_requests_total{job="api"}.')
    bad: SelectorText | None = Field(
        default=None, description="Counter selector for failed events. Give bad or good, not both."
    )
    good: SelectorText | None = Field(
        default=None, description="Counter selector for successful events. Give bad or good, not both."
    )

    @model_validator(mode="after")
    def _one_of_good_bad(self) -> RatioSLI:
        if (self.bad is None) == (self.good is None):
            raise ValueError("ratio SLI needs exactly one of 'bad' or 'good' next to 'total'")
        return self


class LatencySLI(_Strict):
    """Share of requests slower than a histogram bucket boundary."""

    histogram: MetricName = Field(description="Classic histogram base name, e.g. http_request_duration_seconds.")
    threshold: float = Field(
        gt=0, description="Latency threshold in the histogram's unit. Must be an existing bucket boundary (le)."
    )
    selector: MatchersText = Field(
        default="", description='Label matchers only, e.g. \'{job="api",route!="/healthz"}\'.'
    )


class SLI(_Strict):
    ratio: RatioSLI | None = None
    latency: LatencySLI | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> SLI:
        if (self.ratio is None) == (self.latency is None):
            raise ValueError("sli needs exactly one of 'ratio' or 'latency'")
        return self


class BurnWindow(_Strict):
    long: Duration = Field(description="Long window; decides how much budget must burn before alerting.")
    short: Duration = Field(description="Short window; makes the alert stop quickly once the burn stops.")
    burn_rate: float = Field(gt=0, description="Multiple of the sustainable error rate that triggers the alert.")

    @model_validator(mode="after")
    def _short_below_long(self) -> BurnWindow:
        if parse_duration(self.short) >= parse_duration(self.long):
            raise ValueError(f"short window {self.short} must be shorter than long window {self.long}")
        return self


class BurnAlert(_Strict):
    severity: Name = Field(description="Value of the severity label, e.g. page or ticket.")
    for_: Duration | None = Field(
        default=None,
        alias="for",
        description="Optional Prometheus 'for' duration. Usually unnecessary with a short window.",
    )
    windows: list[BurnWindow] = Field(min_length=1)


def default_burn_alerts() -> list[BurnAlert]:
    # Google SRE workbook, chapter 5, "multiwindow, multi-burn-rate alerts",
    # tuned for a 30 day SLO window.
    return [
        BurnAlert(
            severity="page",
            windows=[
                BurnWindow(long="1h", short="5m", burn_rate=14.4),
                BurnWindow(long="6h", short="30m", burn_rate=6),
            ],
        ),
        BurnAlert(
            severity="ticket",
            windows=[
                BurnWindow(long="1d", short="2h", burn_rate=3),
                BurnWindow(long="3d", short="6h", burn_rate=1),
            ],
        ),
    ]


class NoDataAlert(_Strict):
    for_: Duration = Field(default="30m", alias="for")
    severity: Name = "ticket"


class Alerting(_Strict):
    enabled: bool = True
    labels: Labels = Field(default_factory=dict, description="Extra labels on every alert, e.g. team or routing keys.")
    annotations: dict[str, str] = Field(default_factory=dict, description="Extra annotations, e.g. runbook_url.")
    burn_alerts: list[BurnAlert] = Field(default_factory=default_burn_alerts, min_length=1)
    no_data: NoDataAlert | None = Field(
        default_factory=NoDataAlert,
        description="Alert when the SLI's total counter disappears. Set to null to disable.",
    )

    @field_validator("annotations")
    @classmethod
    def _annotation_keys(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not LABEL_NAME_RE.match(key):
                raise ValueError(f"{key!r} is not a valid annotation name")
            if key in ("summary", "description"):
                raise ValueError(f"annotation {key!r} is generated; add your own under a different key")
        return value

    @model_validator(mode="after")
    def _unique_severities(self) -> Alerting:
        seen = [a.severity for a in self.burn_alerts]
        dupes = sorted({s for s in seen if seen.count(s) > 1})
        if dupes:
            raise ValueError(f"severity {', '.join(dupes)} is used by more than one burn alert; merge their windows")
        return self


class SLO(_Strict):
    name: Name
    description: str = ""
    objective: float = Field(gt=0, lt=100, description="Target percentage of good events, e.g. 99.9.")
    window: Duration = Field(default="30d", description="Rolling SLO window.")
    labels: Labels = Field(default_factory=dict)
    sli: SLI
    alerting: Alerting = Field(default_factory=Alerting)

    @property
    def objective_ratio(self) -> Decimal:
        return Decimal(str(self.objective)) / 100

    @property
    def error_budget(self) -> Decimal:
        """Allowed error ratio, e.g. 0.001 for a 99.9% objective (exact decimal)."""
        return (Decimal(100) - Decimal(str(self.objective))) / 100

    @property
    def window_seconds(self) -> int:
        return parse_duration(self.window)

    def burn_threshold(self, burn_rate: float) -> Decimal:
        return Decimal(str(burn_rate)) * self.error_budget

    @model_validator(mode="after")
    def _alerting_fits_objective(self) -> SLO:
        window = self.window_seconds
        for alert in self.alerting.burn_alerts:
            for w in alert.windows:
                threshold = self.burn_threshold(w.burn_rate)
                if threshold >= 1:
                    raise ValueError(
                        f"burn rate {w.burn_rate}x on a {self.objective}% objective means an error "
                        f"ratio above {_pct(threshold)}, which can never happen; lower the burn rate "
                        "or tighten the objective"
                    )
                if parse_duration(w.long) > window:
                    raise ValueError(f"long window {w.long} is longer than the SLO window {self.window}")
        return self

    def rate_windows(self) -> list[str]:
        """All windows that need an error-ratio recording rule, shortest first."""
        windows = {"5m"}
        if self.alerting.enabled:
            for alert in self.alerting.burn_alerts:
                for w in alert.windows:
                    windows.add(w.long)
                    windows.add(w.short)
        return sorted(windows, key=parse_duration)


class Spec(_Strict):
    api_version: Literal["slo-as-code/v1"] = Field(alias="apiVersion")
    service: Name
    labels: Labels = Field(default_factory=dict, description="Labels added to every recorded series of this service.")
    slos: list[SLO] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_slo_names(self) -> Spec:
        names = [slo.name for slo in self.slos]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate SLO name(s): {', '.join(dupes)}")
        return self


class SpecError(Exception):
    """A spec file could not be loaded; ``problems`` are human-readable lines."""

    def __init__(self, path: Path, problems: list[str]) -> None:
        self.path = path
        self.problems = problems
        super().__init__(f"{path}: " + "; ".join(problems))


def _format_loc(loc: tuple[int | str, ...]) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += ("." if out else "") + part
    return out or "(top level)"


def _strip_internal_loc(loc: tuple[int | str, ...]) -> tuple[int | str, ...]:
    # pydantic adds discriminator steps such as "function-after[...]" for
    # Annotated validators; they mean nothing to someone editing YAML.
    return tuple(p for p in loc if not (isinstance(p, str) and "[" in p and "]" in p))


def format_validation_error(err: ValidationError) -> list[str]:
    lines = []
    for item in err.errors(include_url=False):
        loc = _format_loc(_strip_internal_loc(item["loc"]))
        msg = item["msg"]
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, ") :]
        if item["type"] == "extra_forbidden":
            msg = "unknown field (check the spelling; see schema/slo-spec.v1.json)"
        elif item["type"] == "missing":
            msg = "required field is missing"
        lines.append(f"{loc}: {msg}")
    return lines


def parse_spec(data: Any, path: Path) -> Spec:
    if not isinstance(data, dict):
        raise SpecError(path, ["(top level): expected a mapping with apiVersion, service and slos"])
    try:
        return Spec.model_validate(data)
    except ValidationError as exc:
        raise SpecError(path, format_validation_error(exc)) from None


def load_spec(path: Path) -> Spec:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SpecError(path, [f"cannot read file: {exc.strerror}"]) from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark is not None else ""
        problem = getattr(exc, "problem", None) or str(exc)
        raise SpecError(path, [f"invalid YAML: {where}{problem}"]) from None
    return parse_spec(data, path)


def lint_spec(spec: Spec) -> list[str]:
    """Non-fatal advice. Returned as warnings by ``validate``."""
    warnings = []
    default_windows = [a.model_dump(by_alias=True) for a in default_burn_alerts()]
    for slo in spec.slos:
        uses_defaults = [a.model_dump(by_alias=True) for a in slo.alerting.burn_alerts] == default_windows
        if uses_defaults and slo.window_seconds != 30 * 86400:
            warnings.append(
                f"slos[{spec.slos.index(slo)}] ({slo.name}): the default burn rates are tuned for a 30d "
                f"window but this SLO uses {slo.window}; consider setting alerting.burn_alerts explicitly"
            )
        if slo.objective >= 99.99 and slo.alerting.enabled:
            warnings.append(
                f"slos[{spec.slos.index(slo)}] ({slo.name}): a {slo.objective}% objective leaves "
                f"{_pct(slo.error_budget)} budget; low-traffic services will page on a handful of errors"
            )
        if not slo.description:
            warnings.append(f"slos[{spec.slos.index(slo)}] ({slo.name}): no description")
    return warnings


def json_schema() -> dict[str, Any]:
    schema = Spec.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://github.com/Aleem8088/slo-as-code/schema/slo-spec.v1.json"
    schema["title"] = "slo-as-code spec v1"
    return schema
