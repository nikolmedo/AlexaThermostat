"""Checks against the real alexapy, which other integrations can upgrade at any time.

Home Assistant keeps a single alexapy for every integration, so the installed version
can be any one the manifest accepts. Only the HTTP layer is faked here: CI runs this
file on the oldest accepted version and on the newest one.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from aiohttp import ClientConnectionError, ClientSession, ContentTypeError
from packaging.requirements import Requirement
import pytest
from yarl import URL

from custom_components.alexa_thermostat.api import (
    AlexaAuth,
    AlexaAuthError,
    AlexaConnectionError,
)

ROOT = Path(__file__).parent.parent
EMAIL = "user@example.com"
UUID = "0123456789ABCDEF0123456789ABCDEF"


def _cookie(name: str, value: str) -> dict[str, Any]:
    return {
        "Name": name,
        "Value": value,
        "Path": "/",
        "Secure": True,
        "HttpOnly": False,
        "Expires": "1 Jan 2090 00:00:00 GMT",
    }


AMAZON = {
    "/auth/register": {
        "response": {
            "success": {
                "tokens": {
                    "bearer": {
                        "access_token": "Atna|new",
                        "refresh_token": "Atnr|new",
                        "expires_in": "3600",
                    },
                    "mac_dms": {"adp_token": "adp", "device_private_key": "key"},
                },
                "extensions": {"device_info": {"device_name": "Test"}},
            }
        }
    },
    "/auth/token": {"access_token": "Atna|refreshed", "expires_in": 3600},
    "/ap/exchangetoken/cookies": {
        "response": {
            "tokens": {
                "cookies": {
                    ".amazon.com": [
                        _cookie("session-id", "sid"),
                        _cookie("at-main", "at"),
                        _cookie("csrf", "csrf-1"),
                    ]
                }
            }
        }
    },
    "/api/users/me": {
        "id": "CUSTOMER",
        "email": EMAIL,
        "marketPlaceDomainName": "https://www.amazon.com",
    },
}


class FakeResponse:
    """The parts of aiohttp.ClientResponse that alexapy reads."""

    def __init__(self, method: str, url: URL, status: int, payload: Any) -> None:
        """Answer one request with a JSON payload."""
        self.method = method
        self.url = self.real_url = url
        self.status = status
        self.reason = "reason"
        self.history = ()
        self.headers: dict[str, str] = {}
        self.request_info = SimpleNamespace(method=method, url=url, headers={})
        self._payload = payload

    async def __aenter__(self) -> FakeResponse:
        """Support async with."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Support async with."""

    async def json(self, **kwargs: Any) -> Any:
        """Return the payload; Amazon answers refused requests with an HTML page."""
        if self._payload is None:
            raise ContentTypeError(self.request_info, ())
        return self._payload

    async def text(self, **kwargs: Any) -> str:
        """Return the payload as text."""
        return "<html></html>" if self._payload is None else json.dumps(self._payload)


TOKEN_PATHS = ("/auth/token", "/ap/exchangetoken/cookies")


class FakeAmazon:
    """Amazon's token endpoints, with switches for the ways they fail."""

    def __init__(self) -> None:
        """Start reachable and accepting tokens."""
        self.network_error: type[Exception] | None = None
        self.only_token_paths = False
        self.reject_tokens = False

    async def request(self, method: str, url: str | URL, **kwargs: Any) -> FakeResponse:
        """Replace ClientSession._request."""
        url = URL(url)
        # alexapy 1.33 falls back to posting the token request to amazon.com itself.
        token_request = url.path in TOKEN_PATHS or (method == "POST" and url.path == "/")
        if self.network_error and (token_request or not self.only_token_paths):
            raise self.network_error("offline")
        if self.reject_tokens or url.path not in AMAZON:
            return FakeResponse(method, url, 400, None)
        return FakeResponse(method, url, 200, AMAZON[url.path])


@pytest.fixture
def amazon() -> Generator[FakeAmazon]:
    """Send every request alexapy makes to a fake Amazon."""
    fake = FakeAmazon()
    with patch.object(ClientSession, "_request", side_effect=fake.request):
        yield fake


@pytest.fixture
async def auth(tmp_path: Path, amazon: FakeAmazon) -> AsyncGenerator[AlexaAuth]:
    """An AlexaAuth on the real alexapy, restored from a stored refresh token."""
    (tmp_path / ".storage").mkdir()
    alexa_auth = AlexaAuth(
        "amazon.com",
        EMAIL,
        lambda path: str(tmp_path / path),
        tokens={"refresh_token": "Atnr|stored"},
        device_uuid=UUID,
    )
    yield alexa_auth
    await alexa_auth.async_close()


async def test_resume_from_refresh_token(auth: AlexaAuth) -> None:
    """A stored refresh token gives the session and csrf value the client sends."""
    await auth.async_resume()

    assert not auth.session.closed
    assert auth.csrf == "csrf-1"
    assert auth.device_uuid == UUID
    assert auth.tokens["refresh_token"] == "Atnr|stored"
    assert auth.tokens["access_token"] == "Atna|refreshed"


async def test_browser_sign_in_gives_tokens(auth: AlexaAuth) -> None:
    """The code captured by the proxy is exchanged for tokens we can store."""
    auth._login.refresh_token = None
    auth._login.authorization_code = "CODE"

    await auth.async_finish_proxy_login()

    assert auth.tokens["refresh_token"] == "Atnr|new"
    assert auth.tokens["mac_dms"] == {"adp_token": "adp", "device_private_key": "key"}
    assert auth.csrf == "csrf-1"


@pytest.mark.parametrize("error", [ClientConnectionError, TimeoutError])
@pytest.mark.parametrize("only_token_paths", [False, True])
async def test_outage_is_not_a_rejected_token(
    auth: AlexaAuth, amazon: FakeAmazon, error: type[Exception], only_token_paths: bool
) -> None:
    """A network problem must retry later, not ask the user to sign in again."""
    amazon.network_error = error
    amazon.only_token_paths = only_token_paths

    with pytest.raises(AlexaConnectionError):
        await auth.async_resume()


async def test_rejected_token_asks_to_sign_in(auth: AlexaAuth, amazon: FakeAmazon) -> None:
    """A refresh token Amazon refuses is an authentication error."""
    amazon.reject_tokens = True

    with pytest.raises(AlexaAuthError):
        await auth.async_resume()


async def test_files_stay_apart_from_alexa_media_player(auth: AlexaAuth, tmp_path: Path) -> None:
    """The real alexapy writes its cookies under our prefix only."""
    await auth.async_resume()

    names = [path.name for path in tmp_path.rglob("*") if path.is_file()]
    assert names
    assert all(name.startswith("alexa_thermostat.") for name in names)


def test_requirement_never_fights_over_alexapy() -> None:
    """The manifest accepts whatever alexapy another integration pins.

    Regression (issue 15): with an exact pin, or an upper bound, Home Assistant
    downgrades the shared alexapy on every start and breaks Alexa Media Player.
    """
    manifest = json.loads(
        (ROOT / "custom_components" / "alexa_thermostat" / "manifest.json").read_text("utf-8")
    )
    requirement = next(
        req for req in map(Requirement, manifest["requirements"]) if req.name == "alexapy"
    )
    (minimum,) = requirement.specifier
    assert minimum.operator == ">="

    # CI tests the minimum by installing this file as is.
    pins = (ROOT / "requirements_test.txt").read_text("utf-8").splitlines()
    assert f"alexapy=={minimum.version}" in pins
