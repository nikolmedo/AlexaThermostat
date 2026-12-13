"""Schedule switches for Alexa thermostats."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .api import AlexaError, AlexaThermostatClient, ThermostatDevice, ThermostatState
from .coordinator import AlexaThermostatConfigEntry, AlexaThermostatCoordinator
from .entity import AlexaThermostatEntity
from .schedule import ATTR_DAYS, schedule_days
from .vacation import async_apply_vacation_temperatures, vacation_settings

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class AlexaSwitchDescription(SwitchEntityDescription):
    """How to read and write one boolean thermostat setting."""

    field: str
    setter: Callable[[AlexaThermostatClient, ThermostatDevice, bool], Awaitable[None]]


SWITCHES: tuple[AlexaSwitchDescription, ...] = (
    AlexaSwitchDescription(
        key="schedule",
        translation_key="schedule",
        field="schedule_enabled",
        setter=lambda client, device, on: client.async_set_schedule_enabled(device, on),
    ),
    AlexaSwitchDescription(
        key="adaptive_recovery",
        translation_key="adaptive_recovery",
        entity_category=EntityCategory.CONFIG,
        field="adaptive_recovery_enabled",
        setter=lambda client, device, on: client.async_set_adaptive_recovery(device, on),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AlexaThermostatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a switch for each schedule setting a thermostat reports."""
    coordinator = entry.runtime_data.coordinator
    states = coordinator.data or {}
    entities: list[SwitchEntity] = [
        AlexaThermostatSwitch(coordinator, device, description)
        for device in coordinator.devices.values()
        for description in SWITCHES
        if (state := states.get(device.endpoint_id)) is not None
        and getattr(state, description.field) is not None
    ]
    entities.extend(
        AlexaVacationSwitch(coordinator, device)
        for device in coordinator.devices.values()
        if (state := states.get(device.endpoint_id)) is not None
        and state.schedule_enabled is not None
    )
    async_add_entities(entities)


class AlexaThermostatSwitch(AlexaThermostatEntity, SwitchEntity):
    """A boolean thermostat setting."""

    entity_description: AlexaSwitchDescription
    # The schedule is shown for dashboards, not worth a history row per change.
    _unrecorded_attributes = frozenset({ATTR_DAYS, "temperature_unit"})

    def __init__(
        self,
        coordinator: AlexaThermostatCoordinator,
        device: ThermostatDevice,
        description: AlexaSwitchDescription,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Show the weekly schedule on the Schedule switch, for dashboards."""
        if self.entity_description.key != "schedule":
            return None
        schedule = self.coordinator.schedules.get(self._device.endpoint_id)
        if schedule is None:
            return None
        unit = self.hass.config.units.temperature_unit
        return {"temperature_unit": unit, ATTR_DAYS: schedule_days(schedule, unit)}

    @property
    def is_on(self) -> bool | None:
        """Return the reported value."""
        state: ThermostatState | None = self._state
        return getattr(state, self.entity_description.field) if state else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._set(False)

    async def _set(self, value: bool) -> None:
        description = self.entity_description
        await self._run(description.setter(self.coordinator.client, self._device, value))
        self.coordinator.apply_optimistic(self._device.endpoint_id, **{description.field: value})


class AlexaVacationSwitch(AlexaThermostatEntity, SwitchEntity, RestoreEntity):
    """Pause the schedule and hold the vacation temperatures, like the Alexa app.

    The app keeps its vacation switch to itself, so this one only knows about
    vacations started from Home Assistant. It turns off by itself when the
    schedule is turned back on anywhere else.
    """

    def __init__(self, coordinator: AlexaThermostatCoordinator, device: ThermostatDevice) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device, "vacation")
        self._settings = vacation_settings(coordinator, device.endpoint_id)

    async def async_added_to_hass(self) -> None:
        """Restore whether a vacation was running."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._settings.active = last.state == STATE_ON
        self._forget_if_schedule_resumed()

    @property
    def is_on(self) -> bool:
        """Return True while a vacation started here is running."""
        return self._settings.active

    def _handle_coordinator_update(self) -> None:
        self._forget_if_schedule_resumed()
        super()._handle_coordinator_update()

    def _forget_if_schedule_resumed(self) -> None:
        state = self._state
        if self._settings.active and state is not None and state.schedule_enabled:
            self._settings.active = False

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Pause the schedule, then hold the vacation temperatures."""
        client = self.coordinator.client
        endpoint_id = self._device.endpoint_id
        await self._run(client.async_set_schedule_enabled(self._device, False))
        self.coordinator.apply_optimistic(endpoint_id, schedule_enabled=False)
        self._settings.active = True
        self.async_write_ha_state()
        if (state := self._state) is not None:
            try:
                await async_apply_vacation_temperatures(self.coordinator, endpoint_id, state)
            except AlexaError as err:
                self._raise_ha_error(err)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End the vacation by resuming the schedule."""
        await self._run(self.coordinator.client.async_set_schedule_enabled(self._device, True))
        self.coordinator.apply_optimistic(self._device.endpoint_id, schedule_enabled=True)
        self._settings.active = False
        self.async_write_ha_state()
