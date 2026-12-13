"""Schedule period sensor for Alexa thermostats."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import ActivityType, ThermostatDevice
from .coordinator import AlexaThermostatConfigEntry, AlexaThermostatCoordinator
from .entity import AlexaThermostatEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AlexaThermostatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the schedule period sensor to thermostats that have a schedule."""
    coordinator = entry.runtime_data.coordinator
    states = coordinator.data or {}
    async_add_entities(
        AlexaSchedulePeriodSensor(coordinator, device)
        for device in coordinator.devices.values()
        if (state := states.get(device.endpoint_id)) is not None
        and state.schedule_enabled is not None
    )


class AlexaSchedulePeriodSensor(AlexaThermostatEntity, SensorEntity):
    """The last schedule period the thermostat entered (home, away or sleep)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [activity.value.lower() for activity in ActivityType]

    def __init__(self, coordinator: AlexaThermostatCoordinator, device: ThermostatDevice) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device, "schedule_period")

    @property
    def native_value(self) -> str | None:
        """Return the period."""
        state = self._state
        return state.activity.value.lower() if state and state.activity else None
