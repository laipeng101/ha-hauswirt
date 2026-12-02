"""Observed program completion events."""

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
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
    """Expose completed programs on the models that report them."""
    coordinator = entry.runtime_data
    async_add_entities(
        ProgramEvent(coordinator, device)
        for device in coordinator.devices
        if PROFILES[device.product_id].cycle_states
        and "finished" in PROFILES[device.product_id].states
    )


class ProgramEvent(HauswirtEntity, EventEntity):
    """Emit only transitions observed after setup and uninterrupted polling."""

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "program_event")
        self._attr_event_types = ["completed"]
        if {"preheating", "preheated"} <= set(self.profile.states):
            self._attr_event_types.append("preheated")
        reading = self.reading
        self._previous = reading.status if reading and reading.online else None

    @callback
    def _handle_coordinator_update(self) -> None:
        reading = self.reading
        state = reading.status if reading and reading.online else None
        if state == "finished" and self._previous in self.profile.cycle_states:
            self._trigger_event("completed")
        elif state == "preheated" and self._previous == "preheating":
            self._trigger_event("preheated")
        self._previous = state
        super()._handle_coordinator_update()
