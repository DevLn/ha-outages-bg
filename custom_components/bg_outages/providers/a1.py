"""A1: fixed-network incidents by address ids ("Профилактики и аварии").

Undocumented JSON endpoints behind https://www.a1.bg/incidents-hub/fixed, no login:
  GET …/addresses/cities                          -> [{id, name, area_name}]
  GET …/addresses/districts?cityId=               -> [{id, name}]
  GET …/addresses/streets?cityId=                 -> [{id, name, district}]
  GET …/addresses/buildings?cityId=&districtId=   -> [{id, building_number, street_number}]
  GET …/addresses/alarm_fixed_not_logged?cityId=[&districtId=][&streetId=][&buildingId=]
        -> {"has_alarm": true, "alarm_id": 42643069,
            "estimated_completion_time": "2026-11-22T11:20:31"}
The check has no geometry. An alarm for the district alone is a low-tier hit: on
2026-11-21 a district reported one while a home in it was online. Only an alarm for the
exact address counts as high. Some districts answer HTTP 500.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from aiohttp import ClientSession, ClientTimeout

from ..const import (
    CONF_BUILDING_ID,
    CONF_CITY_ID,
    CONF_DISTRICT_ID,
    CONF_STREET_ID,
    KIND_OUTAGE,
    REASON_ADDRESS,
    REASON_DISTRICT,
    SERVICE_INTERNET,
    TIER_HIGH,
    TIER_LOW,
    USER_AGENT,
)
from ..models import Outage
from . import SOFIA, ParseError

if TYPE_CHECKING:
    from ..coordinator import Hub

KEY = "a1"
NAME = "A1"
SERVICE = SERVICE_INTERNET
INTERVAL = timedelta(minutes=30)
# Asked per configured address; a location has no A1 address ids to ask with.
SUBENTRY_ONLY = True

BASE_URL = "https://www.a1.bg/mgw-web/incident-hub-service/addresses"
SOURCE_URL = "https://www.a1.bg/incidents-hub/fixed"
_TIMEOUT = ClientTimeout(total=30)
# Query parameter per address level, coarse to fine.
_LEVELS = (
    (CONF_CITY_ID, "cityId"),
    (CONF_DISTRICT_ID, "districtId"),
    (CONF_STREET_ID, "streetId"),
    (CONF_BUILDING_ID, "buildingId"),
)


async def async_get(session: ClientSession, path: str, **params: int) -> Any:
    """One endpoint of the address service."""
    async with session.get(
        f"{BASE_URL}/{path}",
        params={k: str(v) for k, v in params.items()},
        headers={"User-Agent": USER_AGENT},
        timeout=_TIMEOUT,
    ) as response:
        response.raise_for_status()
        try:
            return await response.json(content_type=None)
        except ValueError as err:
            raise ParseError(f"{path}: not JSON") from err


def is_exact(address: dict[str, Any]) -> bool:
    """The address names a street or a building, not just a district."""
    return bool(address.get(CONF_STREET_ID) or address.get(CONF_BUILDING_ID))


def _query(address: dict[str, Any], levels: int) -> dict[str, int]:
    return {param: address[key] for key, param in _LEVELS[:levels] if address.get(key)}


def parse_alarm(
    data: Any, subentry_id: str, exact: bool, known_since: datetime
) -> Outage | None:
    """An alarm answer -> an outage bound to the address subentry, or None."""
    if not isinstance(data, dict) or "has_alarm" not in data:
        raise ParseError(f"unexpected alarm answer: {str(data)[:200]}")
    if not data["has_alarm"]:
        return None
    end = None
    if estimate := data.get("estimated_completion_time"):
        try:
            end = datetime.fromisoformat(estimate)
        except (TypeError, ValueError) as err:
            raise ParseError(f"unreadable completion time: {estimate!r}") from err
        if end.tzinfo is None:
            end = end.replace(tzinfo=SOFIA)
    return Outage(
        provider=KEY,
        service=SERVICE,
        # The answer does not say whether it is maintenance or a fault.
        kind=KIND_OUTAGE,
        source_id=f"{data.get('alarm_id')}-{subentry_id}",
        # The answer has no start; the alarm counts from when it was first seen.
        start=known_since,
        end=end if end and end > known_since else None,
        source_url=SOURCE_URL,
        max_tier=TIER_HIGH if exact else TIER_LOW,
        live=True,
        subentry_id=subentry_id,
        reason=REASON_ADDRESS if exact else REASON_DISTRICT,
    )


async def async_fetch(session: ClientSession, hub: Hub) -> list[Outage]:
    """Alarms for every configured address: the exact address, then its district."""
    first_seen = {o.source_id: o.start for o in hub.coordinators[KEY].data or ()}
    now = datetime.now(SOFIA).replace(microsecond=0)
    outages: dict[str, Outage] = {}
    for subentry_id, address in hub.addresses(KEY).items():
        # The district first, so an alarm confirmed for the exact address replaces it.
        for exact in (False, True) if is_exact(address) else (False,):
            data = await async_get(
                session, "alarm_fixed_not_logged", **_query(address, 4 if exact else 2)
            )
            if outage := parse_alarm(data, subentry_id, exact, now):
                if known := first_seen.get(outage.source_id):
                    outage = parse_alarm(data, subentry_id, exact, known)
                outages[outage.source_id] = outage
    return list(outages.values())
