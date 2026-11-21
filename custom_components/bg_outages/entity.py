"""Base entity: one device per subentry, state derived from the hub."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import Hub
from .matching import Match


def match_attributes(hit: Match) -> dict[str, Any]:
    """What an outage looks like in state and event attributes."""
    outage = hit.outage
    return {
        "provider": outage.provider,
        "service": outage.service,
        "kind": outage.kind,
        "priority": hit.tier,
        "start": outage.start.isoformat() if outage.start else None,
        "end": outage.end.isoformat() if outage.end else None,
        "description": outage.description,
        "area": outage.area,
        "match_reason": hit.reason,
        "distance_m": hit.distance_m,
        "source_url": outage.source_url,
        "notice_id": outage.source_id,
    }


class OutageEntity(Entity):
    """An entity of one subentry (location) that follows the hub."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    # Long provider texts stay out of the recorder.
    _unrecorded_attributes = frozenset({"description", "area"})

    def __init__(self, hub: Hub, subentry: ConfigSubentry, key: str) -> None:
        self.hub = hub
        self.subentry_id = subentry.subentry_id
        self._attr_unique_id = f"{subentry.subentry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.hub.async_add_listener(self._hub_updated))

    @callback
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Opt in to in-place entity_id changes (HA 2026.11); nothing is keyed on it."""
        if parent := getattr(super(), "async_entity_id_changed", None):
            parent(old_entity_id)

    @callback
    def _hub_updated(self) -> None:
        self.async_write_ha_state()
