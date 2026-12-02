"""On-demand i9-series oven live view."""

import asyncio
import logging
import re
from dataclasses import replace

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    get_dynamic_camera_stream_settings,
)
from homeassistant.components.camera.const import CAMERA_STREAM_SOURCE_TIMEOUT
from homeassistant.components.stream import Stream, create_stream
from homeassistant.components.stream.const import ATTR_STREAMS
from homeassistant.components.stream.const import DOMAIN as STREAM_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import REQUEST_TIMEOUT
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device
from .entity import HauswirtEntity

_RTMP_URL = re.compile(r"rtmp://\S+", flags=re.IGNORECASE)
_LIVE_SOURCE_TIMEOUT = CAMERA_STREAM_SOURCE_TIMEOUT + REQUEST_TIMEOUT


def _redact_stream_url(record: logging.LogRecord) -> bool:
    message, count = _RTMP_URL.subn("[redacted RTMP URL]", record.getMessage())
    if count:
        record.msg, record.args = message, ()
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an oven camera when the account opts in to live video."""
    coordinator = entry.runtime_data
    async_add_entities(
        OvenCamera(coordinator, device)
        for device in coordinator.devices
        if device.product_id == 6
    )


class OvenCamera(HauswirtEntity, Camera):
    """Request a vendor-issued RTMP URL when opening the live view."""

    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "oven_camera")
        # The coordinator entity initializer does not chain to Camera.
        Camera.__init__(self)
        self._create_lock = asyncio.Lock()
        self._removing = False
        self._retiring: asyncio.Task[None] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Core renders only a fixed set of query parameters as credentials.
        self._stream_logger = logging.getLogger(
            f"{Stream.__module__}.stream.{self.entity_id}"
        )
        self._stream_logger.addFilter(_redact_stream_url)

    @property
    def available(self) -> bool:
        return bool(
            not self._removing
            and self.enabled
            and (reading := self.reading)
            and reading.online
            and reading.status == "baking"
        )

    @property
    def use_stream_for_stills(self) -> bool:
        return True

    async def stream_source(self) -> str | None:
        """Pass the session URL directly to HA's video decoder."""
        if not self.available:
            return None
        source = await self.coordinator.async_camera_source(
            self.device, lambda: self.available
        )
        return source if self.available else None

    async def async_refresh_providers(self, *, write_state: bool = True) -> None:
        """Use HLS directly so a WebRTC probe cannot start the vendor stream."""

    async def async_create_stream(self) -> Stream | None:
        async with self._create_lock:
            if self._retiring is not None:
                await asyncio.shield(self._retiring)
            if not self.available:
                return None
            if self.stream is None:
                settings = await get_dynamic_camera_stream_settings(
                    self.hass, self.entity_id
                )
                try:
                    # Allow one extra cloud request to verify the bake after /live.
                    async with asyncio.timeout(_LIVE_SOURCE_TIMEOUT):
                        source = await self.stream_source()
                except TimeoutError:
                    return None
                if not source or not self.available:
                    return None
                self.stream = create_stream(
                    self.hass,
                    source,
                    options=self.stream_options,
                    dynamic_stream_settings=settings,
                    stream_label=self.entity_id,
                )
                self.stream.set_update_callback(self.async_write_ha_state)
            return self.stream

    def _retire_stream(self) -> None:
        if (stream := self.stream) is None:
            return
        self.stream = None
        # HA keeps the worker running on stop when preload is enabled.
        stream.dynamic_stream_settings = replace(
            stream.dynamic_stream_settings, preload_stream=False
        )
        stream.set_update_callback(lambda: None)
        self._retiring = self.hass.async_create_task(self._async_dispose_stream(stream))

    async def _async_dispose_stream(self, stream: Stream) -> None:
        await stream.stop()
        # Core registers every stream for HLS lookup but exposes no removal API.
        streams = self.hass.data[STREAM_DOMAIN][ATTR_STREAMS]
        if stream in streams:
            streams.remove(stream)
        stream.source = ""

    @callback
    def _handle_coordinator_update(self) -> None:
        if not self.available:
            self._retire_stream()
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        self._removing = True
        self._retire_stream()
        try:
            if self._retiring is not None:
                await asyncio.shield(self._retiring)
        finally:
            self._stream_logger.removeFilter(_redact_stream_url)
            await super().async_will_remove_from_hass()
