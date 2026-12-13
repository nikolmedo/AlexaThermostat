"""Pure functions that turn Alexa GraphQL responses into models.

Nothing in here performs I/O, so every function can be tested with JSON
fixtures (see tests/fixtures).
"""

from __future__ import annotations

from typing import Any

from .exceptions import AlexaApiError, AlexaCommandError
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

THERMOSTAT_CATEGORY = "THERMOSTAT"
# Alexa exposes indoor humidity as a generic "range" feature identified only by
# its friendly name, which Amazon localizes per region ("Indoor humidity",
# "Luftfeuchtigkeit", "Humidité", ...). Match by keyword, best effort.
HUMIDITY_KEYWORDS = ("humid", "feucht", "humed", "umid", "vochtig", "湿度")
# The Amazon Smart Thermostat exposes its display brightness the same way, as
# "Active Brightness" (screen in use) and "Inactive Brightness" (idle screen).
BRIGHTNESS_KEYWORDS = ("bright", "helligkeit", "luminosit", "brillo", "helderheid", "明るさ")
INACTIVE_KEYWORDS = ("inactive", "idle", "inaktiv", "inactiv", "inattiv", "inactief")
# The fan mode is a generic "mode" feature named "Fan Mode" (localized).
FAN_KEYWORDS = ("fan", "lüfter", "ventil", "ventola", "ventilador", "ファン")
# Option names as the Amazon Smart Thermostat reports them in English, and its
# option values as a fallback for other languages.
FAN_OPTION_NAMES = {"on": FanMode.ON, "auto": FanMode.AUTO, "circulate": FanMode.CIRCULATE}
FAN_OPTION_VALUES = {"1": FanMode.ON, "2": FanMode.AUTO, "3": FanMode.CIRCULATE}


def raise_for_graphql_errors(response: dict[str, Any]) -> None:
    """Raise AlexaApiError when a GraphQL response carries top-level errors."""
    errors = response.get("errors") or []
    if not errors:
        return
    codes = [_error_code(error) for error in errors]
    raise AlexaApiError(f"Alexa GraphQL error: {', '.join(codes)}", codes)


def parse_thermostats(response: dict[str, Any]) -> list[ThermostatDevice]:
    """Return the thermostats found in an Endpoints query response."""
    raise_for_graphql_errors(response)
    items = _dig(response, "data", "endpoints", "items")
    if not isinstance(items, list):
        raise AlexaApiError("Endpoints response has no items")

    devices: list[ThermostatDevice] = []
    for item in items:
        if _dig(item, "displayCategories", "primary", "value") != THERMOSTAT_CATEGORY:
            continue
        if item.get("enablement") not in (None, "ENABLED"):
            continue
        operations = frozenset(
            operation["name"]
            for feature in item.get("features") or []
            for operation in feature.get("operations") or []
            if operation.get("name")
        )
        if Operation.SET_TARGET_SETPOINT.value not in operations:
            continue
        devices.append(
            ThermostatDevice(
                endpoint_id=item["id"],
                name=item.get("friendlyName") or "Thermostat",
                operations=operations,
                manufacturer=_dig(item, "manufacturer", "value", "text"),
                model=_dig(item, "model", "value", "text"),
                serial_number=_dig(item, "serialNumber", "value", "text"),
            )
        )
    return devices


def parse_thermostat_state(response: dict[str, Any]) -> ThermostatState:
    """Return the thermostat state found in a getThermostatStates response."""
    raise_for_graphql_errors(response)
    features = _dig(response, "data", "endpoint", "features")
    if not isinstance(features, list):
        raise AlexaApiError("State not available")

    values: dict[str, Any] = {}
    for feature in features:
        feature_name = feature.get("name")
        if feature_name == "mode" and _is_fan(feature):
            _read_fan_mode(feature, values)
            continue
        for prop in feature.get("properties") or []:
            _read_property(feature, feature_name, prop, values)

    if not values:
        raise AlexaApiError("State not available")
    return ThermostatState(**values)


def parse_weekly_schedule(response: dict[str, Any]) -> WeeklySchedule:
    """Return the schedule found in a getWeeklySchedule response."""
    raise_for_command_errors(response)
    responses = _dig(response, "data", "setEndpointFeatures", "featureControlResponses") or []
    schedule = None
    for item in responses:
        schedule = _dig(item, "responsePayload", "weeklySchedule")
        if isinstance(schedule, dict):
            break
    if not isinstance(schedule, dict):
        raise AlexaApiError("Weekly schedule not available")
    try:
        scale = TemperatureScale(str(schedule.get("temperatureScale", "")).upper())
    except ValueError as err:
        raise AlexaApiError("Weekly schedule has no temperature scale") from err

    days: list[tuple[ScheduleEntry, ...]] = []
    for weekday in WEEKDAYS:
        entries = [
            entry
            for raw in schedule.get(weekday) or []
            if (entry := _schedule_entry(raw)) is not None
        ]
        days.append(tuple(sorted(entries, key=lambda entry: entry.start_minutes)))
    return WeeklySchedule(scale, tuple(days))


def raise_for_command_errors(response: dict[str, Any]) -> None:
    """Raise AlexaCommandError when setEndpointFeatures reports errors.

    Alexa answers HTTP 200 even when it rejects a command, so the errors
    array is the only reliable signal.
    """
    raise_for_graphql_errors(response)
    result = _dig(response, "data", "setEndpointFeatures")
    if not isinstance(result, dict):
        raise AlexaCommandError("Command response is missing setEndpointFeatures")
    errors = result.get("errors") or []
    if errors:
        codes = [_error_code(error) for error in errors]
        raise AlexaCommandError(f"Alexa rejected the command: {', '.join(codes)}", codes)


def _read_property(
    feature: dict[str, Any],
    feature_name: str | None,
    prop: dict[str, Any],
    values: dict[str, Any],
) -> None:
    name = prop.get("name")
    if feature_name == "temperatureSensor" and (temp := _temperature(prop)):
        values["current_temperature"] = temp
    elif name == "targetSetpoint" and (temp := _temperature(prop)):
        values["target_setpoint"] = temp
    elif name == "lowerSetpoint" and (temp := _temperature(prop)):
        values["lower_setpoint"] = temp
    elif name == "upperSetpoint" and (temp := _temperature(prop)):
        values["upper_setpoint"] = temp
    elif name == "thermostatMode" and (raw := prop.get("thermostatModeValue")):
        values["raw_mode"] = raw
        values["mode"] = _mode(raw)
    elif feature_name == "power" and (power := prop.get("powerStateValue")):
        values["power_on"] = power == "ON"
    elif name == "relativeHumidity":
        humidity = _number(_dig(prop, "relativeHumidityValue", "value"))
        if humidity is not None:
            values["humidity"] = humidity
    elif feature_name == "range" and _is_humidity(feature):
        humidity = _number(_dig(prop, "rangeValue", "value"))
        if humidity is not None:
            values.setdefault("humidity", humidity)
    elif feature_name == "range" and (brightness := _brightness(feature, prop)):
        key, setting = brightness
        values[key] = setting
    elif feature_name == "hvac" and name in _STAGE_FIELDS:
        field_name, value_key = _STAGE_FIELDS[name]
        if isinstance(stage := _dig(prop, value_key, "value"), str):
            values[field_name] = stage
    elif name == "scheduleEnabled":
        _set_bool(
            values,
            "schedule_enabled",
            _dig(prop, "thermostatScheduleScheduleEnabledValue", "value"),
        )
    elif name == "adaptiveRecoveryEnabled":
        _set_bool(
            values,
            "adaptive_recovery_enabled",
            _dig(prop, "thermostatScheduleAdaptiveRecoveryEnabledValue", "value"),
        )
    elif name == "lastActivityType":
        raw_activity = _dig(prop, "thermostatScheduleLastActivityTypeValue", "value")
        if (activity := _activity(raw_activity)) is not None:
            values["activity"] = activity
    elif name == "allowedTemperatureRange":
        allowed = prop.get("thermostatAllowedTemperatureRangeValue") or {}
        if heating := _bounds(allowed.get("heating")):
            values["heating_bounds"] = heating
        if cooling := _bounds(allowed.get("cooling")):
            values["cooling_bounds"] = cooling

    if feature_name == "thermostat" and "supported_modes" not in values:
        raw_modes = _dig(feature, "configuration", "supportedModes")
        if isinstance(raw_modes, list):
            values["supported_modes"] = frozenset(
                mode for raw in raw_modes if isinstance(raw, str) and (mode := _mode(raw))
            )

    if feature_name == "hvac" and "fan_stages" not in values:
        fan_stages = _number(_dig(feature, "configuration", "numberOfFanStage"))
        values["fan_stages"] = int(fan_stages) if fan_stages is not None else 0

    if feature_name == "thermostatSchedule":
        max_entries = _number(_dig(feature, "configuration", "maxEntryPerDay"))
        if max_entries is not None:
            values["max_schedule_entries"] = int(max_entries)


_STAGE_FIELDS = {
    "primaryHeaterStage": ("heater_stage", "primaryHeaterStageValue"),
    "auxiliaryHeaterStage": ("aux_heater_stage", "auxiliaryHeaterStageValue"),
    "coolerStage": ("cooler_stage", "coolerStageValue"),
    "fanStage": ("fan_stage", "fanStageValue"),
}


def _is_fan(feature: dict[str, Any]) -> bool:
    name = _dig(feature, "configuration", "friendlyName", "value", "text")
    return isinstance(name, str) and any(word in name.casefold() for word in FAN_KEYWORDS)


def _read_fan_mode(feature: dict[str, Any], values: dict[str, Any]) -> None:
    instance = feature.get("instance")
    options: list[tuple[FanMode, str]] = []
    for option in _dig(feature, "configuration", "modeOptions") or []:
        value = option.get("value") if isinstance(option, dict) else None
        if not isinstance(value, str):
            continue
        label = _dig(option, "modeResources", "friendlyName", "value", "text")
        mode = FAN_OPTION_NAMES.get(str(label).casefold()) or FAN_OPTION_VALUES.get(value)
        if mode is not None:
            options.append((mode, value))
    if not instance or not options:
        return
    values["fan_mode_instance"] = str(instance)
    values["fan_mode_options"] = tuple(options)
    by_value = {value: mode for mode, value in options}
    for prop in feature.get("properties") or []:
        if (current := _dig(prop, "modeValue", "value")) in by_value:
            values["fan_mode"] = by_value[current]


def _set_bool(values: dict[str, Any], key: str, raw: Any) -> None:
    if isinstance(raw, bool):
        values[key] = raw


def _activity(raw: Any) -> ActivityType | None:
    try:
        return ActivityType(str(raw).upper())
    except ValueError:
        return None


def _bounds(raw: Any) -> TemperatureBounds | None:
    if not isinstance(raw, dict):
        return None
    minimum = _temperature({"value": raw.get("minimum")})
    maximum = _temperature({"value": raw.get("maximum")})
    if minimum is None or maximum is None:
        return None
    return TemperatureBounds(minimum, maximum)


def _brightness(feature: dict[str, Any], prop: dict[str, Any]) -> tuple[str, RangeSetting] | None:
    name = _dig(feature, "configuration", "friendlyName", "value", "text")
    if not isinstance(name, str):
        return None
    lowered = name.casefold()
    if not any(keyword in lowered for keyword in BRIGHTNESS_KEYWORDS):
        return None
    value = _number(_dig(prop, "rangeValue", "value"))
    supported = _dig(feature, "configuration", "supportedRange") or {}
    minimum = _number(supported.get("minimumValue"))
    maximum = _number(supported.get("maximumValue"))
    instance = feature.get("instance")
    if value is None or minimum is None or maximum is None or not instance:
        return None
    step = _number(supported.get("precision")) or 1.0
    key = (
        "inactive_brightness"
        if any(keyword in lowered for keyword in INACTIVE_KEYWORDS)
        else "active_brightness"
    )
    return key, RangeSetting(str(instance), value, minimum, maximum, step)


def _schedule_entry(raw: Any) -> ScheduleEntry | None:
    if not isinstance(raw, dict):
        return None
    start = _number(raw.get("startTimeInMinutes"))
    lower = _number(_dig(raw, "setpoints", "lowerSetpoint"))
    upper = _number(_dig(raw, "setpoints", "upperSetpoint"))
    if start is None or lower is None or upper is None:
        return None
    try:
        fan = FanMode(str(_dig(raw, "fanSetting", "mode")).upper())
    except ValueError:
        fan = None
    # Reads name the field activityType.activityType, writes activityType.type.
    activity = _activity(
        _dig(raw, "activityType", "activityType") or _dig(raw, "activityType", "type")
    )
    return ScheduleEntry(int(start), lower, upper, fan, activity)


def _temperature(prop: dict[str, Any]) -> Temperature | None:
    reading = prop.get("value")
    if not isinstance(reading, dict):
        return None
    value = _number(reading.get("value"))
    try:
        scale = TemperatureScale(str(reading.get("scale", "")).upper())
    except ValueError:
        return None
    return None if value is None else Temperature(value, scale)


def _mode(raw: str) -> ThermostatMode | None:
    try:
        return ThermostatMode(raw.upper())
    except ValueError:
        return None


def _is_humidity(feature: dict[str, Any]) -> bool:
    name = _dig(feature, "configuration", "friendlyName", "value", "text")
    if not isinstance(name, str):
        return False
    lowered = name.casefold()
    return any(keyword in lowered for keyword in HUMIDITY_KEYWORDS)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _error_code(error: Any) -> str:
    if not isinstance(error, dict):
        return str(error)
    return str(
        error.get("code") or _dig(error, "extensions", "code") or error.get("message") or "UNKNOWN"
    )


def _dig(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data
