"""BG Outages: utility outage and planned work alerts for Bulgaria."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import BgOutagesConfigEntry, Hub

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CALENDAR,
    Platform.EVENT,
    Platform.SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: BgOutagesConfigEntry) -> bool:
    """Set up the single config entry."""
    hub = entry.runtime_data = Hub(hass, entry)
    await hub.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Subentry flows only update the entry; this listener does the reload.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BgOutagesConfigEntry) -> bool:
    """Unload the config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: BgOutagesConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
