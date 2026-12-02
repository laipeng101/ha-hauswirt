"""A5 and A7 bread maker contracts from Hauswirt Baking 2.8.40."""

from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from .device import (
    Control,
    ControlError,
    Device,
    JsonObject,
    Profile,
    Reading,
    Request,
    SensorSpec,
    as_bool,
    as_id,
    as_int,
    as_object,
)

A5 = 7
A7 = 65
_STATE = {
    -1: "fault",
    0: "offline",
    1: "sleeping",
    2: "scheduled",
    3: "keeping_warm",
    4: "preheating",
    5: "preheated",
    6: "baking",
    7: "paused",
    8: "finished",
    9: "standby",
    10: "inactive",
    11: "disabled",
    12: "kneading",
    13: "resting",
    14: "stirring",
    15: "proofing",
    16: "automatic_dispensing",
    17: "manual_dispensing",
    18: "adding_yeast",
    19: "manual_operation",
    20: "additional_work",
    21: "configuring",
    22: "operation_error",
    23: "preinfusing",
    24: "extracting",
    25: "hot_water",
}
_ERRORS = {1: "H01", 2: "H02", 16: "U16", 50: "U50", 61: "H61", 62: "H62"}
_CRUST = {0: "standard", 1: "dark", 2: "light", 3: "none"}
_INGREDIENTS = {0: "none", 1: "manual", 2: "automatic"}
_IDLE = frozenset({"sleeping", "standby"})
_PAUSABLE = frozenset(
    {
        "scheduled",
        "baking",
        "kneading",
        "resting",
        "stirring",
        "proofing",
        "automatic_dispensing",
        "adding_yeast",
        "manual_operation",
        "additional_work",
        "configuring",
        "preinfusing",
        "extracting",
        "hot_water",
    }
)
_RESUMABLE = frozenset({"paused", "manual_dispensing"})
_CYCLE = _PAUSABLE | _RESUMABLE | {"preheating", "preheated", "keeping_warm"}
_STOPPABLE = _PAUSABLE | _RESUMABLE | {"keeping_warm", "operation_error"}
_A7_GEAR_MENUS = frozenset({723, 726, 741})


@dataclass(frozen=True, slots=True)
class _TimeRange:
    minimum: int
    maximum: int
    step: int = 1

    def includes(self, value: int) -> bool:
        return (
            self.minimum <= value <= self.maximum
            and (value - self.minimum) % self.step == 0
        )


@dataclass(frozen=True, slots=True)
class _Menu:
    title: str
    duration: int
    crust: int = 3
    ingredients: int = -1
    schedulable: bool = False
    adjustable: _TimeRange | None = None
    appointment: bool = False
    extension: _TimeRange = _TimeRange(5, 30)


_A5_MENUS = {
    701: _Menu("吐司", 240, 0, 0, schedulable=True),
    702: _Menu("快速面包", 120, 0, 0),
    703: _Menu("全麦面包", 300, ingredients=0, schedulable=True),
    704: _Menu("饺子面团", 15),
    705: _Menu("肉松", 100, adjustable=_TimeRange(60, 100, 10), appointment=True),
    706: _Menu("酸奶", 420, adjustable=_TimeRange(60, 720, 30), appointment=True),
    707: _Menu("果干面包", 240, 0, 2, schedulable=True),
    708: _Menu("软式面包", 260, 0, 0, schedulable=True),
    709: _Menu("菠萝面包", 135, ingredients=0),
    710: _Menu("香肠面包", 135, ingredients=0),
    711: _Menu("米饭面包", 260, 0, 0, schedulable=True),
    712: _Menu("红豆面包", 190),
    713: _Menu("杂粮面包", 240, 0, 2, schedulable=True),
    714: _Menu("奶香吐司", 240, 0),
    715: _Menu("面包面团", 60, ingredients=0),
    716: _Menu("披萨面团", 45),
    717: _Menu("蛋糕", 90, 0, extension=_TimeRange(1, 20)),
    718: _Menu("蔬菜蛋糕", 55, extension=_TimeRange(1, 30)),
    719: _Menu("生巧克力", 17, extension=_TimeRange(1, 5)),
    720: _Menu(
        "果酱", 120, adjustable=_TimeRange(90, 150, 5), extension=_TimeRange(10, 30)
    ),
    721: _Menu(
        "红豆馅",
        60,
        adjustable=_TimeRange(60, 100, 5),
        appointment=True,
        extension=_TimeRange(1, 5),
    ),
    722: _Menu("烤地瓜", 90, adjustable=_TimeRange(30, 120, 5), appointment=True),
    723: _Menu(
        "揉面",
        15,
        adjustable=_TimeRange(5, 20),
        appointment=True,
        extension=_TimeRange(10, 30),
    ),
    724: _Menu(
        "发酵一",
        20,
        adjustable=_TimeRange(10, 120, 10),
        appointment=True,
        extension=_TimeRange(10, 30),
    ),
    725: _Menu(
        "发酵二",
        20,
        adjustable=_TimeRange(10, 120, 10),
        appointment=True,
        extension=_TimeRange(10, 30),
    ),
    726: _Menu(
        "烘烤",
        40,
        adjustable=_TimeRange(1, 50),
        appointment=True,
        extension=_TimeRange(1, 50),
    ),
    784: _Menu("冰淇淋", 25),
}

_A7_MENUS = {
    id_: _A5_MENUS[id_]
    for id_ in (702, 704, 706, 707, 708, 711, 713, 716, 717, 719, 720, 721, 722, 784)
}
_A7_MENUS.update(
    {
        703: _Menu("全麦面包", 260, -1, 0, schedulable=True),
        705: _Menu("肉松", 100, adjustable=_TimeRange(80, 100, 10), appointment=True),
        712: _Menu("红豆面包", 190, -1),
        714: _Menu("奶香面包", 240, 0),
        723: _Menu(
            "揉面",
            15,
            adjustable=_TimeRange(1, 30),
            appointment=True,
            extension=_TimeRange(10, 30),
        ),
        726: _Menu(
            "烘烤",
            25,
            adjustable=_TimeRange(1, 50),
            appointment=True,
            extension=_TimeRange(1, 50),
        ),
        727: _Menu("低糖吐司", 240, 0, 0, schedulable=True),
        728: _Menu("大理石面包", 240, 0, 0),
        729: _Menu("面条面团", 240, -1),
        730: _Menu("法国面包", 260, -1, 0, schedulable=True),
        731: _Menu("布里欧修", 260, 0, 0),
        732: _Menu("北海道吐司", 260, 0),
        733: _Menu("巧克力面包", 260, -1, 1),
        734: _Menu("南瓜面包", 260, 0),
        735: _Menu("红薯面包", 170, -1, 1),
        736: _Menu("香浓面包面团", 60, -1, 1),
        737: _Menu("欧式面包面团", 120, -1, 1),
        738: _Menu("8分钟面团", 8),
        739: _Menu("包子面团", 15),
        740: _Menu("月饼饼皮", 8),
        741: _Menu("发酵", 540, adjustable=_TimeRange(5, 1080, 5), appointment=True),
    }
)
BREAD_MENUS: Mapping[int, Mapping[int, _Menu]] = {A5: _A5_MENUS, A7: _A7_MENUS}
MAX_BREAD_PROGRAM_DURATION = max(
    menu.adjustable.maximum
    for menus in BREAD_MENUS.values()
    for menu in menus.values()
    if menu.adjustable is not None
)


def _nonnegative(value: object) -> int | None:
    number = as_int(value)
    return number if number is not None and number >= 0 else None


def _read(product_id: int, data: JsonObject) -> Reading:
    state = _STATE.get(as_int(data.get("workState")))
    error = data.get("errCode")
    error_number = as_int(error)
    if error_number == 0 or error is None or error == "":
        faults = ("unknown",) if state == "fault" else ()
    else:
        faults = (_ERRORS.get(error_number, "unknown"),)

    menu_id = _nonnegative(data.get("menu"))
    menu = BREAD_MENUS[product_id].get(menu_id)
    return Reading(
        status=state,
        online=state != "offline" if state is not None else None,
        values={
            "program": menu.title if menu else None,
            "program_id": menu_id,
            "remaining_time": _nonnegative(data.get("remainingTime")),
            "work_time": _nonnegative(data.get("workTime")),
            "crust": _CRUST.get(as_int(data.get("colorSetting"))),
            "ingredients": _INGREDIENTS.get(as_int(data.get("ingredientSetting"))),
            "extensions_remaining": _nonnegative(data.get("moreNum")),
            "yeast_dispensing": as_bool(data.get("yeastInput")),
            "ingredient_dispensing": as_bool(data.get("sprinkling")),
            "manual_operation": as_bool(data.get("operating")),
        },
        faults=faults,
        raw=data,
    )


def _option(data: JsonObject, key: str, default: int, allowed: range) -> int:
    if key not in data:
        return default
    number = as_int(data[key])
    if number is None or number not in allowed:
        raise ControlError("invalid_parameters")
    return number


def _payload(
    command: int,
    *,
    menu_id: int = 700,
    duration: int = 0,
    crust: int = 0,
    ingredients: int = 0,
    appointment: bool = False,
) -> JsonObject:
    return {
        "wordCmd": command,
        "colorSetting": crust,
        "ingredientSetting": ingredients,
        "appointment": int(appointment),
        "menu": menu_id,
        "workTime": duration,
    }


def _property(device: Device, payload: JsonObject, suffix: str = "") -> Request:
    return Request(f"/bread/{device.id}/property{suffix}", payload)


def _start(device: Device, _reading: Reading, data: JsonObject) -> Request:
    menu_id = as_int(data.get("menu"))
    if menu_id is None:
        raise ControlError("invalid_parameters")
    menu = BREAD_MENUS[device.product_id].get(menu_id)
    if menu is None:
        raise ControlError("invalid_parameters")

    has_gear = device.product_id == A7 and menu_id in _A7_GEAR_MENUS
    gear = _option(data, "gear_level", 1, range(1, 5) if has_gear else range(0))
    knead_gear_four = device.product_id == A7 and menu_id == 723 and gear == 4
    duration = as_int(data.get("duration", 10 if knead_gear_four else menu.duration))
    if duration is None:
        raise ControlError("invalid_parameters")
    if "duration" in data:
        limits = _TimeRange(1, 15) if knead_gear_four else menu.adjustable
        if limits is None or not limits.includes(duration):
            raise ControlError("invalid_parameters")

    appointment = menu.appointment
    if "finish_in" in data:
        finish_in = as_int(data["finish_in"])
        if (
            not menu.schedulable
            or "duration" in data
            or finish_in is None
            or not menu.duration <= finish_in <= 13 * 60
        ):
            raise ControlError("invalid_parameters")
        appointment = True
        duration = finish_in

    crust = _option(
        data, "crust", menu.crust, range(3) if 0 <= menu.crust < 3 else range(0)
    )
    ingredient_options = range(3) if menu.ingredients >= 0 else range(0)
    if device.product_id == A7 and menu_id == 733:
        ingredient_options = range(1, 2)
    ingredients = _option(
        data, "ingredients", max(0, menu.ingredients), ingredient_options
    )
    payload = _payload(
        1,
        menu_id=menu_id,
        duration=duration,
        crust=crust,
        ingredients=ingredients,
        appointment=appointment,
    )
    if device.product_id == A7:
        payload["gearLevel"] = gear
    return _property(device, payload)


def _set_switch(
    command: int, device: Device, _reading: Reading, _data: JsonObject
) -> Request:
    return _property(device, _payload(command))


def _extend(device: Device, reading: Reading, data: JsonObject) -> Request:
    menu_id = as_int(reading.values.get("program_id"))
    menu = BREAD_MENUS[device.product_id].get(menu_id)
    remaining = as_int(reading.values.get("extensions_remaining"))
    if menu is None or remaining is None or remaining < 1:
        raise ControlError("invalid_state")
    duration = as_int(data.get("duration"))
    if duration is None or not menu.extension.includes(duration):
        raise ControlError("invalid_parameters")
    return _property(device, _payload(1, duration=duration))


def _start_custom(device: Device, _reading: Reading, data: JsonObject) -> Request:
    record_id = as_id(data.get("custom_id"))
    custom = as_object(data.get("custom_program"))
    code = as_int(custom.get("code"))
    if (
        record_id is None
        or as_id(custom.get("id")) != record_id
        or code is None
        or not 35 <= code <= 44
        or ("deviceId" in custom and as_id(custom["deviceId"]) != device.id)
    ):
        raise ControlError("invalid_parameters")
    return _property(
        device,
        _payload(1, menu_id=code, crust=3, appointment=True),
        f"/customer/{code}",
    )


_SENSORS = (
    SensorSpec("program"),
    SensorSpec("program_id"),
    SensorSpec("remaining_time", "minutes"),
    SensorSpec("work_time", "minutes"),
    SensorSpec("crust", "enum", tuple(_CRUST.values())),
    SensorSpec("ingredients", "enum", tuple(_INGREDIENTS.values())),
    SensorSpec("extensions_remaining", "count"),
    SensorSpec("yeast_dispensing", "binary"),
    SensorSpec("ingredient_dispensing", "binary"),
    SensorSpec("manual_operation", "binary"),
)
_CONTROLS = {
    "start_bread": Control(_start, _IDLE, heating=True, transition=True, button=False),
    "stop": Control(partial(_set_switch, 0), _STOPPABLE),
    # The shared toggle can resume the device if its state changed outside HA.
    "pause": Control(partial(_set_switch, 1), _PAUSABLE, heating=True, transition=True),
    "resume": Control(
        partial(_set_switch, 1), _RESUMABLE, heating=True, transition=True
    ),
    "finish": Control(partial(_set_switch, 0), frozenset({"finished"})),
    "extend_baking": Control(
        _extend,
        frozenset({"keeping_warm", "finished"}),
        heating=True,
        transition=True,
        button=False,
    ),
}
_A7_CONTROLS = {
    **_CONTROLS,
    "start_custom_bread": Control(
        _start_custom, _IDLE, heating=True, transition=True, button=False
    ),
}

PROFILES = {
    A5: Profile(
        "A5",
        "bread",
        tuple(_STATE.values()),
        partial(_read, A5),
        sensors=_SENSORS,
        controls=_CONTROLS,
        cycle_states=_CYCLE,
        has_faults=True,
    ),
    A7: Profile(
        "A7",
        "bread",
        tuple(_STATE.values()),
        partial(_read, A7),
        sensors=_SENSORS,
        controls=_A7_CONTROLS,
        cycle_states=_CYCLE,
        has_faults=True,
    ),
}
