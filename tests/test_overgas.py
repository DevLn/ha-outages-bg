"""Overgas parser against live responses recorded on 2026-11-21, plus synthetic geometry."""

from datetime import datetime, timedelta
import json
from pathlib import Path

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.bg_outages.providers import SOFIA, ParseError, overgas
from custom_components.bg_outages.providers.overgas import parse

from .test_erm_zapad import StubHub

SAMPLES = Path(__file__).parent.parent / "samples" / "overgas"


def load() -> dict[int, dict]:
    return {
        layer: json.loads(
            (SAMPLES / f"layer{layer}_2026-11-21.json").read_text(encoding="utf-8")
        )
        for layer in range(4)
    }


def feature(started: int, geometry: dict | None, **attrs) -> dict:
    """A synthetic feature; no live record with geometry has been seen yet."""
    return {
        "attributes": {
            "objectid": 1,
            "servicecenter": "19",
            "interruptiondescription": "тест",
            "interruptiontime": started,
            "expectedrestoretime": started + 3_600_000,
            "restoretime": None,
            **attrs,
        },
        "geometry": geometry,
    }


def test_recorded_emergency_zones() -> None:
    layers = load()
    outages = {o.source_id: o for o in parse(layers)}
    # Four zone records; the two from 09.11.2026 18:40 are one interruption.
    assert len(outages) == 3
    merged = outages["outage-19-1794249600000"]
    assert merged.kind == "outage" and merged.service == "gas"
    # Epoch 1794249600000 is 18:40 UTC, and the text field confirms 18:40 local time.
    texts = {f["attributes"]["interruptiontimetext"] for f in layers[3]["features"]}
    assert "09.11.2026 г. 18:40" in texts
    assert merged.start == datetime(2026, 11, 9, 18, 40, tzinfo=SOFIA)
    assert merged.end == datetime(2026, 11, 9, 22, 30, tzinfo=SOFIA)
    assert merged.description == "скъсан РГ Ф63 при изкопни работи"
    # No geometry on any of them, so they can never match a location.
    assert all(not o.rings and not o.points for o in outages.values())
    # Records from 2024 are still listed with an open status; time drops them.
    now = datetime(2026, 11, 21, 20, 0, tzinfo=SOFIA)
    assert all(o.is_over(now) for o in outages.values())


def test_parcel_points_and_zone_merge_into_one_outage() -> None:
    started = 1795600800000
    layers = load()
    layers[0]["features"] = [
        feature(started, {"x": 23.3, "y": 42.7}),
        feature(started, {"x": 23.301, "y": 42.701}, objectid=2),
    ]
    layers[2]["features"] = [
        feature(started, {"rings": [[[23.29, 42.69], [23.31, 42.69], [23.3, 42.71]]]})
    ]
    (outage,) = [o for o in parse(layers) if o.kind == "planned"]
    assert outage.points == ((23.3, 42.7), (23.301, 42.701))
    assert len(outage.rings) == 1
    assert outage.end == outage.start.replace(hour=outage.start.hour + 1)


def test_actual_restore_time_wins() -> None:
    started = 1795600800000
    layers = load()
    layers[1]["features"] = [feature(started, None, restoretime=started + 600_000)]
    (outage,) = [o for o in parse(layers) if o.start.year == 2026 and o.start.day != 9]
    assert (outage.end - outage.start).total_seconds() == 600


def test_own_subscriber_number_is_matched_locally() -> None:
    started = 1795600800000
    layers = load()
    layers[1]["features"] = [
        feature(started, {"x": 23.3, "y": 42.7}, consumernumber="0012345"),
        feature(started, {"x": 23.4, "y": 42.8}, consumernumber="99999", objectid=2),
    ]
    numbers = {"mine": "12345", "other": "777"}
    bound = [o for o in parse(layers, numbers) if o.subentry_id]
    (hit,) = bound
    assert (hit.subentry_id, hit.reason, hit.max_tier) == ("mine", "customer_number", "high")
    assert hit.kind == "outage" and hit.source_id == f"outage-19-{started}-mine"
    assert not hit.points and not hit.rings
    # Nothing that is kept holds a subscriber number, ours or anyone else's.
    kept = str([o.as_dict() for o in parse(layers, numbers)])
    assert "12345" not in kept and "99999" not in kept
    # Without configured numbers the same parcels are plain points.
    assert not [o for o in parse(layers) if o.subentry_id]


async def test_subscriber_numbers_are_fetched_only_when_needed(
    hass: HomeAssistant, aioclient_mock
) -> None:
    for layer, data in load().items():
        aioclient_mock.get(f"{overgas.BASE_URL}/{layer}/query", json=data)
    session = async_get_clientsession(hass)

    def fields() -> dict[str, bool]:
        calls = aioclient_mock.mock_calls[-4:]
        return {
            c[1].path.split("/")[-2]: "consumernumber" in c[1].query["outFields"] for c in calls
        }

    await overgas.async_fetch(session, StubHub())
    assert fields() == {"0": False, "1": False, "2": False, "3": False}
    await overgas.async_fetch(session, StubHub(numbers={"s": "1"}))
    assert fields() == {"0": True, "1": True, "2": False, "3": False}


async def test_emergencies_every_poll_and_planned_works_when_due(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    for layer, data in load().items():
        aioclient_mock.get(f"{overgas.BASE_URL}/{layer}/query", json=data)
    session = async_get_clientsession(hass)
    hub = StubHub()

    def layers() -> list[str]:
        asked = [c[1].path.split("/")[-2] for c in aioclient_mock.mock_calls]
        aioclient_mock.mock_calls.clear()
        return asked

    first = await overgas.async_fetch(session, hub)
    assert layers() == ["0", "2", "1", "3"]
    # Until the planned layers are due again, they come from memory.
    assert await overgas.async_fetch(session, hub) == first
    assert layers() == ["1", "3"]
    # Three times in the 18 hours outside the night pause.
    freezer.tick(timedelta(hours=6, minutes=1))
    await overgas.async_fetch(session, hub)
    assert layers() == ["0", "2", "1", "3"]


def test_unknown_format_raises() -> None:
    layers = load()
    layers[1] = {"error": {"code": 498, "message": "Invalid token"}}
    with pytest.raises(ParseError):
        parse(layers)
    layers[1] = {"features": [{"attributes": {"objectid": 1}}]}
    with pytest.raises(ParseError):
        parse(layers)
