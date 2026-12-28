"""Customer numbers: the ERM Zapad answers, the subentry flow and the entities."""

from datetime import datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from custom_components.bg_outages.diagnostics import async_get_config_entry_diagnostics
from custom_components.bg_outages.models import Outage
from custom_components.bg_outages.providers import SOFIA, ParseError, erm_zapad
from custom_components.bg_outages.providers.erm_zapad import parse_client_outages

from .conftest import customer_number, refresh, setup_entry, state
from .test_erm_zapad import StubHub

# The dummy number of the live checks on 2026-11-21 and a made-up metering point.
NUMBER = "000000000000"
NO_OUTAGE = (
    "За клиентски номер 000000000000, на 21.11.2026 г. към 17:44 ч., няма регистрирано"
    " планирано или непланирано прекъсване. При липса на електрозахранване,"
    ' <a href="https://info.ermzapad.bg/webint/vok/contact-us.php?contact=avnext">моля'
    " свържете се с нас</a>"
)
NO_PLAN = (
    "За клиентски номер 000000000000 към 21.11.2026 17:44 няма планирани прекъсвания"
    " за следващите 48 часа"
)
# The shape wildsystems saw on 2026-11-13.
OUTAGE = (
    "<strong>За клиентски номер 000000000000, на 13.11.2026 г. към 10:02 ч., има"
    " регистрирано прекъсване </strong><ul><li>точка на измерване - 32Z0000000000000</li>"
    "<ul><li>начало на прекъсването - 13.11.2026 09:15</li>"
    "<li>тип на прекъсването - планирано</li>"
    "<li>очаквано време за възстановяване - 13.11.2026 17:00</li></ul></ul>"
)


def test_no_outage_answers() -> None:
    assert parse_client_outages(NO_OUTAGE, "sub", plan=False) == []
    assert parse_client_outages(NO_PLAN, "sub", plan=True) == []


def test_outage_answer_is_bound_to_the_subentry() -> None:
    (outage,) = parse_client_outages(OUTAGE, "sub", plan=False)
    assert outage.start == datetime(2026, 11, 13, 9, 15, tzinfo=SOFIA)
    assert outage.end == datetime(2026, 11, 13, 17, 0, tzinfo=SOFIA)
    assert outage.kind == "planned" and outage.live
    assert (outage.subentry_id, outage.reason, outage.max_tier) == (
        "sub",
        "customer_number",
        "high",
    )
    assert outage.source_id == "now-sub-0"
    # Neither the number nor the metering point is kept.
    assert "0000000000" not in str(outage.as_dict())

    unplanned = OUTAGE.replace("- планирано", "- непланирано")
    assert parse_client_outages(unplanned, "sub", plan=False)[0].kind == "outage"
    (planned,) = parse_client_outages(OUTAGE, "sub", plan=True)
    assert planned.source_id == "plan-sub-0" and not planned.live


def test_unrecognised_answer_raises_without_leaking_the_number() -> None:
    with pytest.raises(ParseError) as err:
        parse_client_outages(
            "Нещо ново за клиентски номер 123456789012 и точка 32ZAB01234567890", "sub", False
        )
    assert "123456789012" not in str(err.value) and "32ZAB" not in str(err.value)


async def test_running_check_every_poll_and_plan_every_six_hours(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    answers = {"viewitn": OUTAGE, "viewitn_plan": NO_PLAN}

    async def answer(method, url, data):
        assert data["itn"] == NUMBER
        return AiohttpClientMockResponse(method, url, text="﻿\r\n" + answers[data["action"]])

    aioclient_mock.post(erm_zapad.URL, side_effect=answer)
    hub = StubHub(numbers={"sub": NUMBER})
    session = async_get_clientsession(hass)

    (outage,) = await erm_zapad.async_fetch(session, hub)
    assert outage.subentry_id == "sub"
    assert [c[2]["action"] for c in aioclient_mock.mock_calls] == ["viewitn", "viewitn_plan"]

    await erm_zapad.async_fetch(session, hub)
    assert [c[2]["action"] for c in aioclient_mock.mock_calls][2:] == ["viewitn"]

    freezer.tick(timedelta(hours=6, minutes=1))
    await erm_zapad.async_fetch(session, hub)
    assert [c[2]["action"] for c in aioclient_mock.mock_calls][3:] == ["viewitn", "viewitn_plan"]


async def test_customer_number_entities(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow().replace(microsecond=0)
    entry = await setup_entry(hass, extra=(customer_number(),))
    meter = list(entry.subentries)[1]

    registry = er.async_get(hass)
    keys = {
        e.unique_id.removeprefix(f"{meter}_")
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.unique_id.startswith(meter)
    }
    # Exact by construction: one service, no "nearby" sensor.
    assert keys == {
        "power_outage",
        "power_next_start",
        "power_next_end",
        "power_description",
        "outages",
        "outage_change",
    }

    snapshots["erm_zapad"] = [
        Outage(
            "erm_zapad", "power", "planned", f"plan-{meter}-0",
            now + timedelta(hours=20), now + timedelta(hours=28),
            subentry_id=meter, reason="customer_number",
        )
    ]
    await refresh(hass, entry)
    assert state(hass, entry, "sensor", "power_next_start", 1).state == (
        now + timedelta(hours=20)
    ).isoformat()
    event = state(hass, entry, "event", "outage_change", 1)
    assert event.attributes["event_type"] == "new"
    assert event.attributes["match_reason"] == "customer_number"
    assert event.attributes["priority"] == "high"
    # The location next to it is not touched by a number-bound outage.
    assert state(hass, entry, "sensor", "power_next_start", 0).state == "unknown"
    assert state(hass, entry, "event", "outage_change", 0).state == "unknown"

    assert NUMBER not in str(await async_get_config_entry_diagnostics(hass, entry))


async def test_customer_number_flow(hass: HomeAssistant, snapshots) -> None:
    entry = await setup_entry(hass)
    flows = hass.config_entries.subentries
    handler = (entry.entry_id, "customer_number")
    user_input = {"name": "Home meter", "provider": "erm_zapad", "number": "12345"}

    result = await flows.async_init(handler, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await flows.async_configure(result["flow_id"], user_input)
    assert result["errors"] == {"number": "invalid_number"}

    result = await flows.async_configure(
        result["flow_id"], {**user_input, "number": f" {NUMBER} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    (meter,) = entry.get_subentries_of_type("customer_number")
    assert meter.data == {"provider": "erm_zapad", "number": NUMBER}

    result = await flows.async_init(handler, context={"source": SOURCE_USER})
    result = await flows.async_configure(result["flow_id"], {**user_input, "number": NUMBER})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
