"""Tests for the async Energy Manager client against a fake device."""
from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from tqenergymanager import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerConnectionError,
    TqEnergyManagerJsonClient,
    TqEnergyManagerResponseError,
)

SERIAL = "12345678"
PASSWORD = "secret"
DATA = {
    "1-0:1.4.0*255": 123.4,
    "1-0:1.8.0*255": 5000,
    "1-0:2.4.0*255": 0,
    "1-0:2.8.0*255": 250.5,
    "1-0:14.4.0*255": 50.01,
    "serial": SERIAL,
}
EXPECTED = {
    "active_power_purchase": 123.4,
    "active_energy_purchase": 5000.0,
    "active_power_feedin": 0.0,
    "active_energy_feedin": 250.5,
    "supply_frequency": 50.01,
}


class FakeDevice:
    """Mimic the session handling of an EM300 (firmware 2.04).

    Every response without a known PHPSESSID cookie starts a new session.
    Unauthenticated data requests get HTTP 200 with {"authentication": false}.
    """

    def __init__(self) -> None:
        self.sessions: dict[str, bool] = {}
        self.logins = 0
        self.data_requests = 0
        self.password = PASSWORD
        self.data_override: Callable[[], web.StreamResponse] | None = None
        self.delay = 0.0

    def _session(
        self, request: web.Request, response: web.StreamResponse
    ) -> str:
        sid = request.cookies.get("PHPSESSID")
        if sid not in self.sessions:
            sid = secrets.token_hex(16)
            self.sessions[sid] = False
            response.set_cookie("PHPSESSID", sid, path="/")
        return sid

    def expire_sessions(self) -> None:
        self.sessions.clear()

    async def start(self, request: web.Request) -> web.Response:
        response = web.json_response({})
        sid = self._session(request, response)
        if request.method == "POST":
            self.logins += 1
            form = await request.post()
            ok = form.get("login") == SERIAL and form.get("password") == self.password
            self.sessions[sid] = ok
        response.text = web.json_response(
            {"serial": SERIAL, "auth_mode": "pass", "authentication": self.sessions[sid]}
        ).text
        return response

    async def data(self, request: web.Request) -> web.StreamResponse:
        self.data_requests += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        response = web.json_response({})
        sid = self._session(request, response)
        if not self.sessions[sid]:
            response.text = '{"authentication":false}'
            return response
        if self.data_override is not None:
            return self.data_override()
        response.text = web.json_response(DATA).text
        return response


@pytest.fixture
async def device() -> AsyncIterator[tuple[FakeDevice, str]]:
    fake = FakeDevice()
    app = web.Application()
    app.router.add_route("*", "/start.php", fake.start)
    app.router.add_get("/mum-webservice/data.php", fake.data)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield fake, f"127.0.0.1:{server.port}"
    await server.close()


ClientFactory = Callable[..., Awaitable[TqEnergyManagerJsonClient]]


@pytest.fixture
async def make_client() -> AsyncIterator[ClientFactory]:
    clients: list[TqEnergyManagerJsonClient] = []

    async def _make(host: str, **kwargs: Any) -> TqEnergyManagerJsonClient:
        client = TqEnergyManagerJsonClient(host, SERIAL, PASSWORD, **kwargs)
        clients.append(client)
        return client

    yield _make
    for client in clients:
        await client.close()


async def test_fetch_logs_in_first(device, make_client) -> None:
    fake, host = device
    client = await make_client(host)

    assert await client.fetch_data() == EXPECTED
    assert fake.logins == 1


async def test_em100_has_no_feedin(device, make_client) -> None:
    fake, host = device
    data = {k: v for k, v in DATA.items() if ":2." not in k}
    fake.data_override = lambda: web.json_response(data)
    client = await make_client(host)

    assert await client.fetch_data() == {
        "active_power_purchase": 123.4,
        "active_energy_purchase": 5000.0,
        "supply_frequency": 50.01,
    }


async def test_fetch_reuses_device_session(device, make_client) -> None:
    fake, host = device
    client = await make_client(host)

    await client.fetch_data()
    await client.fetch_data()
    assert fake.logins == 1
    assert fake.data_requests == 2


async def test_expired_session_is_recovered(device, make_client) -> None:
    fake, host = device
    client = await make_client(host)
    await client.fetch_data()

    fake.expire_sessions()
    assert await client.fetch_data() == EXPECTED
    assert fake.logins == 2


async def test_relogin_rejected(device, make_client) -> None:
    fake, host = device
    client = await make_client(host)
    await client.fetch_data()

    fake.expire_sessions()
    fake.password = "changed"
    with pytest.raises(TqEnergyManagerAuthenticationError):
        await client.fetch_data()


async def test_login_rejected(device, make_client) -> None:
    fake, host = device
    fake.password = "other"
    client = await make_client(host)

    with pytest.raises(TqEnergyManagerAuthenticationError):
        await client.login()
    with pytest.raises(TqEnergyManagerAuthenticationError):
        await client.fetch_data()


async def test_shared_session_with_default_cookie_jar(device, make_client) -> None:
    """An injected session's jar ignores cookies from IPs; the client copes."""
    fake, host = device
    async with aiohttp.ClientSession() as session:
        client = await make_client(host, session=session)
        await client.fetch_data()
        await client.fetch_data()
        assert len(session.cookie_jar) == 0
        assert not session.closed
        await client.close()
        assert not session.closed
    assert fake.logins == 1


async def test_two_devices_on_one_session_do_not_mix(device, make_client) -> None:
    fake, host = device
    async with aiohttp.ClientSession() as session:
        first = await make_client(host, session=session)
        second = await make_client(host, session=session)
        await first.fetch_data()
        await second.fetch_data()
        await first.fetch_data()
        await second.fetch_data()
    assert fake.logins == 2


async def test_concurrent_fetches_log_in_once(device, make_client) -> None:
    fake, host = device
    client = await make_client(host)

    results = await asyncio.gather(*(client.fetch_data() for _ in range(5)))
    assert results == [EXPECTED] * 5
    assert fake.logins == 1


async def test_own_session_is_closed(device) -> None:
    _, host = device
    async with TqEnergyManagerJsonClient(host, SERIAL, PASSWORD) as client:
        await client.fetch_data()
        session = client._session
        assert session is not None
    assert session.closed


async def test_unreachable_device(make_client) -> None:
    client = await make_client("127.0.0.1:1", timeout=2)
    with pytest.raises(TqEnergyManagerConnectionError):
        await client.fetch_data()


async def test_timeout(device, make_client) -> None:
    fake, host = device
    client = await make_client(host, timeout=0.2)
    await client.fetch_data()

    fake.delay = 1
    with pytest.raises(TqEnergyManagerConnectionError):
        await client.fetch_data()
    assert fake.logins == 1


async def test_http_error_does_not_relogin(device, make_client) -> None:
    fake, host = device
    client = await make_client(host)
    await client.fetch_data()

    fake.data_override = lambda: web.Response(status=500)
    with pytest.raises(TqEnergyManagerConnectionError):
        await client.fetch_data()
    assert fake.logins == 1


@pytest.mark.parametrize(
    "body",
    [
        "<html>not json</html>",
        '["not", "a", "dict"]',
        '{"1-0:1.4.0*255": 1}',
        # Data interface switched off
        '{"serial": "12345678", "status": 0}',
        '{"1-0:1.4.0*255": 1, "1-0:1.8.0*255": 1, "1-0:2.4.0*255": "n/a",'
        ' "1-0:2.8.0*255": 1, "1-0:14.4.0*255": 1}',
        '{"1-0:1.4.0*255": "n/a", "1-0:1.8.0*255": 1, "1-0:2.4.0*255": 1,'
        ' "1-0:2.8.0*255": 1, "1-0:14.4.0*255": 1}',
    ],
)
async def test_malformed_payload_does_not_relogin(device, make_client, body) -> None:
    fake, host = device
    client = await make_client(host)
    await client.fetch_data()

    fake.data_override = lambda: web.Response(text=body)
    with pytest.raises(TqEnergyManagerResponseError):
        await client.fetch_data()
    assert fake.logins == 1
