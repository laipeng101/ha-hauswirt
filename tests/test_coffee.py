"""Contract tests for the three coffee machine adapters."""

import pytest

from custom_components.hauswirt.coffee import (
    PROFILES,
    coffee_statistics_request,
    read_coffee_statistics,
    supports_coffee_statistics,
)
from custom_components.hauswirt.device import ControlError, Device


@pytest.fixture
def c5_data():
    return {
        "workState": 9,
        "coffeeTemp": 1,
        "grindState": 4,
        "grindTimeSingle": 8,
        "grindTimeDouble": 10,
        "amountSingleIta": 30,
        "amountDoubleIta": 60,
        "amountSingleAme": 30,
        "amountSingleAmeWater": 150,
        "amountDoubleAme": 60,
        "amountDoubleAmeWater": 240,
        "preSoakingTime": 0,
        "preSoakingWaitingTime": 3,
        "amountWater": 200,
        "milkTemp": 65,
        "steamState": 1,
        "errCode": "01",
    }


@pytest.fixture
def c9_data():
    return {
        "workState": "9",
        "coffeeCount": 0,
        "steamState": "3",
        "coffeeTemp": 95,
        "steamTemp": 125,
        "preSoakingTime": 2,
        "preSoakingWaitingTime": 2,
        "sleepTime": 30,
        "appointmentType": 2,
        "appointmentTimeHour": 0,
        "appointmentTimeMin": 0,
        "errCode": "00",
    }


@pytest.fixture
def c6_data():
    params = {
        "coffeeTemp": "93",
        "steamTemp": "125",
        "steamNTCTemp": "119",
        "priorityMode": "1",
        "powerState": "1",
        "preSoakingTime": 2,
        "preSoakingWaitingTime": 2,
        "coffeeCount": "18",
        "appointmentPowerOnCycle": 0,
        "appointmentPowerOnHour": 6,
        "appointmentPowerOnMin": 30,
        "appointmentPowerOnCustomDays": 0,
        "appointmentPowerOnSwitch": True,
        "appointmentPowerOffCycle": 1,
        "appointmentPowerOffHour": 18,
        "appointmentPowerOffMin": 45,
        "appointmentPowerOffCustomDays": 0,
        "appointmentPowerOffSwitch": 1,
    }
    return {
        "workState": 9,
        "sleepTime": 4,
        "errCode": 0,
        "coffeeTemp": 90,
        "sence": "家用",
        "param": [{"name": key, "value": value} for key, value in params.items()],
    }


def _command(model, action, snapshot, **params):
    profile = PROFILES[model]
    device = Device("123", model, profile.name, profile.name)
    return profile.controls[action].build(device, profile.read(snapshot), params)


def test_c5_status_and_settings_payload(c5_data):
    profile = PROFILES[9]
    reading = profile.read(c5_data)
    assert reading.status == "standby"
    assert reading.online is True
    assert reading.values["coffee_temperature_level"] == 2
    assert reading.values["grinder_status"] == "motor_jammed"
    assert reading.values["steam_status"] == "running"
    assert reading.values["preinfusion_seconds"] == 0
    assert reading.faults == ("H01",)

    request = _command(
        9,
        "set_coffee_settings",
        c5_data,
        coffee_temperature_level=4,
        americano_single_water_ml=125,
    )
    assert request.path == "/coffee/123/property"
    assert request.method == "POST"
    assert request.body == {
        "mode": 15,
        "coffeeTemp": 3,
        "grindTimeSingle": 8,
        "grindTimeDouble": 10,
        "amountSingleIta": 30,
        "amountDoubleIta": 60,
        "amountSingleAme": 30,
        "amountSingleAmeWater": 125,
        "amountDoubleAme": 60,
        "amountDoubleAmeWater": 240,
        "preSoakingTime": 0,
        "preSoakingWaitingTime": 3,
        "amountWater": 200,
        "milkTemp": 65,
    }


@pytest.mark.parametrize(
    ("model", "fixture_name", "params"),
    [
        (9, "c5_data", {}),
        (9, "c5_data", {"coffee_temperature_level": 0}),
        (9, "c5_data", {"hot_water_ml": 105}),
        (9, "c5_data", {"steam_target_temperature": 120}),
        (11, "c9_data", {"coffee_temperature": 106}),
        (11, "c9_data", {"sleep_minutes": 35}),
        (11, "c9_data", {"preinfusion_wait_seconds": True}),
        (85, "c6_data", {"coffee_temperature": 94}),
        (85, "c6_data", {"preinfusion_wait_seconds": 3}),
    ],
)
def test_model_settings_validate_range_and_capabilities(
    request, model, fixture_name, params
):
    with pytest.raises(ControlError, match="invalid_parameters"):
        _command(
            model,
            "set_coffee_settings",
            request.getfixturevalue(fixture_name),
            **params,
        )


@pytest.mark.parametrize("field", ["grindTimeDouble", "preSoakingWaitingTime"])
def test_c5_missing_full_write_field_requires_snapshot(c5_data, field):
    c5_data.pop(field)
    with pytest.raises(ControlError, match="invalid_state"):
        _command(9, "set_coffee_settings", c5_data, milk_target_temperature=67)


def test_c9_reported_steam_and_command_polarity(c9_data):
    profile = PROFILES[11]
    reading = profile.read(c9_data)
    assert reading.values["steam_heater_enabled"] is True
    assert reading.values["steam_status"] == "standby"
    assert reading.values["preheat_schedule_time"] == "00:00"

    turn_on = _command(11, "steam_heater_on", c9_data)
    turn_off = _command(11, "steam_heater_off", c9_data)
    assert turn_on.body["mode"] == 1115
    assert turn_on.body["steamState"] == 0
    assert turn_off.body["steamState"] == 1
    assert turn_off.body["appointmentTimeHour"] == 0
    assert turn_off.body["appointmentTimeMin"] == 0
    assert profile.controls["steam_heater_on"].heating
    assert profile.controls["steam_heater_on"].transition
    assert profile.controls["steam_heater_on"].transition_key == "steam_heater_enabled"


def test_c9_lists_the_reported_coffee_count(c9_data):
    profile = PROFILES[11]
    assert any(
        spec.key == "coffee_count" and spec.kind == "count" for spec in profile.sensors
    )
    assert profile.read(c9_data).values["coffee_count"] == 0
    c9_data["coffeeCount"] = "18"
    assert profile.read(c9_data).values["coffee_count"] == 18


def test_c9_schedule_uses_app_neutral_steam_flag(c9_data):
    command = _command(
        11, "set_coffee_preheat", c9_data, repeat="once", hour=7, minute=5
    )
    assert command.body["coffeeSwitch"] == 3
    assert command.body["steamState"] == 3
    assert command.body["appointmentType"] == 1
    assert command.body["appointmentTimeHour"] == 7
    assert command.body["appointmentTimeMin"] == 5
    with pytest.raises(ControlError, match="invalid_parameters"):
        _command(11, "set_coffee_preheat", c9_data, repeat="daily", hour=7)


def test_c9_cancelling_preheat_keeps_the_reported_time(c9_data):
    c9_data.update(appointmentTimeHour=6, appointmentTimeMin=45)
    cancel = _command(11, "set_coffee_preheat", c9_data, repeat="off")
    assert cancel.body["appointmentType"] == 0
    assert cancel.body["appointmentTimeHour"] == 6
    assert cancel.body["appointmentTimeMin"] == 45


@pytest.mark.parametrize("hour, minute", [(None, 45), (6, None), (24, 45), (6, 60)])
def test_c9_cancelling_preheat_omits_incomplete_or_invalid_time(c9_data, hour, minute):
    c9_data.update(appointmentTimeHour=hour, appointmentTimeMin=minute)
    cancel = _command(11, "set_coffee_preheat", c9_data, repeat="off")
    assert cancel.body["appointmentType"] == 0
    assert "appointmentTimeHour" not in cancel.body
    assert "appointmentTimeMin" not in cancel.body


def test_c9_cancelling_preheat_accepts_an_explicit_time(c9_data):
    cancel = _command(
        11, "set_coffee_preheat", c9_data, repeat="off", hour=9, minute=15
    )
    assert cancel.body["appointmentType"] == 0
    assert cancel.body["appointmentTimeHour"] == 9
    assert cancel.body["appointmentTimeMin"] == 15


@pytest.mark.parametrize("model", (9, 11))
def test_coffee_statistics_requests_use_the_app_endpoints(model):
    device = Device("123", model, "Coffee machine", PROFILES[model].name)
    assert supports_coffee_statistics(device)
    assert coffee_statistics_request(device, "2024-02") == (
        "/coffee/123/record",
        "/coffee/123/log",
        {"month": "202402"},
    )


@pytest.mark.parametrize(
    "model, month", [(85, "2024-02"), (9, "2024-13"), (9, "202402")]
)
def test_coffee_statistics_rejects_unsupported_models_and_invalid_months(model, month):
    device = Device("123", model, "Coffee machine", PROFILES[model].name)
    with pytest.raises(ControlError, match="invalid_parameters"):
        coffee_statistics_request(device, month)


def test_coffee_statistics_include_only_reported_counts_and_marked_dates():
    result = read_coffee_statistics(
        {
            "steamCount": "6",
            "grindSingle": 2,
            "grindDouble": 3,
            "extractSingleAme": 4,
            "extractDoubleAme": 5,
            "extractSingleIta": 6,
            "extractDoubleIta": 7,
            "extractWater": 0,
            "deviceId": "123",
        },
        [
            "2024-02-29",
            "2024-02-30",
            "2024-03-01",
            "2024-02-02",
            "2024-02-02",
            "2024-02-03T06:30:00",
            {"date": "2024-02-14", "deviceId": "123"},
        ],
        "2024-02",
    )
    assert result == {
        "month": "2024-02",
        "counts": {
            "steam_count": 6,
            "grind_single_count": 2,
            "grind_double_count": 3,
            "americano_single_count": 4,
            "americano_double_count": 5,
            "espresso_single_count": 6,
            "espresso_double_count": 7,
            "hot_water_count": 0,
            "grind_count": 5,
            "extraction_count": 22,
        },
        "dates": ["2024-02-02", "2024-02-29"],
    }


def test_coffee_statistics_omit_missing_counts_and_incomplete_totals():
    result = read_coffee_statistics(
        {"grindSingle": 2, "grindDouble": True, "extractSingleIta": -1}, [], "2024-02"
    )
    assert result == {
        "month": "2024-02",
        "counts": {"grind_single_count": 2},
        "dates": [],
    }


def test_c6_snapshot_prefers_nested_params_and_keeps_reported_temperature(c6_data):
    profile = PROFILES[85]
    reading = profile.read(c6_data)
    assert reading.values["coffee_temperature"] == 93
    assert reading.values["steam_target_temperature"] == 125
    assert reading.values["steam_temperature"] == 119
    assert reading.values["coffee_count"] == 18
    assert reading.values["sleep_minutes"] == 60
    assert reading.values["coffee_boiler_status"] == "off"
    assert reading.values["steam_boiler_status"] == "ready"
    assert reading.values["power_on_schedule_time"] == "06:30"
    assert reading.values["power_off_schedule_time"] == "18:45"
    assert reading.values["power_off_schedule_enabled"] is True

    on = _command(85, "coffee_power_on", c6_data)
    off = _command(85, "coffee_power_off", c6_data)
    assert on.body["mode"] == 1101
    assert on.body["powerState"] == 1
    assert off.body["powerState"] == 0
    assert off.body["coffeeTemp"] == 93
    assert off.body["sleepTime"] == 4
    assert off.body["scene"] == "家用"
    assert type(off.body["appointmentPowerOnSwitch"]) is int
    assert profile.controls["coffee_power_on"].heating
    assert profile.controls["coffee_power_on"].transition_key == "coffee_power"
    assert profile.controls["coffee_power_off"].states == {"standby"}


def test_c6_requires_reported_scene_to_write_settings(c6_data):
    del c6_data["sence"]
    with pytest.raises(ControlError, match="invalid_state"):
        _command(85, "set_coffee_settings", c6_data, coffee_temperature=90)


@pytest.mark.parametrize(
    ("model", "fixture_name", "minutes", "wire_value"),
    [
        (11, "c9_data", 120, 120),
        (85, "c6_data", 0, 0),
        (85, "c6_data", 30, 1),
        (85, "c6_data", 120, 10),
        (85, "c6_data", 180, 16),
    ],
)
def test_coffee_standby_time_round_trip_uses_model_encoding(
    request, model, fixture_name, minutes, wire_value
):
    raw = request.getfixturevalue(fixture_name)
    command = _command(model, "set_coffee_settings", raw, sleep_minutes=minutes)
    assert command.body["sleepTime"] == wire_value
    raw["sleepTime"] = wire_value
    assert PROFILES[model].read(raw).values["sleep_minutes"] == minutes


def test_c6_unknown_standby_index_does_not_become_a_minutes_value(c6_data):
    c6_data["sleepTime"] = 30
    assert "sleep_minutes" not in PROFILES[85].read(c6_data).values


def test_c6_schedule_write_keeps_the_other_timer(c6_data):
    request = _command(
        85,
        "set_coffee_power_schedule",
        c6_data,
        power="on",
        repeat="custom",
        hour=5,
        minute=50,
        days_mask=65,
    )
    assert request.body["appointmentPowerOnCycle"] == 3
    assert request.body["appointmentPowerOnHour"] == 5
    assert request.body["appointmentPowerOnMin"] == 50
    assert request.body["appointmentPowerOnCustomDays"] == 65
    assert request.body["appointmentPowerOnSwitch"] == 1
    assert request.body["appointmentPowerOffCycle"] == 1
    assert request.body["appointmentPowerOffMin"] == 45
    assert request.body["appointmentPowerOffSwitch"] == 1

    delete_command = _command(85, "clear_coffee_power_schedule", c6_data, power="off")
    assert delete_command.body["appointmentPowerOffCycle"] == 5
    assert delete_command.body["appointmentPowerOffSwitch"] == 0
    assert delete_command.body["appointmentPowerOnCycle"] == 0
    assert delete_command.body["appointmentPowerOnSwitch"] == 1


def test_c6_cannot_enable_unscheduled_timer_or_send_partial_active_timer(c6_data):
    for field in c6_data["param"]:
        if field["name"] == "appointmentPowerOnCycle":
            field["value"] = 5
        if field["name"] == "appointmentPowerOnSwitch":
            field["value"] = 0
    with pytest.raises(ControlError, match="invalid_state"):
        _command(85, "power_on_schedule_enable", c6_data)
    with pytest.raises(ControlError, match="invalid_parameters"):
        _command(
            85,
            "set_coffee_power_schedule",
            c6_data,
            power="on",
            repeat="custom",
            hour=5,
            minute=0,
        )
    c6_data["param"] = [
        field for field in c6_data["param"] if field["name"] != "appointmentPowerOffMin"
    ]
    with pytest.raises(ControlError, match="invalid_state"):
        _command(85, "set_coffee_settings", c6_data, coffee_temperature=90)


def test_c6_existing_power_on_timer_requires_heating_permission(c6_data):
    enable = PROFILES[85].controls["power_on_schedule_enable"]
    assert enable.heating
    for field in c6_data["param"]:
        if field["name"] == "appointmentPowerOnSwitch":
            field["value"] = False
    command = _command(85, "power_on_schedule_enable", c6_data)
    assert command.confirmation_group == "appointmentPowerOnSwitch"
    assert command.body["appointmentPowerOnSwitch"] == 1
    assert command.body["appointmentPowerOnHour"] == 6
    assert command.body["appointmentPowerOnMin"] == 30
