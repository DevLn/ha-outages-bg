"""Овергаз Мрежи: gas interruptions as parcel points and zone polygons (ArcGIS MapServer)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import re
from typing import TYPE_CHECKING, Any

from aiohttp import ClientSession

from ..const import KIND_OUTAGE, KIND_PLANNED, REASON_CUSTOMER_NUMBER, SERVICE_GAS
from ..models import Outage
from . import SOFIA, ParseError, arcgis, async_planned

if TYPE_CHECKING:
    from ..coordinator import Hub

KEY = "overgas"
NAME = "Овергаз Мрежи"
SERVICE = SERVICE_GAS
INTERVAL = timedelta(minutes=30)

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
# Only the parcel layers carry the subscriber number ("Абонатен номер", free text).
PARCEL_LAYERS = (0, 1)
NUMBER_FIELD = "consumernumber"
CUSTOMER_NUMBER_RE = re.compile(r"\S{1,50}")


def _same_number(a: Any, b: str) -> bool:
    """Subscriber numbers compared without case and leading zeros."""
    return str(a or "").strip().lstrip("0").casefold() == b.strip().lstrip("0").casefold()


def _when(epoch_ms: Any) -> datetime | None:
    """The epoch values hold Sofia wall-clock time labelled as UTC."""
    if epoch_ms is None:
        return None
    return datetime.fromtimestamp(epoch_ms / 1000, UTC).replace(tzinfo=SOFIA)


def parse(layers: dict[int, Any], numbers: dict[str, str] | None = None) -> list[Outage]:
    """Query responses by layer -> one outage per interruption.

    A parcel layer has one point per affected customer and a zone layer may split one
    interruption into several polygons, so features are merged by kind, service centre
    and start time. The layers share no interruption id; the grouping is inferred.

    numbers maps subentry ids to subscriber numbers. A parcel with one of them also
    yields an outage bound to that subentry. The comparison happens here, so no number
    is sent anywhere, and the numbers of other subscribers are dropped with the response.
    """
    groups: dict[str, dict[str, Any]] = {}
    hits: dict[tuple[str, str], str] = {}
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
            for subentry_id, number in (numbers or {}).items():
                if _same_number(attrs.get(NUMBER_FIELD), number):
                    hits[key, subentry_id] = key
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
    for (key, subentry_id), _ in hits.items():
        group = groups[key]
        ends = [end for end in group["ends"] if end is not None]
        outages.append(
            Outage(
                provider=KEY,
                service=SERVICE,
                kind=group["kind"],
                source_id=f"{key}-{subentry_id}",
                start=group["start"],
                end=max(ends) if ends else None,
                description="; ".join(dict.fromkeys(filter(None, group["texts"]))),
                source_url=SOURCE_URL,
                subentry_id=subentry_id,
                reason=REASON_CUSTOMER_NUMBER,
            )
        )
    return outages


async def async_fetch(session: ClientSession, hub: Hub) -> list[Outage]:
    """Snapshot of the interruption layers: emergencies, and planned works when due."""
    numbers = hub.customer_numbers(KEY)

    async def read(kind: str) -> dict[int, Any]:
        return {
            layer: await arcgis.async_query(
                session,
                f"{BASE_URL}/{layer}",
                # Subscriber numbers are fetched only when there is one to look for.
                f"{FIELDS},{NUMBER_FIELD}" if numbers and layer in PARCEL_LAYERS else FIELDS,
            )
            for layer, layer_kind in LAYERS.items()
            if layer_kind == kind
        }

    # Kept apart by whether numbers were asked for, so a number added later is looked
    # for at once and not when the planned layers are next due.
    planned = await async_planned(
        hub, KEY, ("planned", bool(numbers)), lambda: read(KIND_PLANNED)
    )
    return parse({**planned, **await read(KIND_OUTAGE)}, numbers)
