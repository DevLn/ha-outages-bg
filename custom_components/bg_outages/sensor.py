"""Timestamp sensors: start and end of the current or next high-tier outage per service."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import TIER_HIGH
from .coordinator import BgOutagesConfigEntry, Hub
from .entity import OutageEntity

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
                NextOutageSensor(hub, subentry, service, edge)
                for service, tiers in hub.services(subentry.subentry_id).items()
                if TIER_HIGH in tiers
                for edge in ("start", "end")
            ],
            config_subentry_id=subentry.subentry_id,
        )


class NextOutageSensor(OutageEntity, SensorEntity):
    """When the running or next high-tier outage starts or ends."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, hub: Hub, subentry: ConfigSubentry, service: str, edge: str) -> None:
        super().__init__(hub, subentry, f"{service}_next_{edge}")
        self._service = service
        self._edge = edge

    @property
    def available(self) -> bool:
        return self.hub.has_data(self._service)

    @property
    def native_value(self) -> datetime | None:
        for hit in self.hub.current(self.subentry_id, dt_util.utcnow()):
            if hit.outage.service == self._service and hit.tier == TIER_HIGH:
                return getattr(hit.outage, self._edge)
        return None
