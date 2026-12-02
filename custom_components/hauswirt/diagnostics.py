"""Diagnostics limited to non-identifying device and transport information."""

from homeassistant.core import HomeAssistant

from .const import UPDATE_INTERVAL
from .coordinator import HauswirtConfigEntry
from .device import JsonObject


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HauswirtConfigEntry
) -> JsonObject:
    """Return status without credentials, IDs, nicknames, or raw payloads."""
    runtime = entry.runtime_data
    readings = runtime.data if runtime.last_update_success else {}
    return {
        "poll_interval_seconds": UPDATE_INTERVAL.total_seconds(),
        "poll_success": runtime.last_update_success,
        "remote_heating_enabled": runtime.heating_allowed,
        "devices": [
            {
                "product_id": device.product_id,
                "remote_heating_enabled": runtime.device_heating_allowed(device),
                "status": reading.status
                if (reading := readings.get(device.id))
                else None,
                "fault_codes": reading.faults if reading else [],
            }
            for device in runtime.devices
        ],
    }
