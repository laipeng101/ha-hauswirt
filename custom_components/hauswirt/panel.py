"""Expose the appliance control page through Home Assistant's frontend."""

from pathlib import Path

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .bread import BREAD_MENUS, bread_menu_catalog
from .const import DOMAIN, MAX_PROGRAM_PAGE
from .coordinator import HauswirtCoordinator
from .device import Device, JsonObject
from .entity import device_info
from .i7 import PROGRAMS as I7_PROGRAMS
from .i9 import PROGRAMS as I9_PROGRAMS
from .number import coffee_number_units
from .oven import Program
from .profiles import PROFILES

PANEL_PATH = "hauswirt-control"
_ASSET_PATH = "/hauswirt-panel"
_ASSETS = ("device-panel.js", "device-controls.js")
_OVEN_PROGRAMS = {5: I7_PROGRAMS, 6: I9_PROGRAMS}


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Register one panel and two local scripts for all appliances."""
    if "frontend" not in hass.config.components:
        return
    assets = Path(__file__).parent / "frontend"
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(f"{_ASSET_PATH}/{name}", str(assets / name), False)
            for name in _ASSETS
        ]
    )
    websocket_api.async_register_command(hass, websocket_device_panel)
    await panel_custom.async_register_panel(
        hass,
        PANEL_PATH,
        "hauswirt-device-panel",
        module_url=f"{_ASSET_PATH}/{_ASSETS[0]}",
    )


@callback
def async_link_device_panels(coordinator: HauswirtCoordinator) -> None:
    """Link each registry device to the matching control page."""
    hass = coordinator.hass
    if "frontend" not in hass.config.components:
        return
    registry = dr.async_get(hass)
    entry_id = coordinator.config_entry.entry_id
    for device in coordinator.devices:
        info = device_info(device)
        if isinstance(info, dict):  # Core before 2026.11 used a TypedDict.
            entry = registry.async_get_or_create(config_entry_id=entry_id, **info)
        else:
            entry = registry.async_get_or_create_from_info(
                config_entry_id=entry_id, device_info=info
            )
        registry.async_update_device(
            entry.id, configuration_url=f"homeassistant://{PANEL_PATH}/{entry.id}"
        )


def _oven_program(program: Program) -> JsonObject:
    """Use the same temperatures and time scales as the command builder."""
    return {
        "key": program.key,
        "name": program.name,
        "zones": program.zones,
        "min": program.minimum,
        "max": program.maximum,
        "step": program.temperature_step,
        "temperature": program.temperature,
        "duration": program.duration,
        "min_duration": program.minimum_duration,
        "max_duration": program.maximum_duration,
        "duration_options": program.duration_options(),
        "linked_temperatures": program.linked_temperatures,
        "preheat": program.preheat,
    }


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/device_panel", vol.Required("device_id"): str}
)
@callback
def websocket_device_panel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: JsonObject
) -> None:
    """Return UI metadata and permitted entity IDs for one registered appliance."""
    request_id = msg["id"]
    entry = dr.async_get(hass).async_get(msg["device_id"])
    if entry is None or entry.disabled_by is not None:
        connection.send_error(request_id, "not_found", "Hauswirt device not available")
        return

    # Older registries allowed multiple config entries to share a device.
    config_entry_ids = (
        (entry.config_entry_id,)
        if hasattr(entry, "config_entry_id")
        else sorted(entry.config_entries)
    )
    for config_entry_id in config_entry_ids:
        config = hass.config_entries.async_get_entry(config_entry_id)
        if (
            config is None
            or config.domain != DOMAIN
            or config.state is not ConfigEntryState.LOADED
            or config.disabled_by is not None
        ):
            continue
        for device in config.runtime_data.devices:
            if (DOMAIN, device.id) in entry.identifiers:
                _send_device(
                    connection, request_id, hass, entry, config_entry_id, device
                )
                return
    connection.send_error(request_id, "not_found", "Hauswirt device not available")


def _send_device(
    connection: websocket_api.ActiveConnection,
    request_id: int,
    hass: HomeAssistant,
    entry: dr.DeviceEntry,
    config_entry_id: str,
    device: Device,
) -> None:
    entities: dict[str, dict[str, str]] = {}
    for entity in er.async_entries_for_device(er.async_get(hass), entry.id):
        if (
            entity.platform == DOMAIN
            and entity.config_entry_id == config_entry_id
            and entity.translation_key is not None
            and entity.unique_id == f"{device.id}_{entity.translation_key}"
            and connection.user.permissions.check_entity(entity.entity_id, POLICY_READ)
        ):
            entities.setdefault(entity.domain, {})[entity.translation_key] = (
                entity.entity_id
            )
    if "status" not in entities.get("sensor", {}):
        connection.send_error(
            request_id, "unauthorized", "Device status is not accessible"
        )
        return

    profile = PROFILES[device.product_id]
    if device.product_id in _OVEN_PROGRAMS:
        kind = "oven"
        programs = [
            _oven_program(program) for program in _OVEN_PROGRAMS[device.product_id]
        ]
    elif device.product_id in BREAD_MENUS:
        kind = "bread"
        programs = bread_menu_catalog(device.product_id)
    else:
        kind = "coffee"
        programs = []
    controls: dict[str, JsonObject] = {
        action: {
            "states": sorted(control.states) if control.states is not None else None,
            "heating": control.heating,
            **(
                {"heating_unless": dict(control.heating_unless)}
                if control.heating_unless
                else {}
            ),
        }
        for action, control in profile.controls.items()
    }
    connection.send_result(
        request_id,
        {
            "id": entry.id,
            "name": entry.name_by_user or device.name,
            "model": device.model,
            "product_id": device.product_id,
            "kind": kind,
            "entities": entities,
            "controls": controls,
            "switches": {
                spec.key: {"on": spec.on, "off": spec.off} for spec in profile.switches
            },
            "programs": programs,
            "number_units": coffee_number_units(device.product_id)
            if kind == "coffee"
            else {},
            "max_page": MAX_PROGRAM_PAGE,
        },
    )
