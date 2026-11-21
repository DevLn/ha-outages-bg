"""Area names around a location, from polygons tested locally."""

from homeassistant.core import HomeAssistant

from custom_components.bg_outages import areas
from custom_components.bg_outages.areas import name_in, names_within, norm

from .conftest import LAT, LON, district_geojson, setup_entry, square


def test_names_within_radius() -> None:
    geojson = district_geojson()
    assert names_within(geojson, "obns_cyr", LAT, LON, 500) == ("ВИТОША", "ОВЧА КУПЕЛ")
    assert names_within(geojson, "obns_cyr", LAT, LON, 50) == ("ВИТОША",)


def test_polygon_and_multipolygon() -> None:
    ring = [list(p) for p in square(100)]
    geojson = {
        "features": [
            {"properties": {"n": "A"}, "geometry": {"type": "Polygon", "coordinates": [ring]}},
            {
                "properties": {"n": "B"},
                "geometry": {"type": "MultiPolygon", "coordinates": [[ring]]},
            },
        ]
    }
    assert names_within(geojson, "n", LAT, LON, 0) == ("A", "B")


def test_names_are_compared_as_whole_words() -> None:
    assert norm("ЖК.ОВЧА КУПЕЛ ІІ") == norm("жк. Овча купел 2") == "ЖК ОВЧА КУПЕЛ 2"
    assert name_in("Овча купел 2", "Част от ЖК.ОВЧА КУПЕЛ ІІ")
    assert not name_in("Овча купел 1", "Част от ЖК.ОВЧА КУПЕЛ ІІ")
    assert name_in("ВИТОША", "община Витоша")
    assert not name_in("Изток", "ИЗТОЧЕН")
    assert not name_in(" ", "anything")


async def test_districts_are_looked_up_once_and_keywords_added(
    hass: HomeAssistant, snapshots, aioclient_mock
) -> None:
    aioclient_mock.get(areas.DISTRICTS_URL, json=district_geojson())
    entry = await setup_entry(hass, keywords="Княжево, Карпузица ,")
    hub = entry.runtime_data
    (found,) = (await hub.async_areas()).values()
    assert found.districts == ("ВИТОША", "ОВЧА КУПЕЛ")
    assert found.keywords == ("Княжево", "Карпузица")
    await hub.async_areas()
    assert aioclient_mock.call_count == 1
    # The location never leaves the machine: the whole dataset is asked for.
    assert str(aioclient_mock.mock_calls[0][1]) == areas.DISTRICTS_URL
