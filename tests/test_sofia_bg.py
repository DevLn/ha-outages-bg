"""The sofia.bg road works feed, recorded on 2026-11-21, matched by keywords."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from custom_components.bg_outages.areas import Areas
from custom_components.bg_outages.models import Outage
from custom_components.bg_outages.providers import ParseError, sofia_bg

from .conftest import refresh, setup_entry, state
from .test_erm_zapad import StubHub

FEED = (Path(__file__).parent.parent / "samples" / "sofia_bg" / "rss_2026-11-21.xml").read_text(
    encoding="utf-8"
)


def test_title_with_a_keyword_becomes_a_low_tier_notice() -> None:
    areas = {
        "centre": Areas(keywords=("Мария-Луиза",)),
        "home": Areas(districts=("ВИТОША",), quarters=("КАРПУЗИЦА",)),
    }
    (notice,) = sofia_bg.parse(FEED, areas)
    assert notice.subentry_id == "centre"
    assert (notice.service, notice.kind, notice.max_tier) == ("traffic", "planned", "low")
    assert notice.reason == "area_name"
    assert notice.description == (
        "Променя се временната организация на движение по бул. „Княгиня Мария-Луиза“"
    )
    assert notice.start == datetime(2026, 11, 20, 15, 53, tzinfo=UTC)
    assert notice.source_url == "https://www.sofia.bg/bg/web/guest/w/8174153"
    assert notice.source_id == "8174153-centre"
    # No dates in the feed: the notice shows for a day after it is published.
    assert notice.is_active(notice.start + timedelta(hours=23))
    assert notice.is_over(notice.start + timedelta(hours=25))


def test_sample_holds_no_editor_names() -> None:
    assert FEED.count("<dc:creator>(removed)</dc:creator>") == 20


def test_not_a_feed_raises() -> None:
    for garbage in ("<html><body>Проверка за сигурност</body></html>", "not xml at all"):
        with pytest.raises(ParseError):
            sofia_bg.parse(garbage, {"loc": Areas(keywords=("x",))})


async def test_feed_is_fetched_only_with_names_to_look_for(
    hass: HomeAssistant, aioclient_mock
) -> None:
    aioclient_mock.get(sofia_bg.URL, text=FEED)
    session = async_get_clientsession(hass)
    # A district alone names too much ("Витоша" is also a boulevard).
    assert await sofia_bg.async_fetch(session, StubHub(districts=("ВИТОША",))) == []
    assert aioclient_mock.call_count == 0
    notices = await sofia_bg.async_fetch(session, StubHub(keywords=("Цар Шишман",)))
    assert [n.source_id for n in notices] == ["8173789-loc"]


async def test_traffic_has_only_a_nearby_sensor(hass: HomeAssistant, snapshots) -> None:
    entry = await setup_entry(hass)
    location = next(iter(entry.subentries))
    assert state(hass, entry, "binary_sensor", "traffic_outage_nearby").state == "off"
    traffic = [
        e.unique_id.removeprefix(f"{location}_")
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if "traffic" in e.unique_id
    ]
    assert sorted(traffic) == ["traffic_description", "traffic_outage_nearby"]

    snapshots["sofia_bg"] = [
        Outage(
            "sofia_bg", "traffic", "planned", f"1-{location}", dt_util.utcnow(), None,
            "Ремонт на ул. „Тест“", max_tier="low", subentry_id=location, reason="area_name",
        )
    ]
    await refresh(hass, entry)
    nearby = state(hass, entry, "binary_sensor", "traffic_outage_nearby")
    assert nearby.state == "on"
    assert nearby.attributes["description"] == "Ремонт на ул. „Тест“"
    assert state(hass, entry, "event", "outage_change").attributes["event_type"] == "new"
