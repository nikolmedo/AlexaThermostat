"""Tests for serving the schedule card that ships with the integration."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alexa_thermostat.card import CARD_FILE, CARD_URL, async_register_card


async def test_card_file_ships_with_the_integration() -> None:
    """The served file exists and defines the card type the README documents."""
    source = CARD_FILE.read_text(encoding="utf-8")
    assert 'customElements.define("alexa-thermostat-schedule-card"' in source
    assert '"set_schedule"' in source


async def test_card_is_served_and_loaded_once(hass: HomeAssistant) -> None:
    """The static path and the frontend module are registered once per run."""
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    hass.config.components.add("frontend")
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_extra_js_url:
        await async_register_card(hass)
        await async_register_card(hass)

    hass.http.async_register_static_paths.assert_awaited_once()
    (config,) = hass.http.async_register_static_paths.await_args.args[0]
    assert config.url_path == CARD_URL
    assert config.path == str(CARD_FILE)
    add_extra_js_url.assert_called_once()
    url = add_extra_js_url.call_args.args[1]
    assert url.startswith(f"{CARD_URL}?v=")
    assert len(url) > len(CARD_URL) + 3


async def test_card_is_not_loaded_without_the_frontend(hass: HomeAssistant) -> None:
    """Headless setups (no frontend) still serve the file but load nothing."""
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_extra_js_url:
        await async_register_card(hass)

    hass.http.async_register_static_paths.assert_awaited_once()
    add_extra_js_url.assert_not_called()


async def test_setup_entry_registers_the_card(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_auth: MagicMock,
    mock_client: MagicMock,
) -> None:
    """Loading an entry registers the card."""
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.alexa_thermostat.async_register_card", AsyncMock()) as register:
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    register.assert_awaited_once_with(hass)
