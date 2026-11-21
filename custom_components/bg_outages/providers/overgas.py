"""Овергаз Мрежи: gas interruptions as parcel points and zone polygons (ArcGIS MapServer)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from aiohttp import ClientSession

from ..const import KIND_OUTAGE, KIND_PLANNED, SERVICE_GAS
from ..models import Outage
from . import SOFIA, ParseError, arcgis

KEY = "overgas"
NAME = "Овергаз Мрежи"
SERVICE = SERVICE_GAS
INTERVAL = timedelta(minutes=15)

BASE_URL = (
    "https://gisportal.overgas.bg/arcgis/rest/services"
    "/OVERGAS_PUBLIC/PublicInterruption/MapServer"
)
SOURCE_URL = "https://www.overgas.bg/planirani-remonti-i-avarii/"
# 0 and 1: affected parcels (points); 2 and 3: interruption zones (polygons).
LAYERS = {0: KIND_PLANNED, 1: KIND_OUTAGE, 2: KIND_PLANNED, 3: KIND_OUTAGE}
FIELDS = (
    "objectid,servicecenter,interruptiondescription,"
    "interruptiontime,expectedrestoretime,restoretime"
)


def _when(epoch_ms: Any) -> datetime | None:
    """The epoch values hold Sofia wall-clock time labelled as UTC."""
    if epoch_ms is None:
        return None
    return datetime.fromtimestamp(epoch_ms / 1000, UTC).replace(tzinfo=SOFIA)


def parse(layers: dict[int, Any]) -> list[Outage]:
    """Query responses by layer -> one outage per interruption.

    A parcel layer has one point per affected customer and a zone layer may split one
    interruption into several polygons, so features are merged by kind, service centre
    and start time. The layers share no interruption id; the grouping is inferred.
    """
    groups: dict[str, dict[str, Any]] = {}
    for layer, data in layers.items():
        kind = LAYERS[layer]
        for attrs, geometry in arcgis.features(data):
            try:
                started = attrs["interruptiontime"]
                key = f"{kind}-{attrs['servicecenter']}-{started}"
                group = groups.setdefault(
                    key,
                    {"kind": kind, "start": _when(started), "ends": [], "texts": [],
                     "rings": [], "points": []},
                )
                group["ends"].append(
                    _when(attrs["restoretime"] or attrs["expectedrestoretime"])
                )
                group["texts"].append(attrs["interruptiondescription"] or "")
            except KeyError as err:
                raise ParseError(f"layer {layer}: field {err} is missing") from err
            # Emergency zones often come without geometry; they then match no location.
            group["rings"].extend(arcgis.rings(geometry))
            group["points"].extend(arcgis.point(geometry))
    outages = []
    for key, group in groups.items():
        ends = [end for end in group["ends"] if end is not None]
        outages.append(
            Outage(
                provider=KEY,
                service=SERVICE,
                kind=group["kind"],
                source_id=key,
                start=group["start"],
                end=max(ends) if ends else None,
                description="; ".join(dict.fromkeys(filter(None, group["texts"]))),
                source_url=SOURCE_URL,
                rings=tuple(group["rings"]),
                points=tuple(group["points"]),
            )
        )
    return outages


async def async_fetch(session: ClientSession, hub: Any = None) -> list[Outage]:
    """Snapshot of the four interruption layers."""
    return parse(
        {
            layer: await arcgis.async_query(session, f"{BASE_URL}/{layer}", FIELDS)
            for layer in LAYERS
        }
    )
