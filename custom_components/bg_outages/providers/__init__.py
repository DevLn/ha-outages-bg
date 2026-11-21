"""Outage providers. Each module fetches a city-wide snapshot and returns Outage records."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Hashable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from ..coordinator import Hub

SOFIA = ZoneInfo("Europe/Sofia")

# Running outages are asked for on every poll. The planned side of a provider is read
# this many times in the hours it is polled: morning, midday and evening.
PLANNED_PER_DAY = 3
# After a provider refuses a request (HTTP 4xx, or its own way of saying "too many"),
# it is left alone for this long.
REFUSAL_PAUSE = timedelta(hours=1)


async def async_planned[T](
    hub: Hub, key: str, part: Hashable, read: Callable[[], Awaitable[T]]
) -> T:
    """The planned side of a provider, read when due and kept in between.

    A published plan may change, so what was read once is not final; it is read again
    PLANNED_PER_DAY times a day.
    """
    cache = hub.coordinators[key].cache
    now = datetime.now(SOFIA)
    fetched, value = cache.get(part, (None, None))
    if fetched is None or now - fetched >= hub.awake(key) / PLANNED_PER_DAY:
        value = await read()
        cache[part] = (now, value)
    return value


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
