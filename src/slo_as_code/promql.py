"""A deliberately small parser for PromQL *instant vector selectors*.

The spec only accepts plain selectors such as ``http_requests_total{code=~"5.."}``.
The generator wraps them in ``sum(rate(...[window]))`` itself, so users cannot
accidentally hand it a ``rate()`` with a hard-coded window. Parsing them (instead
of pasting strings around) lets ``validate`` give a precise error message and
lets the latency SLI merge extra matchers such as ``le="0.3"`` safely.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

METRIC_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

_METRIC_PREFIX_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
_LABEL_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
_OP_RE = re.compile(r"=~|!~|!=|=")


class SelectorError(ValueError):
    """Raised when a selector string is not a plain instant vector selector."""


@dataclass(frozen=True)
class Matcher:
    label: str
    op: str
    value: str

    def render(self) -> str:
        escaped = self.value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'{self.label}{self.op}"{escaped}"'


@dataclass(frozen=True)
class Selector:
    metric: str | None
    matchers: tuple[Matcher, ...] = ()

    def with_metric(self, metric: str) -> Selector:
        return Selector(metric=metric, matchers=self.matchers)

    def with_matchers(self, *extra: Matcher) -> Selector:
        return Selector(metric=self.metric, matchers=self.matchers + tuple(extra))

    def label_names(self) -> set[str]:
        return {m.label for m in self.matchers}

    def render(self) -> str:
        body = ",".join(m.render() for m in self.matchers)
        if self.metric is None:
            return "{" + body + "}"
        if not body:
            return self.metric
        return f"{self.metric}{{{body}}}"


_HINT = (
    'expected a plain selector such as \'http_requests_total{job="api",code=~"5.."}\'; '
    "do not wrap it in rate() or sum() and do not add a [range], the generator does that"
)


def _read_string(text: str, pos: int) -> tuple[str, int]:
    quote = text[pos]
    if quote not in "\"'`":
        raise SelectorError(f"expected a quoted label value at position {pos} in {text!r}")
    pos += 1
    out: list[str] = []
    while pos < len(text):
        char = text[pos]
        if char == quote:
            return "".join(out), pos + 1
        if char == "\\" and quote != "`":
            if pos + 1 >= len(text):
                break
            nxt = text[pos + 1]
            out.append({"n": "\n", "t": "\t"}.get(nxt, nxt))
            pos += 2
            continue
        out.append(char)
        pos += 1
    raise SelectorError(f"unterminated label value string in {text!r}")


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def parse_selector(text: str, *, allow_metric: bool = True, require_metric: bool = False) -> Selector:
    """Parse ``metric{label="value", ...}`` into a :class:`Selector`.

    ``allow_metric=False`` is used for latency SLIs, where the spec gives only
    the label matchers and the histogram name comes from a separate field.
    A bare matcher list without braces (``job="api"``) is accepted there too.
    """
    if not isinstance(text, str):
        raise SelectorError(f"selector must be a string, got {type(text).__name__}")
    src = text.strip()
    if not src:
        if require_metric:
            raise SelectorError("selector must not be empty")
        return Selector(metric=None)
    if any(token in src for token in ("(", ")", "[", "]")):
        raise SelectorError(f"{src!r}: {_HINT}")

    pos = 0
    metric: str | None = None
    prefix = _METRIC_PREFIX_RE.match(src)
    if prefix and (prefix.end() == len(src) or src[_skip_ws(src, prefix.end())] == "{"):
        metric = prefix.group(0)
        pos = _skip_ws(src, prefix.end())
    elif not allow_metric and not src.startswith("{"):
        # Accept 'job="api", route!="/healthz"' without braces.
        src = "{" + src + "}"

    if metric is not None and not allow_metric:
        raise SelectorError(
            f"{text!r}: give only label matchers here (for example '{{job=\"api\"}}'); "
            "the metric name comes from the 'histogram' field"
        )
    if require_metric and metric is None:
        raise SelectorError(f"{text!r}: a metric name is required, {_HINT}")

    matchers: list[Matcher] = []
    if pos < len(src):
        if src[pos] != "{":
            raise SelectorError(f"{src!r}: {_HINT}")
        pos = _skip_ws(src, pos + 1)
        while True:
            if pos >= len(src):
                raise SelectorError(f"{src!r}: missing closing '}}'")
            if src[pos] == "}":
                pos += 1
                break
            label = _LABEL_RE.match(src, pos)
            if label is None:
                raise SelectorError(f"{src!r}: expected a label name at position {pos}")
            pos = _skip_ws(src, label.end())
            op = _OP_RE.match(src, pos)
            if op is None:
                raise SelectorError(f"{src!r}: expected one of = != =~ !~ after label {label.group(0)!r}")
            pos = _skip_ws(src, op.end())
            if pos >= len(src):
                raise SelectorError(f"{src!r}: missing value for label {label.group(0)!r}")
            value, pos = _read_string(src, pos)
            matchers.append(Matcher(label.group(0), op.group(0), value))
            pos = _skip_ws(src, pos)
            if pos < len(src) and src[pos] == ",":
                pos = _skip_ws(src, pos + 1)
                continue
            if pos < len(src) and src[pos] == "}":
                pos += 1
                break
            if pos >= len(src):
                raise SelectorError(f"{src!r}: missing closing '}}'")
            raise SelectorError(f"{src!r}: expected ',' or '}}' after a label matcher")
        if _skip_ws(src, pos) != len(src):
            raise SelectorError(f"{src!r}: unexpected text after the closing '}}'")

    names = [m.label for m in matchers]
    if "__name__" in names:
        raise SelectorError(f"{src!r}: put the metric name before the braces instead of using __name__")
    if metric is None and not matchers and require_metric:
        raise SelectorError(f"{src!r}: {_HINT}")
    if metric is None and allow_metric and not any(m.op in ("=", "=~") for m in matchers):
        raise SelectorError(f"{src!r}: needs a metric name or at least one positive matcher")
    return Selector(metric=metric, matchers=tuple(matchers))


def le_label_value(threshold: float) -> str:
    """Label value Prometheus 3.x stores for a classic histogram bucket boundary.

    Prometheus 3 normalises ``le`` on ingestion so integer boundaries carry a
    trailing ``.0`` (``le="1"`` is stored as ``le="1.0"``). Python's float repr
    matches that formatting for the usual bucket sizes.
    """
    return repr(float(threshold))
