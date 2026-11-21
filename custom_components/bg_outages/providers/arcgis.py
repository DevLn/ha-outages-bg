"""Minimal ArcGIS REST client shared by the GIS-based providers."""

from __future__ import annotations

from typing import Any

from aiohttp import ClientSession, ClientTimeout

from ..const import USER_AGENT
from ..models import Point
from . import ParseError

_TIMEOUT = ClientTimeout(total=30)


async def async_query(
    session: ClientSession,
    layer_url: str,
    out_fields: str = "*",
    headers: dict[str, str] | None = None,
) -> Any:
    """All features of one layer in WGS84."""
    # ponytail: no paging; the layers hold a handful of records (server cap 2000).
    params = {
        "where": "1=1",
        "outFields": out_fields,
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "json",
    }
    async with session.get(
        f"{layer_url}/query",
        params=params,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
        timeout=_TIMEOUT,
    ) as response:
        response.raise_for_status()
        try:
            return await response.json(content_type=None)
        except ValueError as err:
            raise ParseError(f"{layer_url}: not JSON") from err


def features(data: Any) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """(attributes, geometry) pairs; ArcGIS reports errors as HTTP 200 without features."""
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        raise ParseError(f"no feature list in response: {str(data)[:200]}")
    try:
        return [(f["attributes"], f.get("geometry")) for f in data["features"]]
    except (KeyError, TypeError, AttributeError) as err:
        raise ParseError(f"malformed feature: {err!r}") from err


def rings(geometry: dict[str, Any] | None) -> tuple[tuple[Point, ...], ...]:
    """Polygon rings as (lon, lat) tuples; empty when the record has no geometry."""
    return tuple(
        tuple((float(p[0]), float(p[1])) for p in ring)
        for ring in (geometry or {}).get("rings") or ()
    )


def point(geometry: dict[str, Any] | None) -> tuple[Point, ...]:
    """A point geometry as a one-item tuple; empty when the record has no geometry."""
    if not geometry or geometry.get("x") is None or geometry.get("y") is None:
        return ()
    return ((float(geometry["x"]), float(geometry["y"])),)
