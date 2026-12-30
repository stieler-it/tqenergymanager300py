"""Async client for TQ Energy Manager JSON API."""
from __future__ import annotations

import asyncio
import json
from types import TracebackType
from typing import Any

import aiohttp

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DEFAULT_TIMEOUT = 10.0
SESSION_COOKIE = "PHPSESSID"

TQDATA_ACTIVE_POWER_PURCHASE = "active_power_purchase"
TQDATA_ACTIVE_ENERGY_PURCHASE = "active_energy_purchase"
TQDATA_ACTIVE_POWER_FEEDIN = "active_power_feedin"
TQDATA_ACTIVE_ENERGY_FEEDIN = "active_energy_feedin"
TQDATA_SUPPLY_FREQUENCY = "supply_frequency"

# OBIS codes of an EM300 as described in the docs at
# https://www.tq-group.com/filedownloads/files/products/automation/manuals/EM300_sensorbars/spezifikationen/TQ_EM_JSON-API.0104.pdf
_OBIS_FIELDS = {
    TQDATA_ACTIVE_POWER_PURCHASE: "1-0:1.4.0*255",
    TQDATA_ACTIVE_ENERGY_PURCHASE: "1-0:1.8.0*255",
    TQDATA_ACTIVE_POWER_FEEDIN: "1-0:2.4.0*255",
    TQDATA_ACTIVE_ENERGY_FEEDIN: "1-0:2.8.0*255",
    TQDATA_SUPPLY_FREQUENCY: "1-0:14.4.0*255",
}


class TqEnergyManagerError(Exception):
    """Base class for all errors raised by this library."""


class TqEnergyManagerConnectionError(TqEnergyManagerError):
    """The device could not be reached or answered with an HTTP error."""


class TqEnergyManagerAuthenticationError(TqEnergyManagerError):
    """The device rejected the serial number or password."""


class TqEnergyManagerResponseError(TqEnergyManagerError):
    """The device answered with a payload this library does not understand."""


class TqEnergyManagerJsonClient:
    """Async client to access the JSON API of an Energy Manager 300.

    Pass an existing ``aiohttp.ClientSession`` to share connections (for
    example the one Home Assistant provides). Without one, the client creates
    its own session; close it with ``close()`` or use the client as an async
    context manager.

    The device keeps a server-side session identified by the ``PHPSESSID``
    cookie. The client tracks that cookie itself instead of relying on the
    session's cookie jar: aiohttp's default jar ignores cookies from IP
    addresses, and a shared jar would mix devices. When the device session
    has expired, data requests are answered with ``{"authentication": false}``;
    ``fetch_data`` then logs in again once and retries.
    """

    def __init__(
        self,
        hostname: str,
        serialNumber: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Create object."""
        self.hostname = hostname
        self.serialNumber = serialNumber
        self.password = password
        self.timeout = timeout
        self._session = session
        self._close_session = False
        self._session_id: str | None = None
        self._logged_in = False
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> TqEnergyManagerJsonClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the HTTP session if this client created it."""
        if self._session is not None and self._close_session:
            await self._session.close()
            self._session = None
            self._close_session = False

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._close_session = True
        return self._session

    async def _request_json(
        self, method: str, path: str, data: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Send a request within the device session and decode the JSON object."""
        cookies = {SESSION_COOKIE: self._session_id} if self._session_id else None
        try:
            async with self._get_session().request(
                method,
                f"http://{self.hostname}/{path}",
                headers=HEADERS,
                cookies=cookies,
                data=data,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as response:
                if (cookie := response.cookies.get(SESSION_COOKIE)) is not None:
                    self._session_id = cookie.value
                response.raise_for_status()
                text = await response.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise TqEnergyManagerConnectionError(
                f"Error communicating with {self.hostname}: {err!r}"
            ) from err
        try:
            result = json.loads(text)
        except ValueError as err:
            raise TqEnergyManagerResponseError(
                f"Invalid JSON from {self.hostname}/{path}"
            ) from err
        if not isinstance(result, dict):
            raise TqEnergyManagerResponseError(
                f"Unexpected JSON from {self.hostname}/{path}: {result!r}"
            )
        return result

    async def login(self) -> None:
        """Log in to the JSON API with a new device session.

        Raises TqEnergyManagerAuthenticationError if the credentials are rejected,
        TqEnergyManagerConnectionError if the device cannot be reached and
        TqEnergyManagerResponseError if it answers with something unexpected.
        """
        async with self._lock:
            await self._login()

    async def _login(self) -> None:
        self._session_id = None
        self._logged_in = False

        # Opens the device session; it is expected before the login.
        await self._request_json("GET", "start.php")
        result = await self._request_json(
            "POST",
            "start.php",
            data={
                "login": self.serialNumber,
                "password": self.password,
                "save_login": "1",
            },
        )
        if result.get("authentication") is not True:
            raise TqEnergyManagerAuthenticationError(
                f"Login to {self.hostname} was rejected"
            )
        self._logged_in = True

    async def _fetch_raw(self) -> dict[str, Any] | None:
        """Return the raw data, or None if the session is not valid (anymore)."""
        data = await self._request_json("GET", "mum-webservice/data.php")
        if data.get("authentication") is False:
            return None
        return data

    async def fetch_data(self) -> dict[str, float]:
        """Fetch data from the Energy Manager, logging in when needed.

        Raises the same errors as ``login``.
        """
        async with self._lock:
            if not self._logged_in:
                await self._login()
            data = await self._fetch_raw()
            if data is None:
                # The session expired on the device: log in again and retry once.
                await self._login()
                data = await self._fetch_raw()
                if data is None:
                    self._logged_in = False
                    raise TqEnergyManagerAuthenticationError(
                        f"{self.hostname} rejected the session right after login"
                    )

        try:
            return {key: float(data[obis]) for key, obis in _OBIS_FIELDS.items()}
        except (KeyError, TypeError, ValueError) as err:
            raise TqEnergyManagerResponseError(
                f"Missing or invalid measurement in data from {self.hostname}: {err!r}"
            ) from err
