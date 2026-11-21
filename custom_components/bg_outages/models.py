"""The common outage record every provider returns."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from .const import TIER_HIGH

# A record without an end is treated as over this long after it starts.
OPEN_ENDED = timedelta(hours=24)

Point = tuple[float, float]  # (longitude, latitude), WGS84


@dataclass(frozen=True, slots=True)
class Outage:
    provider: str
    service: str
    kind: str  # KIND_OUTAGE or KIND_PLANNED
    source_id: str
    start: datetime | None  # timezone-aware
    end: datetime | None
    description: str = ""
    area: str = ""
    source_url: str = ""
    # Polygon rings of the affected zone. A point is inside when it is inside an odd
    # number of rings, which covers holes and multi-part polygons alike.
    rings: tuple[tuple[Point, ...], ...] = ()
    points: tuple[Point, ...] = ()
    # The best tier this record can reach, however close it is.
    max_tier: str = TIER_HIGH
    # The source lists only what is running right now, so the record stays active
    # past its estimated end for as long as it is in the snapshot.
    live: bool = False
    # Set when the record belongs to one subentry (a customer number, an address).
    # It then matches that subentry at max_tier for the given reason, without geometry.
    subentry_id: str | None = None
    reason: str = ""

    @property
    def key(self) -> str:
        """Identity of the record across snapshots."""
        return f"{self.provider}:{self.source_id}"

    def is_over(self, now: datetime) -> bool:
        """Filter by time, not by the source's status: records linger after they end."""
        if self.live:
            return False
        end = self.end
        if end is None and self.start is not None:
            end = self.start + OPEN_ENDED
        return end is not None and end <= now

    def is_active(self, now: datetime) -> bool:
        return (self.start is None or self.start <= now) and not self.is_over(now)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly form for storage and diagnostics."""
        return {
            **asdict(self),
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Outage:
        return cls(
            **{
                **data,
                "start": datetime.fromisoformat(data["start"]) if data["start"] else None,
                "end": datetime.fromisoformat(data["end"]) if data["end"] else None,
                "rings": tuple(tuple((x, y) for x, y in ring) for ring in data["rings"]),
                "points": tuple((x, y) for x, y in data["points"]),
            }
        )
