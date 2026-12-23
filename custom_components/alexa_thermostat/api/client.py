"""GraphQL client for Alexa smart home thermostats."""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from aiohttp import ClientError, ClientSession, ClientTimeout

from .exceptions import AlexaAuthError, AlexaConnectionError
from .models import (
    WEEKDAYS,
    Operation,
    RangeSetting,
    ScheduleEntry,
    Temperature,
    ThermostatDevice,
    ThermostatMode,
    ThermostatState,
    WeeklySchedule,
)
from .parser import (
    parse_thermostat_state,
    parse_thermostats,
    parse_weekly_schedule,
    raise_for_command_errors,
)
from .queries import (
    ENDPOINTS_QUERY,
    GET_WEEKLY_SCHEDULE_MUTATION,
    GRAPHQL_PATH,
    SET_ENDPOINT_FEATURES_MUTATION,
    THERMOSTAT_STATE_QUERY,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = ClientTimeout(total=20)
THERMOSTAT_FEATURE = "thermostat"
POWER_FEATURE = "power"
SCHEDULE_FEATURE = "thermostatSchedule"
RANGE_FEATURE = "range"
MODE_FEATURE = "mode"

# The Alexa app identity sent to the GraphQL API. Since 2026-11-19 Amazon
# answers HTTP 403 to the older agent alexapy logs in with
# ("AmazonWebView/Amazon Alexa/2.2.556530.0/iOS/16.6/iPhone"). Login requests
# keep alexapy's agent; only the API calls below use this one.
ALEXA_APP_USER_AGENT = "AmazonWebView/AmazonAlexa/2.2.663733.0/iOS/18.5/iPhone"


class AuthProvider(Protocol):
    """What the client needs from the login layer (see auth.AlexaAuth)."""

    @property
    def domain(self) -> str: ...

    @property
    def session(self) -> ClientSession: ...

    @property
    def csrf(self) -> str | None: ...

    async def async_resume(self) -> None: ...


def setpoint_payload(temperature: Temperature) -> dict[str, Any]:
    """Build a setpoint payload.

    The value MUST be a JSON number. Amazon answers BAD_REQUEST when it is a
    string.
    """
    value = round(float(temperature.value), 1)
    return {
        "value": int(value) if value.is_integer() else value,
        "scale": temperature.scale.value,
    }


def _number(value: float) -> int | float:
    value = round(float(value), 1)
    return int(value) if value.is_integer() else value


def weekly_schedule_payload(schedule: WeeklySchedule) -> dict[str, Any]:
    """Build a setWeeklySchedule payload.

    Alexa reads the activity as ``activityType.activityType`` but only accepts
    ``activityType.type`` on writes (the Alexa.ThermostatController.Schedule
    directive shape). Setpoints are plain numbers in ``temperatureScale``.
    """

    def entry(item: ScheduleEntry) -> dict[str, Any]:
        out: dict[str, Any] = {
            "startTimeInMinutes": item.start_minutes,
            "setpoints": {
                "lowerSetpoint": _number(item.lower),
                "upperSetpoint": _number(item.upper),
            },
        }
        if item.fan_mode is not None:
            out["fanSetting"] = {"mode": item.fan_mode.value}
        if item.activity is not None:
            out["activityType"] = {"type": item.activity.value}
        return out

    weekly: dict[str, Any] = {"temperatureScale": schedule.scale.value}
    for weekday, entries in zip(WEEKDAYS, schedule.days, strict=True):
        weekly[weekday] = [entry(item) for item in entries]
    return {"weeklySchedule": weekly}


class AlexaThermostatClient:
    """Discover, read and control thermostats linked to an Alexa account."""

    def __init__(self, auth: AuthProvider) -> None:
        """Wrap an authenticated login."""
        self._auth = auth

    async def async_get_thermostats(self) -> list[ThermostatDevice]:
        """Return every enabled thermostat on the account."""
        return parse_thermostats(await self._graphql(ENDPOINTS_QUERY))

    async def async_get_state(self, endpoint_id: str) -> ThermostatState:
        """Return the current state of one thermostat."""
        response = await self._graphql(THERMOSTAT_STATE_QUERY, {"endpointId": endpoint_id})
        return parse_thermostat_state(response)

    async def async_set_target_temperature(
        self, device: ThermostatDevice, temperature: Temperature
    ) -> None:
        """Set the single target setpoint (HEAT or COOL mode)."""
        await self._command(
            device,
            THERMOSTAT_FEATURE,
            Operation.SET_TARGET_SETPOINT,
            {"targetSetpoint": setpoint_payload(temperature)},
        )

    async def async_set_temperature_range(
        self, device: ThermostatDevice, lower: Temperature, upper: Temperature
    ) -> None:
        """Set both setpoints at once (AUTO mode)."""
        await self._command(
            device,
            THERMOSTAT_FEATURE,
            Operation.SET_TARGET_SETPOINT,
            {
                "lowerSetpoint": setpoint_payload(lower),
                "upperSetpoint": setpoint_payload(upper),
            },
        )

    async def async_set_mode(self, device: ThermostatDevice, mode: ThermostatMode) -> None:
        """Change the thermostat mode."""
        await self._command(
            device,
            THERMOSTAT_FEATURE,
            Operation.SET_THERMOSTAT_MODE,
            {"thermostatMode": mode.value},
        )

    async def async_turn_on(self, device: ThermostatDevice) -> None:
        """Turn the thermostat on through the power feature."""
        await self._command(device, POWER_FEATURE, Operation.TURN_ON)

    async def async_turn_off(self, device: ThermostatDevice) -> None:
        """Turn the thermostat off through the power feature."""
        await self._command(device, POWER_FEATURE, Operation.TURN_OFF)

    async def async_get_weekly_schedule(self, device: ThermostatDevice) -> WeeklySchedule:
        """Return the weekly schedule stored on the thermostat."""
        request = _request(device, SCHEDULE_FEATURE, Operation.GET_WEEKLY_SCHEDULE)
        response = await self._graphql(
            GET_WEEKLY_SCHEDULE_MUTATION, {"featureControlRequests": [request]}
        )
        return parse_weekly_schedule(response)

    async def async_set_weekly_schedule(
        self, device: ThermostatDevice, schedule: WeeklySchedule
    ) -> None:
        """Replace the whole weekly schedule."""
        await self._command(
            device,
            SCHEDULE_FEATURE,
            Operation.SET_WEEKLY_SCHEDULE,
            weekly_schedule_payload(schedule),
        )

    async def async_set_schedule_enabled(self, device: ThermostatDevice, enabled: bool) -> None:
        """Turn the weekly schedule on or off (off holds the current setpoints)."""
        await self._command(
            device, SCHEDULE_FEATURE, Operation.SET_SCHEDULE_STATE, {"scheduleEnabled": enabled}
        )

    async def async_set_adaptive_recovery(self, device: ThermostatDevice, enabled: bool) -> None:
        """Turn adaptive recovery (pre-heating/cooling before a period) on or off."""
        await self._command(
            device,
            SCHEDULE_FEATURE,
            Operation.SET_ADAPTIVE_RECOVERY,
            {"adaptiveRecoveryEnabled": enabled},
        )

    async def async_set_range_value(
        self, device: ThermostatDevice, setting: RangeSetting, value: float
    ) -> None:
        """Set a generic range feature, for example the display brightness."""
        await self._command(
            device,
            RANGE_FEATURE,
            Operation.SET_RANGE_VALUE,
            {"rangeValue": _number(value)},
            instance=setting.instance,
        )

    async def async_set_fan_mode(
        self, device: ThermostatDevice, instance: str, option_value: str
    ) -> None:
        """Set the fan mode feature to one of its option values ("1", "2", ...)."""
        await self._command(
            device, MODE_FEATURE, Operation.SET_MODE, {"mode": option_value}, instance=instance
        )

    async def _command(
        self,
        device: ThermostatDevice,
        feature: str,
        operation: Operation,
        payload: dict[str, Any] | None = None,
        instance: str | None = None,
    ) -> None:
        request = _request(device, feature, operation, payload, instance)
        response = await self._graphql(
            SET_ENDPOINT_FEATURES_MUTATION, {"featureControlRequests": [request]}
        )
        raise_for_command_errors(response)

    async def _graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        body = {"query": query, "variables": variables or {}}
        status, data = await self._post(body)
        if status == 401:
            _LOGGER.debug("Alexa answered 401, refreshing the session once")
            await self._auth.async_resume()
            status, data = await self._post(body)
            if status == 401:
                raise AlexaAuthError("Alexa rejected the refreshed session")
        if status == 429:
            raise AlexaConnectionError("Alexa rate limit reached (HTTP 429)")
        if status >= 400:
            raise AlexaConnectionError(f"Alexa answered HTTP {status}")
        if not isinstance(data, dict):
            raise AlexaConnectionError("Alexa answered with an unexpected body")
        return data

    async def _post(self, body: dict[str, Any]) -> tuple[int, Any]:
        url = f"https://alexa.{self._auth.domain}{GRAPHQL_PATH}"
        try:
            async with self._auth.session.post(
                url, json=body, headers=self._headers(), timeout=REQUEST_TIMEOUT
            ) as response:
                text = await response.text()
                if response.status >= 400:
                    return response.status, None
        except (ClientError, TimeoutError) as err:
            raise AlexaConnectionError(f"Error talking to Alexa: {err}") from err
        try:
            return response.status, json.loads(text)
        except ValueError as err:
            raise AlexaConnectionError("Alexa answered with invalid JSON") from err

    def _headers(self) -> dict[str, str]:
        domain = self._auth.domain
        headers = {
            "Accept": "application/json; charset=utf-8",
            "Content-Type": "application/json; charset=utf-8",
            "Origin": f"https://alexa.{domain}",
            "Referer": f"https://alexa.{domain}/spa/index.html",
            "User-Agent": ALEXA_APP_USER_AGENT,
        }
        if csrf := self._auth.csrf:
            headers["csrf"] = csrf
        return headers


def _request(
    device: ThermostatDevice,
    feature: str,
    operation: Operation,
    payload: dict[str, Any] | None = None,
    instance: str | None = None,
) -> dict[str, Any]:
    request: dict[str, Any] = {
        "endpointId": device.endpoint_id,
        "featureName": feature,
        "featureOperationName": operation.value,
    }
    if instance is not None:
        request["instance"] = instance
    if payload:
        request["payload"] = payload
    return request
