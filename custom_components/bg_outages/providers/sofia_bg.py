"""Столична община: the "Ремонти и промени в движението" RSS feed, matched by keywords.

The feed carries titles only: no description, no dates of the works, no coordinates. A
title that names a quarter around a location, or one of its keywords, becomes a low-tier
notice for that location, dated by its publication and shown for a day.
"""

from __future__ import annotations

from datetime import timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from aiohttp import ClientSession, ClientTimeout

from ..areas import Areas, name_in
from ..const import KIND_PLANNED, REASON_AREA_NAME, SERVICE_TRAFFIC, TIER_LOW, USER_AGENT
from ..models import Outage
from . import ParseError, async_planned

if TYPE_CHECKING:
    from ..coordinator import Hub

KEY = "sofia_bg"
NAME = "Столична община"
SERVICE = SERVICE_TRAFFIC
# How often the provider is looked at; the feed itself is read only when due.
INTERVAL = timedelta(minutes=30)
# A title can only ever say "somewhere around".
TIERS = (TIER_LOW,)

URL = (
    "https://www.sofia.bg/bg/web/epsof-rss/rss-repairs-and-traffic-changes"
    "/-/asset_publisher/gqms/rss"
)
_TIMEOUT = ClientTimeout(total=30)


def parse(feed: str, areas: dict[str, Areas]) -> list[Outage]:
    """The RSS feed -> notices bound to the locations whose names a title mentions."""
    try:
        root = ET.fromstring(feed)
    except ET.ParseError as err:
        raise ParseError(f"feed is not XML: {err}") from err
    if root.tag != "rss" or root.find("channel") is None:
        raise ParseError(f"not an RSS feed: <{root.tag}>")
    outages = []
    for item in root.iterfind("channel/item"):
        title = " ".join((item.findtext("title") or "").split())
        link = (item.findtext("link") or "").partition("?")[0]
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
        except ValueError as err:
            raise ParseError(f"unreadable pubDate in feed: {err}") from err
        for subentry_id, area in areas.items():
            # Districts are left out: "Витоша" is also a boulevard in the centre.
            if any(name_in(name, title) for name in (*area.quarters, *area.keywords)):
                outages.append(
                    Outage(
                        provider=KEY,
                        service=SERVICE,
                        kind=KIND_PLANNED,
                        source_id=f"{link.rpartition('/')[2]}-{subentry_id}",
                        start=published,
                        end=None,
                        description=title,
                        source_url=link,
                        max_tier=TIER_LOW,
                        subentry_id=subentry_id,
                        reason=REASON_AREA_NAME,
                    )
                )
    return outages


async def async_fetch(session: ClientSession, hub: Hub) -> list[Outage]:
    """Feed items that mention the surroundings of a configured location."""
    areas = {
        subentry_id: area
        for subentry_id, area in (await hub.async_areas()).items()
        if area.quarters or area.keywords
    }
    if not areas:
        return []

    async def read() -> str:
        async with session.get(
            URL, headers={"User-Agent": USER_AGENT}, timeout=_TIMEOUT
        ) as response:
            response.raise_for_status()
            return await response.text()

    # Announcements only, so the whole feed is the planned side.
    return parse(await async_planned(hub, KEY, "feed", read), areas)
