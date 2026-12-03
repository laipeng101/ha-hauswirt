"""The bound product IDs that the vendor app routes to a device page."""

from hashlib import blake2s

from .bread import PROFILES as BREAD_PROFILES
from .coffee import PROFILES as COFFEE_PROFILES
from .device import Device, Profile, Reading, as_id, as_int, as_object, as_text
from .i7 import PROFILE as I7
from .i9 import PREHEAT_STATES as I9_PREHEAT_STATES
from .i9 import PROFILE as I9
from .oven import OVEN_CYCLE, OVEN_READY, ZONE_NAMES

PROFILES: dict[int, Profile] = {5: I7, 6: I9, **BREAD_PROFILES, **COFFEE_PROFILES}


def program_context(device: Device, reading: Reading | None) -> str | None:
    """Identify the reported cycle without exposing history IDs or the countdown."""
    if reading is None or reading.online is not True:
        return None
    status = reading.status
    if device.product_id == 6 and status in OVEN_READY:
        status, fields = "ready", ()
    elif device.product_id in (5, 6) and status in OVEN_CYCLE | {"finished"}:
        if device.product_id == 6 and status in I9_PREHEAT_STATES:
            # Reaching the target temperature does not start another cycle.
            status = "preheat"
        bake = as_object(reading.raw.get("bakeParam"))
        fields = (
            as_int(bake.get("bakeMode")),
            as_int(bake.get("bakeType")),
            as_id(bake.get("relationId")),
            as_text(bake.get("bakeHistoryCode")) or as_id(bake.get("bakeHistoryCode")),
            *(reading.values.get(key) for key in (*ZONE_NAMES, "program_duration")),
        )
    elif device.product_id in BREAD_PROFILES and reading.status in (
        "keeping_warm",
        "finished",
    ):
        fields = tuple(
            reading.values.get(key)
            for key in ("program_id", "extensions_remaining", "work_time")
        )
    else:
        return None
    snapshot = (device.id, device.product_id, status, fields)
    return blake2s(repr(snapshot).encode(), digest_size=16).hexdigest()
