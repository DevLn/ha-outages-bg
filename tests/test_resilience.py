"""Stored snapshots, the broken-parser issue and diagnostics."""

from datetime import datetime, timedelta
from unittest.mock import Mock

from aiohttp import ClientResponseError

from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.bg_outages.const import DOMAIN
from custom_components.bg_outages.diagnostics import async_get_config_entry_diagnostics
from custom_components.bg_outages.models import Outage
from custom_components.bg_outages.providers import SOFIA, ParseError

from .conftest import LAT, LON, refresh, setup_entry, square, state

HOUR = timedelta(hours=1)


def running(now) -> Outage:
    return Outage(
        "sofiyska_voda", "water", "outage", "w1", now - HOUR, now + HOUR, rings=(square(100),)
    )


def test_outage_survives_storage() -> None:
    now = dt_util.utcnow()
    outage = running(now)
    assert Outage.from_dict(outage.as_dict()) == outage
    assert Outage.from_dict(Outage("p", "s", "k", "1", None, None).as_dict()).start is None


async def test_last_snapshot_survives_restart_and_provider_failure(
    hass: HomeAssistant, snapshots, freezer
) -> None:
    now = dt_util.utcnow()
    snapshots["sofiyska_voda"] = [running(now)]
    entry = await setup_entry(hass)
    assert state(hass, entry, "binary_sensor", "water_outage").state == "on"
    # Let the delayed save run.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()

    # The provider goes down and Home Assistant restarts.
    snapshots["sofiyska_voda"] = None
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert state(hass, entry, "binary_sensor", "water_outage").state == "on"
    # Restored outages are known, not new.
    assert state(hass, entry, "event", "outage_change").state == "unknown"

    # The stand-in snapshot is not trusted forever.
    freezer.tick(timedelta(hours=13))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert state(hass, entry, "binary_sensor", "water_outage").state == "unavailable"


async def test_unrecognised_response_raises_a_repair_issue(
    hass: HomeAssistant, snapshots
) -> None:
    now = dt_util.utcnow()
    snapshots["sofiyska_voda"] = [running(now)]
    entry = await setup_entry(hass)
    issues = ir.async_get(hass)
    fetch = entry.runtime_data.coordinators["sofiyska_voda"].provider.async_fetch

    good = fetch.side_effect
    fetch.side_effect = ParseError("layer 2: field 'START_' is missing")
    await refresh(hass, entry)
    assert issues.async_get_issue(DOMAIN, "parser_broken_sofiyska_voda")
    # The last good data stays; a broken parser never reads as "no outages".
    assert state(hass, entry, "binary_sensor", "water_outage").state == "on"

    fetch.side_effect = good
    await refresh(hass, entry)
    assert not issues.async_get_issue(DOMAIN, "parser_broken_sofiyska_voda")


async def test_diagnostics_hide_the_location(hass: HomeAssistant, snapshots) -> None:
    snapshots["sofiyska_voda"] = [running(dt_util.utcnow())]
    entry = await setup_entry(hass)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diagnostics)
    assert str(LAT) not in text and str(LON) not in text
    assert "distance" not in text
    (matches,) = diagnostics["matches"].values()
    assert matches == [
        {"notice": "sofiyska_voda:w1", "priority": "high", "match_reason": "inside_area"}
    ]
    assert diagnostics["providers"]["sofiyska_voda"]["outages"][0]["rings"] == 1


async def test_night_pause_keeps_the_evening_snapshot(
    hass: HomeAssistant, snapshots, freezer
) -> None:
    freezer.move_to(datetime(2026, 11, 22, 3, 0, tzinfo=SOFIA))
    # The default hours everywhere, except that the water is asked around the clock.
    entry = await setup_entry(hass, night={"sofiyska_voda": [0, 0]})
    coordinators = entry.runtime_data.coordinators
    gas = coordinators["overgas"].provider.async_fetch
    water = coordinators["sofiyska_voda"].provider.async_fetch
    # Without a snapshot the first fetch goes out even at night.
    assert gas.call_count == water.call_count == 1

    await refresh(hass, entry)
    assert (gas.call_count, water.call_count) == (1, 2)
    assert coordinators["overgas"].last_update_success

    freezer.move_to(datetime(2026, 11, 22, 6, 0, tzinfo=SOFIA))
    await refresh(hass, entry)
    assert (gas.call_count, water.call_count) == (2, 3)


async def test_refused_request_is_not_repeated_for_an_hour(
    hass: HomeAssistant, snapshots
) -> None:
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data.coordinators["sofiyska_voda"]
    fetch = coordinator.provider.async_fetch

    fetch.side_effect = ClientResponseError(Mock(), (), status=403)
    await refresh(hass, entry)
    assert coordinator.last_exception.retry_after == 3600
    # A server that is broken, not refusing, is asked again on the usual schedule.
    fetch.side_effect = ClientResponseError(
        Mock(), (), status=502, headers={"Set-Cookie": "session=secret"}
    )
    await refresh(hass, entry)
    assert coordinator.last_exception.retry_after is None
    # The log line carries the status, not the request or the response headers.
    assert str(coordinator.last_exception) == "Софийска вода: HTTP 502"
