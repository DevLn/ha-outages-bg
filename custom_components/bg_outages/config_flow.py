"""Config flow: one entry, locations as subentries."""

from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_LATITUDE, CONF_LOCATION, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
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
    CONF_BUILDING_ID,
    CONF_CITY_ID,
    CONF_DISTRICT_ID,
    CONF_KEYWORDS,
    CONF_NIGHT,
    CONF_NIGHT_END,
    CONF_NIGHT_START,
    CONF_NUMBER,
    CONF_PROVIDER,
    CONF_RADIUS_HIGH,
    CONF_RADIUS_LOW,
    CONF_STREET_ID,
    CONF_TRACK_HOME,
    DEFAULT_NIGHT,
    DEFAULT_RADIUS_HIGH,
    DEFAULT_RADIUS_LOW,
    DOMAIN,
    SUBENTRY_A1,
    SUBENTRY_CUSTOMER,
    SUBENTRY_LOCATION,
)
from .coordinator import PROVIDERS, PROVIDERS_BY_KEY
from .providers import ParseError, a1

A1_SOFIA = 981  # the id of София in the city list of A1

_RADIUS = NumberSelector(
    NumberSelectorConfig(
        min=0, max=5000, step=1, unit_of_measurement="m", mode=NumberSelectorMode.BOX
    )
)
_HOUR = NumberSelector(NumberSelectorConfig(min=0, max=23, step=1, mode=NumberSelectorMode.BOX))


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

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> NightOptionsFlow:
        return NightOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {
            SUBENTRY_LOCATION: LocationSubentryFlow,
            SUBENTRY_CUSTOMER: CustomerNumberSubentryFlow,
            SUBENTRY_A1: A1AddressSubentryFlow,
        }


def _dropdown(options: list[tuple[Any, str]]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=str(value), label=label) for value, label in options],
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


class NightOptionsFlow(OptionsFlow):
    """The night pause of one provider: pick the provider, then its hours.

    Saving goes through the entry's update listener, which reloads the entry.
    """

    _provider: str

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._provider = user_input[CONF_PROVIDER]
            return await self.async_step_night()
        schema = vol.Schema(
            {vol.Required(CONF_PROVIDER): _dropdown([(p.KEY, p.NAME) for p in PROVIDERS])}
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_night(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        options = self.config_entry.options
        night = dict(options.get(CONF_NIGHT, {}))
        if user_input is not None:
            night[self._provider] = [
                int(user_input[CONF_NIGHT_START]),
                int(user_input[CONF_NIGHT_END]),
            ]
            return self.async_create_entry(data={**options, CONF_NIGHT: night})
        start, end = night.get(self._provider, DEFAULT_NIGHT)
        schema = vol.Schema(
            {
                vol.Required(CONF_NIGHT_START, default=start): _HOUR,
                vol.Required(CONF_NIGHT_END, default=end): _HOUR,
            }
        )
        return self.async_show_form(
            step_id="night",
            data_schema=schema,
            description_placeholders={"provider": PROVIDERS_BY_KEY[self._provider].NAME},
        )


class A1AddressSubentryFlow(ConfigSubentryFlow):
    """Pick an address from the lists of A1: city, then district and street, then building."""

    def __init__(self) -> None:
        self._name = ""
        self._address: dict[str, int] = {}
        self._buildings: list[dict[str, Any]] = []

    async def _load(self, path: str, **params: int) -> list[dict[str, Any]]:
        try:
            data = await a1.async_get(async_get_clientsession(self.hass), path, **params)
        except (aiohttp.ClientError, TimeoutError, ParseError) as err:
            raise AbortFlow("cannot_connect") from err
        if not isinstance(data, list):
            raise AbortFlow("cannot_connect")
        return data

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            self._name = user_input[CONF_NAME]
            self._address = {CONF_CITY_ID: int(user_input[CONF_CITY_ID])}
            return await self.async_step_address()
        cities = await self._load("cities")
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="A1"): str,
                vol.Required(CONF_CITY_ID, default=str(A1_SOFIA)): _dropdown(
                    [(c["id"], f"{c['name']} ({c['area_name']})") for c in cities]
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_address(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            for key in (CONF_DISTRICT_ID, CONF_STREET_ID):
                if user_input.get(key):
                    self._address[key] = int(user_input[key])
            if len(self._address) == 1:
                errors["base"] = "district_or_street"
            elif CONF_DISTRICT_ID in self._address:
                self._buildings = await self._load(
                    "buildings",
                    cityId=self._address[CONF_CITY_ID],
                    districtId=self._address[CONF_DISTRICT_ID],
                )
                if self._buildings:
                    return await self.async_step_building()
            if not errors:
                return self._finish()
        city = self._address[CONF_CITY_ID]
        districts = await self._load("districts", cityId=city)
        streets = await self._load("streets", cityId=city)
        schema = vol.Schema(
            {
                vol.Optional(CONF_DISTRICT_ID): _dropdown(
                    [(d["id"], d["name"]) for d in districts]
                ),
                vol.Optional(CONF_STREET_ID): _dropdown([(s["id"], s["name"]) for s in streets]),
            }
        )
        return self.async_show_form(step_id="address", data_schema=schema, errors=errors)

    async def async_step_building(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            if user_input.get(CONF_BUILDING_ID):
                self._address[CONF_BUILDING_ID] = int(user_input[CONF_BUILDING_ID])
            return self._finish()
        schema = vol.Schema(
            {
                vol.Optional(CONF_BUILDING_ID): _dropdown(
                    [(b["id"], str(b["building_number"])) for b in self._buildings]
                )
            }
        )
        return self.async_show_form(step_id="building", data_schema=schema)

    def _finish(self) -> SubentryFlowResult:
        return self.async_create_entry(title=self._name, data=self._address)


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
