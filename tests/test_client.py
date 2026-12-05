"""Tests for the Energy Manager client."""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from tqenergymanager300 import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerConnectionError,
    TqEnergyManagerJsonClient,
    TqEnergyManagerResponseError,
)

DATA = {
    "1-0:1.4.0*255": 123.4,
    "1-0:1.8.0*255": 5000,
    "1-0:2.4.0*255": 0,
    "1-0:2.8.0*255": 250.5,
    "1-0:14.4.0*255": 50.01,
    "serial": "12345678",
}
EXPECTED = {
    "active_power_purchase": 123.4,
    "active_energy_purchase": 5000.0,
    "active_power_feedin": 0.0,
    "active_energy_feedin": 250.5,
    "supply_frequency": 50.01,
}
NOT_AUTHENTICATED = {"authentication": False}
START = {"serial": "12345678", "auth_mode": "pass", "authentication": False}
LOGIN_OK = {"serial": "12345678", "authentication": True}


def _response(payload: Any, status: int = 200) -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    if isinstance(payload, Exception):
        response.json.side_effect = payload
    else:
        response.json.return_value = payload
    if status >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(status)
    return response


class FakeDevice:
    """Answer requests by (method, path) from queued responses."""

    def __init__(self) -> None:
        self.queue: dict[tuple[str, str], list[Any]] = {}
        self.calls: list[tuple[str, str]] = []

    def add(self, method: str, path: str, *results: Any) -> None:
        self.queue.setdefault((method, path), []).extend(results)

    def request(self, method: str, url: str, **kwargs: Any) -> MagicMock:
        path = url.split("/", 3)[3]
        self.calls.append((method, path))
        result = self.queue[(method, path)].pop(0)
        if isinstance(result, requests.exceptions.RequestException):
            raise result
        if isinstance(result, MagicMock):
            return result
        return _response(result)

    def count(self, method: str, path: str) -> int:
        return self.calls.count((method, path))


@pytest.fixture
def device():
    fake = FakeDevice()
    with patch.object(requests.Session, "request", side_effect=fake.request):
        yield fake


@pytest.fixture
def client() -> TqEnergyManagerJsonClient:
    return TqEnergyManagerJsonClient("em300", "12345678", "secret", timeout=1)


def _expect_login(device: FakeDevice, result: Any = LOGIN_OK) -> None:
    device.add("GET", "start.php", START)
    device.add("POST", "start.php", result)


def test_fetch_logs_in_first(device: FakeDevice, client) -> None:
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", DATA)

    assert client.fetch_data() == EXPECTED
    assert device.count("POST", "start.php") == 1


def test_fetch_reuses_session(device: FakeDevice, client) -> None:
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", DATA, DATA)

    client.fetch_data()
    client.fetch_data()
    assert device.count("POST", "start.php") == 1


def test_expired_session_is_recovered(device: FakeDevice, client) -> None:
    _expect_login(device)
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", DATA, NOT_AUTHENTICATED, DATA)

    client.fetch_data()
    assert client.fetch_data() == EXPECTED
    assert device.count("POST", "start.php") == 2


def test_relogin_rejected(device: FakeDevice, client) -> None:
    _expect_login(device)
    _expect_login(device, {"authentication": False})
    device.add("GET", "mum-webservice/data.php", DATA, NOT_AUTHENTICATED)

    client.fetch_data()
    with pytest.raises(TqEnergyManagerAuthenticationError):
        client.fetch_data()


def test_session_rejected_right_after_login(device: FakeDevice, client) -> None:
    _expect_login(device)
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", NOT_AUTHENTICATED, NOT_AUTHENTICATED)

    with pytest.raises(TqEnergyManagerAuthenticationError):
        client.fetch_data()
    assert device.count("POST", "start.php") == 2


@pytest.mark.parametrize("result", [{"authentication": False}, {}, START])
def test_login_rejected(device: FakeDevice, client, result) -> None:
    _expect_login(device, result)
    with pytest.raises(TqEnergyManagerAuthenticationError):
        client.login()


def test_connection_error_does_not_relogin(device: FakeDevice, client) -> None:
    _expect_login(device)
    device.add(
        "GET", "mum-webservice/data.php", DATA, requests.exceptions.ConnectTimeout()
    )

    client.fetch_data()
    with pytest.raises(TqEnergyManagerConnectionError):
        client.fetch_data()
    assert device.count("POST", "start.php") == 1


def test_http_error(device: FakeDevice, client) -> None:
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", _response({}, status=500))
    with pytest.raises(TqEnergyManagerConnectionError):
        client.fetch_data()


def test_login_connection_error(device: FakeDevice, client) -> None:
    device.add("GET", "start.php", requests.exceptions.ConnectionError())
    with pytest.raises(TqEnergyManagerConnectionError):
        client.login()


@pytest.mark.parametrize(
    "payload",
    [
        ValueError("Expecting value"),
        ["not", "a", "dict"],
        {"1-0:1.4.0*255": 1},
        dict(DATA, **{"1-0:1.4.0*255": "n/a"}),
    ],
)
def test_malformed_payload_does_not_relogin(
    device: FakeDevice, client, payload
) -> None:
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", DATA, _response(payload))

    client.fetch_data()
    with pytest.raises(TqEnergyManagerResponseError):
        client.fetch_data()
    assert device.count("POST", "start.php") == 1


def test_requests_use_timeout(device: FakeDevice, client) -> None:
    _expect_login(device)
    device.add("GET", "mum-webservice/data.php", DATA)
    with patch.object(requests.Session, "request", wraps=device.request) as req:
        client.fetch_data()
    assert all(call.kwargs["timeout"] == 1 for call in req.call_args_list)
