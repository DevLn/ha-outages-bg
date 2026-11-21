"""Outage providers. Each module fetches a city-wide snapshot and returns Outage records."""

from __future__ import annotations

from zoneinfo import ZoneInfo

SOFIA = ZoneInfo("Europe/Sofia")


class RateLimited(Exception):
    """The provider refused the request, or the request budget for it is used up."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ParseError(Exception):
    """The response is not in the format the parser knows.

    Raised instead of returning an empty list, so a changed format is never mistaken
    for "no outages".
    """
