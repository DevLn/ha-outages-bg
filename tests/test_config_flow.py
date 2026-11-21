"""Config, options and subentry flows."""

from datetime import datetime, timedelta

import pytest

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.bg_outages.const import DOMAIN
from custom_components.bg_outages.providers import SOFIA

pytestmark = pytest.mark.usefixtures("snapshots")

# A made-up point; never the real home.
POINT = {"latitude": 42.7, "longitude": 23.3}


async def _setup(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    return result["result"]


async def test_entry_gets_home_location(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    (subentry,) = entry.subentries.values()
    assert subentry.subentry_type == "location"
    assert subentry.data == {
        "track_home": True,
        "radius_high": 50,
        "radius_low": 500,
        "keywords": "",
    }
    # Home coordinates are read at runtime, never copied into the entry.
    assert "latitude" not in subentry.data


async def test_only_one_entry(hass: HomeAssistant) -> None:
    await _setup(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_add_and_reconfigure_location(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    flows = hass.config_entries.subentries
    result = await flows.async_init((entry.entry_id, "location"), context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    user_input = {
        "name": "Office",
        "track_home": False,
        "location": POINT,
        "radius_high": 500,
        "radius_low": 100,
    }
    result = await flows.async_configure(result["flow_id"], user_input)
    assert result["errors"] == {"base": "radius_order"}

    result = await flows.async_configure(result["flow_id"], {**user_input, "radius_high": 30})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    office = next(s for s in entry.subentries.values() if s.title == "Office")
    assert office.data == {
        "track_home": False,
        "radius_high": 30,
        "radius_low": 100,
        "keywords": "",
        **POINT,
    }

    result = await flows.async_init(
        (entry.entry_id, "location"),
        context={"source": "reconfigure", "subentry_id": office.subentry_id},
    )
    result = await flows.async_configure(
        result["flow_id"],
        {**user_input, "radius_high": 30, "radius_low": 800, "keywords": "Княжево"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.subentries[office.subentry_id].data["radius_low"] == 800
    assert entry.subentries[office.subentry_id].data["keywords"] == "Княжево"


async def test_night_pause_is_set_per_provider(hass: HomeAssistant, freezer) -> None:
    entry = await _setup(hass)
    assert entry.runtime_data.night("overgas") == (0, 6)

    flows = hass.config_entries.options
    result = await flows.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await flows.async_configure(result["flow_id"], {"provider": "overgas"})
    assert result["step_id"] == "night"
    result = await flows.async_configure(result["flow_id"], {"night_start": 23, "night_end": 5})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)

    # Saving reloads the entry, so the new hours are in force; the others keep theirs.
    hub = entry.runtime_data
    assert hub.night("overgas") == (23, 5) and hub.night("erm_zapad") == (0, 6)
    assert hub.awake("overgas") == timedelta(hours=18)
    for hour, gas, power in ((22, False, False), (23, True, False), (2, True, True),
                             (5, False, True), (6, False, False)):
        freezer.move_to(datetime(2026, 11, 22, hour, 30, tzinfo=SOFIA))
        assert (hub.asleep("overgas"), hub.asleep("erm_zapad")) == (gas, power), hour
