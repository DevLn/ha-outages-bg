"""Outage providers. Each module fetches a city-wide snapshot and returns Outage records."""

from __future__ import annotations

from zoneinfo import ZoneInfo

SOFIA = ZoneInfo("Europe/Sofia")


class ParseError(Exception):
    """The response is not in the format the parser knows.

    Raised instead of returning an empty list, so a changed format is never mistaken
    for "no outages".
    """
