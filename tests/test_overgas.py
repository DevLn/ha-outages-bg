"""Overgas parser against live responses recorded on 2026-11-21, plus synthetic geometry."""

from datetime import datetime
import json
from pathlib import Path

import pytest

from custom_components.bg_outages.providers import SOFIA, ParseError
from custom_components.bg_outages.providers.overgas import parse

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


def test_unknown_format_raises() -> None:
    layers = load()
    layers[1] = {"error": {"code": 498, "message": "Invalid token"}}
    with pytest.raises(ParseError):
        parse(layers)
    layers[1] = {"features": [{"attributes": {"objectid": 1}}]}
    with pytest.raises(ParseError):
        parse(layers)
