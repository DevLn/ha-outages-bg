"""One calendar per subentry with every matched outage, both tiers."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import LABELS, TIER_LOW
from .coordinator import BgOutagesConfigEntry, Hub
from .entity import OutageEntity
from .models import OPEN_ENDED

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BgOutagesConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    for subentry in entry.subentries.values():
        async_add_entities(
            [OutageCalendar(hub, subentry)], config_subentry_id=subentry.subentry_id
        )


class OutageCalendar(OutageEntity, CalendarEntity):
    """Outages as calendar events, so calendar triggers can warn ahead of time."""

    def __init__(self, hub: Hub, subentry: ConfigSubentry) -> None:
        super().__init__(hub, subentry, "outages")

    def _events(self) -> list[CalendarEvent]:
        labels = LABELS["bg" if self.hass.config.language == "bg" else "en"]
        events = []
        for hit in self.hub.matches(self.subentry_id):
            outage = hit.outage
            if outage.start is None:
                continue
            end = outage.end if outage.end and outage.end > outage.start else None
            summary = f"{labels[outage.service]}: {labels[outage.kind]}"
            if hit.tier == TIER_LOW:
                summary += f" ({labels[TIER_LOW]})"
            events.append(
                CalendarEvent(
                    start=outage.start,
                    end=end or outage.start + OPEN_ENDED,
                    summary=summary,
                    description="\n".join(
                        filter(None, (outage.description, outage.area, outage.source_url))
                    ),
                    location=outage.area or None,
                    uid=outage.key,
                )
            )
        return events

    @property
    def event(self) -> CalendarEvent | None:
        """The running or next outage."""
        now = dt_util.utcnow()
        return next((event for event in self._events() if event.end > now), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [e for e in self._events() if e.start < end_date and e.end > start_date]
