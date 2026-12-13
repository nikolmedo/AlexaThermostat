"""Data models for Alexa thermostat endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum


class TemperatureScale(StrEnum):
    """Temperature scales reported by Alexa."""

    CELSIUS = "CELSIUS"
    FAHRENHEIT = "FAHRENHEIT"
    KELVIN = "KELVIN"


class ThermostatMode(StrEnum):
    """Thermostat modes used by the Alexa ThermostatController."""

    HEAT = "HEAT"
    COOL = "COOL"
    AUTO = "AUTO"
    ECO = "ECO"
    OFF = "OFF"


class ActivityType(StrEnum):
    """Schedule periods of the Amazon Smart Thermostat."""

    HOME = "HOME"
    AWAY = "AWAY"
    SLEEP = "SLEEP"


class FanMode(StrEnum):
    """Fan settings a schedule entry can carry."""

    ON = "ON"
    AUTO = "AUTO"
    CIRCULATE = "CIRCULATE"


class Operation(StrEnum):
    """Feature operations the client knows how to send."""

    SET_TARGET_SETPOINT = "setTargetSetpoint"
    SET_THERMOSTAT_MODE = "setThermostatMode"
    TURN_ON = "turnOn"
    TURN_OFF = "turnOff"
    GET_WEEKLY_SCHEDULE = "getWeeklySchedule"
    SET_WEEKLY_SCHEDULE = "setWeeklySchedule"
    SET_SCHEDULE_STATE = "setScheduleState"
    SET_ADAPTIVE_RECOVERY = "setAdaptiveRecovery"
    SET_RANGE_VALUE = "setRangeValue"
    SET_MODE = "setMode"


WEEKDAYS: tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
MINUTES_PER_DAY = 24 * 60


@dataclass(frozen=True, slots=True)
class Temperature:
    """A temperature value with the scale Alexa reported it in."""

    value: float
    scale: TemperatureScale

    def to(self, scale: TemperatureScale) -> Temperature:
        """Return this temperature converted to another scale."""
        if scale == self.scale:
            return self
        celsius = _to_celsius(self.value, self.scale)
        return Temperature(_from_celsius(celsius, scale), scale)


def _to_celsius(value: float, scale: TemperatureScale) -> float:
    if scale == TemperatureScale.FAHRENHEIT:
        return (value - 32) / 1.8
    if scale == TemperatureScale.KELVIN:
        return value - 273.15
    return value


def _from_celsius(value: float, scale: TemperatureScale) -> float:
    if scale == TemperatureScale.FAHRENHEIT:
        return value * 1.8 + 32
    if scale == TemperatureScale.KELVIN:
        return value + 273.15
    return value


@dataclass(frozen=True, slots=True)
class ThermostatDevice:
    """A thermostat endpoint discovered on the Alexa account."""

    endpoint_id: str
    name: str
    operations: frozenset[str]
    manufacturer: str | None = None
    model: str | None = None
    serial_number: str | None = None

    def supports(self, operation: Operation) -> bool:
        """Return True when the endpoint advertises an operation."""
        return operation.value in self.operations


@dataclass(frozen=True, slots=True)
class RangeSetting:
    """A numeric device setting exposed as a generic Alexa "range" feature."""

    instance: str
    value: float
    minimum: float
    maximum: float
    step: float = 1.0


@dataclass(frozen=True, slots=True)
class TemperatureBounds:
    """The lowest and highest setpoint the thermostat accepts."""

    minimum: Temperature
    maximum: Temperature


@dataclass(frozen=True, slots=True)
class ScheduleEntry:
    """One schedule period: it starts at a time and lasts until the next entry.

    Setpoints are plain numbers in the schedule's temperature scale.
    """

    start_minutes: int
    lower: float
    upper: float
    fan_mode: FanMode | None = None
    activity: ActivityType | None = None


@dataclass(frozen=True, slots=True)
class WeeklySchedule:
    """The weekly schedule of a thermostat, Monday first."""

    scale: TemperatureScale
    days: tuple[tuple[ScheduleEntry, ...], ...]

    def __post_init__(self) -> None:
        """Check there is one list of entries per weekday."""
        if len(self.days) != len(WEEKDAYS):
            raise ValueError("A weekly schedule needs exactly seven days")

    def day(self, weekday: str) -> tuple[ScheduleEntry, ...]:
        """Return the entries of a weekday ("Monday" ... "Sunday")."""
        return self.days[WEEKDAYS.index(weekday)]

    def with_day(self, weekday: str, entries: tuple[ScheduleEntry, ...]) -> WeeklySchedule:
        """Return a copy with one weekday replaced."""
        index = WEEKDAYS.index(weekday)
        days = list(self.days)
        days[index] = tuple(sorted(entries, key=lambda entry: entry.start_minutes))
        return WeeklySchedule(self.scale, tuple(days))

    def comfort(
        self, activity: ActivityType, weekday_index: int = 0
    ) -> tuple[Temperature, Temperature] | None:
        """Return the (lower, upper) setpoints the schedule uses for an activity.

        The search starts on ``weekday_index`` (0 = Monday) so today's entry
        wins when the same activity has different temperatures across days.
        """
        for offset in range(len(WEEKDAYS)):
            for entry in self.days[(weekday_index + offset) % len(WEEKDAYS)]:
                if entry.activity == activity:
                    return (
                        Temperature(entry.lower, self.scale),
                        Temperature(entry.upper, self.scale),
                    )
        return None


@dataclass(frozen=True, slots=True)
class ThermostatState:
    """The state of one thermostat as read from Alexa."""

    current_temperature: Temperature | None = None
    target_setpoint: Temperature | None = None
    lower_setpoint: Temperature | None = None
    upper_setpoint: Temperature | None = None
    mode: ThermostatMode | None = None
    power_on: bool | None = None
    humidity: float | None = None
    raw_mode: str | None = field(default=None, compare=False)
    # HVAC stages as Alexa reports them (STAGE_1, STAGE_2, ON, OFF, ...).
    heater_stage: str | None = None
    aux_heater_stage: str | None = None
    cooler_stage: str | None = None
    fan_stage: str | None = None
    schedule_enabled: bool | None = None
    adaptive_recovery_enabled: bool | None = None
    activity: ActivityType | None = None
    max_schedule_entries: int | None = None
    # Modes the thermostat accepts; None when Alexa does not say.
    supported_modes: frozenset[ThermostatMode] | None = None
    heating_bounds: TemperatureBounds | None = None
    cooling_bounds: TemperatureBounds | None = None
    active_brightness: RangeSetting | None = None
    inactive_brightness: RangeSetting | None = None
    # The fan is a generic "mode" feature: its instance and the option value
    # Alexa uses for each fan mode ("1" On, "2" Auto, "3" Circulate).
    fan_mode: FanMode | None = None
    fan_mode_instance: str | None = None
    fan_mode_options: tuple[tuple[FanMode, str], ...] = ()
    # Fan stages wired to the thermostat (hvac configuration). 0 means no fan
    # wire (G): Alexa still lists the fan mode feature, but it does nothing.
    fan_stages: int | None = None

    @property
    def has_fan_control(self) -> bool:
        """Return True when the fan mode can actually be controlled."""
        return bool(self.fan_mode_options) and self.fan_stages != 0

    def fan_mode_value(self, mode: FanMode) -> str | None:
        """Return the option value Alexa expects for a fan mode."""
        return dict(self.fan_mode_options).get(mode)

    @property
    def scale(self) -> TemperatureScale | None:
        """Return the scale the thermostat reports its readings in."""
        for reading in (
            self.current_temperature,
            self.target_setpoint,
            self.lower_setpoint,
            self.upper_setpoint,
        ):
            if reading is not None:
                return reading.scale
        return None

    def evolve(self, **changes: object) -> ThermostatState:
        """Return a copy with some fields replaced."""
        return replace(self, **changes)
