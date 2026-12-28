"""A1 fixed-network alarms: answers recorded on 2026-11-21, the flow and the entities."""

from datetime import datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.bg_outages.diagnostics import async_get_config_entry_diagnostics
from custom_components.bg_outages.providers import SOFIA, ParseError, a1

from .conftest import refresh, setup_entry, state

SAMPLES = Path(__file__).parent.parent / "samples" / "a1"
ALARM = json.loads((SAMPLES / "alarm_district_2026-11-21.json").read_text())
NO_ALARM = json.loads((SAMPLES / "alarm_none_2026-11-21.json").read_text())
NOW = datetime(2026, 11, 21, 20, 30, tzinfo=SOFIA)

# Neutral ids from the recorded lists: district Кремиковци with one of its buildings and
# the first street of the list. Not anybody's address.
CITY, DISTRICT, STREET, BUILDING = 981, 46, 31908, 3645976
DISTRICT_ONLY = {"city_id": CITY, "district_id": DISTRICT}
EXACT = {**DISTRICT_ONLY, "street_id": STREET, "building_id": BUILDING}
ALARM_URL = f"{a1.BASE_URL}/alarm_fixed_not_logged"
DISTRICT_QUERY = {"cityId": str(CITY), "districtId": str(DISTRICT)}
EXACT_QUERY = {**DISTRICT_QUERY, "streetId": str(STREET), "buildingId": str(BUILDING)}


def a1_address(data: dict) -> dict:
    return {"subentry_type": "a1_address", "title": "Fibre", "unique_id": None, "data": data}


class StubHub:
    def __init__(self, address: dict) -> None:
        self._address = address
        self.coordinators = {a1.KEY: SimpleNamespace(data=None)}

    def addresses(self, provider: str) -> dict[str, dict]:
        return {"sub": self._address}


def mock_alarms(aioclient_mock, district: dict, exact: dict) -> None:
    """Answers for the two checks. The mock picks the first matcher whose query is part of
    the request, so the exact address is registered before its district."""
    aioclient_mock.get(ALARM_URL, params=EXACT_QUERY, json=exact)
    aioclient_mock.get(ALARM_URL, params=DISTRICT_QUERY, json=district)


def test_district_alarm_is_a_low_tier_outage() -> None:
    outage = a1.parse_alarm(ALARM, "sub", exact=False, known_since=NOW)
    assert (outage.service, outage.max_tier, outage.reason) == ("internet", "low", "district")
    assert outage.source_id == "42643069-sub" and outage.subentry_id == "sub"
    assert outage.start == NOW
    # "2026-11-22T11:20:31" carries no zone; it is Sofia local time.
    assert outage.end == datetime(2026, 11, 22, 11, 20, 31, tzinfo=SOFIA)
    assert outage.live

    exact = a1.parse_alarm(ALARM, "sub", exact=True, known_since=NOW)
    assert (exact.max_tier, exact.reason) == ("high", "address")
    assert a1.parse_alarm(NO_ALARM, "sub", exact=False, known_since=NOW) is None
    for garbage in ([], {"error": "Internal Server Error"}, "<html>"):
        with pytest.raises(ParseError):
            a1.parse_alarm(garbage, "sub", exact=False, known_since=NOW)


async def test_district_and_exact_address_are_asked_separately(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    session = async_get_clientsession(hass)
    hub = StubHub(EXACT)

    # The district has an alarm, the exact address does not: nearby only.
    mock_alarms(aioclient_mock, district=ALARM, exact=NO_ALARM)
    (outage,) = await a1.async_fetch(session, hub)
    assert (outage.max_tier, outage.reason, outage.start) == ("low", "district", NOW)
    assert [dict(c[1].query) for c in aioclient_mock.mock_calls] == [DISTRICT_QUERY, EXACT_QUERY]

    # Later the same alarm is confirmed for the address: one outage, now high, and it
    # still counts from when it was first seen.
    hub.coordinators[a1.KEY].data = [outage]
    freezer.tick(timedelta(minutes=30))
    aioclient_mock.clear_requests()
    mock_alarms(aioclient_mock, district=ALARM, exact=ALARM)
    (outage,) = await a1.async_fetch(session, hub)
    assert (outage.max_tier, outage.reason, outage.start) == ("high", "address", NOW)

    # A district-only address costs one request.
    aioclient_mock.clear_requests()
    aioclient_mock.get(ALARM_URL, params=DISTRICT_QUERY, json=NO_ALARM)
    assert await a1.async_fetch(session, StubHub(DISTRICT_ONLY)) == []
    assert aioclient_mock.call_count == 1


def mock_lists(aioclient_mock) -> None:
    for path, name in (
        ("cities", "cities"),
        ("districts", "districts_981"),
        ("streets", "streets_981_head"),
        ("buildings", "buildings_981_46"),
    ):
        aioclient_mock.get(
            f"{a1.BASE_URL}/{path}",
            json=json.loads((SAMPLES / f"{name}_2026-11-21.json").read_text(encoding="utf-8")),
        )


async def test_address_flow(hass: HomeAssistant, snapshots, aioclient_mock) -> None:
    mock_lists(aioclient_mock)
    aioclient_mock.get(ALARM_URL, json=NO_ALARM)
    entry = await setup_entry(hass)
    flows = hass.config_entries.subentries

    result = await flows.async_init((entry.entry_id, "a1_address"), context={"source": SOURCE_USER})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user")
    result = await flows.async_configure(result["flow_id"], {"name": "Fibre", "city_id": "981"})
    assert result["step_id"] == "address"

    result = await flows.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "district_or_street"}

    result = await flows.async_configure(
        result["flow_id"], {"district_id": str(DISTRICT), "street_id": str(STREET)}
    )
    assert result["step_id"] == "building"
    result = await flows.async_configure(result["flow_id"], {"building_id": str(BUILDING)})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    (subentry,) = entry.get_subentries_of_type("a1_address")
    assert subentry.title == "Fibre" and subentry.data == EXACT
    # The buildings were asked for by district, as the A1 page does.
    assert any(
        c[1].path.endswith("/buildings") and dict(c[1].query) == DISTRICT_QUERY
        for c in aioclient_mock.mock_calls
    )


async def test_flow_aborts_when_a1_is_down(hass: HomeAssistant, snapshots, aioclient_mock) -> None:
    aioclient_mock.get(f"{a1.BASE_URL}/cities", status=500)
    entry = await setup_entry(hass)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "a1_address"), context={"source": SOURCE_USER}
    )
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cannot_connect")


def keys(hass: HomeAssistant, entry, subentry_id: str) -> set[str]:
    return {
        e.unique_id.removeprefix(f"{subentry_id}_")
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.unique_id.startswith(subentry_id)
    }


async def test_entities_per_address_precision(
    hass: HomeAssistant, snapshots, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(NOW)
    mock_alarms(aioclient_mock, district=NO_ALARM, exact=NO_ALARM)
    entry = await setup_entry(hass, extra=(a1_address(EXACT), a1_address(DISTRICT_ONLY)))
    exact, district_only = list(entry.subentries)[1:]

    assert keys(hass, entry, exact) == {
        "internet_outage",
        "internet_outage_nearby",
        "internet_next_start",
        "internet_next_end",
        "internet_description",
        "outages",
        "outage_change",
    }
    # A district can only ever say "nearby".
    assert keys(hass, entry, district_only) == {
        "internet_outage_nearby",
        "internet_description",
        "outages",
        "outage_change",
    }
    # The location has no A1 address and so no internet sensors.
    assert not any(k.startswith("internet") for k in keys(hass, entry, list(entry.subentries)[0]))
    assert state(hass, entry, "binary_sensor", "internet_outage_nearby", 1).state == "off"

    aioclient_mock.clear_requests()
    mock_alarms(aioclient_mock, district=ALARM, exact=NO_ALARM)
    await refresh(hass, entry)
    for index in (1, 2):
        nearby = state(hass, entry, "binary_sensor", "internet_outage_nearby", index)
        assert nearby.state == "on"
        assert nearby.attributes["match_reason"] == "district"
        event = state(hass, entry, "event", "outage_change", index)
        assert (event.attributes["event_type"], event.attributes["priority"]) == ("new", "low")
    assert state(hass, entry, "binary_sensor", "internet_outage", 1).state == "off"
    calendar = state(hass, entry, "calendar", "outages", 1)
    assert calendar.attributes["message"] == "Internet: outage (nearby)"

    text = str(await async_get_config_entry_diagnostics(hass, entry))
    assert str(STREET) not in text and str(BUILDING) not in text
