"""One coordinator per provider, and the hub that matches their snapshots to locations."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import hashlib
import logging
import random
from types import ModuleType
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import areas
from .areas import Areas
from .const import (
    CONF_KEYWORDS,
    CONF_NIGHT,
    CONF_NUMBER,
    CONF_PROVIDER,
    CONF_RADIUS_HIGH,
    CONF_RADIUS_LOW,
    CONF_TRACK_HOME,
    DEFAULT_NIGHT,
    DOMAIN,
    STALE_AFTER_HOURS,
    SUBENTRY_A1,
    SUBENTRY_CUSTOMER,
    SUBENTRY_LOCATION,
    TIER_HIGH,
    TIER_LOW,
)
from .matching import Location, Match, match
from .models import Outage
from .providers import (
    REFUSAL_PAUSE,
    SOFIA,
    ParseError,
    RateLimited,
    a1,
    erm_zapad,
    overgas,
    sofia_bg,
    sofiyska_voda,
)

_LOGGER = logging.getLogger(__name__)

PROVIDERS: tuple[ModuleType, ...] = (erm_zapad, sofiyska_voda, overgas, a1, sofia_bg)
PROVIDERS_BY_KEY = {p.KEY: p for p in PROVIDERS}

type BgOutagesConfigEntry = ConfigEntry[Hub]


class ProviderCoordinator(DataUpdateCoordinator[list[Outage]]):
    """Fetches one provider's snapshot; every poll replaces the previous one."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, provider: ModuleType, hub: Hub
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {provider.KEY}",
        )
        self.provider = provider
        self.hub = hub
        # Scratch space for the provider between polls (slower schedules, request log).
        # It outlives a reload of the entry, so reconfiguring costs no extra requests.
        self.cache: dict[Any, Any] = hass.data.setdefault(DOMAIN, {}).setdefault(
            provider.KEY, {}
        )
        self.last_success: datetime | None = None
        self._store: Store[dict] = Store(hass, 1, f"{DOMAIN}.{provider.KEY}")
        self._issue_id = f"parser_broken_{provider.KEY}"

    async def async_restore(self) -> None:
        """Start from the last good snapshot, so alerts survive a restart."""
        try:
            if stored := await self._store.async_load():
                self.data = [Outage.from_dict(o) for o in stored["outages"]]
                self.last_success = dt_util.parse_datetime(stored["fetched"])
        except Exception:  # noqa: BLE001 - a bad cache must never block setup
            _LOGGER.debug("Ignoring stored %s snapshot", self.provider.KEY, exc_info=True)

    @property
    def fresh(self) -> bool:
        """A snapshot exists and is recent enough to stand in for the provider."""
        return self.last_success is not None and (
            dt_util.utcnow() - self.last_success < timedelta(hours=STALE_AFTER_HOURS)
        )

    async def _async_update_data(self) -> list[Outage]:
        # ponytail: in the night pause the evening snapshot stands, so an outage that
        # was running when the pause began reads as running until the first poll after
        # it. Ask once when the outage is due to end if that misleads.
        if self.data is not None and self.hub.asleep(self.provider.KEY):
            return self.data
        try:
            outages = await self.provider.async_fetch(
                async_get_clientsession(self.hass), self.hub
            )
        except RateLimited as err:
            raise UpdateFailed(
                f"{self.provider.NAME}: {err}", retry_after=err.retry_after
            ) from err
        except aiohttp.ClientResponseError as err:
            retry_after = (err.headers or {}).get("Retry-After", "")
            if retry_after.isdigit():
                pause: float | None = float(retry_after)
            elif 400 <= err.status < 500:
                # Refused, not broken: asking again in a few minutes only adds to it.
                pause = REFUSAL_PAUSE.total_seconds()
            else:
                pause = None
            # The status only: the error's repr carries the request and response
            # headers, cookies included, and A1's address ids in the URL.
            message = f"{self.provider.NAME}: HTTP {err.status}"
            raise UpdateFailed(message, retry_after=pause) from err
        except ParseError as err:
            # A changed format must be visible, not read as "no outages".
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="parser_broken",
                translation_placeholders={"provider": self.provider.NAME},
            )
            raise UpdateFailed(f"{self.provider.NAME}: unrecognised response: {err}") from err
        except (aiohttp.ClientError, TimeoutError, ValueError, LookupError) as err:
            raise UpdateFailed(f"{self.provider.NAME}: {err!r}") from err
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        self.last_success = dt_util.utcnow()
        self._store.async_delay_save(
            lambda: {
                "fetched": self.last_success.isoformat(),
                "outages": [o.as_dict() for o in outages],
            },
            10,
        )
        return outages


class Hub:
    """Matches every provider snapshot against every location, locally."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinators = {
            p.KEY: ProviderCoordinator(hass, entry, p, self) for p in PROVIDERS
        }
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
        # Customer numbers by subentry: (provider key, number).
        self.customers: dict[str, tuple[str, str]] = {
            s.subentry_id: (s.data[CONF_PROVIDER], s.data[CONF_NUMBER])
            for s in entry.get_subentries_of_type(SUBENTRY_CUSTOMER)
        }
        # A1 address ids by subentry.
        self.a1_addresses: dict[str, dict[str, Any]] = {
            s.subentry_id: dict(s.data) for s in entry.get_subentries_of_type(SUBENTRY_A1)
        }
        self._listeners: list[CALLBACK_TYPE] = []
        self._matches: dict[str, list[Match]] = {}
        self._area_store: Store[dict[str, dict[str, list[str]]]] = Store(
            hass, 1, f"{DOMAIN}.areas"
        )
        self._area_cache: dict[str, dict[str, list[str]]] | None = None
        # Several providers ask at once on startup; the polygons are downloaded once.
        self._area_lock = asyncio.Lock()

    async def async_areas(self) -> dict[str, Areas]:
        """What sources without geometry call the surroundings of each location.

        The polygons are downloaded once per position and the result is cached under a
        hash of it. A failed download raises, so the caller keeps its previous data and
        the lookup is tried again on the next poll.
        """
        async with self._area_lock:
            return await self._async_areas()

    async def _async_areas(self) -> dict[str, Areas]:
        if self._area_cache is None:
            self._area_cache = await self._area_store.async_load() or {}
        session = async_get_clientsession(self.hass)
        result = {}
        for subentry in self.entry.get_subentries_of_type(SUBENTRY_LOCATION):
            location = self.locations[subentry.subentry_id]
            position = f"{location.latitude:.6f},{location.longitude:.6f},{location.radius_low}"
            key = hashlib.sha256(position.encode()).hexdigest()[:16]
            if key not in self._area_cache:
                names = {}
                for kind, (url, name_of) in (
                    ("districts", areas.DISTRICTS),
                    ("quarters", areas.QUARTERS),
                ):
                    names[kind] = list(
                        await self.hass.async_add_executor_job(
                            areas.names_within,
                            await areas.async_download(session, url),
                            name_of,
                            location.latitude,
                            location.longitude,
                            location.radius_low,
                        )
                    )
                self._area_cache[key] = names
                self._area_store.async_delay_save(lambda: self._area_cache, 10)
            keywords = subentry.data.get(CONF_KEYWORDS, "")
            result[subentry.subentry_id] = Areas(
                districts=tuple(self._area_cache[key]["districts"]),
                quarters=tuple(self._area_cache[key]["quarters"]),
                keywords=tuple(k.strip() for k in keywords.split(",") if k.strip()),
            )
        return result

    async def async_start(self) -> None:
        """Start polling. The first fetch runs in the background so setup never waits."""
        entry = self.entry
        for coordinator in self.coordinators.values():
            provider = coordinator.provider
            base = provider.interval(self) if hasattr(provider, "interval") else provider.INTERVAL
            # Up to 10% slower, so installations do not all hit a provider at the same
            # moment. Never faster: a request budget is worked out from the base.
            coordinator.update_interval = base * random.uniform(1.0, 1.1)
            await coordinator.async_restore()
            entry.async_on_unload(coordinator.async_add_listener(self._data_updated))
            entry.async_create_background_task(
                self.hass, coordinator.async_refresh(), coordinator.name
            )
        self._check_shared_limit()
        # Outages start and end between polls; entities re-evaluate every minute.
        entry.async_on_unload(
            async_track_time_interval(self.hass, self._notify, timedelta(minutes=1))
        )
        if any(s.data[CONF_TRACK_HOME] for s in entry.get_subentries_of_type(SUBENTRY_LOCATION)):
            entry.async_on_unload(
                self.hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, self._core_config_updated)
            )

    @callback
    def _check_shared_limit(self) -> None:
        """Warn when ws-bg-power-outages polls ERM Zapad too: both share one limit."""
        shared = any(
            other.disabled_by is None and other.data.get("operator") == erm_zapad.KEY
            for other in self.hass.config_entries.async_entries("bg_power_outages")
        )
        if shared:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                "erm_zapad_shared_limit",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="erm_zapad_shared_limit",
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "erm_zapad_shared_limit")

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

    def night(self, provider: str) -> tuple[int, int]:
        """The hours, Sofia time, between which the provider is not asked."""
        start, end = self.entry.options.get(CONF_NIGHT, {}).get(provider, DEFAULT_NIGHT)
        return start, end

    def awake(self, provider: str) -> timedelta:
        """How much of a day the provider is asked."""
        start, end = self.night(provider)
        return timedelta(hours=24 - (end - start) % 24)

    def asleep(self, provider: str) -> bool:
        """True during the night pause of the provider; a pause may span midnight."""
        start, end = self.night(provider)
        return (datetime.now(SOFIA).hour - start) % 24 < (end - start) % 24

    def customer_numbers(self, provider: str) -> dict[str, str]:
        """Subentry id -> customer number, for one provider."""
        return {sid: number for sid, (key, number) in self.customers.items() if key == provider}

    def addresses(self, provider: str) -> dict[str, dict[str, Any]]:
        """Subentry id -> address ids, for one provider."""
        return self.a1_addresses if provider == a1.KEY else {}

    def services(self, subentry_id: str) -> dict[str, tuple[str, ...]]:
        """The services a subentry gets entities for, and the tiers each can reach."""
        both = (TIER_HIGH, TIER_LOW)
        if subentry_id in self.customers:
            # A customer number is exact, so it has no "nearby" tier.
            return {PROVIDERS_BY_KEY[self.customers[subentry_id][0]].SERVICE: (TIER_HIGH,)}
        if subentry_id in self.a1_addresses:
            exact = a1.is_exact(self.a1_addresses[subentry_id])
            return {a1.SERVICE: both if exact else (TIER_LOW,)}
        return {
            p.SERVICE: getattr(p, "TIERS", both)
            for p in PROVIDERS
            if not getattr(p, "SUBENTRY_ONLY", False)
        }

    def has_data(self, service: str) -> bool:
        """True while a recent enough snapshot exists for the service."""
        return any(
            c.fresh
            for c in self.coordinators.values()
            if c.provider.SERVICE == service
        )

    def matches(self, subentry_id: str) -> list[Match]:
        """Every outage matching the subentry, earliest first; ended ones included."""
        if subentry_id not in self._matches:
            location = self.locations.get(subentry_id)
            found = []
            for coordinator in self.coordinators.values():
                for outage in coordinator.data or ():
                    if outage.subentry_id == subentry_id:
                        found.append(Match(outage, outage.max_tier, outage.reason, None))
                    elif (
                        outage.subentry_id is None
                        and location
                        and (hit := match(outage, location))
                    ):
                        found.append(hit)
            found.sort(key=lambda m: m.outage.start.timestamp() if m.outage.start else 0)
            self._matches[subentry_id] = found
        return self._matches[subentry_id]

    def current(self, subentry_id: str, now: datetime) -> list[Match]:
        """Matches that are running or still ahead."""
        return [m for m in self.matches(subentry_id) if not m.outage.is_over(now)]
