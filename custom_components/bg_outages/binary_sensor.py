"""Binary sensors: "outage" (high tier) and "outage nearby" (low tier) per service."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import TIER_HIGH, TIER_LOW
from .coordinator import BgOutagesConfigEntry, Hub
from .entity import OutageEntity, match_attributes
from .matching import Match

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BgOutagesConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    for subentry in entry.subentries.values():
        async_add_entities(
            [
                OutageBinarySensor(hub, subentry, service, tier)
                for service in hub.services(subentry.subentry_id)
                for tier in (TIER_HIGH, TIER_LOW)
            ],
            config_subentry_id=subentry.subentry_id,
        )


class OutageBinarySensor(OutageEntity, BinarySensorEntity):
    """On while an outage of its service and tier is running."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, hub: Hub, subentry: ConfigSubentry, service: str, tier: str) -> None:
        suffix = "outage" if tier == TIER_HIGH else "outage_nearby"
        super().__init__(hub, subentry, f"{service}_{suffix}")
        self._service = service
        self._tier = tier

    @property
    def available(self) -> bool:
        return self.hub.has_data(self._service)

    def _active(self) -> list[Match]:
        now = dt_util.utcnow()
        return [
            m
            for m in self.hub.matches(self.subentry_id)
            if m.outage.service == self._service
            and m.tier == self._tier
            and m.outage.is_active(now)
        ]

    @property
    def is_on(self) -> bool:
        return bool(self._active())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not (active := self._active()):
            return None
        return {**match_attributes(active[0]), "count": len(active)}
