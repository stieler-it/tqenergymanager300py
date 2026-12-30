"""Tests for the access token client against a fake EM420.

The payloads follow the examples in the specifications of TQ-Systems.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from tqenergymanager300 import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerConnectionError,
    TqEnergyManagerResponseError,
    TqEnergyManagerTokenClient,
)

TOKEN = "eyJ.test"
# OBIS code, key in API 2.4.0, key in the "gdr" API, unit, value
VALUES: list[tuple[str, str, str, str, float]] = [
    ("1-0:1.4.0*255", "active_power_+", "1099528667391", "mW", 4070700),
    ("1-0:1.8.0*255", "active_energy_+", "1099528929535", "mWh", 124596300),
    ("1-0:2.4.0*255", "active_power_-", "1099545444607", "mW", 0),
    ("1-0:2.8.0*255", "active_energy_-", "1099545706751", "mWh", 250500),
    ("1-0:14.4.0*255", "supply_frequency", "1099746771199", "Hz", 50.01),
    ("1-0:21.8.0*255", "active_energy_+_L1", "1099864473855", "mWh", 1),
]
EXPECTED = {
    "active_power_purchase": 4070.7,
    "active_energy_purchase": 124596.3,
    "active_power_feedin": 0.0,
    "active_energy_feedin": 250.5,
    "supply_frequency": 50.01,
}


class FakeEm420:
    """Serve one of the two documented API variants."""

    def __init__(self) -> None:
        self.variant = "local"
        self.html_for_unknown = False
        self.status = 200
        self.override: dict[str, Any] = {}
        self.values = {row[0]: row[4] for row in VALUES}
        self.units = {row[0]: row[3] for row in VALUES}
        self.requests: list[str] = []

    def _payload(self, kind: str) -> dict[str, Any]:
        gdr = self.variant == "gdr/local"
        key = 2 if gdr else 1
        if kind == "values":
            values = {row[key]: self.values[row[0]] for row in VALUES}
            meter: dict[str, Any] = {"status": "STATUS_OK", "values": values}
            return {"GDRs": {"smart-meter": meter}} if gdr else {"smart-meter": meter}
        obis = "obis" if gdr else "obis_code"
        described = {
            row[key]: {obis: row[0], "unit": self.units[row[0]]} for row in VALUES
        }
        if gdr:
            return {"gcrs": {"smart-meter": {"values": described}}}
        return {"smart-meter": {"id": "x", "configuration": {"values": described}}}

    async def handle(self, request: web.Request) -> web.Response:
        path = request.path.removeprefix("/api/json/")
        self.requests.append(path)
        if self.status != 200:
            return web.Response(status=self.status)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        for kind in ("config", "values"):
            if path == f"{self.variant}/{kind}/smart-meter":
                return web.json_response(
                    self.override.get(kind, self._payload(kind))
                )
        if self.html_for_unknown:
            return web.Response(text="<html></html>", content_type="text/html")
        return web.Response(status=404)


@pytest.fixture
async def device() -> AsyncIterator[tuple[FakeEm420, str]]:
    fake = FakeEm420()
    app = web.Application()
    app.router.add_get("/{path:.*}", fake.handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield fake, f"127.0.0.1:{server.port}"
    await server.close()


@pytest.mark.parametrize("html_for_unknown", [False, True])
@pytest.mark.parametrize("variant", ["local", "gdr/local"])
async def test_fetch(device, variant, html_for_unknown) -> None:
    fake, host = device
    fake.variant = variant
    fake.html_for_unknown = html_for_unknown
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        assert await client.fetch_data() == EXPECTED
        fake.requests.clear()
        assert await client.fetch_data() == EXPECTED
    assert fake.requests == [f"{variant}/values/smart-meter"]


async def test_frequency_in_millihertz_labelled_as_hertz(device) -> None:
    fake, host = device
    fake.values["1-0:14.4.0*255"] = 49987
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        data = await client.fetch_data()
    assert data["supply_frequency"] == 49.987


async def test_api_change_is_recovered(device) -> None:
    fake, host = device
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        await client.fetch_data()
        fake.variant = "gdr/local"
        assert await client.fetch_data() == EXPECTED


async def test_token_rejected(device) -> None:
    fake, host = device
    async with TqEnergyManagerTokenClient(host, "wrong") as client:
        with pytest.raises(TqEnergyManagerAuthenticationError):
            await client.login()
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        await client.fetch_data()
        fake.status = 403
        with pytest.raises(TqEnergyManagerAuthenticationError):
            await client.fetch_data()


async def test_server_error(device) -> None:
    fake, host = device
    fake.status = 500
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        with pytest.raises(TqEnergyManagerConnectionError):
            await client.login()


async def test_other_device(device) -> None:
    fake, host = device
    fake.variant = "none"
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        with pytest.raises(TqEnergyManagerResponseError):
            await client.login()


async def test_unknown_unit(device) -> None:
    fake, host = device
    fake.units["1-0:1.4.0*255"] = "horsepower"
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        with pytest.raises(TqEnergyManagerResponseError, match="horsepower"):
            await client.login()


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        ("config", {}),
        ("config", {"smart-meter": {"configuration": {"values": None}}}),
        ("values", {"smart-meter": {"values": None}}),
        ("values", {"smart-meter": {"values": {"active_power_+": 1}}}),
    ],
)
async def test_malformed_payload(device, kind, body) -> None:
    fake, host = device
    fake.override[kind] = body
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        with pytest.raises(TqEnergyManagerResponseError):
            await client.fetch_data()


async def test_real_device_data(device) -> None:
    """Data of an EM420 with software 3.5.0, from ha-tq-energymanager issue 3."""
    fake, host = device
    recorded = Path(__file__).with_name("em420_3.5.0.json").read_text("utf-8")
    fake.override = json.loads(recorded)
    async with TqEnergyManagerTokenClient(host, TOKEN) as client:
        assert await client.fetch_data() == {
            "active_power_purchase": 29.9,
            "active_energy_purchase": 14964156.0,
            "active_power_feedin": 0.0,
            "active_energy_feedin": 19419317.7,
            "supply_frequency": 50.018,
        }
