"""Validate and target Home Assistant actions for Hauswirt devices."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.helpers.service import (
    async_register_platform_entity_service,
    remove_entity_service_fields,
)

from .bread import MAX_BREAD_PROGRAM_DURATION
from .const import DOMAIN, MAX_PROGRAM_PAGE
from .device import as_id, as_int
from .oven import BACK, BOTTOM, TOP

if TYPE_CHECKING:
    from .sensor import StatusSensor

_PROGRAM_KEYS = (
    "top_bottom",
    "convection",
    "proof",
    "top",
    "bottom",
    "defrost",
    "chiffon",
    "toast",
    "cookies",
    "dinner_rolls",
    "chinese_pastry",
    "artisan_bread",
    "croissants",
    "dehydrate",
    "air_fry",
)


def _integer(value: Any) -> int:
    if (number := as_int(value)) is None:
        raise vol.Invalid("expected an integer")
    return number


def _identifier(value: Any) -> str:
    if (identifier := as_id(value)) is None:
        raise vol.Invalid("expected a Hauswirt ID")
    return identifier


def _range(minimum: int, maximum: int) -> vol.All:
    return vol.All(_integer, vol.Range(min=minimum, max=maximum))


_TEMPERATURES = {vol.Optional(zone): _range(28, 230) for zone in (TOP, BOTTOM, BACK)}
_DURATION = _range(1, 900)
_PROGRAM_CONTEXT = {
    vol.Optional("expected_program_context"): vol.Match(r"[0-9a-f]{32}\Z")
}
_COFFEE_SETTINGS = {
    "coffee_temperature_level": (1, 4),
    "coffee_temperature": (80, 105),
    "steam_target_temperature": (110, 135),
    "grind_single_seconds": (1, 30),
    "grind_double_seconds": (1, 30),
    "espresso_single_ml": (15, 40),
    "espresso_double_ml": (30, 70),
    "americano_single_espresso_ml": (15, 40),
    "americano_single_water_ml": (50, 200),
    "americano_double_espresso_ml": (30, 70),
    "americano_double_water_ml": (100, 300),
    "preinfusion_seconds": (0, 30),
    "preinfusion_wait_seconds": (0, 30),
    "hot_water_ml": (100, 300),
    "milk_target_temperature": (60, 80),
    "sleep_minutes": (0, 180),
}
_CLOCK_TIME = {
    vol.Optional("hour"): _range(0, 23),
    vol.Optional("minute"): _range(0, 59),
}
_ACTIONS = {
    "start_oven_program": {
        vol.Required("program"): vol.In(_PROGRAM_KEYS),
        vol.Optional("duration"): _DURATION,
        **_TEMPERATURES,
        **_PROGRAM_CONTEXT,
    },
    "adjust_oven_program": {
        vol.Required("duration"): _DURATION,
        **_TEMPERATURES,
        **_PROGRAM_CONTEXT,
    },
    "skip_preheat": {
        vol.Optional("duration"): _DURATION,
        **_TEMPERATURES,
        **_PROGRAM_CONTEXT,
    },
    "preheat_oven": {vol.Required("temperature"): _range(60, 230), **_PROGRAM_CONTEXT},
    "extend_oven_program": {
        vol.Required("duration"): _range(1, 10),
        **_TEMPERATURES,
        **_PROGRAM_CONTEXT,
    },
    "start_recipe": {vol.Required("recipe_id"): _identifier},
    "start_multi_program": {vol.Required("multi_bake_id"): _identifier},
    "start_bread": {
        vol.Required("menu"): _range(1, 999),
        vol.Optional("duration"): _range(1, MAX_BREAD_PROGRAM_DURATION),
        vol.Optional("finish_in"): _range(1, 780),
        vol.Optional("crust"): _range(0, 2),
        vol.Optional("ingredients"): _range(0, 2),
        vol.Optional("gear_level"): _range(1, 4),
    },
    "extend_baking": {vol.Required("duration"): _range(1, 120), **_PROGRAM_CONTEXT},
    "start_custom_bread": {
        vol.Required("custom_slot"): _range(1, 10),
        vol.Optional("expected_custom_id"): _identifier,
    },
    "set_coffee_settings": {
        **{
            vol.Optional(key): _range(*bounds)
            for key, bounds in _COFFEE_SETTINGS.items()
        },
        vol.Optional("priority_mode"): vol.In(("coffee", "steam")),
    },
    "set_coffee_preheat": {
        vol.Required("repeat"): vol.In(("off", "once", "daily")),
        **_CLOCK_TIME,
    },
    "set_coffee_power_schedule": {
        vol.Required("power"): vol.In(("on", "off")),
        vol.Required("repeat"): vol.In(("daily", "weekdays", "weekends", "custom")),
        vol.Required("hour"): _range(0, 23),
        vol.Required("minute"): _range(0, 59),
        vol.Optional("days_mask"): _range(1, 127),
    },
    "clear_coffee_power_schedule": {vol.Required("power"): vol.In(("on", "off"))},
}


ACTION_FEATURES = {
    name: 1 << index
    for index, name in enumerate(
        (*_ACTIONS, "list_programs", "get_baking_history", "get_coffee_statistics")
    )
}


async def _async_execute(
    entity: StatusSensor, call: ServiceCall, *, action: str
) -> None:
    data = remove_entity_service_fields(call)
    await entity.coordinator.async_execute(
        entity.device,
        action,
        data,
        expected_program_context=data.pop("expected_program_context", None),
    )


@callback
def async_register_actions(hass: HomeAssistant) -> None:
    """Register actions on the status sensor so that devices are targetable."""
    for name, schema in _ACTIONS.items():
        async_register_platform_entity_service(
            hass,
            DOMAIN,
            name,
            entity_domain=Platform.SENSOR,
            func=partial(_async_execute, action=name),
            required_features=(ACTION_FEATURES[name],),
            schema=schema,
        )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "list_programs",
        entity_domain=Platform.SENSOR,
        func="async_list_programs",
        required_features=(ACTION_FEATURES["list_programs"],),
        schema={
            vol.Required("source"): vol.In(("built_in", "recipes", "saved")),
            vol.Optional("page", default=1): _range(1, MAX_PROGRAM_PAGE),
        },
        supports_response=SupportsResponse.ONLY,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "get_baking_history",
        entity_domain=Platform.SENSOR,
        func="async_baking_history",
        required_features=(ACTION_FEATURES["get_baking_history"],),
        schema={vol.Optional("page", default=1): _range(1, 10000)},
        supports_response=SupportsResponse.ONLY,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "get_coffee_statistics",
        entity_domain=Platform.SENSOR,
        func="async_coffee_statistics",
        required_features=(ACTION_FEATURES["get_coffee_statistics"],),
        schema={vol.Required("month"): str},
        supports_response=SupportsResponse.ONLY,
    )
