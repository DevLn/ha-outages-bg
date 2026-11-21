"""ERM Zapad parsers against live answers recorded on 2026-11-21."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.bg_outages.areas import Areas
from custom_components.bg_outages.coordinator import Hub
from custom_components.bg_outages.matching import Location, match
from custom_components.bg_outages.providers import SOFIA, ParseError, erm_zapad
from custom_components.bg_outages.providers.erm_zapad import (
    parse_events,
    parse_municipalities,
    parse_schedule_list,
    schedule_outages,
)
from custom_components.bg_outages.providers.erm_zapad_pdf import schedule_rows

SAMPLES = Path(__file__).parent.parent / "samples" / "erm_zapad"
PDF = SAMPLES / "plan_2026-11-23.pdf"


def sample(name: str) -> str:
    """A recorded answer the way the client hands it to the parser: BOM stripped."""
    return (SAMPLES / name).read_bytes().decode("utf-8-sig").strip()


class StubHub:
    """Stands in for the hub: one location with the given names, and client numbers."""

    # The night pause arithmetic is the hub's own, over the default hours.
    night, awake, asleep = Hub.night, Hub.awake, Hub.asleep

    def __init__(
        self, hass: HomeAssistant | None = None, numbers: dict[str, str] | None = None, **names
    ) -> None:
        self.hass = hass
        self.entry = SimpleNamespace(options={})
        self._areas = Areas(**names)
        self._numbers = numbers or {}
        self.coordinators = defaultdict(lambda: SimpleNamespace(cache={}, data=None))

    async def async_areas(self) -> dict[str, Areas]:
        return {"loc": self._areas}

    def customer_numbers(self, provider: str) -> dict[str, str]:
        return self._numbers


def mock_erm(aioclient_mock, page: str | None = None, **answers: str | bytes) -> None:
    """Serve the outage page on GET and one answer per POST action."""

    async def post(method, url, data):
        answer = answers[data["action"]]
        if isinstance(answer, bytes):
            return AiohttpClientMockResponse(method, url, response=answer)
        return AiohttpClientMockResponse(method, url, text="﻿\r\n" + answer)

    aioclient_mock.get(erm_zapad.URL, text=page or sample("page_fragment_2026-11-21.html"))
    aioclient_mock.post(erm_zapad.URL, side_effect=post)


def actions(aioclient_mock) -> list[str]:
    return [c[2]["action"] if c[2] else c[0] for c in aioclient_mock.mock_calls]


def test_municipalities_on_the_page() -> None:
    assert parse_municipalities(sample("page_fragment_2026-11-21.html")) == {"PVN39": "Кнежа"}
    with pytest.raises(ParseError):
        parse_municipalities("<html>This page can't be displayed</html>")


def test_events_with_customer_points() -> None:
    events = parse_events(sample("draw_MON29_2026-11-21.json"))
    assert len(events) == 13
    first = next(e for e in events if e.source_id == "MO_0571")
    assert first.kind == "outage" and first.service == "power" and first.live
    assert first.start == datetime(2026, 11, 21, 20, 11, tzinfo=SOFIA)
    assert first.end == datetime(2026, 11, 21, 22, 15, tzinfo=SOFIA)
    assert len(first.points) == 126 and first.max_tier == "high"
    assert first.description == "ТП MO_0571"
    assert all(22 < lon < 29 and 41 < lat < 44.5 for e in events for lon, lat in e.points)

    # Standing on an affected customer point is a high-tier match...
    lon, lat = first.points[0]
    hit = match(first, Location("loc", "Test", lat, lon, 50, 500))
    assert (hit.tier, hit.reason, hit.distance_m) == ("high", "near_point", 0)
    # ...and a passed estimate does not end an outage the map still lists.
    assert first.is_active(datetime(2026, 11, 21, 23, 0, tzinfo=SOFIA))


def test_event_without_points_matches_by_centre_and_stays_low() -> None:
    events = parse_events(sample("draw_PVN39_2026-11-21.json"))
    assert len(events) == 104
    bare = next(e for e in events if e.source_id == "PL_1723_13")
    assert bare.max_tier == "low" and len(bare.points) == 1
    lon, lat = bare.points[0]
    hit = match(bare, Location("loc", "Test", lat, lon, 50, 500))
    assert (hit.tier, hit.distance_m) == ("low", 0)
    assert sum(e.max_tier == "low" for e in events) > 50


def test_idle_municipality_and_garbage() -> None:
    assert parse_events(sample("draw_SOF44_empty_2026-11-21.json")) == []
    assert parse_events("") == []
    for body in ("[1, 2]", "<html>"):
        with pytest.raises(ParseError):
            parse_events(body)


def test_swapped_and_impossible_coordinates() -> None:
    body = (
        '{"1": {"lat": "23.3", "lon": "42.7", "typedist": "планирано", "ceo": "SF_1",'
        ' "begin_event": "21.11.2026 09:00", "end_event": "21.11.2026 16:30",'
        ' "points": {"1": {"lat": "23.31", "lon": "42.71"}, "2": {"lat": "0", "lon": "0"},'
        ' "cnt": "2"}}}'
    )
    (event,) = parse_events(body)
    assert event.kind == "planned"
    assert event.points == ((23.31, 42.71),)


async def test_only_maps_of_named_municipalities_are_fetched(
    hass: HomeAssistant, aioclient_mock
) -> None:
    mock_erm(aioclient_mock, draw=(SAMPLES / "draw_PVN39_2026-11-21.json").read_bytes())
    session = async_get_clientsession(hass)

    # Nobody lives near Кнежа: the page is read, no map is requested.
    assert await erm_zapad.async_fetch(session, StubHub(districts=("ВИТОША",))) == []
    assert actions(aioclient_mock) == ["GET"]

    events = await erm_zapad._map_outages(session, StubHub(keywords=("кнежа",)))
    assert len(events) == 104
    method, _, data, headers = aioclient_mock.mock_calls[-1]
    assert method == "POST"
    assert data == {"action": "draw", "gm_obstina": "PVN39", "lat": "0", "lon": "0"}
    assert "bg_outages" in headers["User-Agent"]

    # Without any name there is nothing to ask for, not even the page.
    calls = len(aioclient_mock.mock_calls)
    assert await erm_zapad.async_fetch(session, StubHub()) == []
    assert len(aioclient_mock.mock_calls) == calls


async def test_sofia_district_is_not_a_namesake_municipality(
    hass: HomeAssistant, aioclient_mock
) -> None:
    # Seen live on 2026-11-21: община Искър near Pleven shares its name with район Искър.
    page = sample("page_fragment_2026-11-21.html")
    both = page.replace("</ul>", "", 1) + page.replace("PVN39", "SOF15").replace("Кнежа", "ИСКЪР")
    both = both.replace("PVN39", "PVN23").replace("Кнежа", "Искър")
    assert parse_municipalities(both) == {"PVN23": "Искър", "SOF15": "ИСКЪР"}
    aioclient_mock.get(erm_zapad.URL, text=both)
    aioclient_mock.post(erm_zapad.URL, text='{"1":{"cities":""}}')
    session = async_get_clientsession(hass)

    await erm_zapad._map_outages(session, StubHub(districts=("ИСКЪР",)))
    assert [c[2]["gm_obstina"] for c in aioclient_mock.mock_calls[1:]] == ["SOF15"]
    # A typed keyword is taken at its word.
    aioclient_mock.mock_calls.clear()
    await erm_zapad._map_outages(session, StubHub(keywords=("Искър",)))
    assert [c[2]["gm_obstina"] for c in aioclient_mock.mock_calls[1:]] == ["PVN23", "SOF15"]


def test_schedule_list() -> None:
    listing = sample("showpdf_head_2026-11-21.html")
    assert parse_schedule_list(listing, date(2026, 11, 22)) == {
        date(2026, 11, 22): 1849,
        date(2026, 11, 23): 1850,
        date(2026, 11, 24): 1851,
    }
    with pytest.raises(ParseError):
        parse_schedule_list("<p>Няма документи</p>", date(2026, 11, 22))


def test_schedule_pdf_rows() -> None:
    rows = schedule_rows(PDF.read_bytes())
    assert len(rows) == 237
    sofia = [(r["district"], r["place"]) for r in rows if r["oblast"] == "СОФИЯ-ГРАД"]
    assert ("ВИТОША", "КВ. КНЯЖЕВО") in sofia
    assert ("ОВЧА КУПЕЛ", "ЖК.ОВЧА КУПЕЛ ІІ") in sofia
    assert len(sofia) == 10


def test_schedule_row_of_a_nearby_quarter_is_a_low_tier_outage() -> None:
    rows = schedule_rows(PDF.read_bytes())
    areas = {
        "home": Areas(districts=("ВИТОША",), quarters=("КНЯЖЕВО", "КАРПУЗИЦА")),
        "flat": Areas(districts=("ОВЧА КУПЕЛ",), quarters=("ОВЧА КУПЕЛ 2",)),
        "elsewhere": Areas(districts=("ПАНЧАРЕВО",), quarters=("БИСТРИЦА",)),
    }
    by_location = {o.subentry_id: o for o in schedule_outages(rows, areas)}
    assert set(by_location) == {"home", "flat"}

    home = by_location["home"]
    assert home.kind == "planned" and home.max_tier == "low" and not home.live
    assert home.reason == "area_name"
    assert home.start == datetime(2026, 11, 23, 9, 0, tzinfo=SOFIA)
    assert home.end == datetime(2026, 11, 23, 16, 30, tzinfo=SOFIA)
    assert home.area == "Част от КВ. КНЯЖЕВО, община ВИТОША"
    assert home.source_id == "pdf-home-20261123-ВИТОША-КВ КНЯЖЕВО-1"
    # "ЖК.ОВЧА КУПЕЛ ІІ" in the PDF is "ЖК. ОВЧА КУПЕЛ 2" at Sofiaplan.
    assert by_location["flat"].area == "Част от ЖК.ОВЧА КУПЕЛ ІІ, община ОВЧА КУПЕЛ"


def test_same_quarter_name_in_another_town_is_not_ours() -> None:
    rows = [
        {
            "oblast": oblast,
            "district": "X",
            "place": "ЖК.ИЗТОК",
            "start": "23.11.2026 09:00",
            "end": "23.11.2026 15:00",
        }
        for oblast in ("ПЕРНИК", "СОФИЯ-ГРАД")
    ]
    in_sofia = {"loc": Areas(districts=("ИЗГРЕВ",), quarters=("ИЗТОК",))}
    assert len(schedule_outages(rows, in_sofia)) == 1
    # Outside Sofiaplan's polygons only the typed names decide.
    assert len(schedule_outages(rows, {"loc": Areas(keywords=("Изток",))})) == 2


async def test_schedules_for_today_and_ahead_are_downloaded_again(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(datetime(2026, 11, 22, 8, 0, tzinfo=SOFIA))
    mock_erm(
        aioclient_mock,
        showpdf=sample("showpdf_head_2026-11-21.html"),
        showdocid=PDF.read_bytes(),
    )
    session = async_get_clientsession(hass)
    hub = StubHub(hass, districts=("ВИТОША",), quarters=("КНЯЖЕВО",))

    outages = await erm_zapad.async_fetch(session, hub)
    # The same PDF stands in for all three days, so the row is found three times.
    assert len(outages) == 3 and {o.subentry_id for o in outages} == {"loc"}
    assert actions(aioclient_mock) == ["GET", "showpdf", "showdocid", "showdocid", "showdocid"]
    assert [c[2]["doc_id"] for c in aioclient_mock.mock_calls[2:]] == ["1849", "1850", "1851"]

    # Within six hours the schedules come from memory...
    await erm_zapad.async_fetch(session, hub)
    assert actions(aioclient_mock)[5:] == ["GET"]
    # ...after that they are read again, not assumed final.
    freezer.tick(timedelta(hours=6, minutes=1))
    await erm_zapad.async_fetch(session, hub)
    assert actions(aioclient_mock)[6:] == ["GET", "showpdf", "showdocid", "showdocid", "showdocid"]


async def test_schedule_that_is_not_a_pdf_raises(hass: HomeAssistant, aioclient_mock) -> None:
    mock_erm(
        aioclient_mock,
        showpdf=sample("showpdf_head_2026-11-21.html").replace("2026", "2099"),
        showdocid="<html>error</html>",
    )
    with pytest.raises(ParseError):
        await erm_zapad.async_fetch(
            async_get_clientsession(hass), StubHub(hass, quarters=("КНЯЖЕВО",))
        )
