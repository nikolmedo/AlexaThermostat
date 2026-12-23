"""Tests for the schedule, preset, HVAC action and display entities."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

from homeassistant.components.climate import (
    ATTR_FAN_MODE,
    ATTR_FAN_MODES,
    ATTR_HVAC_ACTION,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_PRESET_MODE,
    ATTR_PRESET_MODES,
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_AWAY,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_PRESET_MODE,
    HVACAction,
)
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)

from custom_components.alexa_thermostat.api import (
    ActivityType,
    FanMode,
    ScheduleEntry,
    Temperature,
    TemperatureScale,
    ThermostatMode,
)
from custom_components.alexa_thermostat.api.parser import parse_thermostat_state
from custom_components.alexa_thermostat.const import DOMAIN

from .conftest import load_fixture

CLIMATE = "climate.living_room_thermostat"
F = TemperatureScale.FAHRENHEIT
SMART_STATE = parse_thermostat_state(load_fixture("state_smart_thermostat.json"))


@pytest.fixture
async def setup_smart(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_auth: MagicMock,
    mock_client: MagicMock,
) -> MagicMock:
    """Set up the integration with an Amazon Smart Thermostat that heats right now."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_client.async_get_state.return_value = replace(SMART_STATE, heater_stage="STAGE_1")
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_client


async def _preset(hass: HomeAssistant, preset: str) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: CLIMATE, ATTR_PRESET_MODE: preset},
        blocking=True,
    )


async def test_climate_extras(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """HVAC action, bounds and schedule presets come from the thermostat."""
    state = hass.states.get(CLIMATE)

    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.HEATING
    assert state.attributes[ATTR_MIN_TEMP] == 40
    assert state.attributes[ATTR_MAX_TEMP] == 87
    # ECO is not in the thermostat's supported modes, so no eco preset.
    assert state.attributes[ATTR_PRESET_MODES] == [
        PRESET_NONE,
        PRESET_HOME,
        PRESET_AWAY,
        PRESET_SLEEP,
    ]
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_HOME
    assert state.attributes["schedule_period"] == "home"


async def test_idle_when_no_stage_runs(
    hass: HomeAssistant, setup_smart: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """All stages OFF means idle."""
    setup_smart.async_get_state.return_value = SMART_STATE
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(CLIMATE).attributes[ATTR_HVAC_ACTION] == HVACAction.IDLE


async def test_sleep_preset_applies_schedule_temperature(
    hass: HomeAssistant, setup_smart: MagicMock
) -> None:
    """In HEAT mode the sleep preset holds the schedule's sleep low temperature."""
    await _preset(hass, PRESET_SLEEP)

    setup_smart.async_set_target_temperature.assert_awaited_once()
    assert setup_smart.async_set_target_temperature.await_args.args[1] == Temperature(55.0, F)
    state = hass.states.get(CLIMATE)
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_SLEEP
    assert state.attributes["temperature"] == 55


async def test_preset_missing_from_schedule(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """The fixture schedule has no away period."""
    with pytest.raises(ServiceValidationError) as err:
        await _preset(hass, PRESET_AWAY)
    assert err.value.translation_key == "preset_not_in_schedule"
    setup_smart.async_set_target_temperature.assert_not_awaited()


async def test_preset_in_heat_cool_sets_range(
    hass: HomeAssistant, setup_smart: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """In heat/cool both schedule setpoints are applied."""
    setup_smart.async_get_state.return_value = replace(SMART_STATE, mode=ThermostatMode.AUTO)
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    await _preset(hass, PRESET_HOME)

    lower, upper = setup_smart.async_set_temperature_range.await_args.args[1:]
    assert (lower, upper) == (Temperature(68.0, F), Temperature(80.0, F))


async def test_schedule_switches(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """The schedule switch reflects and changes scheduleEnabled."""
    entity_id = "switch.living_room_thermostat_schedule"
    assert hass.states.get(entity_id).state == STATE_ON
    assert hass.states.get("switch.living_room_thermostat_adaptive_recovery").state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )

    setup_smart.async_set_schedule_enabled.assert_awaited_once()
    assert setup_smart.async_set_schedule_enabled.await_args.args[1] is False
    assert hass.states.get(entity_id).state == "off"


async def test_brightness_numbers(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """Display brightness levels are numbers with the reported range."""
    active = hass.states.get("number.living_room_thermostat_display_brightness")
    idle = hass.states.get("number.living_room_thermostat_idle_display_brightness")
    assert float(active.state) == 1
    assert (active.attributes["min"], active.attributes["max"]) == (1, 5)
    assert float(idle.state) == 3

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: idle.entity_id, ATTR_VALUE: 0},
        blocking=True,
    )

    setting, value = setup_smart.async_set_range_value.await_args.args[1:]
    assert (setting.instance, value) == ("2", 0)
    assert float(hass.states.get(idle.entity_id).state) == 0


async def test_schedule_period_sensor(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """The sensor shows the last schedule period."""
    assert hass.states.get("sensor.living_room_thermostat_schedule_period").state == "home"


async def test_get_schedule(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """get_schedule returns every weekday in Home Assistant's unit."""
    response = await hass.services.async_call(
        DOMAIN, "get_schedule", {ATTR_ENTITY_ID: CLIMATE}, blocking=True, return_response=True
    )

    schedule = response[CLIMATE]
    assert schedule["temperature_unit"] == "°F"
    assert schedule["days"]["monday"][0] == {
        "time": "07:00",
        "low": 68.0,
        "high": 80.0,
        "activity": "home",
        "fan_mode": "auto",
    }
    assert set(schedule["days"]) == {
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    }


async def test_set_schedule_replaces_only_given_days(
    hass: HomeAssistant, setup_smart: MagicMock
) -> None:
    """Days left out keep their entries."""
    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {
            ATTR_ENTITY_ID: CLIMATE,
            "days": {
                "monday": [
                    {"time": "22:30", "low": 60, "high": 80, "activity": "sleep"},
                    {"time": "06:30", "low": 69.4, "high": 78, "activity": "home"},
                ]
            },
        },
        blocking=True,
    )

    schedule = setup_smart.async_set_weekly_schedule.await_args.args[1]
    assert schedule.day("Monday") == (
        ScheduleEntry(390, 69.0, 78.0, None, ActivityType.HOME),
        ScheduleEntry(1350, 60.0, 80.0, None, ActivityType.SLEEP),
    )
    assert schedule.day("Tuesday")[0] == ScheduleEntry(
        420, 68.0, 80.0, FanMode.AUTO, ActivityType.HOME
    )


@pytest.mark.parametrize(
    ("entries", "key"),
    [
        (
            [{"time": "07:00", "low": 60, "high": 80}, {"time": "07:00", "low": 61, "high": 80}],
            "duplicate_schedule_time",
        ),
        ([{"time": "07:00", "low": 81, "high": 80}], "schedule_low_above_high"),
        (
            [{"time": f"0{hour}:00", "low": 60, "high": 80} for hour in range(8)],
            "too_many_schedule_entries",
        ),
    ],
)
async def test_set_schedule_validation(
    hass: HomeAssistant, setup_smart: MagicMock, entries: list[dict], key: str
) -> None:
    """Invalid days are refused before anything is sent."""
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {ATTR_ENTITY_ID: CLIMATE, "days": {"friday": entries}},
            blocking=True,
        )
    assert err.value.translation_key == key
    setup_smart.async_set_weekly_schedule.assert_not_awaited()


async def test_no_fan_mode_without_fan_wire(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """The fixture thermostat has no fan stage (no G wire), so no fan modes."""
    assert ATTR_FAN_MODES not in hass.states.get(CLIMATE).attributes


async def test_fan_mode(
    hass: HomeAssistant, setup_smart: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Fan modes come from the mode feature; setting one sends its option value."""
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    setup_smart.async_get_state.return_value = replace(SMART_STATE, fan_stages=1)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(CLIMATE)
    assert state.attributes[ATTR_FAN_MODES] == ["on", "auto", "circulate"]
    assert state.attributes[ATTR_FAN_MODE] is None

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_FAN_MODE,
        {ATTR_ENTITY_ID: CLIMATE, ATTR_FAN_MODE: "circulate"},
        blocking=True,
    )

    setup_smart.async_set_fan_mode.assert_awaited_once()
    assert setup_smart.async_set_fan_mode.await_args.args[1:] == ("5", "3")
    assert hass.states.get(CLIMATE).attributes[ATTR_FAN_MODE] == "circulate"


VACATION = "switch.living_room_thermostat_vacation"
VACATION_HEAT = "number.living_room_thermostat_vacation_heat_temperature"


async def test_vacation_pauses_schedule_and_holds_temperature(
    hass: HomeAssistant, setup_smart: MagicMock
) -> None:
    """Vacation on: schedule off, then the vacation heat temperature in HEAT mode."""
    assert hass.states.get(VACATION).state == "off"
    assert float(hass.states.get(VACATION_HEAT).state) == 50  # default, Fahrenheit

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: VACATION_HEAT, ATTR_VALUE: 45},
        blocking=True,
    )
    # Not on vacation yet: only stored.
    setup_smart.async_set_target_temperature.assert_not_awaited()

    await hass.services.async_call(
        SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: VACATION}, blocking=True
    )

    assert setup_smart.async_set_schedule_enabled.await_args.args[1] is False
    assert setup_smart.async_set_target_temperature.await_args.args[1] == Temperature(45.0, F)
    assert hass.states.get(VACATION).state == STATE_ON
    assert hass.states.get("switch.living_room_thermostat_schedule").state == "off"

    # Changing the temperature during a vacation applies it right away.
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: VACATION_HEAT, ATTR_VALUE: 48},
        blocking=True,
    )
    assert setup_smart.async_set_target_temperature.await_args.args[1] == Temperature(48.0, F)

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: VACATION}, blocking=True
    )
    # Unlike the Alexa app, ending the vacation resumes the schedule.
    assert setup_smart.async_set_schedule_enabled.await_args.args[1] is True
    assert hass.states.get(VACATION).state == "off"


async def test_vacation_in_heat_cool_holds_both(
    hass: HomeAssistant, setup_smart: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """In heat/cool the heat and cool vacation temperatures form the range."""
    setup_smart.async_get_state.return_value = replace(SMART_STATE, mode=ThermostatMode.AUTO)
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    await hass.services.async_call(
        SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: VACATION}, blocking=True
    )

    assert setup_smart.async_set_temperature_range.await_args.args[1:] == (
        Temperature(50.0, F),
        Temperature(85.0, F),
    )


async def test_vacation_ends_when_schedule_resumes_elsewhere(
    hass: HomeAssistant, setup_smart: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Turning the schedule back on in the Alexa app ends a vacation started here."""
    setup_smart.async_get_state.return_value = replace(SMART_STATE, schedule_enabled=False)
    await hass.services.async_call(
        SWITCH_DOMAIN, "turn_on", {ATTR_ENTITY_ID: VACATION}, blocking=True
    )
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(VACATION).state == STATE_ON

    setup_smart.async_get_state.return_value = SMART_STATE
    mock_config_entry.runtime_data.coordinator._pending.clear()
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(VACATION).state == "off"


async def test_vacation_settings_restored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_auth: MagicMock,
    mock_client: MagicMock,
) -> None:
    """The vacation temperature and a running vacation survive a restart."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    mock_client.async_get_state.return_value = replace(SMART_STATE, schedule_enabled=False)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (State(VACATION, STATE_ON), {}),
            (
                State(VACATION_HEAT, "47"),
                {
                    "native_value": 47.0,
                    "native_unit_of_measurement": "°F",
                    "native_min_value": 40.0,
                    "native_max_value": 87.0,
                    "native_step": 1.0,
                },
            ),
        ],
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(VACATION).state == STATE_ON
    assert float(hass.states.get(VACATION_HEAT).state) == 47


async def test_schedule_switch_shows_schedule(hass: HomeAssistant, setup_smart: MagicMock) -> None:
    """The Schedule switch carries the weekly schedule for dashboards, and follows edits."""
    entity_id = "switch.living_room_thermostat_schedule"
    attributes = hass.states.get(entity_id).attributes
    assert attributes["temperature_unit"] == "°F"
    assert attributes["days"]["saturday"][1] == {
        "time": "22:00",
        "low": 55.0,
        "high": 80.0,
        "activity": "sleep",
        "fan_mode": "auto",
    }
    # Only the Schedule switch shows it.
    assert (
        "days" not in hass.states.get("switch.living_room_thermostat_adaptive_recovery").attributes
    )

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {ATTR_ENTITY_ID: CLIMATE, "days": {"saturday": [{"time": "09:00", "low": 66, "high": 79}]}},
        blocking=True,
    )
    await hass.async_block_till_done()

    saturday = hass.states.get(entity_id).attributes["days"]["saturday"]
    assert saturday == [
        {"time": "09:00", "low": 66.0, "high": 79.0, "activity": None, "fan_mode": None}
    ]
