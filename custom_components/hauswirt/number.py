"""Numeric configuration for Hauswirt coffee machines."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coffee import coffee_numbers
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device, SensorKind
from .entity import CoffeeSettingEntity

_TYPES = {
    "temperature": (NumberDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    "duration": (NumberDeviceClass.DURATION, UnitOfTime.SECONDS),
    "volume": (NumberDeviceClass.VOLUME, UnitOfVolume.MILLILITERS),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up numbers for the ranges supported by the bound model."""
    coordinator = entry.runtime_data
    async_add_entities(
        CoffeeNumber(coordinator, device, key, kind, allowed)
        for device in coordinator.devices
        for key, kind, allowed in coffee_numbers(device.product_id)
    )


class CoffeeNumber(CoffeeSettingEntity, NumberEntity):
    """A coffee setting with a regular range of values."""

    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        coordinator: HauswirtCoordinator,
        device: Device,
        key: str,
        kind: SensorKind,
        allowed: range,
    ) -> None:
        super().__init__(coordinator, device, key)
        self._allowed = allowed
        self._attr_device_class, self._attr_native_unit_of_measurement = _TYPES[kind]
        self._attr_native_min_value = allowed.start
        self._attr_native_max_value = allowed[-1]
        self._attr_native_step = allowed.step

    @property
    def native_value(self) -> float | None:
        """Return the reported setting when the model can represent it."""
        value = self.reported_value
        return value if type(value) is int and value in self._allowed else None

    async def async_set_native_value(self, value: float) -> None:
        """Align a Home Assistant unit conversion to the device's step."""
        if self.unit_of_measurement != self.native_unit_of_measurement:
            start, step = self._allowed.start, self._allowed.step
            value = start + round((value - start) / step) * step
        await self.async_set_setting(value)
