"""Hauswirt device connectivity, faults and binary status."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device
from .entity import HauswirtEntity
from .profiles import PROFILES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors selected by each profile."""
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []
    for device in coordinator.devices:
        profile = PROFILES[device.product_id]
        entities.append(ConnectivitySensor(coordinator, device, "online"))
        if profile.has_faults:
            entities.append(FaultSensor(coordinator, device, "fault"))
        entities.extend(
            ReadingBinarySensor(coordinator, device, spec.key)
            for spec in profile.sensors
            if spec.kind == "binary"
        )
    async_add_entities(entities)


class ConnectivitySensor(HauswirtEntity, BinarySensorEntity):
    """Whether the appliance itself is online."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        return reading.online if (reading := self.reading) else None


class FaultSensor(HauswirtEntity, BinarySensorEntity):
    """Faults reported by the device."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        if (reading := self.reading) and reading.online is True:
            return bool(reading.faults)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, list[str]] | None:
        if (reading := self.reading) and reading.faults:
            return {"fault_codes": list(reading.faults)}
        return None


class ReadingBinarySensor(HauswirtEntity, BinarySensorEntity):
    """A model-specific binary field."""

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, key: str
    ) -> None:
        super().__init__(coordinator, device, key)
        self._key = key

    @property
    def is_on(self) -> bool | None:
        if (reading := self.reading) and reading.online is True:
            value = reading.values.get(self._key)
            return value if isinstance(value, bool) else None
        return None
