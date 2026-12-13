"""Weekly schedule as Home Assistant shows it (get_schedule and the Schedule switch)."""

from __future__ import annotations

from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.util.unit_conversion import TemperatureConverter

from .api import WEEKDAYS, TemperatureScale, WeeklySchedule

ATTR_DAYS = "days"
ATTR_TIME = "time"
ATTR_LOW = "low"
ATTR_HIGH = "high"
ATTR_ACTIVITY = "activity"
ATTR_FAN_MODE = "fan_mode"


def unit_of(scale: TemperatureScale) -> str:
    """Return the Home Assistant unit for an Alexa temperature scale."""
    if scale == TemperatureScale.FAHRENHEIT:
        return UnitOfTemperature.FAHRENHEIT
    if scale == TemperatureScale.KELVIN:
        return UnitOfTemperature.KELVIN
    return UnitOfTemperature.CELSIUS


def clock(minutes: int) -> str:
    """Return minutes after midnight as HH:MM."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def schedule_days(schedule: WeeklySchedule, unit: str) -> dict[str, list[dict[str, Any]]]:
    """Return {"monday": [entries], ...} with temperatures in ``unit``."""

    def convert(value: float) -> float:
        return round(TemperatureConverter.convert(value, unit_of(schedule.scale), unit), 1)

    return {
        day.lower(): [
            {
                ATTR_TIME: clock(entry.start_minutes),
                ATTR_LOW: convert(entry.lower),
                ATTR_HIGH: convert(entry.upper),
                ATTR_ACTIVITY: entry.activity.value.lower() if entry.activity else None,
                ATTR_FAN_MODE: entry.fan_mode.value.lower() if entry.fan_mode else None,
            }
            for entry in schedule.day(day)
        ]
        for day in WEEKDAYS
    }
