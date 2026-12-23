"""Serve the schedule card that ships with the integration and load it in the frontend."""

from __future__ import annotations

import hashlib
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

CARD_FILE = Path(__file__).parent / "frontend" / "alexa-thermostat-schedule-card.js"
CARD_URL = f"/{DOMAIN}/alexa-thermostat-schedule-card.js"
DATA_CARD_REGISTERED = f"{DOMAIN}_card_registered"


def _fingerprint() -> str:
    return hashlib.sha256(CARD_FILE.read_bytes()).hexdigest()[:12]


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and add it to every dashboard, once per run.

    Routes cannot be removed, so this runs once however often entries reload. The
    query string changes with the file's content, so browsers never keep a stale card.
    """
    if hass.data.get(DATA_CARD_REGISTERED):
        return
    hass.data[DATA_CARD_REGISTERED] = True
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=True)]
    )
    if "frontend" not in hass.config.components:
        return
    # Imported here: the frontend is an after-dependency, absent in headless setups.
    from homeassistant.components.frontend import add_extra_js_url

    version = await hass.async_add_executor_job(_fingerprint)
    add_extra_js_url(hass, f"{CARD_URL}?v={version}")
