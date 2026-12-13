"""Display brightness and vacation temperature settings for Alexa thermostats."""

from __future__ import annotations

from dataclasses import replace

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import (
    AlexaError,
    RangeSetting,
    TemperatureScale,
    ThermostatDevice,
)
from .coordinator import AlexaThermostatConfigEntry, AlexaThermostatCoordinator
from .entity import AlexaThermostatEntity
from .vacation import async_apply_vacation_temperatures, rounded, vacation_settings

PARALLEL_UPDATES = 1

BRIGHTNESS_FIELDS = ("active_brightness", "inactive_brightness")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AlexaThermostatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a number for each brightness setting a thermostat reports."""
    coordinator = entry.runtime_data.coordinator
    states = coordinator.data or {}
    entities: list[NumberEntity] = [
        AlexaBrightnessNumber(coordinator, device, field)
        for device in coordinator.devices.values()
        for field in BRIGHTNESS_FIELDS
        if (state := states.get(device.endpoint_id)) is not None
        and getattr(state, field) is not None
    ]
    entities.extend(
        AlexaVacationTemperatureNumber(coordinator, device, side)
        for device in coordinator.devices.values()
        if (state := states.get(device.endpoint_id)) is not None
        and state.schedule_enabled is not None
        for side in ("heat", "cool")
    )
    async_add_entities(entities)


class AlexaBrightnessNumber(AlexaThermostatEntity, NumberEntity):
    """The display brightness, as a 0-5 style level."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.SLIDER

    def __init__(
        self, coordinator: AlexaThermostatCoordinator, device: ThermostatDevice, field: str
    ) -> None:
        """Initialize the number."""
        super().__init__(coordinator, device, field)
        self._field = field

    @property
    def _setting(self) -> RangeSetting | None:
        state = self._state
        return getattr(state, self._field) if state else None

    @property
    def available(self) -> bool:
        """Return True while the thermostat reports this setting."""
        return super().available and self._setting is not None

    @property
    def native_value(self) -> float | None:
        """Return the current level."""
        setting = self._setting
        return setting.value if setting else None

    @property
    def native_min_value(self) -> float:
        """Return the lowest level."""
        setting = self._setting
        return setting.minimum if setting else 0

    @property
    def native_max_value(self) -> float:
        """Return the highest level."""
        setting = self._setting
        return setting.maximum if setting else 5

    @property
    def native_step(self) -> float:
        """Return the level step."""
        setting = self._setting
        return setting.step if setting else 1

    async def async_set_native_value(self, value: float) -> None:
        """Change the level."""
        setting = self._setting
        if setting is None:
            return
        await self._run(self.coordinator.client.async_set_range_value(self._device, setting, value))
        self.coordinator.apply_optimistic(
            self._device.endpoint_id, **{self._field: replace(setting, value=float(value))}
        )


class AlexaVacationTemperatureNumber(AlexaThermostatEntity, RestoreNumber):
    """A vacation temperature, kept by Home Assistant (the app keeps its own)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.BOX

    def __init__(
        self, coordinator: AlexaThermostatCoordinator, device: ThermostatDevice, side: str
    ) -> None:
        """Initialize the number; side is "heat" or "cool"."""
        super().__init__(coordinator, device, f"vacation_{side}")
        self._side = side
        self._settings = vacation_settings(coordinator, device.endpoint_id)

    async def async_added_to_hass(self) -> None:
        """Restore the temperature chosen before a restart."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            setattr(self._settings, self._side, float(last.native_value))

    @property
    def _scale(self) -> TemperatureScale:
        state = self._state
        return (state.scale if state else None) or TemperatureScale.CELSIUS

    @property
    def native_unit_of_measurement(self) -> str:
        """Return the thermostat's unit."""
        if self._scale == TemperatureScale.FAHRENHEIT:
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS

    @property
    def native_step(self) -> float:
        """Return the thermostat step."""
        return 1.0 if self._scale == TemperatureScale.FAHRENHEIT else 0.5

    @property
    def native_min_value(self) -> float:
        """Return the lowest temperature the thermostat accepts."""
        bounds = self._bounds
        return bounds.minimum.to(self._scale).value if bounds else 5.0

    @property
    def native_max_value(self) -> float:
        """Return the highest temperature the thermostat accepts."""
        bounds = self._bounds
        return bounds.maximum.to(self._scale).value if bounds else 35.0

    @property
    def _bounds(self):
        state = self._state
        if state is None:
            return None
        return state.heating_bounds if self._side == "heat" else state.cooling_bounds

    @property
    def native_value(self) -> float:
        """Return the vacation temperature."""
        heat, cool = self._settings.temperatures(self._scale)
        return (heat if self._side == "heat" else cool).value

    async def async_set_native_value(self, value: float) -> None:
        """Store the temperature, and apply it at once during a vacation."""
        setattr(self._settings, self._side, rounded(value, self._scale).value)
        self.async_write_ha_state()
        state = self._state
        if self._settings.active and state is not None:
            try:
                await async_apply_vacation_temperatures(
                    self.coordinator, self._device.endpoint_id, state
                )
            except AlexaError as err:
                self._raise_ha_error(err)
