"""Prometheus-style duration strings ("5m", "1h30m", "30d") to seconds and back."""

from __future__ import annotations

import re

_UNIT_SECONDS: dict[str, int] = {
    "w": 7 * 86400,
    "d": 86400,
    "h": 3600,
    "m": 60,
    "s": 1,
}

# Units in the order Prometheus requires them. "ms" is accepted by Prometheus
# but makes no sense for SLO windows, so it is rejected here on purpose.
_DURATION_RE = re.compile(r"^(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


class DurationError(ValueError):
    """Raised for a malformed duration string."""


def parse_duration(text: str) -> int:
    """Parse a Prometheus duration such as ``"1h30m"`` into whole seconds.

    Units must appear largest first (w, d, h, m, s), like Prometheus requires.
    """
    if not isinstance(text, str) or not text:
        raise DurationError("duration must be a non-empty string like '5m', '1h' or '30d'")
    match = _DURATION_RE.match(text.strip())
    if match is None:
        raise DurationError(
            f"invalid duration {text!r}: use whole numbers with units w, d, h, m, s, "
            "largest first (for example '5m', '1h30m', '30d')"
        )
    seconds = 0
    for value, unit in zip(match.groups(), "wdhms", strict=True):
        if value is not None:
            seconds += int(value) * _UNIT_SECONDS[unit]
    if seconds <= 0:
        raise DurationError(f"duration {text!r} must be greater than zero")
    return seconds


def format_duration(seconds: int) -> str:
    """Format seconds as a compact duration using d, h, m and s.

    Weeks are deliberately not used so that 30 days renders as ``30d``
    (Prometheus itself would print ``4w2d``), which reads better in metric names.
    """
    if seconds <= 0:
        raise DurationError("duration must be greater than zero")
    parts = []
    remaining = seconds
    for unit in "dhms":
        size = _UNIT_SECONDS[unit]
        value, remaining = divmod(remaining, size)
        if value:
            parts.append(f"{value}{unit}")
    return "".join(parts)


def humanize(seconds: float) -> str:
    """Human-friendly rendering for reports, e.g. ``2d 3h`` or ``43m12s``."""
    if seconds == float("inf"):
        return "never (no errors)"
    total = round(seconds)
    if total <= 0:
        return "0s"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m{secs}s" if secs else f"{minutes}m"
    return f"{secs}s"
