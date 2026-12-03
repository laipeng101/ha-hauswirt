"""Hauswirt appliance states and measurements."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import (
    PERCENTAGE,
    UnitOfMass,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .actions import ACTION_FEATURES
from .coffee import supports_coffee_statistics
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device, JsonObject, SensorSpec
from .entity import HauswirtEntity
from .i7 import active_settings
from .oven import OVEN_READY, oven_recipe_ready
from .profiles import PROFILES, program_context

_UNITS = {
    "temperature": (SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    "duration": (SensorDeviceClass.DURATION, UnitOfTime.SECONDS),
    "minutes": (SensorDeviceClass.DURATION, UnitOfTime.MINUTES),
    "volume": (SensorDeviceClass.VOLUME, UnitOfVolume.MILLILITERS),
    "weight": (SensorDeviceClass.WEIGHT, UnitOfMass.GRAMS),
    "pressure": (SensorDeviceClass.PRESSURE, UnitOfPressure.BAR),
    "percent": (None, PERCENTAGE),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up state and measurement entities for each device."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for device in coordinator.devices:
        profile = PROFILES[device.product_id]
        entities.append(StatusSensor(coordinator, device))
        entities.extend(
            ReadingSensor(coordinator, device, spec)
            for spec in profile.sensors
            if spec.kind != "binary"
        )
    async_add_entities(entities)


class StatusSensor(HauswirtEntity, SensorEntity):
    """The appliance's operating state and target for integration actions."""

    _attr_device_class = SensorDeviceClass.ENUM
    _unrecorded_attributes = frozenset(
        {"active_program", "ready_context", "recipe_ready"}
    )

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "status")
        self._attr_options = list(self.profile.states)
        actions = set(self.profile.controls)
        if device.product_id in (5, 6, 7, 65):
            actions.add("list_programs")
        if device.product_id == 6:
            actions.add("get_baking_history")
        if supports_coffee_statistics(device):
            actions.add("get_coffee_statistics")
        self._attr_supported_features = sum(
            ACTION_FEATURES.get(action, 0) for action in actions
        )

    @property
    def native_value(self) -> str | None:
        """Return the state reported by the appliance."""
        return reading.status if (reading := self.reading) else None

    @property
    def extra_state_attributes(self) -> JsonObject | None:
        """Publish the preconditions for controls on the device panel."""
        reading = self.reading
        attrs: JsonObject = {}
        if self.device.product_id in (5, 6):
            attrs["recipe_ready"] = oven_recipe_ready(reading)
        if reading is not None and (context := program_context(self.device, reading)):
            if self.device.product_id == 6 and reading.status in OVEN_READY:
                return {**attrs, "ready_context": context}
            active: JsonObject = {"context": context}
            if self.device.product_id in (5, 6):
                active.update(
                    mode=reading.values.get("program"),
                    source=reading.values.get("program_source"),
                    standalone=reading.values.get("standalone_preheat"),
                )
                if self.device.product_id == 5 and (
                    settings := active_settings(reading)
                ):
                    active["setpoints"] = settings.values
            else:
                active.update(
                    menu=reading.values.get("program_id"),
                    extensions_remaining=reading.values.get("extensions_remaining"),
                )
            attrs["active_program"] = active
        return attrs or None

    async def async_list_programs(self, source: str, page: int) -> JsonObject:
        """Return App recipe or saved program IDs for this device."""
        return await self.coordinator.async_list_programs(self.device, source, page)

    async def async_baking_history(self, page: int) -> JsonObject:
        """Return the oven history without camera URLs."""
        return await self.coordinator.async_baking_history(self.device, page)

    async def async_coffee_statistics(self, month: str) -> JsonObject:
        """Return the coffee machine's counters and monthly activity dates."""
        return await self.coordinator.async_coffee_statistics(self.device, month)


class ReadingSensor(HauswirtEntity, SensorEntity):
    """A model-specific field read from its cloud snapshot."""

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, spec: SensorSpec
    ) -> None:
        super().__init__(coordinator, device, spec.key)
        self._key = spec.key
        if spec.kind == "enum":
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(spec.options)
        elif spec.kind in _UNITS:
            self._attr_device_class, self._attr_native_unit_of_measurement = _UNITS[
                spec.kind
            ]

    @property
    def native_value(self) -> str | int | float | None:
        """Return a measurement when the appliance reports it online."""
        if not (reading := self.reading) or reading.online is not True:
            return None
        value = reading.values.get(self._key)
        return value if not isinstance(value, bool) else None
