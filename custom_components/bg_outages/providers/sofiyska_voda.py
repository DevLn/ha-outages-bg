"""Софийска вода: current and planned water stops as polygons (ArcGIS MapServer)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from aiohttp import ClientSession

from ..const import KIND_OUTAGE, KIND_PLANNED, SERVICE_WATER
from ..models import Outage
from . import SOFIA, ParseError, arcgis

KEY = "sofiyska_voda"
NAME = "Софийска вода"
SERVICE = SERVICE_WATER
INTERVAL = timedelta(minutes=15)

BASE_URL = (
    "https://gispx.sofiyskavoda.bg/arcgis/rest/services"
    "/WSI_PUBLIC/InfoCenter_Public/MapServer"
)
# The server answers 403 without a Referer from its own map application.
REFERER = "https://gispx.sofiyskavoda.bg/WebApp.InfoCenter/?a=0&tab=0"
SOURCE_URL = "https://www.sofiyskavoda.bg/water-stops"
# Layer 3 "Планирани спирания" first, so layer 2 "Текущи спирания" wins on a shared id.
LAYERS = (3, 2)
# Named explicitly: the layers also carry staff logins, which must never be fetched.
FIELDS = (
    "ALERTID,ALERTTYPE,DESCRIPTION,LOCATION,START_,ALERTEND,"
    "START_H,START_M,END_H,END_M,ACTIVESTATUS,PUBLICITY,GlobalID"
)
PUBLICITY_REMOVE = 3  # "Премахни от картата"
# Explicitly finished or not yet published. Activity itself is decided by time, because
# "Confirmed" records stay in the layer for days after they end.
CLOSED_STATUSES = {"Incident Closed", "Repair Completed", "Draft"}


def _when(epoch_ms: Any, hour: Any, minute: Any) -> datetime | None:
    """START_/ALERTEND hold the right date; the real time is in the hour and minute fields.

    The epoch's time of day is the wall clock at data entry stored as if it were UTC, so
    the date is read as UTC. Inferred from a few records; unverified around midnight.
    """
    if epoch_ms is None:
        return None
    when = datetime.fromtimestamp(epoch_ms / 1000, UTC).replace(tzinfo=SOFIA)
    try:
        return when.replace(hour=int(hour), minute=int(minute or 0), second=0, microsecond=0)
    except (TypeError, ValueError):
        return when


def parse(data: Any, layer: int) -> list[Outage]:
    """One layer's query response -> outages."""
    outages = []
    for attrs, geometry in arcgis.features(data):
        try:
            if (
                attrs["PUBLICITY"] == PUBLICITY_REMOVE
                or attrs["ACTIVESTATUS"] in CLOSED_STATUSES
            ):
                continue
            start = _when(attrs["START_"], attrs["START_H"], attrs["START_M"])
            end = _when(attrs["ALERTEND"], attrs["END_H"], attrs["END_M"])
            alert_type = attrs["ALERTTYPE"] or ""
            planned = layer == 3 or alert_type.startswith("Планирано")
            outages.append(
                Outage(
                    provider=KEY,
                    service=SERVICE,
                    kind=KIND_PLANNED if planned else KIND_OUTAGE,
                    source_id=str(attrs["GlobalID"] or attrs["ALERTID"]),
                    start=start,
                    # An end that is not after the start is a data-entry slip; unknown
                    # is safer than hiding the stop.
                    end=end if start and end and end > start else None,
                    description=": ".join(filter(None, (alert_type, attrs["DESCRIPTION"]))),
                    area=attrs["LOCATION"] or "",
                    source_url=SOURCE_URL,
                    rings=arcgis.rings(geometry),
                )
            )
        except KeyError as err:
            raise ParseError(f"layer {layer}: field {err} is missing") from err
    return outages


async def async_fetch(session: ClientSession, hub: Any = None) -> list[Outage]:
    """Snapshot of both layers for the whole city."""
    by_id: dict[str, Outage] = {}
    for layer in LAYERS:
        data = await arcgis.async_query(
            session, f"{BASE_URL}/{layer}", FIELDS, {"Referer": REFERER}
        )
        by_id.update((o.source_id, o) for o in parse(data, layer))
    return list(by_id.values())
