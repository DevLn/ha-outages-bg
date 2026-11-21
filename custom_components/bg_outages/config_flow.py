"""Config flow: one entry, locations as subentries."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_LATITUDE, CONF_LOCATION, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    LocationSelector,
    LocationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_KEYWORDS,
    CONF_NUMBER,
    CONF_PROVIDER,
    CONF_RADIUS_HIGH,
    CONF_RADIUS_LOW,
    CONF_TRACK_HOME,
    DEFAULT_RADIUS_HIGH,
    DEFAULT_RADIUS_LOW,
    DOMAIN,
    SUBENTRY_CUSTOMER,
    SUBENTRY_LOCATION,
)
from .coordinator import PROVIDERS, PROVIDERS_BY_KEY

_RADIUS = NumberSelector(
    NumberSelectorConfig(
        min=0, max=5000, step=1, unit_of_measurement="m", mode=NumberSelectorMode.BOX
    )
)


class BgOutagesConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the single entry with a location that follows HA's home."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(
            title="BG Outages",
            data={},
            subentries=[
                {
                    "subentry_type": SUBENTRY_LOCATION,
                    "title": self.hass.config.location_name,
                    "unique_id": None,
                    "data": {
                        CONF_KEYWORDS: "",
                        CONF_TRACK_HOME: True,
                        CONF_RADIUS_HIGH: DEFAULT_RADIUS_HIGH,
                        CONF_RADIUS_LOW: DEFAULT_RADIUS_LOW,
                    },
                }
            ],
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {
            SUBENTRY_LOCATION: LocationSubentryFlow,
            SUBENTRY_CUSTOMER: CustomerNumberSubentryFlow,
        }


class CustomerNumberSubentryFlow(ConfigSubentryFlow):
    """Add or reconfigure a customer number that a provider can be asked about."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = None if self.source == "user" else self._get_reconfigure_subentry()
        providers = [p for p in PROVIDERS if hasattr(p, "CUSTOMER_NUMBER_RE")]
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_PROVIDER: user_input[CONF_PROVIDER],
                CONF_NUMBER: user_input[CONF_NUMBER].strip(),
            }
            pattern = PROVIDERS_BY_KEY[data[CONF_PROVIDER]].CUSTOMER_NUMBER_RE
            if not pattern.fullmatch(data[CONF_NUMBER]):
                errors[CONF_NUMBER] = "invalid_number"
            elif any(
                other.data == data and other is not subentry
                for other in self._get_entry().get_subentries_of_type(SUBENTRY_CUSTOMER)
            ):
                return self.async_abort(reason="already_configured")
            elif subentry is None:
                return self.async_create_entry(title=user_input[CONF_NAME], data=data)
            else:
                return self.async_update_and_abort(
                    self._get_entry(), subentry, title=user_input[CONF_NAME], data=data
                )
        elif subentry is not None:
            user_input = {CONF_NAME: subentry.title, **subentry.data}
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME): str,
                vol.Required(CONF_PROVIDER, default=providers[0].KEY): SelectSelector(
                    SelectSelectorConfig(
                        options=[SelectOptionDict(value=p.KEY, label=p.NAME) for p in providers],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(CONF_NUMBER): str,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async_step_reconfigure = async_step_user


class LocationSubentryFlow(ConfigSubentryFlow):
    """Add or reconfigure a monitored location."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = None if self.source == "user" else self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_RADIUS_LOW] < user_input[CONF_RADIUS_HIGH]:
                errors["base"] = "radius_order"
            else:
                data: dict[str, Any] = {
                    CONF_TRACK_HOME: user_input[CONF_TRACK_HOME],
                    CONF_RADIUS_HIGH: user_input[CONF_RADIUS_HIGH],
                    CONF_RADIUS_LOW: user_input[CONF_RADIUS_LOW],
                    CONF_KEYWORDS: user_input.get(CONF_KEYWORDS, ""),
                }
                if not user_input[CONF_TRACK_HOME]:
                    data[CONF_LATITUDE] = user_input[CONF_LOCATION][CONF_LATITUDE]
                    data[CONF_LONGITUDE] = user_input[CONF_LOCATION][CONF_LONGITUDE]
                if subentry is None:
                    return self.async_create_entry(title=user_input[CONF_NAME], data=data)
                return self.async_update_and_abort(
                    self._get_entry(), subentry, title=user_input[CONF_NAME], data=data
                )
        elif subentry is not None:
            user_input = {CONF_NAME: subentry.title, **subentry.data}
            if CONF_LATITUDE in subentry.data:
                user_input[CONF_LOCATION] = {
                    CONF_LATITUDE: subentry.data[CONF_LATITUDE],
                    CONF_LONGITUDE: subentry.data[CONF_LONGITUDE],
                }
        home = {
            CONF_LATITUDE: self.hass.config.latitude,
            CONF_LONGITUDE: self.hass.config.longitude,
        }
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=self.hass.config.location_name): str,
                vol.Required(CONF_TRACK_HOME, default=False): bool,
                vol.Required(CONF_LOCATION, default=home): LocationSelector(
                    LocationSelectorConfig(radius=False)
                ),
                vol.Required(CONF_RADIUS_HIGH, default=DEFAULT_RADIUS_HIGH): _RADIUS,
                vol.Required(CONF_RADIUS_LOW, default=DEFAULT_RADIUS_LOW): _RADIUS,
                vol.Optional(CONF_KEYWORDS): str,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async_step_reconfigure = async_step_user
