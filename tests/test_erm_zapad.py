"""ERM Zapad parsers against live answers recorded on 2026-11-21."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.bg_outages.areas import Areas
from custom_components.bg_outages.matching import Location, match
from custom_components.bg_outages.providers import SOFIA, ParseError, erm_zapad
from custom_components.bg_outages.providers.erm_zapad import (
    parse_events,
    parse_municipalities,
)

SAMPLES = Path(__file__).parent.parent / "samples" / "erm_zapad"


def sample(name: str) -> str:
    """A recorded answer the way the client hands it to the parser: BOM stripped."""
    return (SAMPLES / name).read_bytes().decode("utf-8-sig").strip()


class StubHub:
    """Stands in for the hub: one location with the given names, and client numbers."""

    def __init__(self, numbers: dict[str, str] | None = None, **names) -> None:
        self._areas = Areas(**names)
        self._numbers = numbers or {}
        self.coordinators = {erm_zapad.KEY: SimpleNamespace(cache={})}

    async def async_areas(self) -> dict[str, Areas]:
        return {"loc": self._areas}

    def customer_numbers(self, provider: str) -> dict[str, str]:
        return self._numbers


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
    for body in ("tomuch", "[1, 2]", "<html>"):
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
    aioclient_mock.get(erm_zapad.URL, text=sample("page_fragment_2026-11-21.html"))
    aioclient_mock.post(
        erm_zapad.URL, content=(SAMPLES / "draw_PVN39_2026-11-21.json").read_bytes()
    )
    session = async_get_clientsession(hass)

    # Nobody lives near Кнежа: the page is read, no map is requested.
    assert await erm_zapad.async_fetch(session, StubHub(districts=("ВИТОША",))) == []
    assert [c[0] for c in aioclient_mock.mock_calls] == ["GET"]

    events = await erm_zapad.async_fetch(session, StubHub(keywords=("кнежа",)))
    assert len(events) == 104
    method, _, data, headers = aioclient_mock.mock_calls[-1]
    assert method == "POST"
    assert data == {"action": "draw", "gm_obstina": "PVN39", "lat": "0", "lon": "0"}
    assert "bg_outages" in headers["User-Agent"]

    # Without any name there is nothing to ask for, not even the page.
    calls = len(aioclient_mock.mock_calls)
    assert await erm_zapad.async_fetch(session, StubHub()) == []
    assert len(aioclient_mock.mock_calls) == calls
