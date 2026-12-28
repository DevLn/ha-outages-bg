"""The notification blueprint runs as a real automation."""

from datetime import timedelta
from pathlib import Path

from pytest_homeassistant_custom_component.common import async_mock_service

from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint import Blueprint, BlueprintInputs
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util, yaml as yaml_util

from custom_components.bg_outages.models import Outage

from .conftest import at, refresh, setup_entry, square, state

BLUEPRINT = (
    Path(__file__).parent.parent
    / "blueprints"
    / "automation"
    / "bg_outages"
    / "outage_notification.yaml"
)
HOUR = timedelta(hours=1)


async def test_notifications_by_priority(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow()
    entry = await setup_entry(hass)
    event_entity = state(hass, entry, "event", "outage_change").entity_id
    calls = async_mock_service(hass, "notify", "phone")

    blueprint = Blueprint(
        await hass.async_add_executor_job(yaml_util.load_yaml_dict, str(BLUEPRINT)),
        expected_domain="automation",
        schema=AUTOMATION_BLUEPRINT_SCHEMA,
    )
    config = BlueprintInputs(
        blueprint,
        {
            "use_blueprint": {
                "path": "bg_outages/outage_notification.yaml",
                "input": {"event_entities": [event_entity], "notify_action": "notify.phone"},
            }
        },
    ).async_substitute()
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    # High tier: an urgent notification.
    snapshots["sofiyska_voda"] = [
        Outage(
            "sofiyska_voda", "water", "outage", "w1", now, now + HOUR,
            "Ремонт на уличен водопровод", "ул. Тест", rings=(square(100),),
        )
    ]
    await refresh(hass, entry)
    assert len(calls) == 1
    assert calls[0].data["title"] == "Вода: авария"
    # The reason comes before the street list, which can be long.
    assert calls[0].data["message"].split("\n")[1:] == [
        "Ремонт на уличен водопровод",
        "ул. Тест",
        "Софийска вода, в зоната на спирането",
    ]
    assert calls[0].data["data"]["priority"] == "high"
    assert calls[0].data["data"]["push"] == {"interruption-level": "time-sensitive"}

    # Low tier: a plain one.
    snapshots["overgas"] = [
        Outage(
            "overgas", "gas", "planned", "g1", now + HOUR, now + 2 * HOUR, points=(at(300, 0),)
        )
    ]
    await refresh(hass, entry)
    assert len(calls) == 2
    assert calls[1].data["title"] == "Газ: планирано спиране наблизо"
    assert calls[1].data["data"] == {"tag": "g1"}
    # No text from the provider: the period and the source are still there.
    period, source = calls[1].data["message"].split("\n")
    assert period.startswith("от ")
    assert source == "Овергаз Мрежи, на 300 m"

    # A removed entity (a deleted subentry) is not an outage change.
    hass.states.async_remove(event_entity)
    await hass.async_block_till_done()
    assert len(calls) == 2
