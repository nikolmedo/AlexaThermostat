"""Climate entity for Alexa thermostats."""

from __future__ import annotations

from datetime import time
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    PRESET_AWAY,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter
import voluptuous as vol

from .api import (
    WEEKDAYS,
    ActivityType,
    AlexaCommandError,
    AlexaError,
    FanMode,
    Operation,
    ScheduleEntry,
    Temperature,
    TemperatureScale,
    ThermostatDevice,
    ThermostatMode,
    ThermostatState,
    WeeklySchedule,
)
from .const import DOMAIN
from .coordinator import AlexaThermostatConfigEntry, AlexaThermostatCoordinator
from .entity import AlexaThermostatEntity
from .schedule import (
    ATTR_ACTIVITY,
    ATTR_DAYS,
    ATTR_FAN_MODE,
    ATTR_HIGH,
    ATTR_LOW,
    ATTR_TIME,
    schedule_days,
    unit_of,
)

PARALLEL_UPDATES = 1

ALEXA_TO_HVAC: dict[ThermostatMode, HVACMode] = {
    ThermostatMode.HEAT: HVACMode.HEAT,
    ThermostatMode.COOL: HVACMode.COOL,
    ThermostatMode.AUTO: HVACMode.HEAT_COOL,
    ThermostatMode.OFF: HVACMode.OFF,
}
HVAC_TO_ALEXA: dict[HVACMode, ThermostatMode] = {
    hvac: alexa for alexa, hvac in ALEXA_TO_HVAC.items()
}
ACTIVITY_TO_PRESET: dict[ActivityType, str] = {
    ActivityType.HOME: PRESET_HOME,
    ActivityType.AWAY: PRESET_AWAY,
    ActivityType.SLEEP: PRESET_SLEEP,
}
PRESET_TO_ACTIVITY = {preset: activity for activity, preset in ACTIVITY_TO_PRESET.items()}
# Stages that mean "not running"; anything else (STAGE_1, STAGE_2, ON) is running.
IDLE_STAGES = frozenset({"OFF", "UNKNOWN"})

SERVICE_GET_SCHEDULE = "get_schedule"
SERVICE_SET_SCHEDULE = "set_schedule"

SCHEDULE_ENTRY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TIME): cv.time,
        vol.Required(ATTR_LOW): vol.Coerce(float),
        vol.Required(ATTR_HIGH): vol.Coerce(float),
        vol.Optional(ATTR_ACTIVITY): vol.In([activity.value.lower() for activity in ActivityType]),
        vol.Optional(ATTR_FAN_MODE): vol.In([mode.value.lower() for mode in FanMode]),
    }
)
SET_SCHEDULE_SCHEMA = {
    vol.Required(ATTR_DAYS): vol.Schema(
        {
            vol.Optional(day.lower()): vol.All(cv.ensure_list, [SCHEDULE_ENTRY_SCHEMA])
            for day in WEEKDAYS
        }
    )
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AlexaThermostatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one climate entity per thermostat."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        AlexaThermostatClimate(coordinator, device) for device in coordinator.devices.values()
    )

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_GET_SCHEDULE,
        None,
        "async_get_schedule",
        supports_response=SupportsResponse.ONLY,
    )
    platform.async_register_entity_service(
        SERVICE_SET_SCHEDULE, SET_SCHEDULE_SCHEMA, "async_set_schedule"
    )


class AlexaThermostatClimate(AlexaThermostatEntity, ClimateEntity):
    """An Alexa thermostat exposed as a Home Assistant climate entity."""

    _attr_name = None
    _attr_precision = PRECISION_TENTHS
    _attr_translation_key = "thermostat"

    def __init__(self, coordinator: AlexaThermostatCoordinator, device: ThermostatDevice) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, device)
        # None until a HEAT, COOL or AUTO mode has been seen (the first poll may be ECO).
        self._last_active_mode: ThermostatMode | None = None
        # A Home/Away/Sleep preset applied from Home Assistant, shown until the
        # schedule moves on or the setpoints change.
        self._applied_preset: tuple[str, ThermostatState] | None = None
        self._remember_active_mode()

        can_change_mode = device.supports(Operation.SET_THERMOSTAT_MODE)
        self._attr_hvac_modes = list(HVAC_TO_ALEXA) if can_change_mode else [HVACMode.HEAT_COOL]
        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        )
        if can_change_mode:
            features |= (
                ClimateEntityFeature.TURN_ON
                | ClimateEntityFeature.TURN_OFF
                | ClimateEntityFeature.PRESET_MODE
            )
        if (state := self._state) is not None and state.schedule_enabled is not None:
            features |= ClimateEntityFeature.PRESET_MODE
        if state is not None and state.has_fan_control:
            features |= ClimateEntityFeature.FAN_MODE
        self._attr_supported_features = features

    @property
    def _scale(self) -> TemperatureScale:
        state = self._state
        return (state.scale if state else None) or TemperatureScale.CELSIUS

    @property
    def preset_modes(self) -> list[str] | None:
        """Return eco when the thermostat accepts it, and the schedule periods."""
        state = self._state
        presets = [PRESET_NONE]
        supported = state.supported_modes if state else None
        if supported is None or ThermostatMode.ECO in supported:
            presets.append(PRESET_ECO)
        if state is not None and state.schedule_enabled is not None:
            presets.extend(ACTIVITY_TO_PRESET.values())
        return presets

    @property
    def fan_modes(self) -> list[str] | None:
        """Return the fan modes the thermostat offers."""
        state = self._state
        if state is None or not state.has_fan_control:
            return None
        return [mode.value.lower() for mode, _ in state.fan_mode_options]

    @property
    def fan_mode(self) -> str | None:
        """Return the fan mode; None until the thermostat has reported one."""
        state = self._state
        return state.fan_mode.value.lower() if state and state.fan_mode else None

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Change the fan mode (on, auto or circulate)."""
        state = self._state
        mode = FanMode(fan_mode.upper())
        if state is None or state.fan_mode_instance is None:
            return
        value = state.fan_mode_value(mode)
        if value is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unsupported_fan_mode",
                translation_placeholders={"fan_mode": fan_mode},
            )
        await self._run(
            self.coordinator.client.async_set_fan_mode(self._device, state.fan_mode_instance, value)
        )
        self.coordinator.apply_optimistic(self._device.endpoint_id, fan_mode=mode)

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return what the HVAC equipment is doing right now."""
        state = self._state
        if state is None:
            return None
        stages = (state.heater_stage, state.aux_heater_stage, state.cooler_stage, state.fan_stage)
        if all(stage is None for stage in stages):
            return None
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if _running(state.heater_stage) or _running(state.aux_heater_stage):
            return HVACAction.HEATING
        if _running(state.cooler_stage):
            return HVACAction.COOLING
        if _running(state.fan_stage):
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    def min_temp(self) -> float:
        """Return the lowest setpoint the thermostat accepts in this mode."""
        state = self._state
        mode = self._alexa_mode
        bounds = None
        if state is not None:
            bounds = state.cooling_bounds if mode == ThermostatMode.COOL else state.heating_bounds
        if bounds is None:
            return super().min_temp
        return self._value(bounds.minimum) or super().min_temp

    @property
    def max_temp(self) -> float:
        """Return the highest setpoint the thermostat accepts in this mode."""
        state = self._state
        mode = self._alexa_mode
        bounds = None
        if state is not None:
            bounds = state.heating_bounds if mode == ThermostatMode.HEAT else state.cooling_bounds
        if bounds is None:
            return super().max_temp
        return self._value(bounds.maximum) or super().max_temp

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the schedule settings next to the thermostat."""
        state = self._state
        if state is None or state.schedule_enabled is None:
            return None
        return {
            "schedule_enabled": state.schedule_enabled,
            "schedule_period": state.activity.value.lower() if state.activity else None,
        }

    @property
    def native_temperature_unit(self) -> str:
        """Return the unit Alexa reports in, Home Assistant converts the rest."""
        if self._scale == TemperatureScale.FAHRENHEIT:
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS

    @property
    def target_temperature_step(self) -> float:
        """Return the setpoint step."""
        return 1.0 if self._scale == TemperatureScale.FAHRENHEIT else 0.5

    @property
    def native_current_temperature(self) -> float | None:
        """Return the measured temperature."""
        return self._value((self._state or ThermostatState()).current_temperature)

    @property
    def current_humidity(self) -> float | None:
        """Return the indoor humidity when the thermostat reports it."""
        return (self._state or ThermostatState()).humidity

    @property
    def native_target_temperature(self) -> float | None:
        """Return the single setpoint (not used in heat/cool mode)."""
        state = self._state
        if state is None or self._alexa_mode == ThermostatMode.AUTO:
            return None
        return self._value(state.target_setpoint)

    @property
    def native_target_temperature_low(self) -> float | None:
        """Return the lower setpoint in heat/cool mode."""
        state = self._state
        if state is None or self._alexa_mode != ThermostatMode.AUTO:
            return None
        return self._value(state.lower_setpoint)

    @property
    def native_target_temperature_high(self) -> float | None:
        """Return the upper setpoint in heat/cool mode."""
        state = self._state
        if state is None or self._alexa_mode != ThermostatMode.AUTO:
            return None
        return self._value(state.upper_setpoint)

    # Home Assistant 2026.12 renamed the temperature properties to native_*. Before
    # 2026.12 it reads the names below; from 2026.12 it reads native_* and, because
    # this class provides them, no longer warns. Drop these once hacs.json requires
    # 2026.12 or later.
    @property
    def temperature_unit(self) -> str:  # type: ignore[override]
        """Return native_temperature_unit for Home Assistant before 2026.12."""
        return self.native_temperature_unit

    @property
    def current_temperature(self) -> float | None:  # type: ignore[override]
        """Return native_current_temperature for Home Assistant before 2026.12."""
        return self.native_current_temperature

    @property
    def target_temperature(self) -> float | None:  # type: ignore[override]
        """Return native_target_temperature for Home Assistant before 2026.12."""
        return self.native_target_temperature

    @property
    def target_temperature_low(self) -> float | None:  # type: ignore[override]
        """Return native_target_temperature_low for Home Assistant before 2026.12."""
        return self.native_target_temperature_low

    @property
    def target_temperature_high(self) -> float | None:  # type: ignore[override]
        """Return native_target_temperature_high for Home Assistant before 2026.12."""
        return self.native_target_temperature_high

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return the current HVAC mode."""
        state = self._state
        if state is None:
            return None
        if state.power_on is False:
            return HVACMode.OFF
        mode = self._alexa_mode
        return ALEXA_TO_HVAC.get(mode) if mode else None

    @property
    def preset_mode(self) -> str | None:
        """Return eco, the preset applied from Home Assistant, or the schedule period."""
        state = self._state
        if state is None:
            return None
        if state.mode == ThermostatMode.ECO:
            return PRESET_ECO
        if self._applied_preset is not None:
            return self._applied_preset[0]
        if state.schedule_enabled and state.activity is not None:
            return ACTIVITY_TO_PRESET[state.activity]
        return PRESET_NONE

    @property
    def _alexa_mode(self) -> ThermostatMode | None:
        """Return the active mode, with ECO reported as the last real mode."""
        state = self._state
        if state is None or state.mode is None:
            return None
        if state.mode == ThermostatMode.ECO:
            return self._last_active_mode
        return state.mode

    def _handle_coordinator_update(self) -> None:
        self._remember_active_mode()
        self._expire_applied_preset()
        super()._handle_coordinator_update()

    def _expire_applied_preset(self) -> None:
        """Forget an applied preset once the schedule or the setpoints move on."""
        if self._applied_preset is None:
            return
        _, applied = self._applied_preset
        state = self._state
        if state is None or any(
            getattr(state, key) != getattr(applied, key)
            for key in ("activity", "target_setpoint", "lower_setpoint", "upper_setpoint", "mode")
        ):
            self._applied_preset = None

    def _remember_active_mode(self) -> None:
        """Track the last real mode so ECO and turn_on can return to it."""
        state = self._state
        if state and state.mode in (ThermostatMode.HEAT, ThermostatMode.COOL, ThermostatMode.AUTO):
            self._last_active_mode = state.mode

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Change the HVAC mode."""
        target = HVAC_TO_ALEXA[hvac_mode]
        client = self.coordinator.client

        if target == ThermostatMode.OFF:
            try:
                await client.async_set_mode(self._device, ThermostatMode.OFF)
            except AlexaCommandError as err:
                # Some thermostats only turn off through the power feature.
                if not self._device.supports(Operation.TURN_OFF):
                    self._raise_ha_error(err)
                await self._run(client.async_turn_off(self._device))
                self.coordinator.apply_optimistic(self._device.endpoint_id, power_on=False)
                return
            except AlexaError as err:
                self._raise_ha_error(err)
            self.coordinator.apply_optimistic(self._device.endpoint_id, mode=ThermostatMode.OFF)
            return

        state = self._state
        if state and state.power_on is False and self._device.supports(Operation.TURN_ON):
            await self._run(client.async_turn_on(self._device))
            # Show the partial success even if the mode change below fails.
            self.coordinator.apply_optimistic(self._device.endpoint_id, power_on=True)
        await self._run(client.async_set_mode(self._device, target))
        self._last_active_mode = target
        self.coordinator.apply_optimistic(self._device.endpoint_id, mode=target)

    async def async_turn_on(self) -> None:
        """Turn the thermostat on in its last active mode.

        With no known previous mode, heat/cool (Alexa AUTO) is used so the
        thermostat decides between heating and cooling.
        """
        mode = self._last_active_mode or ThermostatMode.AUTO
        await self.async_set_hvac_mode(ALEXA_TO_HVAC[mode])

    async def async_turn_off(self) -> None:
        """Turn the thermostat off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Enter or leave ECO mode, or apply a schedule period's temperatures."""
        if preset_mode in PRESET_TO_ACTIVITY:
            await self._apply_schedule_preset(preset_mode)
            return
        state = self._state
        if preset_mode == PRESET_NONE and (state is None or state.mode != ThermostatMode.ECO):
            # Nothing to leave: the schedule periods are not a mode.
            self._applied_preset = None
            self.async_write_ha_state()
            return
        target = ThermostatMode.ECO if preset_mode == PRESET_ECO else self._last_active_mode
        if target is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unknown_previous_mode"
            )
        await self._run(self.coordinator.client.async_set_mode(self._device, target))
        self.coordinator.apply_optimistic(self._device.endpoint_id, mode=target)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set one setpoint, or both in heat/cool mode."""
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        low, high = kwargs.get(ATTR_TARGET_TEMP_LOW), kwargs.get(ATTR_TARGET_TEMP_HIGH)
        temperature = kwargs.get(ATTR_TEMPERATURE)
        has_range = low is not None and high is not None

        # Validate before sending anything, so a bad call never half-applies.
        mode_after = HVAC_TO_ALEXA[hvac_mode] if hvac_mode is not None else self._alexa_mode
        if not has_range and temperature is not None and mode_after == ThermostatMode.AUTO:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="single_setpoint_in_auto"
            )

        if hvac_mode is not None:
            await self.async_set_hvac_mode(hvac_mode)

        client = self.coordinator.client
        if has_range:
            lower, upper = self._temperature(low), self._temperature(high)
            await self._run(client.async_set_temperature_range(self._device, lower, upper))
            self.coordinator.apply_optimistic(
                self._device.endpoint_id, lower_setpoint=lower, upper_setpoint=upper
            )
            return

        if temperature is None:
            return
        target = self._temperature(temperature)
        await self._run(client.async_set_target_temperature(self._device, target))
        self.coordinator.apply_optimistic(self._device.endpoint_id, target_setpoint=target)

    async def _apply_schedule_preset(self, preset_mode: str) -> None:
        """Hold the temperatures the schedule uses for Home, Away or Sleep.

        The Amazon Smart Thermostat has no separate comfort settings: each
        period's temperatures live in the weekly schedule. Like a manual change
        in the Alexa app, the hold lasts until the next scheduled period.
        """
        activity = PRESET_TO_ACTIVITY[preset_mode]
        schedule = await self._schedule()
        comfort = schedule.comfort(activity, dt_util.now().weekday())
        if comfort is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="preset_not_in_schedule",
                translation_placeholders={"preset": preset_mode},
            )
        lower, upper = (self._temperature(t.to(self._scale).value) for t in comfort)
        mode = self._alexa_mode
        client = self.coordinator.client
        endpoint_id = self._device.endpoint_id
        if mode == ThermostatMode.AUTO:
            await self._run(client.async_set_temperature_range(self._device, lower, upper))
            self.coordinator.apply_optimistic(
                endpoint_id, lower_setpoint=lower, upper_setpoint=upper
            )
        elif mode in (ThermostatMode.HEAT, ThermostatMode.COOL):
            target = lower if mode == ThermostatMode.HEAT else upper
            await self._run(client.async_set_target_temperature(self._device, target))
            self.coordinator.apply_optimistic(endpoint_id, target_setpoint=target)
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="preset_needs_active_mode"
            )
        if (state := self._state) is not None:
            self._applied_preset = (preset_mode, state)
        self.async_write_ha_state()

    async def _schedule(self, refresh: bool = False) -> WeeklySchedule:
        """Return the cached schedule, reading it from Alexa when needed."""
        endpoint_id = self._device.endpoint_id
        schedule = self.coordinator.schedules.get(endpoint_id)
        if schedule is not None and not refresh:
            return schedule
        try:
            return await self.coordinator.async_read_schedule(endpoint_id)
        except AlexaError as err:
            self._raise_ha_error(err)

    async def async_get_schedule(self) -> ServiceResponse:
        """Return the weekly schedule, temperatures in Home Assistant's unit."""
        schedule = await self._schedule(refresh=True)
        unit = self.hass.config.units.temperature_unit
        return {
            "temperature_unit": unit,
            "schedule_enabled": self._state.schedule_enabled if self._state else None,
            ATTR_DAYS: schedule_days(schedule, unit),
        }

    async def async_set_schedule(self, days: dict[str, list[dict[str, Any]]]) -> None:
        """Replace the entries of the given weekdays; other days stay as they are."""
        schedule = await self._schedule(refresh=True)
        unit = self.hass.config.units.temperature_unit
        state = self._state
        limit = state.max_schedule_entries if state else None
        for day in WEEKDAYS:
            if (raw_entries := days.get(day.lower())) is None:
                continue
            entries = tuple(_schedule_entry(raw, unit, schedule.scale) for raw in raw_entries)
            starts = [entry.start_minutes for entry in entries]
            if len(set(starts)) != len(starts):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="duplicate_schedule_time",
                    translation_placeholders={"day": day},
                )
            if limit is not None and len(entries) > limit:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="too_many_schedule_entries",
                    translation_placeholders={"day": day, "limit": str(limit)},
                )
            if any(entry.lower > entry.upper for entry in entries):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="schedule_low_above_high",
                    translation_placeholders={"day": day},
                )
            schedule = schedule.with_day(day, entries)
        await self._run(self.coordinator.client.async_set_weekly_schedule(self._device, schedule))
        self.coordinator.store_schedule(self._device.endpoint_id, schedule)

    def _temperature(self, value: float) -> Temperature:
        """Round to the thermostat step; Alexa wants a number, never a string."""
        scale = self._scale
        if scale == TemperatureScale.FAHRENHEIT:
            return Temperature(float(round(value)), scale)
        return Temperature(round(value * 2) / 2, scale)

    def _value(self, reading: Temperature | None) -> float | None:
        if reading is None:
            return None
        return round(reading.to(self._scale).value, 1)


def _running(stage: str | None) -> bool:
    return stage is not None and stage.upper() not in IDLE_STAGES


def _schedule_entry(raw: dict[str, Any], unit: str, scale: TemperatureScale) -> ScheduleEntry:
    """Turn a set_schedule entry into the thermostat's scale and step."""
    start: time = raw[ATTR_TIME]

    def setpoint(value: float) -> float:
        converted = TemperatureConverter.convert(value, unit, unit_of(scale))
        if scale == TemperatureScale.FAHRENHEIT:
            return float(round(converted))
        return round(converted * 2) / 2

    activity = raw.get(ATTR_ACTIVITY)
    fan_mode = raw.get(ATTR_FAN_MODE)
    return ScheduleEntry(
        start_minutes=start.hour * 60 + start.minute,
        lower=setpoint(raw[ATTR_LOW]),
        upper=setpoint(raw[ATTR_HIGH]),
        fan_mode=FanMode(fan_mode.upper()) if fan_mode else None,
        activity=ActivityType(activity.upper()) if activity else None,
    )
