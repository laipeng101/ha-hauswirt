"""Integration constants."""

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "hauswirt"
CONF_ALLOW_HEATING = "allow_heating"
CONF_CAMERA_RESOLUTION = "camera_resolution"
CONF_DEVICE_HEATING = "device_heating"
CONF_ENABLE_CAMERA = "enable_camera"
CONF_I7_HEATING = "i7_heating"
CONF_PHONE = "phone"
CONF_USER_ID = "user_id"
MANUFACTURER = "Hauswirt"
MAX_PROGRAM_PAGE = 10000
UPDATE_INTERVAL = timedelta(seconds=30)
PLATFORMS = (
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.EVENT,
)
