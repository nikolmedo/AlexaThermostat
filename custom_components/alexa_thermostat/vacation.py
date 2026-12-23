"""Vacation hold, done the way the Alexa app does it.

The Alexa app's vacation switch pauses the weekly schedule (setScheduleState
false) and holds a vacation temperature. The vacation temperature and the
switch itself live in the app, not on the thermostat, so Home Assistant keeps
its own copy (restored after a restart). Unlike the app, turning vacation off
here turns the schedule back on: the app only restores a temperature and leaves
the schedule paused.
"""

from __future__ import annotations

from dataclasses import dataclass

from .api import Temperature, TemperatureScale, ThermostatMode, ThermostatState
from .coordinator import AlexaThermostatCoordinator

# Used until the user sets their own (Fahrenheit, Celsius).
DEFAULT_HEAT = {TemperatureScale.FAHRENHEIT: 50.0, TemperatureScale.CELSIUS: 10.0}
DEFAULT_COOL = {TemperatureScale.FAHRENHEIT: 85.0, TemperatureScale.CELSIUS: 29.5}


@dataclass
class VacationSettings:
    """Vacation temperatures (in the thermostat's scale) and whether it is on."""

    heat: float | None = None
    cool: float | None = None
    active: bool = False

    def temperatures(self, scale: TemperatureScale) -> tuple[Temperature, Temperature]:
        """Return the (heat, cool) temperatures, defaults filled in."""
        heat = self.heat if self.heat is not None else DEFAULT_HEAT.get(scale, 10.0)
        cool = self.cool if self.cool is not None else DEFAULT_COOL.get(scale, 29.5)
        return Temperature(heat, scale), Temperature(cool, scale)


def vacation_settings(
    coordinator: AlexaThermostatCoordinator, endpoint_id: str
) -> VacationSettings:
    """Return the vacation settings of one thermostat, created on first use."""
    return coordinator.vacations.setdefault(endpoint_id, VacationSettings())


def rounded(value: float, scale: TemperatureScale) -> Temperature:
    """Round to the thermostat step: whole degrees Fahrenheit, half degrees Celsius."""
    if scale == TemperatureScale.FAHRENHEIT:
        return Temperature(float(round(value)), scale)
    return Temperature(round(value * 2) / 2, scale)


async def async_apply_vacation_temperatures(
    coordinator: AlexaThermostatCoordinator, endpoint_id: str, state: ThermostatState
) -> None:
    """Hold the vacation temperatures that fit the current mode.

    Raises AlexaError when Alexa rejects the command.
    """
    scale = state.scale or TemperatureScale.CELSIUS
    heat, cool = vacation_settings(coordinator, endpoint_id).temperatures(scale)
    heat, cool = rounded(heat.value, scale), rounded(cool.value, scale)
    device = coordinator.devices[endpoint_id]
    client = coordinator.client
    if state.mode == ThermostatMode.AUTO:
        await client.async_set_temperature_range(device, heat, cool)
        coordinator.apply_optimistic(endpoint_id, lower_setpoint=heat, upper_setpoint=cool)
    elif state.mode in (ThermostatMode.HEAT, ThermostatMode.COOL):
        target = heat if state.mode == ThermostatMode.HEAT else cool
        await client.async_set_target_temperature(device, target)
        coordinator.apply_optimistic(endpoint_id, target_setpoint=target)
