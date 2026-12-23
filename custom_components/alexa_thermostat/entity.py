"""Shared base for Alexa Thermostat entities."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import NoReturn

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import AlexaAuthError, AlexaCommandError, AlexaError, ThermostatDevice, ThermostatState
from .const import DOMAIN
from .coordinator import AlexaThermostatCoordinator


class AlexaThermostatEntity(CoordinatorEntity[AlexaThermostatCoordinator]):
    """An entity that belongs to one thermostat device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AlexaThermostatCoordinator,
        device: ThermostatDevice,
        key: str | None = None,
    ) -> None:
        """Initialize the entity; ``key`` suffixes the unique id of secondary entities."""
        super().__init__(coordinator)
        self._device = device
        self._attr_unique_id = f"{device.endpoint_id}_{key}" if key else device.endpoint_id
        if key:
            self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.endpoint_id)},
            name=device.name,
            manufacturer=device.manufacturer or "Amazon",
            model=device.model,
            serial_number=device.serial_number,
        )

    @property
    def _state(self) -> ThermostatState | None:
        return (self.coordinator.data or {}).get(self._device.endpoint_id)

    @property
    def available(self) -> bool:
        """Return True when the last poll returned this thermostat."""
        return super().available and self._state is not None

    async def _run(self, command: Awaitable[None]) -> None:
        """Run a command and turn API errors into Home Assistant errors."""
        try:
            await command
        except AlexaError as err:
            self._raise_ha_error(err)

    def _raise_ha_error(self, err: AlexaError) -> NoReturn:
        if isinstance(err, AlexaCommandError):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_rejected",
                translation_placeholders={"codes": ", ".join(err.codes) or "unknown"},
            ) from err
        if isinstance(err, AlexaAuthError):
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err
