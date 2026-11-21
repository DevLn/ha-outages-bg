"""Diagnostics with locations and customer numbers redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant

from .const import (
    CONF_BUILDING_ID,
    CONF_DISTRICT_ID,
    CONF_KEYWORDS,
    CONF_NUMBER,
    CONF_STREET_ID,
)
from .coordinator import BgOutagesConfigEntry

TO_REDACT = {
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NUMBER,
    CONF_KEYWORDS,
    CONF_DISTRICT_ID,
    CONF_STREET_ID,
    CONF_BUILDING_ID,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BgOutagesConfigEntry
) -> dict[str, Any]:
    hub = entry.runtime_data
    return {
        "subentries": {
            subentry_id: {
                "type": subentry.subentry_type,
                "data": async_redact_data(dict(subentry.data), TO_REDACT),
            }
            for subentry_id, subentry in entry.subentries.items()
        },
        "providers": {
            key: {
                "last_success": c.last_success.isoformat() if c.last_success else None,
                "last_update_success": c.last_update_success,
                "last_error": repr(c.last_exception) if c.last_exception else None,
                # Geometry is public but bulky; counts are enough to debug matching.
                "outages": [
                    {**o.as_dict(), "rings": len(o.rings), "points": len(o.points)}
                    for o in c.data or ()
                ],
            }
            for key, c in hub.coordinators.items()
        },
        # No distances: distances to several public polygons would locate the home.
        "matches": {
            subentry_id: [
                {"notice": m.outage.key, "priority": m.tier, "match_reason": m.reason}
                for m in hub.matches(subentry_id)
            ]
            for subentry_id in entry.subentries
        },
    }
