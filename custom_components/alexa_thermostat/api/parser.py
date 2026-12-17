"""Pure functions that turn Alexa GraphQL responses into models.

Nothing in here performs I/O, so every function can be tested with JSON
fixtures (see tests/fixtures).
"""

from __future__ import annotations

from typing import Any

from .exceptions import AlexaApiError, AlexaCommandError
from .models import (
    FanMode,
    Operation,
    Temperature,
    TemperatureScale,
    ThermostatDevice,
    ThermostatMode,
    ThermostatState,
)

THERMOSTAT_CATEGORY = "THERMOSTAT"
# Alexa exposes indoor humidity as a generic "range" feature identified only by
# its friendly name, which Amazon localizes per region ("Indoor humidity",
# "Luftfeuchtigkeit", "Humidité", ...). Match by keyword, best effort.
HUMIDITY_KEYWORDS = ("humid", "feucht", "humed", "umid", "vochtig", "湿度")
# The fan mode is a generic "mode" feature, also identified by its localized name.
FAN_KEYWORDS = ("fan", "ventil", "lüfter", "ventola", "ファン")
# What each option of the Amazon Smart Thermostat's "Fan Mode" means. The
# option names are localized, so the English name is tried first and the option
# value is the fallback.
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
        if feature_name == "mode" and _name_contains(feature, FAN_KEYWORDS):
            _read_fan_mode(feature, values)
        elif feature_name == "hvac":
            stages = _number(_dig(feature, "configuration", "numberOfFanStage"))
            values["fan_stages"] = int(stages or 0)
        for prop in feature.get("properties") or []:
            _read_property(feature, feature_name, prop, values)

    # The fan wiring alone is not a state.
    if not values.keys() - {"fan_stages"}:
        raise AlexaApiError("State not available")
    return ThermostatState(**values)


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
        # The Amazon Smart Thermostat has a dedicated humiditySensor feature.
        humidity = _number(_dig(prop, "relativeHumidityValue", "value"))
        if humidity is not None:
            values["humidity"] = humidity
    elif feature_name == "range" and _name_contains(feature, HUMIDITY_KEYWORDS):
        humidity = _number(_dig(prop, "rangeValue", "value"))
        if humidity is not None:
            values.setdefault("humidity", humidity)


def _read_fan_mode(feature: dict[str, Any], values: dict[str, Any]) -> None:
    options: dict[FanMode, str] = {}
    for option in _dig(feature, "configuration", "modeOptions") or []:
        value = str(_dig(option, "value"))
        label = str(_dig(option, "modeResources", "friendlyName", "value", "text"))
        mode = FAN_OPTION_NAMES.get(label.casefold()) or FAN_OPTION_VALUES.get(value)
        if mode is not None:
            options[mode] = value
    if not options:
        return
    values["fan_mode_options"] = options
    values["fan_mode_instance"] = feature.get("instance")
    modes = {value: mode for mode, value in options.items()}
    for prop in feature.get("properties") or []:
        if (mode := modes.get(str(_dig(prop, "modeValue", "value")))) is not None:
            values["fan_mode"] = mode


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


def _name_contains(feature: dict[str, Any], keywords: tuple[str, ...]) -> bool:
    name = _dig(feature, "configuration", "friendlyName", "value", "text")
    if not isinstance(name, str):
        return False
    lowered = name.casefold()
    return any(keyword in lowered for keyword in keywords)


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
