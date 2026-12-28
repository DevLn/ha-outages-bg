"""The notification blueprint runs as a real automation."""

from datetime import timedelta
from pathlib import Path

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockEntityPlatform,
    async_mock_service,
)

from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint import Blueprint, BlueprintInputs
from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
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


async def add_recipient(
    hass: HomeAssistant, integration: str, name: str, features: int = 0
) -> str:
    """A notify entity on its own device, as that integration would add it."""
    entry = MockConfigEntry(domain=integration)
    entry.add_to_hass(hass)
    platform = MockEntityPlatform(hass, domain="notify", platform_name=integration)
    platform.config_entry = entry
    entity = NotifyEntity()
    entity._attr_unique_id = name
    entity._attr_name = name
    entity._attr_supported_features = NotifyEntityFeature(features)
    entity._attr_device_info = DeviceInfo(identifiers={(integration, name)}, name=name)
    await platform.async_add_entities([entity])
    return entity.entity_id


async def test_notifications_by_priority(hass: HomeAssistant, snapshots) -> None:
    now = dt_util.utcnow()
    entry = await setup_entry(hass)
    event_entity = state(hass, entry, "event", "outage_change").entity_id
    calls = async_mock_service(hass, "notify", "mobile_app_telefon_na_test")
    shown = async_mock_service(hass, "persistent_notification", "create")

    async def unreachable(call: ServiceCall) -> None:
        raise HomeAssistantError("not connected")

    hass.services.async_register("notify", "mobile_app_broken", unreachable)
    sent = async_mock_service(hass, "notify", "send_message")
    recipients = [
        await add_recipient(hass, "mobile_app", "Broken", NotifyEntityFeature.TITLE),
        await add_recipient(hass, "mobile_app", "Телефон на Тест", NotifyEntityFeature.TITLE),
        await add_recipient(hass, "telegram_bot", "Chat", NotifyEntityFeature.TITLE),
        await add_recipient(hass, "mqtt", "Display"),
    ]
    # Renaming the phone in HA does not rename its notify action.
    phone = er.async_get(hass).async_get(recipients[1])
    dr.async_get(hass).async_update_device(phone.device_id, name_by_user="Друго име")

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
                "input": {
                    "event_entities": [event_entity],
                    "recipients": recipients,
                },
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
    # Other recipients get the same text; the title moves into it where it is not supported.
    title, message = calls[0].data["title"], calls[0].data["message"]
    assert [call.data for call in sent] == [
        {"entity_id": [recipients[2]], "title": title, "message": message},
        {"entity_id": [recipients[3]], "title": title, "message": f"{title}\n{message}"},
    ]
    # The default extra action shows the same text in Home Assistant.
    assert len(shown) == 1
    assert shown[0].data == {
        "title": title,
        "message": message,
        "notification_id": "w1",
    }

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
    assert len(calls) == len(shown) == 2
    assert len(sent) == 4
