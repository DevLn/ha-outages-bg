"""Entities follow the provider snapshots."""

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.bg_outages.models import Outage

from .conftest import at, refresh, setup_entry, square, state

HOUR = timedelta(hours=1)


def water(start, end, **kwargs) -> Outage:
    return Outage(
        "sofiyska_voda", "water", "outage", "w1", start, end, "Авария", "ул. Тест", **kwargs
    )


async def test_running_outage_on_the_location(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow().replace(microsecond=0)
    snapshots["sofiyska_voda"] = [water(now - HOUR, now + HOUR, rings=(square(100),))]
    entry = await setup_entry(hass)

    high = state(hass, entry, "binary_sensor", "water_outage")
    assert high.state == "on"
    assert high.attributes["match_reason"] == "inside_area"
    assert high.attributes["distance_m"] == 0
    assert high.attributes["priority"] == "high"
    assert high.attributes["notice_id"] == "w1"
    assert state(hass, entry, "binary_sensor", "water_outage_nearby").state == "off"
    assert state(hass, entry, "binary_sensor", "gas_outage").state == "off"
    assert state(hass, entry, "sensor", "water_next_start").state == (now - HOUR).isoformat()
    assert state(hass, entry, "sensor", "water_next_end").state == (now + HOUR).isoformat()
    assert state(hass, entry, "sensor", "gas_next_start").state == "unknown"
    calendar = state(hass, entry, "calendar", "outages")
    assert calendar.state == "on"
    assert calendar.attributes["message"] == "Water: outage"
    # Known when the first snapshot arrived, so no event.
    assert state(hass, entry, "event", "outage_change").state == "unknown"


async def test_planned_outage_ahead(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow().replace(microsecond=0)
    snapshots["overgas"] = [
        Outage("overgas", "gas", "planned", "g1", now + HOUR, now + 2 * HOUR, points=(at(0, 20),))
    ]
    entry = await setup_entry(hass)
    assert state(hass, entry, "binary_sensor", "gas_outage").state == "off"
    assert state(hass, entry, "sensor", "gas_next_start").state == (now + HOUR).isoformat()
    assert state(hass, entry, "calendar", "outages").state == "off"


async def test_description_sensor(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow().replace(microsecond=0)
    nearby = water(now - HOUR, now + HOUR, points=(at(200, 0),))
    snapshots["sofiyska_voda"] = [nearby]
    # No text from the provider.
    snapshots["overgas"] = [
        Outage("overgas", "gas", "planned", "g1", now + HOUR, None, points=(at(0, 20),))
    ]
    entry = await setup_entry(hass)
    text = state(hass, entry, "sensor", "water_description")
    assert text.state == "Авария | ул. Тест"
    assert text.attributes["priority"] == "low"
    assert state(hass, entry, "sensor", "gas_description").state == "planned work"
    assert state(hass, entry, "sensor", "power_description").state == "unknown"

    # A planned one that affects us goes before a running one nearby.
    streets = "ул. Дълга, " * 40
    snapshots["sofiyska_voda"] = [
        nearby,
        Outage(
            "sofiyska_voda", "water", "planned", "w2", now + HOUR, None, "Ремонт", streets,
            points=(at(0, 0),),
        ),
    ]
    await refresh(hass, entry)
    text = state(hass, entry, "sensor", "water_description")
    assert text.state.startswith("Ремонт | ул. Дълга") and len(text.state) == 255
    assert text.attributes["area"] == streets


async def test_new_updated_cancelled_events(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow().replace(microsecond=0)
    entry = await setup_entry(hass)
    assert state(hass, entry, "event", "outage_change").state == "unknown"

    snapshots["sofiyska_voda"] = [water(now + HOUR, now + 2 * HOUR, points=(at(200, 0),))]
    await refresh(hass, entry)
    event = state(hass, entry, "event", "outage_change")
    assert event.attributes["event_type"] == "new"
    assert event.attributes["priority"] == "low"
    assert event.attributes["distance_m"] == 200

    snapshots["sofiyska_voda"] = [water(now + HOUR, now + 3 * HOUR, points=(at(200, 0),))]
    await refresh(hass, entry)
    event = state(hass, entry, "event", "outage_change")
    assert event.attributes["event_type"] == "updated"
    assert event.attributes["end"] == (now + 3 * HOUR).isoformat()

    snapshots["sofiyska_voda"] = []
    await refresh(hass, entry)
    assert state(hass, entry, "event", "outage_change").attributes["event_type"] == "cancelled"


async def test_failed_first_fetch_leaves_service_unavailable(
    hass: HomeAssistant, snapshots
) -> None:
    snapshots["overgas"] = None  # list(None) raises inside the fetch
    entry = await setup_entry(hass)
    assert state(hass, entry, "binary_sensor", "gas_outage").state == "unavailable"
    assert state(hass, entry, "binary_sensor", "water_outage").state == "off"


async def test_unload(hass: HomeAssistant, snapshots) -> None:
    entry = await setup_entry(hass)
    # Three services with five entities each, two for traffic, the calendar and the event.
    assert len(hass.states.async_all()) == 19
    assert await hass.config_entries.async_unload(entry.entry_id)
