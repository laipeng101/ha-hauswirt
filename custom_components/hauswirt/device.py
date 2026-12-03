"""Shared types for the device contracts found in the Hauswirt app."""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

type JsonObject = dict[str, Any]
type Value = str | int | float | bool | None
type SensorKind = Literal[
    "text",
    "enum",
    "temperature",
    "duration",
    "minutes",
    "volume",
    "weight",
    "count",
    "percent",
    "pressure",
    "binary",
]


@dataclass(frozen=True, slots=True)
class Device:
    """A bound device identified by the account API."""

    id: str
    product_id: int
    name: str
    model: str


@dataclass(frozen=True, slots=True)
class Reading:
    """Normalized fields and protocol details from a device snapshot."""

    status: str | None
    online: bool | None
    values: Mapping[str, Value] = field(default_factory=dict)
    faults: tuple[str, ...] = ()
    raw: JsonObject = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class SensorSpec:
    """A model's observable field."""

    key: str
    kind: SensorKind = "text"
    options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Request:
    """A single device write. The cloud can acknowledge before delivery."""

    path: str
    body: JsonObject
    query: Mapping[str, str] = field(default_factory=dict)
    method: Literal["POST", "PUT", "DELETE"] = "POST"
    # A later full-property write must not undo these protective settings.
    retained_properties: Mapping[str, int] = field(default_factory=dict)
    confirmation_properties: Mapping[str, int] = field(default_factory=dict)
    # Schedule intents can still take effect after the fast polling window.
    confirmation_group: str | None = None


@dataclass(frozen=True, slots=True)
class Control:
    """A model's validated device write."""

    build: Callable[[Device, Reading, JsonObject], Request]
    states: frozenset[str] | None = None
    heating: bool = False
    transition: bool = False
    button: bool = True
    transition_key: str | None = None
    heating_unless: Mapping[str, Value] = field(default_factory=dict)

    def requires_heating(self, params: JsonObject | None = None) -> bool:
        """Check whether these parameters can enable a heater."""
        return self.heating and not (
            self.heating_unless
            and params is not None
            and all(
                params.get(key) == value for key, value in self.heating_unless.items()
            )
        )


@dataclass(frozen=True, slots=True)
class SwitchSpec:
    """An observable field with explicit on and off device commands."""

    key: str
    on: str
    off: str
    track_reversal: bool = False
    property_field: str | None = None


@dataclass(frozen=True, slots=True)
class Profile:
    """The cloud contract for one model."""

    name: str
    endpoint: Literal["device", "bread", "coffee"]
    states: tuple[str, ...]
    read: Callable[[JsonObject], Reading]
    sensors: tuple[SensorSpec, ...] = ()
    controls: Mapping[str, Control] = field(default_factory=dict)
    switches: tuple[SwitchSpec, ...] = ()
    cycle_states: frozenset[str] = frozenset()
    has_faults: bool = False

    @property
    def has_heating_controls(self) -> bool:
        """Whether any Home Assistant action on this model needs protection."""
        return any(control.heating for control in self.controls.values())


class ControlError(ValueError):
    """A parameter or device state cannot safely be sent to the cloud."""


def as_int(value: Any) -> int | None:
    """Read an integral JSON number or decimal string, excluding booleans."""
    if type(value) is int or (isinstance(value, float) and value.is_integer()):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,15}", value):
        return int(value)
    return None


def as_bool(value: Any) -> bool | None:
    """Read the boolean and 0/1 encodings used by the app."""
    if isinstance(value, bool):
        return value
    if (number := as_int(value)) in (0, 1):
        return bool(number)
    return None


def as_object(value: Any) -> JsonObject:
    """Read an optional JSON object."""
    return value if isinstance(value, dict) else {}


def as_id(value: Any) -> str | None:
    """Validate an identifier before putting it in a URL path."""
    if type(value) is int:
        value = str(value)
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        return value
    return None


def as_text(value: Any) -> str | None:
    """Read a nonempty display string."""
    if isinstance(value, str):
        return value.strip() or None
    return None


def oven_faults(value: Any) -> tuple[str, ...]:
    """Decode the oven app's nested JSON error list."""

    def decode(item: Any, depth: int) -> set[str]:
        if item is None or item == "":
            return set()
        if depth > 4:
            return {"unknown"}
        if isinstance(item, list):
            return {code for child in item for code in decode(child, depth + 1)}
        if item in ("ntc1", "ntc2", "ovenOvertemper"):
            return {item}
        if isinstance(item, str):
            try:
                return decode(json.loads(item), depth + 1)
            except ValueError:
                pass
        return {"unknown"}

    return tuple(sorted(decode(value, 0)))
