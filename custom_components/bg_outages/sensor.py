"""Sensors per service: start and end of the current or next high-tier outage, and what
the provider says about the outage, nearby ones included."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import LABELS, TIER_HIGH
from .coordinator import BgOutagesConfigEntry, Hub
from .entity import OutageEntity, match_attributes
from .matching import Match

PARALLEL_UPDATES = 0

# The longest state Home Assistant accepts.
MAX_STATE = 255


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
            ]
            + [
                OutageDescriptionSensor(hub, subentry, service)
                for service in hub.services(subentry.subentry_id)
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


class OutageDescriptionSensor(OutageEntity, SensorEntity):
    """What is known about the running or next outage; one that affects us goes first."""

    def __init__(self, hub: Hub, subentry: ConfigSubentry, service: str) -> None:
        super().__init__(hub, subentry, f"{service}_description")
        self._service = service

    @property
    def available(self) -> bool:
        return self.hub.has_data(self._service)

    def _hit(self) -> Match | None:
        hits = [
            m
            for m in self.hub.current(self.subentry_id, dt_util.utcnow())
            if m.outage.service == self._service
        ]
        return min(hits, key=lambda m: m.tier != TIER_HIGH, default=None)

    @property
    def native_value(self) -> str | None:
        if (hit := self._hit()) is None:
            return None
        outage = hit.outage
        # Some sources give no text at all; the kind is then all there is to say.
        labels = LABELS["bg" if self.hass.config.language == "bg" else "en"]
        text = " | ".join(filter(None, (outage.description, outage.area))) or labels[outage.kind]
        # The attributes hold the whole text.
        return text if len(text) <= MAX_STATE else text[: MAX_STATE - 1] + "…"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        hit = self._hit()
        return match_attributes(hit) if hit else None
