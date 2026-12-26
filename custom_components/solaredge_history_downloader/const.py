"""Constants for SolarEdge History Downloader."""

DOMAIN = "solaredge_history_downloader"
SERVICE_INSPECT_HISTORY = "inspect_history"
SERVICE_UPDATE_HISTORY = "update_history"

CONF_SITE_ID = "site_id"
CONF_START_DATE = "start_date"
CONF_TARGET_ENTITY = "target_entity"
CONF_TARGET_TYPE = "target_type"
CONF_GRANULARITY = "granularity"
CONF_CONFIRM_REPLACEMENT = "confirm_replacement"

TARGET_TYPE_METER = "meter"
TARGET_TYPE_SENSOR = "sensor"

CONFIRM_REPLACEMENT = "REPLACE"
DATA_LOCKS = "locks"

API_BASE_URL = "https://monitoringapi.solaredge.com/v2"
OAUTH2_AUTHORIZE_URL = "https://connect.solaredge.com/authorize"
OAUTH2_TOKEN_URL = f"{API_BASE_URL}/oauth2/token"
OAUTH2_REDIRECT_URL = "https://my.home-assistant.io/redirect/oauth"
DEVELOPER_CONSOLE_URL = "https://developer.solaredge.com"
