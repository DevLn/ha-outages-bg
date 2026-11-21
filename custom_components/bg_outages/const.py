"""Constants for BG Outages."""

DOMAIN = "bg_outages"

SUBENTRY_LOCATION = "location"
SUBENTRY_CUSTOMER = "customer_number"

CONF_TRACK_HOME = "track_home"
CONF_RADIUS_HIGH = "radius_high"
CONF_RADIUS_LOW = "radius_low"
CONF_KEYWORDS = "keywords"
CONF_PROVIDER = "provider"
CONF_NUMBER = "number"

# Starting values; tune per location after the first real outages.
DEFAULT_RADIUS_HIGH = 50
DEFAULT_RADIUS_LOW = 500

# How long the last good snapshot stands in while a provider cannot be reached.
STALE_AFTER_HOURS = 12

SERVICE_WATER = "water"
SERVICE_GAS = "gas"
SERVICE_POWER = "power"

KIND_OUTAGE = "outage"
KIND_PLANNED = "planned"

TIER_HIGH = "high"
TIER_LOW = "low"

REASON_INSIDE_AREA = "inside_area"
REASON_NEAR_AREA = "near_area"
REASON_NEAR_POINT = "near_point"
REASON_CUSTOMER_NUMBER = "customer_number"
REASON_AREA_NAME = "area_name"

# Sent with every provider request so operators can tell who is calling.
USER_AGENT = "Mozilla/5.0 (Home Assistant bg_outages)"

# Calendar event summaries; entity names come from the translation files.
LABELS = {
    "bg": {
        SERVICE_WATER: "Вода",
        SERVICE_GAS: "Газ",
        SERVICE_POWER: "Ток",
        KIND_OUTAGE: "авария",
        KIND_PLANNED: "планирано спиране",
        TIER_LOW: "наблизо",
    },
    "en": {
        SERVICE_WATER: "Water",
        SERVICE_GAS: "Gas",
        SERVICE_POWER: "Power",
        KIND_OUTAGE: "outage",
        KIND_PLANNED: "planned work",
        TIER_LOW: "nearby",
    },
}
