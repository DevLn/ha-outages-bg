"""ЕРМ Запад: power outages registered right now, with the affected customer points.

Undocumented endpoints of https://info.ermzapad.bg/webint/vok/avplan.php:
  GET                            -> HTML page listing the municipalities that have an outage
                                    right now: show_obstina('<code>','<oblast>') … община <name>
  POST action=draw&gm_obstina=<code>&lat=0&lon=0
                                 -> JSON {"1": {lat, lon, typedist, begin_event, end_event,
                                    city_name, cities, ceo, points: {"1": {lat, lon}, "cnt"}}}
Answers are UTF-8 with a BOM and served as text/html even when they are JSON.

The endpoint inventory and the parsers are ported from wildsystems/ws-bg-power-outages
(MIT, Copyright (c) 2026 wildsystems; see erm_zapad_LICENSE.txt). Matching by the point
coordinates instead of the place text is new here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
import re
from typing import TYPE_CHECKING, Any

from aiohttp import ClientSession, ClientTimeout

from ..areas import name_in
from ..const import KIND_OUTAGE, KIND_PLANNED, SERVICE_POWER, TIER_HIGH, TIER_LOW, USER_AGENT
from ..models import Outage, Point
from . import SOFIA, ParseError

if TYPE_CHECKING:
    from ..coordinator import Hub

_LOGGER = logging.getLogger(__name__)

KEY = "erm_zapad"
NAME = "ЕРМ Запад"
SERVICE = SERVICE_POWER
INTERVAL = timedelta(minutes=30)

# The host has moved before (info.cez.bg, info.electrohold.bg); redirects are followed.
URL = "https://info.ermzapad.bg/webint/vok/avplan.php"
_TIMEOUT = ClientTimeout(total=40)
# Municipalities whose outage map is fetched in one poll; each costs a request.
MAX_MUNICIPALITIES = 3

MUNICIPALITY_RE = re.compile(
    r"show_obstina\('([A-Z]{3}\d{2})','[A-Z]{3}'\)[^>]*>(?:\s*<[^>]*>)*\s*община\s+([^<]+?)\s*<"
)
TIME_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2})")


def _time(text: str) -> datetime:
    """"DD.MM.YYYY HH:MM" in Sofia local time."""
    return datetime.strptime(text, "%d.%m.%Y %H:%M").replace(tzinfo=SOFIA)


def _point(lat: Any, lon: Any) -> Point | None:
    """A (lon, lat) inside Bulgaria, or None. The source sometimes swaps the two."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if 22 <= lat <= 29 and 41 <= lon <= 44.5:
        lat, lon = lon, lat
    return (lon, lat) if 41 <= lat <= 44.5 and 22 <= lon <= 29 else None


def parse_municipalities(page: str) -> dict[str, str]:
    """The outage page -> municipalities with an outage right now, code -> name."""
    if "show_obstina" not in page:
        raise ParseError("outage page without the municipality list")
    return {code: name.strip() for code, name in MUNICIPALITY_RE.findall(page)}


def parse_events(body: str) -> list[Outage]:
    """A draw answer -> the municipality's running outages, planned and unplanned.

    Each event is one transformer station (ceo) with the points of its affected
    customers. The distance to the nearest point decides the tier; single points lie
    kilometres from the event centre, so a hull would mislead. An event without points
    keeps only its centre and reaches the low tier at most.
    """
    if not body:
        return []
    try:
        data = json.loads(body)
    except ValueError as err:
        raise ParseError(f"unexpected outage map answer: {body[:200]!r}") from err
    if not isinstance(data, dict):
        raise ParseError(f"unexpected outage map answer: {body[:200]!r}")
    outages = {}
    for item in data.values():
        # An idle municipality answers {"1": {"cities": ""}}.
        if not isinstance(item, dict) or not (
            begin := TIME_RE.search(str(item.get("begin_event")))
        ):
            continue
        start = _time(begin.group(1))
        end_match = TIME_RE.search(str(item.get("end_event")))
        end = _time(end_match.group(1)) if end_match else None
        raw_points = item.get("points")
        points = tuple(
            point
            for value in (raw_points.values() if isinstance(raw_points, dict) else ())
            if isinstance(value, dict) and (point := _point(value.get("lat"), value.get("lon")))
        )
        centre = _point(item.get("lat"), item.get("lon"))
        ceo = str(item.get("ceo") or "")
        outage = Outage(
            provider=KEY,
            service=SERVICE,
            kind=KIND_PLANNED if item.get("typedist") == "планирано" else KIND_OUTAGE,
            source_id=ceo or f"{item.get('lat')},{item.get('lon')}@{begin.group(1)}",
            start=start,
            end=end if end and end > start else None,
            description=f"ТП {ceo}" if ceo else "",
            area=str(item.get("cities") or item.get("city_name") or ""),
            source_url=URL,
            points=points or ((centre,) if centre else ()),
            max_tier=TIER_HIGH if points else TIER_LOW,
            live=True,
        )
        outages[outage.source_id] = outage
    return list(outages.values())


async def _request(session: ClientSession, data: dict[str, str] | None = None) -> str:
    """GET the page, or POST a form-encoded action; the BOM is stripped."""
    async with session.request(
        "POST" if data else "GET",
        URL,
        data=data,
        headers={"User-Agent": USER_AGENT},
        timeout=_TIMEOUT,
    ) as response:
        response.raise_for_status()
        return (await response.read()).decode("utf-8-sig", "replace").strip()


async def async_fetch(session: ClientSession, hub: Hub) -> list[Outage]:
    """Running outages in the municipalities around the configured locations."""
    names = {
        name
        for areas in (await hub.async_areas()).values()
        for name in (*areas.districts, *areas.keywords)
    }
    if not names:
        # Outside Sofiaplan's polygons and no keywords: nothing says which map to ask for.
        return []
    municipalities = parse_municipalities(await _request(session))
    codes = [
        code
        for code, municipality in municipalities.items()
        if any(name_in(name, municipality) for name in names)
    ]
    if len(codes) > MAX_MUNICIPALITIES:
        _LOGGER.debug("Skipping outage maps of %s", codes[MAX_MUNICIPALITIES:])
    outages: dict[str, Outage] = {}
    for code in codes[:MAX_MUNICIPALITIES]:
        body = await _request(
            session, {"action": "draw", "gm_obstina": code, "lat": "0", "lon": "0"}
        )
        outages.update((o.source_id, o) for o in parse_events(body))
    return list(outages.values())
