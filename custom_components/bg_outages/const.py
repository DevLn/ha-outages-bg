"""Constants for BG Outages."""

DOMAIN = "bg_outages"

SUBENTRY_LOCATION = "location"
SUBENTRY_CUSTOMER = "customer_number"
SUBENTRY_A1 = "a1_address"

CONF_TRACK_HOME = "track_home"
CONF_RADIUS_HIGH = "radius_high"
CONF_RADIUS_LOW = "radius_low"
CONF_KEYWORDS = "keywords"
CONF_PROVIDER = "provider"
CONF_NUMBER = "number"
CONF_CITY_ID = "city_id"
CONF_DISTRICT_ID = "district_id"
CONF_STREET_ID = "street_id"
CONF_BUILDING_ID = "building_id"
# Entry options: provider key -> [start hour, end hour] of its night pause.
CONF_NIGHT = "night"
CONF_NIGHT_START = "night_start"
CONF_NIGHT_END = "night_end"

# Hours, Sofia time, between which a provider is not asked. Equal hours mean no pause.
DEFAULT_NIGHT = (0, 6)

# Starting values; tune per location after the first real outages.
DEFAULT_RADIUS_HIGH = 50
DEFAULT_RADIUS_LOW = 500

# How long the last good snapshot stands in while a provider cannot be reached.
STALE_AFTER_HOURS = 12

SERVICE_WATER = "water"
SERVICE_GAS = "gas"
SERVICE_POWER = "power"
SERVICE_INTERNET = "internet"
SERVICE_TRAFFIC = "traffic"

KIND_OUTAGE = "outage"
KIND_PLANNED = "planned"

TIER_HIGH = "high"
TIER_LOW = "low"

REASON_INSIDE_AREA = "inside_area"
REASON_NEAR_AREA = "near_area"
REASON_NEAR_POINT = "near_point"
REASON_CUSTOMER_NUMBER = "customer_number"
REASON_AREA_NAME = "area_name"
REASON_ADDRESS = "address"
REASON_DISTRICT = "district"

# Sent with every provider request so operators can tell who is calling.
USER_AGENT = "Mozilla/5.0 (Home Assistant bg_outages)"

# Calendar event summaries; entity names come from the translation files.
LABELS = {
    "bg": {
        SERVICE_WATER: "Вода",
        SERVICE_GAS: "Газ",
        SERVICE_POWER: "Ток",
        SERVICE_INTERNET: "Интернет",
        SERVICE_TRAFFIC: "Движение",
        KIND_OUTAGE: "авария",
        KIND_PLANNED: "планирано спиране",
        TIER_LOW: "наблизо",
    },
    "en": {
        SERVICE_WATER: "Water",
        SERVICE_GAS: "Gas",
        SERVICE_POWER: "Power",
        SERVICE_INTERNET: "Internet",
        SERVICE_TRAFFIC: "Traffic",
        KIND_OUTAGE: "outage",
        KIND_PLANNED: "planned work",
        TIER_LOW: "nearby",
    },
}
