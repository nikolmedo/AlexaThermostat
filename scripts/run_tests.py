"""Run pytest with a Home Assistant newer than the one the test harness pins.

pytest-homeassistant-custom-component 0.13.375 targets Home Assistant 2026.10.4, and
hacs.json requires 2026.11. Delete this script, and run pytest directly, once a harness
release supports 2026.11 or later.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

# Must come before pytest loads the harness: it aliases httpx to httpx2 and fails
# when httpx is already imported.
import homeassistant  # noqa: F401, I001
import habluetooth.util
from homeassistant.components import logger
from homeassistant.components.logger import helpers
import pytest

# Names the harness still looks up where 2026.10 had them.
logger._clear_logger_overwrites = helpers._clear_logger_overwrites
if not hasattr(habluetooth.util, "recover_adapter"):
    habluetooth.util.recover_adapter = None

sys.exit(pytest.main(sys.argv[1:]))
