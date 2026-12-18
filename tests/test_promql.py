from __future__ import annotations

import pytest

from slo_as_code.promql import Matcher, SelectorError, le_label_value, parse_selector


def test_metric_only() -> None:
    sel = parse_selector("http_requests_total")
    assert sel.metric == "http_requests_total"
    assert sel.matchers == ()
    assert sel.render() == "http_requests_total"


def test_metric_with_matchers_all_operators() -> None:
    sel = parse_selector('http_requests_total{ job = "api", code=~"5..", path!="/healthz", method!~"OPTIONS|HEAD" }')
    assert sel.metric == "http_requests_total"
    assert [m.op for m in sel.matchers] == ["=", "=~", "!=", "!~"]
    assert sel.render() == 'http_requests_total{job="api",code=~"5..",path!="/healthz",method!~"OPTIONS|HEAD"}'


def test_single_quotes_backticks_and_escapes() -> None:
    sel = parse_selector("""m{a='x"y', b=`raw\\d`, c="q\\"z\\n"}""")
    assert [m.value for m in sel.matchers] == ['x"y', "raw\\d", 'q"z\n']
    # Values are re-rendered with double quotes and escaped.
    assert sel.render() == 'm{a="x\\"y",b="raw\\\\d",c="q\\"z\\n"}'


def test_trailing_comma_and_empty_braces() -> None:
    assert parse_selector('m{a="1",}').render() == 'm{a="1"}'
    assert parse_selector("m{}").render() == "m"


def test_matchers_only_selector() -> None:
    sel = parse_selector('{job="api"}')
    assert sel.metric is None
    assert sel.render() == '{job="api"}'


def test_matchers_without_braces_when_metric_not_allowed() -> None:
    sel = parse_selector('job="api", route!="/healthz"', allow_metric=False)
    assert sel.metric is None
    assert sel.with_metric("h_count").render() == 'h_count{job="api",route!="/healthz"}'


def test_empty_selector_for_latency() -> None:
    assert parse_selector("", allow_metric=False).render() == "{}"


def test_with_matchers_appends() -> None:
    sel = parse_selector('h_bucket{job="api"}').with_matchers(Matcher("le", "=", "0.3"))
    assert sel.render() == 'h_bucket{job="api",le="0.3"}'
    assert sel.label_names() == {"job", "le"}


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ('rate(http_requests_total{job="api"}[5m])', "do not wrap it in rate()"),
        ('http_requests_total{job="api"}[5m]', "do not wrap it in rate()"),
        ("sum(http_requests_total)", "do not wrap"),
        ('http_requests_total{job="api"', "missing closing"),
        ("http_requests_total{job}", "expected one of"),
        ("http_requests_total{job=api}", "expected a quoted label value"),
        ('http_requests_total{job="api}', "unterminated"),
        ('http_requests_total{job="api" code="1"}', "expected ',' or '}'"),
        ('http_requests_total{job="api"} extra', "unexpected text"),
        ('http_requests_total{1job="api"}', "expected a label name"),
        ('{__name__="x"}', "__name__"),
        ('{job!="api"}', "positive matcher"),
        ("{}", "positive matcher"),
        ('job="api"', "expected a plain selector"),
        ("m{job=", "missing value"),
        ('m{job="a\\', "unterminated"),
    ],
)
def test_rejects(text: str, fragment: str) -> None:
    with pytest.raises(SelectorError) as info:
        parse_selector(text)
    assert fragment in str(info.value)


def test_empty_rejected_when_metric_required() -> None:
    with pytest.raises(SelectorError, match="must not be empty"):
        parse_selector("  ", require_metric=True)


def test_require_metric_rejects_matchers_only() -> None:
    with pytest.raises(SelectorError, match="a metric name is required"):
        parse_selector('{job="api"}', require_metric=True)


def test_metric_not_allowed_for_latency() -> None:
    with pytest.raises(SelectorError, match="give only label matchers"):
        parse_selector('http_request_duration_seconds{job="api"}', allow_metric=False)


def test_non_string() -> None:
    with pytest.raises(SelectorError, match="must be a string"):
        parse_selector(42)  # type: ignore[arg-type]


@pytest.mark.parametrize(("value", "text"), [(0.3, "0.3"), (1.0, "1.0"), (2.5, "2.5"), (10, "10.0"), (0.05, "0.05")])
def test_le_label_value_matches_prometheus_3_normalisation(value: float, text: str) -> None:
    assert le_label_value(value) == text
