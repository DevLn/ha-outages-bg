"""Names of the administrative areas around a location, worked out locally.

Some sources name a district or quarter instead of giving geometry. The names come from
Sofiaplan's open polygons, which are downloaded whole and tested on this machine, so the
location itself is never sent anywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Any

from aiohttp import ClientSession, ClientTimeout

from .const import USER_AGENT
from .matching import distance

# Dataset URL and how to read a name from the properties of a feature.
# "Райони на Столична община": 24 polygons, e.g. "ВИТОША".
DISTRICTS = ("https://api.sofiaplan.bg/datasets/350", lambda p: p["obns_cyr"])
# "Квартали на Столична община": 310 polygons, e.g. "КВ. КАРПУЗИЦА" with the prefix
# repeated in prefname; the bare name is what other sources can be compared with.
QUARTERS = (
    "https://api.sofiaplan.bg/datasets/297",
    lambda p: p["kvname"].removeprefix(p.get("prefname") or ""),
)

_TIMEOUT = ClientTimeout(total=60)
_ROMAN = {"I": "1", "II": "2", "III": "3", "IV": "4", "V": "5"}


@dataclass(frozen=True, slots=True)
class Areas:
    """What a location is called in sources without geometry."""

    districts: tuple[str, ...] = ()  # административни райони within the large radius
    quarters: tuple[str, ...] = ()  # квартали within the large radius
    keywords: tuple[str, ...] = ()  # extra names typed by the user


def norm(text: str) -> str:
    """Upper case, punctuation to spaces, Roman numerals to digits.

    Sources write the same place as "ЖК.ОВЧА КУПЕЛ ІІ" (with Cyrillic І) and
    "ЖК. ОВЧА КУПЕЛ 2".
    """
    tokens = re.sub(r"[\W_]+", " ", text.upper().replace("І", "I")).split()
    return " ".join(_ROMAN.get(token, token) for token in tokens)


def name_in(name: str, text: str) -> bool:
    """The name appears in the text as whole words."""
    # ponytail: plain word containment, no fuzzy matching; typos in a source are missed.
    # Add aliases through the location's keywords before reaching for difflib.
    name = norm(name)
    return bool(name) and f" {name} " in f" {norm(text)} "


def names_within(
    geojson: Any,
    name_of: Callable[[dict[str, Any]], str],
    latitude: float,
    longitude: float,
    radius: float,
) -> tuple[str, ...]:
    """Names of the GeoJSON polygons that contain the position or lie within the radius."""
    names = []
    for feature in geojson["features"]:
        geometry = feature["geometry"]
        polygons = (
            geometry["coordinates"]
            if geometry["type"] == "MultiPolygon"
            else [geometry["coordinates"]]
        )
        rings = tuple(
            tuple((p[0], p[1]) for p in ring) for polygon in polygons for ring in polygon
        )
        hit = distance(latitude, longitude, rings)
        # Some quarters are named "---"; a name without letters cannot be compared.
        if hit and hit[0] <= radius and norm(name := name_of(feature["properties"]).strip()):
            names.append(name)
    return tuple(names)


async def async_download(session: ClientSession, url: str) -> Any:
    """One whole Sofiaplan dataset (GeoJSON in WGS84, served as text/html)."""
    async with session.get(
        url, headers={"User-Agent": USER_AGENT}, timeout=_TIMEOUT
    ) as response:
        response.raise_for_status()
        return await response.json(content_type=None)
