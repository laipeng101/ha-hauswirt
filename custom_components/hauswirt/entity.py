"""Shared Home Assistant device and coordinator information."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import HauswirtCoordinator
from .device import Device, Reading
from .profiles import PROFILES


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
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.id)},
            manufacturer=MANUFACTURER,
            model=device.model,
            model_id=str(device.product_id),
            name=device.name,
        )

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
