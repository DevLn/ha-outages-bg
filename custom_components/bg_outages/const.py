"""Constants for BG Outages."""

DOMAIN = "bg_outages"

SUBENTRY_LOCATION = "location"

CONF_TRACK_HOME = "track_home"
CONF_RADIUS_HIGH = "radius_high"
CONF_RADIUS_LOW = "radius_low"

# Starting values; tune per location after the first real outages.
DEFAULT_RADIUS_HIGH = 50
DEFAULT_RADIUS_LOW = 500
