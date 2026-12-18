from __future__ import annotations

import pytest

from slo_as_code.durations import DurationError, format_duration, humanize, parse_duration


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("5m", 300), ("1h", 3600), ("1h30m", 5400), ("30d", 2_592_000), ("1w", 604_800), ("90s", 90), ("2d12h", 216_000)],
)
def test_parse(text: str, seconds: int) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "5", "m5", "1m1h", "1.5h", "5ms", "0m", "-1h", "1 h"])
def test_parse_rejects(text: str) -> None:
    with pytest.raises(DurationError):
        parse_duration(text)


def test_parse_rejects_non_string() -> None:
    with pytest.raises(DurationError):
        parse_duration(5)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(300, "5m"), (3600, "1h"), (5400, "1h30m"), (2_592_000, "30d"), (604_800, "7d"), (90, "1m30s")],
)
def test_format(seconds: int, text: str) -> None:
    assert format_duration(seconds) == text


def test_format_rejects_zero() -> None:
    with pytest.raises(DurationError):
        format_duration(0)


def test_roundtrip_normalises() -> None:
    assert format_duration(parse_duration("60m")) == "1h"
    assert format_duration(parse_duration("1w")) == "7d"


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (float("inf"), "never (no errors)"),
        (0, "0s"),
        (42, "42s"),
        (60, "1m"),
        (2592, "43m12s"),
        (3600, "1h"),
        (5400, "1h 30m"),
        (86400, "1d"),
        (93600, "1d 2h"),
    ],
)
def test_humanize(seconds: float, text: str) -> None:
    assert humanize(seconds) == text
