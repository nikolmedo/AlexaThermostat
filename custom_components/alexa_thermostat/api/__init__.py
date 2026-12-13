"""Alexa smart home thermostat API.

This package has no Home Assistant imports on purpose: it can be extracted
into a standalone PyPI library, which Home Assistant core requires before an
integration can be accepted there.
"""

from .auth import (
    AlexaAuth,
    AlexaSignInProxy,
    is_one_time_code,
    normalize_otp_input,
)
from .client import AlexaThermostatClient, setpoint_payload, weekly_schedule_payload
from .exceptions import (
    AlexaApiError,
    AlexaAuthError,
    AlexaCommandError,
    AlexaConnectionError,
    AlexaError,
    AlexaInvalidOtpSecret,
)
from .models import (
    WEEKDAYS,
    ActivityType,
    FanMode,
    Operation,
    RangeSetting,
    ScheduleEntry,
    Temperature,
    TemperatureBounds,
    TemperatureScale,
    ThermostatDevice,
    ThermostatMode,
    ThermostatState,
    WeeklySchedule,
)

__all__ = [
    "WEEKDAYS",
    "ActivityType",
    "AlexaApiError",
    "AlexaAuth",
    "AlexaAuthError",
    "AlexaCommandError",
    "AlexaConnectionError",
    "AlexaError",
    "AlexaInvalidOtpSecret",
    "AlexaSignInProxy",
    "AlexaThermostatClient",
    "FanMode",
    "Operation",
    "RangeSetting",
    "ScheduleEntry",
    "Temperature",
    "TemperatureBounds",
    "TemperatureScale",
    "ThermostatDevice",
    "ThermostatMode",
    "ThermostatState",
    "WeeklySchedule",
    "is_one_time_code",
    "normalize_otp_input",
    "setpoint_payload",
    "weekly_schedule_payload",
]
