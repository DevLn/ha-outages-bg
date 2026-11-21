"""Two-tier matching of outages against a location, in pure Python."""

from __future__ import annotations

from dataclasses import dataclass
import math

from .const import (
    REASON_INSIDE_AREA,
    REASON_NEAR_AREA,
    REASON_NEAR_POINT,
    TIER_HIGH,
    TIER_LOW,
)
from .models import Outage, Point

# ponytail: flat-earth projection around the location, off by well under 1% within
# tens of km. Switch to haversine if matching ever spans a country.
_M_PER_DEG = 111_320.0


@dataclass(frozen=True, slots=True)
class Location:
    subentry_id: str
    name: str
    latitude: float
    longitude: float
    radius_high: float
    radius_low: float


@dataclass(frozen=True, slots=True)
class Match:
    outage: Outage
    tier: str
    reason: str
    distance_m: int | None


def _segment_distance(x1: float, y1: float, x2: float, y2: float) -> float:
    """Distance from the origin to a segment."""
    dx, dy = x2 - x1, y2 - y1
    if dx == 0 and dy == 0:
        return math.hypot(x1, y1)
    t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy)))
    return math.hypot(x1 + t * dx, y1 + t * dy)


def distance(
    latitude: float,
    longitude: float,
    rings: tuple[tuple[Point, ...], ...],
    points: tuple[Point, ...] = (),
) -> tuple[float, str] | None:
    """Metres to the nearest point or polygon edge (0 inside), and how it was measured.

    A position is inside when it is inside an odd number of rings.
    """
    kx = _M_PER_DEG * math.cos(math.radians(latitude))

    def xy(point: tuple[float, float]) -> tuple[float, float]:
        return (point[0] - longitude) * kx, (point[1] - latitude) * _M_PER_DEG

    best: tuple[float, str] | None = None
    inside = False
    for ring in rings:
        pts = [xy(p) for p in ring]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
            # Ray casting from the origin along +x.
            if (y1 > 0) != (y2 > 0) and 0 < (x2 - x1) * -y1 / (y2 - y1) + x1:
                inside = not inside
            d = _segment_distance(x1, y1, x2, y2)
            if best is None or d < best[0]:
                best = (d, REASON_NEAR_AREA)
    if inside:
        return 0.0, REASON_INSIDE_AREA
    for point in points:
        d = math.hypot(*xy(point))
        if best is None or d < best[0]:
            best = (d, REASON_NEAR_POINT)
    return best


def match(outage: Outage, location: Location) -> Match | None:
    """High within the small radius, low within the large one, else no match."""
    hit = distance(location.latitude, location.longitude, outage.rings, outage.points)
    if hit is None:
        return None
    metres, reason = hit
    if metres <= location.radius_high and outage.max_tier == TIER_HIGH:
        tier = TIER_HIGH
    elif metres <= location.radius_low:
        tier = TIER_LOW
    else:
        return None
    return Match(outage, tier, reason, round(metres))
