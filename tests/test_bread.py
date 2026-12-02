"""Contracts shared by A5 and A7 and the cases where they differ."""

import pytest

from custom_components.hauswirt.bread import BREAD_MENUS, PROFILES
from custom_components.hauswirt.device import ControlError, Device, Reading

A5 = Device("device_5", 7, "Bread maker", "A5")
A7 = Device("device_7", 65, "Bread maker", "A7")


def test_bread_reading_uses_flat_fields_and_converts_codes() -> None:
    profile = PROFILES[A7.product_id]
    reading = profile.read(
        {
            "workState": "15",
            "remainingTime": "90",
            "workTime": 180,
            "menu": "727",
            "errCode": "01",
            "colorSetting": 2,
            "ingredientSetting": 1,
            "yeastInput": False,
            "sprinkling": "1",
            "moreNum": 2,
            "bakeParam": {"workState": 0},
        }
    )
    assert profile.endpoint == "bread"
    assert reading.online and reading.status == "proofing"
    assert reading.faults == ("H01",)
    assert reading.values == {
        "program": "低糖吐司",
        "program_id": 727,
        "remaining_time": 90,
        "work_time": 180,
        "crust": "light",
        "ingredients": "manual",
        "extensions_remaining": 2,
        "yeast_dispensing": False,
        "ingredient_dispensing": True,
        "manual_operation": None,
    }
    assert profile.read({"workState": 0}).online is False
    assert profile.read({"workState": 111}).online is None
    assert profile.read({"workState": -1}).faults == ("unknown",)
    assert profile.read({"workState": 9, "errCode": "00"}).faults == ()
    assert profile.read({"workState": 9, "errCode": "invalid"}).faults == ("unknown",)


def test_a5_schedules_completion_by_relative_minute_count() -> None:
    control = PROFILES[A5.product_id].controls["start_bread"]
    assert len(BREAD_MENUS[A5.product_id]) == 27
    assert control.states == {"sleeping", "standby"}
    assert control.heating and control.transition and not control.button
    result = control.build(
        A5, Reading("standby", True), {"menu": 701, "finish_in": 345, "crust": 1}
    )
    assert result.path == "/bread/device_5/property"
    assert result.body == {
        "wordCmd": 1,
        "colorSetting": 1,
        "ingredientSetting": 0,
        "appointment": 1,
        "menu": 701,
        "workTime": 345,
    }
    for value in (239, 781, True):
        with pytest.raises(ControlError, match="invalid_parameters"):
            control.build(
                A5, Reading("standby", True), {"menu": 701, "finish_in": value}
            )


def test_a7_applies_selected_gear_limits_and_menu_specific_settings() -> None:
    control = PROFILES[A7.product_id].controls["start_bread"]
    assert len(BREAD_MENUS[A7.product_id]) == 35
    idle = Reading("standby", True)
    request = control.build(A7, idle, {"menu": 723, "gear_level": 4})
    assert request.body == {
        "wordCmd": 1,
        "colorSetting": 3,
        "ingredientSetting": 0,
        "appointment": 1,
        "menu": 723,
        "workTime": 10,
        "gearLevel": 4,
    }
    for parameters in (
        {"menu": 701},
        {"menu": 723, "gear_level": 4, "duration": 16},
        {"menu": 733, "ingredients": 2},
        {"menu": 741, "duration": 12},
        {"menu": 739, "finish_in": 240},
        {"menu": 727, "duration": 120},
    ):
        with pytest.raises(ControlError, match="invalid_parameters"):
            control.build(A7, idle, parameters)
    assert (
        control.build(A7, idle, {"menu": 741, "duration": 1080}).body["workTime"]
        == 1080
    )


def test_bread_toggle_and_finish_commands_use_different_state_gates() -> None:
    controls = PROFILES[A5.product_id].controls
    pause, resume = controls["pause"], controls["resume"]
    assert "baking" in pause.states and "manual_dispensing" not in pause.states
    assert resume.states == {"paused", "manual_dispensing"}
    assert pause.heating and pause.transition
    assert resume.heating and resume.transition
    paused_command = pause.build(A5, Reading("baking", True), {})
    resumed_command = resume.build(A5, Reading("paused", True), {})
    assert paused_command == resumed_command
    assert resumed_command.body == {
        "wordCmd": 1,
        "colorSetting": 0,
        "ingredientSetting": 0,
        "appointment": 0,
        "menu": 700,
        "workTime": 0,
    }
    finish = controls["finish"]
    assert finish.states == {"finished"} and not finish.heating
    assert finish.build(A5, Reading("finished", True), {}).body["wordCmd"] == 0


def test_extension_uses_current_menu_range_and_device_allowance() -> None:
    control = PROFILES[A7.product_id].controls["extend_baking"]
    assert control.states == {"keeping_warm", "finished"}
    state = PROFILES[A7.product_id].read({"workState": 8, "menu": 719, "moreNum": 1})
    assert control.build(A7, state, {"duration": 5}).body["workTime"] == 5
    with pytest.raises(ControlError, match="invalid_parameters"):
        control.build(A7, state, {"duration": 6})
    with pytest.raises(ControlError, match="invalid_state"):
        control.build(
            A7, Reading("finished", True, {"program_id": 719}), {"duration": 5}
        )


def test_custom_start_requires_catalog_record_for_target_device() -> None:
    assert "start_custom_bread" not in PROFILES[A5.product_id].controls
    control = PROFILES[A7.product_id].controls["start_custom_bread"]
    state = Reading("standby", True)
    parameters = {"custom_id": "12", "custom_program": {"id": 12, "code": 44}}
    request = control.build(A7, state, parameters)
    assert request.path == "/bread/device_7/property/customer/44"
    assert request.body == {
        "wordCmd": 1,
        "colorSetting": 3,
        "ingredientSetting": 0,
        "appointment": 1,
        "menu": 44,
        "workTime": 0,
    }
    for record in (
        {"id": 13, "code": 35},
        {"id": 12, "code": 45},
        {"id": 12, "code": 35, "deviceId": "other"},
    ):
        with pytest.raises(ControlError, match="invalid_parameters"):
            control.build(A7, state, {**parameters, "custom_program": record})
