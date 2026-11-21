"""One coordinator per provider, and the hub that matches their snapshots to locations."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
import random
from types import ModuleType

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_RADIUS_HIGH,
    CONF_RADIUS_LOW,
    CONF_TRACK_HOME,
    DOMAIN,
    SUBENTRY_LOCATION,
)
from .matching import Location, Match, match
from .models import Outage
from .providers import ParseError, overgas, sofiyska_voda

_LOGGER = logging.getLogger(__name__)

PROVIDERS: tuple[ModuleType, ...] = (sofiyska_voda, overgas)

type BgOutagesConfigEntry = ConfigEntry[Hub]


class ProviderCoordinator(DataUpdateCoordinator[list[Outage]]):
    """Fetches one provider's snapshot; every poll replaces the previous one."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, provider: ModuleType
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {provider.KEY}",
            # ±10% so installations do not all hit a provider at the same moment.
            update_interval=provider.INTERVAL * random.uniform(0.9, 1.1),
        )
        self.provider = provider

    async def _async_update_data(self) -> list[Outage]:
        try:
            return await self.provider.async_fetch(async_get_clientsession(self.hass))
        except ParseError as err:
            raise UpdateFailed(f"{self.provider.NAME}: unrecognised response: {err}") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(f"{self.provider.NAME}: {err!r}") from err


class Hub:
    """Matches every provider snapshot against every location, locally."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinators = {p.KEY: ProviderCoordinator(hass, entry, p) for p in PROVIDERS}
        self._home = (hass.config.latitude, hass.config.longitude)
        self.locations: dict[str, Location] = {}
        for subentry in entry.get_subentries_of_type(SUBENTRY_LOCATION):
            data = subentry.data
            # A location that tracks home reads HA's coordinates; they are never copied.
            latitude, longitude = (
                self._home
                if data[CONF_TRACK_HOME]
                else (data[CONF_LATITUDE], data[CONF_LONGITUDE])
            )
            self.locations[subentry.subentry_id] = Location(
                subentry.subentry_id,
                subentry.title,
                latitude,
                longitude,
                data[CONF_RADIUS_HIGH],
                data[CONF_RADIUS_LOW],
            )
        self._listeners: list[CALLBACK_TYPE] = []
        self._matches: dict[str, list[Match]] = {}

    def async_start(self) -> None:
        """Start polling. The first fetch runs in the background so setup never waits."""
        entry = self.entry
        for coordinator in self.coordinators.values():
            entry.async_on_unload(coordinator.async_add_listener(self._data_updated))
            entry.async_create_background_task(
                self.hass, coordinator.async_refresh(), coordinator.name
            )
        # Outages start and end between polls; entities re-evaluate every minute.
        entry.async_on_unload(
            async_track_time_interval(self.hass, self._notify, timedelta(minutes=1))
        )
        if any(s.data[CONF_TRACK_HOME] for s in entry.get_subentries_of_type(SUBENTRY_LOCATION)):
            entry.async_on_unload(
                self.hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, self._core_config_updated)
            )

    @callback
    def _core_config_updated(self, _: Event) -> None:
        if (self.hass.config.latitude, self.hass.config.longitude) != self._home:
            _LOGGER.info("Home location changed, reloading")
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> Callable[[], None]:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _data_updated(self) -> None:
        self._matches.clear()
        self._notify()

    @callback
    def _notify(self, _: datetime | None = None) -> None:
        for update in list(self._listeners):
            update()

    def services(self, subentry_id: str) -> list[str]:
        """Services a subentry gets entities for."""
        return list(dict.fromkeys(p.SERVICE for p in PROVIDERS))

    def has_data(self, service: str | None = None) -> bool:
        """True once a snapshot exists for the service (or for anything at all)."""
        return any(
            c.data is not None
            for c in self.coordinators.values()
            if service is None or c.provider.SERVICE == service
        )

    def matches(self, subentry_id: str) -> list[Match]:
        """Every outage matching the subentry, earliest first; ended ones included."""
        if subentry_id not in self._matches:
            location = self.locations[subentry_id]
            found = [
                hit
                for coordinator in self.coordinators.values()
                for outage in coordinator.data or ()
                if (hit := match(outage, location))
            ]
            found.sort(key=lambda m: m.outage.start.timestamp() if m.outage.start else 0)
            self._matches[subentry_id] = found
        return self._matches[subentry_id]

    def current(self, subentry_id: str, now: datetime) -> list[Match]:
        """Matches that are running or still ahead."""
        return [m for m in self.matches(subentry_id) if not m.outage.is_over(now)]
