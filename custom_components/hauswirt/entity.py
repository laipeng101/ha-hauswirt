"""Shared Home Assistant device and coordinator information."""

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coffee import coffee_priority_available
from .const import DOMAIN, MANUFACTURER
from .coordinator import HauswirtCoordinator
from .device import Device, Reading, Value
from .oven import OVEN_READY, Program
from .profiles import PROFILES


def device_info(device: Device) -> DeviceInfo:
    """Identify an appliance consistently in entities and the device registry."""
    return DeviceInfo(
        identifiers={(DOMAIN, device.id)},
        manufacturer=MANUFACTURER,
        model=device.model,
        model_id=str(device.product_id),
        name=device.name,
    )


class HauswirtEntity(CoordinatorEntity[HauswirtCoordinator]):
    """An entity attached to a bound Hauswirt device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, context=device.id)
        self.device = device
        self.profile = PROFILES[device.product_id]
        self._attr_translation_key = key
        self._attr_unique_id = f"{device.id}_{key}"
        self._attr_device_info = device_info(device)

    @property
    def reading(self) -> Reading | None:
        """Return the current successful snapshot for this appliance."""
        if self.coordinator.last_update_success and self.coordinator.data is not None:
            return self.coordinator.data.get(self.device.id)
        return None

    @property
    def available(self) -> bool:
        """Keep cloud errors distinct from a reported offline device."""
        return self.reading is not None


class CoffeeSettingEntity(HauswirtEntity):
    """An editable coffee parameter backed by a reported device value."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, device, key)
        self._key = key
        self._control = self.profile.controls["set_coffee_settings"]

    @property
    def available(self) -> bool:
        """Respect the same state and heater guard as the parameter action."""
        reading = self.reading
        return (
            reading is not None
            and self.coordinator.control_available(self.device, self._control, reading)
            and (self._key != "priority_mode" or coffee_priority_available(reading))
        )

    @property
    def reported_value(self) -> Value:
        """Only expose a value reported by the device."""
        if (reading := self.reading) and reading.online is True:
            return reading.values.get(self._key)
        return None

    async def async_set_setting(self, value: float | str) -> None:
        """Use the same validated property action as an automation."""
        await self.coordinator.async_execute(
            self.device, "set_coffee_settings", {self._key: value}
        )


class I7ControlEntity(HauswirtEntity):
    """Share the local oven settings between the i7 device-page controls."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, device, key)
        self.settings = coordinator.i7_settings[device.id]

    @property
    def can_select_program(self) -> bool:
        reading = self.reading
        return (
            reading is not None
            and reading.online is True
            and reading.status in OVEN_READY
        )

    @property
    def editable_program(self) -> Program | None:
        if self.settings.active is not None:
            return self.settings.active.program
        return self.settings.program if self.can_select_program else None
