"""Sofiyska voda parser against live responses recorded on 2026-11-21."""

from datetime import datetime
import json
from pathlib import Path

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.bg_outages.providers import SOFIA, ParseError, sofiyska_voda
from custom_components.bg_outages.providers.sofiyska_voda import parse

from .test_erm_zapad import StubHub

SAMPLES = Path(__file__).parent.parent / "samples" / "sofiyska_voda"


def load(layer: int) -> dict:
    return json.loads((SAMPLES / f"layer{layer}_2026-11-21.json").read_text(encoding="utf-8"))


def local(*args: int) -> datetime:
    return datetime(*args, tzinfo=SOFIA)


def test_current_stop_uses_hour_fields_and_end_date() -> None:
    (stop,) = parse(load(2), 2)
    assert stop.kind == "outage"
    assert stop.source_id == "{D8588A32-C4FD-4436-B8E7-472F7D09069A}"
    # START_ says 15:55 UTC on the 21st; the real window is 18:00 until 11:30 next day.
    assert stop.start == local(2026, 11, 21, 18, 0)
    assert stop.end == local(2026, 11, 22, 11, 30)
    assert stop.description == "Аварийно спиране: Ремонт на уличен водопровод"
    assert "спиране" in stop.area
    assert len(stop.rings) == 1 and len(stop.rings[0]) > 3
    lon, lat = stop.rings[0][0]
    assert 23 < lon < 24 and 42 < lat < 43


def test_planned_stops() -> None:
    stops = {s.source_id: s for s in parse(load(3), 3)}
    assert len(stops) == 6
    assert {s.kind for s in stops.values()} == {"planned"}
    gardova_glava = stops["{C4888794-0555-410B-85D1-6391FB35B1A5}"]
    assert gardova_glava.start == local(2026, 11, 25, 9, 0)
    assert gardova_glava.end == local(2026, 11, 25, 19, 0)
    # Still "Confirmed" nine days after it ended: only the time filter drops it.
    stale = stops["{48499760-22A0-4EED-8CC5-62F8BB7FE94D}"]
    assert stale.is_over(local(2026, 11, 21, 20, 0))
    assert not gardova_glava.is_over(local(2026, 11, 21, 20, 0))


def test_removed_and_closed_records_are_skipped() -> None:
    data = load(3)
    data["features"][0]["attributes"]["PUBLICITY"] = 3
    data["features"][1]["attributes"]["ACTIVESTATUS"] = "Repair Completed"
    assert len(parse(data, 3)) == 4


def test_end_before_start_becomes_unknown() -> None:
    data = load(2)
    data["features"][0]["attributes"]["ALERTEND"] = data["features"][0]["attributes"]["START_"]
    assert parse(data, 2)[0].end is None


@pytest.mark.parametrize(
    "data",
    [
        {"error": {"code": 400, "message": "Invalid query"}},
        {"features": [{"attributes": {"ALERTID": "1"}, "geometry": None}]},
        "<html>403</html>",
    ],
)
def test_unknown_format_raises(data) -> None:
    with pytest.raises(ParseError):
        parse(data, 2)


def test_samples_hold_no_staff_names() -> None:
    for path in SAMPLES.glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert not any(f in text for f in ("wsi_", "LASTEDITOR", "CREATEDBY", "CONTACT"))


async def test_current_stops_every_poll_and_planned_ones_when_due(
    hass: HomeAssistant, aioclient_mock
) -> None:
    for layer in (2, 3):
        aioclient_mock.get(f"{sofiyska_voda.BASE_URL}/{layer}/query", json=load(layer))
    session = async_get_clientsession(hass)
    hub = StubHub()

    stops = await sofiyska_voda.async_fetch(session, hub)
    assert await sofiyska_voda.async_fetch(session, hub) == stops
    # The planned layer is read once and kept; the current one is asked both times.
    assert [c[1].path.split("/")[-2] for c in aioclient_mock.mock_calls] == ["3", "2", "2"]
    assert all(c[3]["Referer"] == sofiyska_voda.REFERER for c in aioclient_mock.mock_calls)
