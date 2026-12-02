"""Numeric settings for Hauswirt appliances."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coffee import coffee_numbers
from .const import DOMAIN, MAX_PROGRAM_PAGE
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device, SensorKind, as_int
from .entity import CoffeeSettingEntity, I7ControlEntity
from .oven import ZONE_NAMES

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
    async_add_entities(
        entity
        for device in coordinator.devices
        if device.id in coordinator.i7_settings
        for entity in (
            *(
                I7ProgramNumber(coordinator, device, key)
                for key in (*ZONE_NAMES, "duration")
            ),
            I7RecipePage(coordinator, device),
        )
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


class I7ProgramNumber(I7ControlEntity, NumberEntity):
    """Edit only the zones and minute range of the selected or active mode."""

    _attr_mode = NumberMode.BOX

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, device, f"oven_setting_{key}")
        self._key = key
        self._is_duration = key == "duration"
        if self._is_duration:
            self._attr_device_class = NumberDeviceClass.DURATION
            self._attr_native_unit_of_measurement = UnitOfTime.MINUTES
        else:
            self._attr_device_class, self._attr_native_unit_of_measurement = _TYPES[
                "temperature"
            ]

    @property
    def available(self) -> bool:
        program = self.editable_program
        return program is not None and (self._is_duration or self._key in program.zones)

    @property
    def native_min_value(self) -> float:
        if (program := self.editable_program) is not None:
            return program.minimum_duration if self._is_duration else program.minimum
        return super().native_min_value

    @property
    def native_max_value(self) -> float:
        if (program := self.editable_program) is not None:
            return program.maximum_duration if self._is_duration else program.maximum
        return super().native_max_value

    @property
    def native_step(self) -> float:
        if (program := self.editable_program) is not None:
            if self._is_duration:
                return 10 if program.segmented else 1
            return program.temperature_step
        return super().native_step

    @property
    def native_value(self) -> float | None:
        return self.settings.value(self._key) if self.available else None

    async def async_set_native_value(self, value: float) -> None:
        program = self.editable_program
        if program is None or not self.available:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_state"
            )
        if self._is_duration:
            number = as_int(value)
            valid = number is not None and program.duration_valid(number)
        else:
            if self.unit_of_measurement != self.native_unit_of_measurement:
                start, step = program.minimum, program.temperature_step
                value = start + round((value - start) / step) * step
            number = as_int(value)
            valid = number is not None and program.temperature_valid(number)
        if number is None or not valid:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_parameters"
            )
        self.settings.set_value(self._key, number)
        self.coordinator.async_update_listeners()


class I7RecipePage(I7ControlEntity, NumberEntity):
    """Choose the cloud recipe page to load on demand."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = MAX_PROGRAM_PAGE
    _attr_native_step = 1

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "oven_recipe_page")

    @property
    def available(self) -> bool:
        return not self.settings.loading_recipes

    @property
    def native_value(self) -> float:
        return self.settings.recipe_page

    async def async_set_native_value(self, value: float) -> None:
        page = as_int(value)
        if not self.available or page is None or not 1 <= page <= MAX_PROGRAM_PAGE:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_parameters"
            )
        self.settings.set_recipe_page(page)
        self.coordinator.async_update_listeners()
