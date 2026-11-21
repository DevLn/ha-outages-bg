"""Event entity per subentry: an outage is new, updated or cancelled."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import BgOutagesConfigEntry, Hub
from .entity import OutageEntity, match_attributes
from .matching import Match

PARALLEL_UPDATES = 0

EVENT_NEW = "new"
EVENT_UPDATED = "updated"
EVENT_CANCELLED = "cancelled"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BgOutagesConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    for subentry in entry.subentries.values():
        async_add_entities(
            [OutageEvent(hub, subentry)], config_subentry_id=subentry.subentry_id
        )


def _fingerprint(hit: Match) -> tuple:
    """What has to change for an outage to count as updated."""
    o = hit.outage
    return (hit.tier, hit.distance_m, o.kind, o.start, o.end, o.description, o.area)


class OutageEvent(OutageEntity, EventEntity):
    """Fires on real differences between consecutive snapshots, never on what is
    already known when a provider's first snapshot arrives."""

    _attr_event_types = [EVENT_NEW, EVENT_UPDATED, EVENT_CANCELLED]

    def __init__(self, hub: Hub, subentry: ConfigSubentry) -> None:
        super().__init__(hub, subentry, "outage_change")
        self._known: dict[str, Match] = {}
        self._baselined: set[str] = set()
        # Whatever the snapshots hold right now is the baseline.
        self._changes()

    def _changes(self) -> list[tuple[str, Match]]:
        """Differences since the previous call."""
        now = dt_util.utcnow()
        current = {m.outage.key: m for m in self.hub.current(self.subentry_id, now)}
        changes: list[tuple[str, Match]] = []
        for key, hit in current.items():
            if hit.outage.provider not in self._baselined:
                continue
            old = self._known.get(key)
            if old is None:
                changes.append((EVENT_NEW, hit))
            elif _fingerprint(old) != _fingerprint(hit):
                changes.append((EVENT_UPDATED, hit))
        # Gone before it started means cancelled; gone after it started just ended.
        changes.extend(
            (EVENT_CANCELLED, old)
            for key, old in self._known.items()
            if key not in current and old.outage.start and old.outage.start > now
        )
        self._known = current
        self._baselined = {
            key for key, c in self.hub.coordinators.items() if c.data is not None
        }
        return changes

    @callback
    def _hub_updated(self) -> None:
        for event_type, hit in self._changes():
            self._trigger_event(event_type, match_attributes(hit))
            self.async_write_ha_state()
