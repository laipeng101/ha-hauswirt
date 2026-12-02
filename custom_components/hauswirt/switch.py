"""Hauswirt controls with confirmed state from the cloud."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device, SwitchSpec
from .entity import HauswirtEntity
from .profiles import PROFILES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up toggles supported by the configured device models."""
    coordinator = entry.runtime_data
    async_add_entities(
        HauswirtSwitch(coordinator, device, spec)
        for device in coordinator.devices
        for spec in PROFILES[device.product_id].switches
    )
    async_add_entities(
        I7HeatingProtection(coordinator, device)
        for device in coordinator.devices
        if device.id in coordinator.i7_settings
    )


class HauswirtSwitch(HauswirtEntity, SwitchEntity):
    """A two-way control whose state is read from the vendor."""

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, spec: SwitchSpec
    ) -> None:
        super().__init__(coordinator, device, spec.key)
        self._spec = spec

    @property
    def is_on(self) -> bool | None:
        if (reading := self.reading) and reading.online is True:
            value = reading.values.get(self._spec.key)
            return value if isinstance(value, bool) else None
        return None

    @property
    def available(self) -> bool:
        return any(
            self.coordinator.control_available(
                self.device, self.profile.controls[action], self.reading
            )
            for action in (self._spec.on, self._spec.off)
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_execute(self.device, self._spec.on, {})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_execute(self.device, self._spec.off, {})


class I7HeatingProtection(HauswirtEntity, SwitchEntity):
    """Prevent heating commands for this i7 when the switch is on."""

    _attr_icon = "mdi:shield-lock-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "heating_protection")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return not self.coordinator.device_heating_allowed(self.device)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.async_set_i7_heating(self.device, allowed=False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.async_set_i7_heating(self.device, allowed=True)
