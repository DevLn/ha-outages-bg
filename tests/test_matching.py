"""Distance and tier matching; pure Python, no Home Assistant needed."""

from datetime import UTC, datetime, timedelta

from custom_components.bg_outages.matching import Location, distance, match
from custom_components.bg_outages.models import Outage

from .conftest import LAT, LON, at, square



def outage(**kwargs) -> Outage:
    return Outage("test", "water", "outage", "1", None, None, **kwargs)


def location(east: float = 0, north: float = 0) -> Location:
    lon, lat = at(east, north)
    return Location("loc", "Test", lat, lon, 50, 500)


def test_inside_polygon_is_high() -> None:
    m = match(outage(rings=(square(100),)), location())
    assert (m.tier, m.reason, m.distance_m) == ("high", "inside_area", 0)


def test_300_m_from_polygon_is_low() -> None:
    m = match(outage(rings=(square(100),)), location(east=400))
    assert (m.tier, m.reason, m.distance_m) == ("low", "near_area", 300)


def test_just_outside_the_edge_is_still_high() -> None:
    assert match(outage(rings=(square(100),)), location(north=130)).tier == "high"


def test_beyond_large_radius_is_no_match() -> None:
    assert match(outage(rings=(square(100),)), location(east=700)) is None


def test_hole_is_outside() -> None:
    donut = outage(rings=(square(200), square(100)))
    metres, reason = distance(LAT, LON, donut.rings)
    assert (round(metres), reason) == (100, "near_area")
    assert match(donut, location(east=150)).reason == "inside_area"


def test_nearest_point_wins() -> None:
    m = match(outage(points=(at(3000, 0), at(0, 30), at(-200, 0))), location())
    assert (m.tier, m.reason, m.distance_m) == ("high", "near_point", 30)


def test_capped_outage_stays_low_however_close() -> None:
    m = match(outage(points=(at(0, 10),), max_tier="low"), location())
    assert (m.tier, m.distance_m) == ("low", 10)


def test_no_geometry_never_matches() -> None:
    assert match(outage(), location()) is None


def test_time_window() -> None:
    now = datetime(2026, 11, 21, 12, tzinfo=UTC)
    hour = timedelta(hours=1)
    assert outage().is_active(now)
    assert Outage("p", "s", "k", "1", now - hour, now + hour).is_active(now)
    assert not Outage("p", "s", "k", "1", now + hour, None).is_active(now)
    assert Outage("p", "s", "k", "1", now - hour, now - hour / 2).is_over(now)
    # A two-year-old record without an end must not stay active forever.
    assert Outage("p", "s", "k", "1", now - 30 * hour, None).is_over(now)
    assert Outage("p", "s", "k", "1", now - 3 * hour, None).is_active(now)
    # A live source lists only running outages; a passed estimate does not end one.
    assert Outage("p", "s", "k", "1", now - 3 * hour, now - hour, live=True).is_active(now)
