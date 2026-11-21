"""The ERM Zapad request budget, the "tomuch" refusal and the shared-limit warning."""

from datetime import datetime, timedelta

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.bg_outages.const import DOMAIN
from custom_components.bg_outages.providers import SOFIA, RateLimited, erm_zapad

from .conftest import refresh, setup_entry
from .test_customer_number import NO_OUTAGE, NO_PLAN, NUMBER, OUTAGE
from .test_erm_zapad import SAMPLES, StubHub, actions, mock_erm, sample


def test_poll_interval_follows_the_daily_budget() -> None:
    def minutes(count: int) -> int:
        hub = StubHub(numbers={str(i): NUMBER for i in range(count)})
        return round(erm_zapad.interval(hub) / timedelta(minutes=1))

    # Locations only: the page every half hour, 48 + 16 requests a day.
    assert minutes(0) == 30
    # Each client number costs a check per poll, so polls are spaced out to fit 90 a day.
    assert minutes(1) == 44
    assert minutes(3) == 115
    for count in (0, 1, 3, 8):
        hub = StubHub(numbers={str(i): NUMBER for i in range(count)})
        polls = timedelta(days=1) / erm_zapad.interval(hub)
        per_day = polls * (count + 1) + count * 8 + 16
        assert per_day <= erm_zapad.BUDGET + 0.01


async def test_refusal_pauses_everything_for_an_hour(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory, caplog
) -> None:
    mock_erm(aioclient_mock, viewitn="tomuch", viewitn_plan=NO_PLAN)
    session = async_get_clientsession(hass)
    hub = StubHub(numbers={"sub": NUMBER})

    with pytest.raises(RateLimited) as err:
        await erm_zapad.async_fetch(session, hub)
    assert err.value.retry_after == 3600
    assert "1 requests in the last hour" in caplog.text
    assert NUMBER not in caplog.text

    # Nothing is sent while paused, whatever asks for it.
    with pytest.raises(RateLimited) as err:
        await erm_zapad.async_fetch(session, hub)
    assert 3590 < err.value.retry_after <= 3600
    assert aioclient_mock.call_count == 1

    freezer.tick(timedelta(hours=1, seconds=1))
    aioclient_mock.clear_requests()
    mock_erm(aioclient_mock, viewitn=NO_OUTAGE, viewitn_plan=NO_PLAN)
    assert await erm_zapad.async_fetch(session, hub) == []


async def test_client_checks_outlast_maps_when_the_budget_runs_low(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(datetime(2026, 11, 21, 21, 0, tzinfo=SOFIA))
    mock_erm(
        aioclient_mock,
        # The recorded page with a made-up Sofia code, so that a district selects the map.
        page=sample("page_fragment_2026-11-21.html").replace("PVN39", "SOF99"),
        viewitn=NO_OUTAGE,
        viewitn_plan=NO_PLAN,
        draw=(SAMPLES / "draw_PVN39_2026-11-21.json").read_bytes(),
    )
    session = async_get_clientsession(hass)
    # A district without quarters: maps are fetched, schedules are not.
    hub = StubHub(numbers={"sub": NUMBER}, districts=("КНЕЖА",))
    cache = hub.coordinators[erm_zapad.KEY].cache

    assert len(await erm_zapad.async_fetch(session, hub)) == 104
    assert actions(aioclient_mock) == ["viewitn", "viewitn_plan", "GET", "draw"]

    # 80 of 90 used: the last ten are kept for client number checks.
    cache["requests"].extend([datetime.now(SOFIA)] * 76)
    sent = aioclient_mock.call_count
    outages = await erm_zapad.async_fetch(session, hub)
    assert actions(aioclient_mock)[sent:] == ["viewitn"]
    # The previous map stands in instead of reading as "no outages".
    assert len(outages) == 104

    # 90 of 90 used: now the client number check is refused too.
    cache["requests"].extend([datetime.now(SOFIA)] * 9)
    with pytest.raises(RateLimited):
        await erm_zapad.async_fetch(session, hub)

    # The window rolls on and requests flow again.
    freezer.tick(timedelta(hours=24, minutes=1))
    sent = aioclient_mock.call_count
    await erm_zapad.async_fetch(session, hub)
    assert actions(aioclient_mock)[sent:] == ["viewitn", "viewitn_plan", "GET", "draw"]


async def test_client_checks_survive_a_failed_area_lookup(
    hass: HomeAssistant, aioclient_mock
) -> None:
    class NoAreas(StubHub):
        async def async_areas(self):
            raise ClientError("sofiaplan is down")

    mock_erm(aioclient_mock, viewitn=OUTAGE, viewitn_plan=NO_PLAN)
    session = async_get_clientsession(hass)

    # The exact answer is not thrown away because the district could not be worked out.
    (outage,) = await erm_zapad.async_fetch(session, NoAreas(numbers={"sub": NUMBER}))
    assert outage.subentry_id == "sub"
    # With locations only, the failure shows, and the last good snapshot stays in place.
    with pytest.raises(ClientError):
        await erm_zapad.async_fetch(session, NoAreas())


async def test_refusal_keeps_data_and_delays_the_next_poll(hass: HomeAssistant, snapshots) -> None:
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data.coordinators["erm_zapad"]
    assert coordinator.data == []
    # 30 minutes with ±10% jitter.
    assert timedelta(minutes=27) <= coordinator.update_interval <= timedelta(minutes=33)

    coordinator.provider.async_fetch.side_effect = RateLimited("refused with tomuch", 3600)
    await refresh(hass, entry)
    assert coordinator.data == []
    assert coordinator.last_exception.retry_after == 3600
    # A refusal is not a changed format.
    assert not ir.async_get(hass).async_get_issue(DOMAIN, "parser_broken_erm_zapad")


async def test_warning_when_the_other_integration_polls_erm_zapad(
    hass: HomeAssistant, snapshots
) -> None:
    issues = ir.async_get(hass)
    other = MockConfigEntry(domain="bg_power_outages", data={"operator": "erm_zapad"})
    other.add_to_hass(hass)
    MockConfigEntry(domain="bg_power_outages", data={"operator": "evn"}).add_to_hass(hass)

    entry = await setup_entry(hass)
    assert issues.async_get_issue(DOMAIN, "erm_zapad_shared_limit")

    # Disabling the other integration's ERM Zapad entry is the fix.
    await hass.config_entries.async_set_disabled_by(other.entry_id, ConfigEntryDisabler.USER)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not issues.async_get_issue(DOMAIN, "erm_zapad_shared_limit")
