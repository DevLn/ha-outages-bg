"""Phase 1 acceptance: recorded responses through HTTP, parsing, matching and entities.

The water stop recorded on 2026-11-21 runs from 18:00 that day until 11:30 the next.
One test location sits inside its polygon and another 300 m east of it.
"""

import copy
from datetime import datetime
import json
import math
from pathlib import Path

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.bg_outages import areas
from custom_components.bg_outages.const import DOMAIN
from custom_components.bg_outages.providers import (
    SOFIA,
    erm_zapad,
    overgas,
    sofia_bg,
    sofiyska_voda,
)

from .conftest import district_geojson, quarter_geojson, refresh, state

SAMPLES = Path(__file__).parent.parent / "samples"
INSIDE, NEAR = 0, 1


def load(path: str) -> dict:
    return json.loads((SAMPLES / path).read_text(encoding="utf-8"))


def mock_providers(aioclient_mock, water_current: dict) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(areas.DISTRICTS[0], json=district_geojson())
    aioclient_mock.get(areas.QUARTERS[0], json=quarter_geojson())
    aioclient_mock.get(
        sofia_bg.URL,
        text=(SAMPLES / "sofia_bg/rss_2026-11-21.xml").read_text(encoding="utf-8"),
    )
    aioclient_mock.get(
        erm_zapad.URL,
        text=(SAMPLES / "erm_zapad/page_fragment_2026-11-21.html").read_text(encoding="utf-8"),
    )
    aioclient_mock.get(f"{sofiyska_voda.BASE_URL}/2/query", json=water_current)
    aioclient_mock.get(
        f"{sofiyska_voda.BASE_URL}/3/query", json=load("sofiyska_voda/layer3_2026-11-21.json")
    )
    for layer in overgas.LAYERS:
        aioclient_mock.get(
            f"{overgas.BASE_URL}/{layer}/query",
            json=load(f"overgas/layer{layer}_2026-11-21.json"),
        )


def location(title: str, lon: float, lat: float) -> dict:
    return {
        "subentry_type": "location",
        "title": title,
        "unique_id": None,
        "data": {
            "track_home": False,
            "latitude": lat,
            "longitude": lon,
            "radius_high": 50,
            "radius_low": 500,
            "keywords": "",
        },
    }


async def test_recorded_water_stop(hass: HomeAssistant, aioclient_mock, freezer) -> None:
    freezer.move_to(datetime(2026, 11, 21, 20, 0, tzinfo=SOFIA))
    water = load("sofiyska_voda/layer2_2026-11-21.json")
    ring = water["features"][0]["geometry"]["rings"][0]
    centre = [sum(p[i] for p in ring[:-1]) / (len(ring) - 1) for i in (0, 1)]
    east = max(ring)
    near = (east[0] + 300 / (111_320 * math.cos(math.radians(east[1]))), east[1])
    mock_providers(aioclient_mock, water)

    entry = MockConfigEntry(
        domain=DOMAIN,
        subentries_data=[location("Inside", *centre), location("Near", *near)],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The server refuses requests without its own Referer; staff fields are never asked for.
    water_calls = [c for c in aioclient_mock.mock_calls if "sofiyskavoda" in str(c[1])]
    assert len(water_calls) == 2
    for _, url, _, headers in water_calls:
        assert headers["Referer"] == sofiyska_voda.REFERER
        assert "wsi_" not in url.query["outFields"] and "*" not in url.query["outFields"]

    # A polygon over the location turns the high-tier sensor on...
    high = state(hass, entry, "binary_sensor", "water_outage", INSIDE)
    assert high.state == "on"
    assert high.attributes["match_reason"] == "inside_area"
    assert high.attributes["kind"] == "outage"
    assert state(hass, entry, "binary_sensor", "water_outage_nearby", INSIDE).state == "off"
    end = state(hass, entry, "sensor", "water_next_end", INSIDE)
    assert datetime.fromisoformat(end.state) == datetime(2026, 11, 22, 11, 30, tzinfo=SOFIA)

    # ...and the same polygon 300 m away turns on only "nearby".
    assert state(hass, entry, "binary_sensor", "water_outage", NEAR).state == "off"
    nearby = state(hass, entry, "binary_sensor", "water_outage_nearby", NEAR)
    assert nearby.state == "on"
    assert nearby.attributes["distance_m"] == 300
    assert state(hass, entry, "sensor", "water_next_end", NEAR).state == "unknown"

    # Stale and geometry-less gas records match nothing.
    assert state(hass, entry, "binary_sensor", "gas_outage", INSIDE).state == "off"
    assert state(hass, entry, "event", "outage_change", INSIDE).state == "unknown"

    # The next snapshot moves the end from 11:30 to 13:30: sensors follow, "updated" fires.
    changed = copy.deepcopy(water)
    changed["features"][0]["attributes"]["END_H"] = "13"
    mock_providers(aioclient_mock, changed)
    await refresh(hass, entry)

    end = state(hass, entry, "sensor", "water_next_end", INSIDE)
    assert datetime.fromisoformat(end.state) == datetime(2026, 11, 22, 13, 30, tzinfo=SOFIA)
    for index, priority in ((INSIDE, "high"), (NEAR, "low")):
        event = state(hass, entry, "event", "outage_change", index)
        assert event.attributes["event_type"] == "updated"
        assert event.attributes["priority"] == priority
        assert event.attributes["end"] == "2026-11-22T13:30:00+02:00"

    # The stop ends; nothing fires for an outage that simply ran its course.
    freezer.move_to(datetime(2026, 11, 22, 14, 0, tzinfo=SOFIA))
    await refresh(hass, entry)
    assert state(hass, entry, "binary_sensor", "water_outage", INSIDE).state == "off"
    assert (
        state(hass, entry, "event", "outage_change", INSIDE).attributes["event_type"]
        == "updated"
    )
