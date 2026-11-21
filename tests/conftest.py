"""Shared fixtures."""

import math
import sys
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.bg_outages.const import DOMAIN
from custom_components.bg_outages.coordinator import PROVIDERS

# A made-up point; never the real home.
LAT, LON = 42.7, 23.3
_M_LAT = 1 / 111_320
_M_LON = _M_LAT / math.cos(math.radians(LAT))


def at(east_m: float, north_m: float) -> tuple[float, float]:
    """(lon, lat) of a point that many metres from the test point."""
    return LON + east_m * _M_LON, LAT + north_m * _M_LAT


def square(half: float, east: float = 0, north: float = 0) -> tuple:
    """A square ring around a point that many metres from the test point."""
    return tuple(
        at(east + x * half, north + y * half) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    )


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from custom_components/."""
    return


@pytest.fixture
def snapshots():
    """What each provider returns on its next fetch, instead of real requests."""
    data: dict[str, list] = {
        "erm_zapad": [],
        "sofiyska_voda": [],
        "overgas": [],
        "sofia_bg": [],
    }
    patches = [
        patch(
            f"custom_components.bg_outages.providers.{key}.async_fetch",
            new=AsyncMock(side_effect=lambda *_, key=key: list(data[key])),
        )
        for key in data
    ]
    for p in patches:
        p.start()
    yield data
    for p in patches:
        p.stop()


def _feature(properties: dict, half: float, east: float) -> dict:
    ring = [list(p) for p in square(half, east)]
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": {"type": "MultiPolygon", "coordinates": [[ring + ring[:1]]]},
    }


def district_geojson() -> dict:
    """Synthetic stand-in for Sofiaplan dataset 350: the test point is in ВИТОША,
    ОВЧА КУПЕЛ starts 300 m to the east and БАНКЯ lies far to the west."""
    return {
        "type": "FeatureCollection",
        "features": [
            _feature({"obns_cyr": "БАНКЯ"}, 1000, -9000),
            _feature({"obns_cyr": "ВИТОША"}, 300, 0),
            _feature({"obns_cyr": "ОВЧА КУПЕЛ"}, 300, 600),
        ],
    }


def quarter_geojson() -> dict:
    """Synthetic stand-in for Sofiaplan dataset 297: the test point is in КВ. КНЯЖЕВО,
    with an unnamed patch on top of it and ЖК. ОВЧА КУПЕЛ 2 starting 300 m to the east."""
    return {
        "type": "FeatureCollection",
        "features": [
            _feature({"kvname": "---", "prefname": None}, 50, 0),
            _feature({"kvname": "КВ. КНЯЖЕВО", "prefname": "КВ."}, 300, 0),
            _feature({"kvname": "ЖК. ОВЧА КУПЕЛ 2", "prefname": "ЖК."}, 300, 600),
            _feature({"kvname": "С. ЧЕПИНЦИ", "prefname": "С."}, 1000, 20000),
        ],
    }


def customer_number(provider: str = "erm_zapad", number: str = "000000000000") -> dict:
    """A customer number subentry with a dummy number."""
    return {
        "subentry_type": "customer_number",
        "title": "Meter",
        "unique_id": None,
        "data": {"provider": provider, "number": number},
    }


async def setup_entry(
    hass: HomeAssistant,
    east: float = 0,
    keywords: str = "",
    extra: tuple[dict, ...] = (),
    night: dict[str, list[int]] | None = None,
) -> MockConfigEntry:
    """An entry with one fixed location that many metres east of the test point.

    Without night hours no provider pauses, so a test does not depend on when it runs.
    """
    lon, lat = at(east, 0)
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"night": {p.KEY: [0, 0] for p in PROVIDERS} if night is None else night},
        subentries_data=[
            {
                "subentry_type": "location",
                "title": "Test",
                "unique_id": None,
                "data": {
                    "track_home": False,
                    "latitude": lat,
                    "longitude": lon,
                    "radius_high": 50,
                    "radius_low": 500,
                    "keywords": keywords,
                },
            },
            *extra,
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Poll every provider again."""
    for coordinator in entry.runtime_data.coordinators.values():
        await coordinator.async_refresh()
    await hass.async_block_till_done()


def state(hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str, index: int = 0):
    """State of the entity with that key on the subentry at that position."""
    subentry_id = list(entry.subentries)[index]
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{subentry_id}_{key}")
    assert entity_id, key
    return hass.states.get(entity_id)


if sys.platform == "win32":
    # Dev machines only (CI is Linux). The asyncio loop on Windows needs a local socket
    # pair, which the harness blocks; connections to other hosts stay blocked.
    # HA is POSIX-only, so a Windows venv also needs stub fcntl and resource modules.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None
