"""Async client for TQ Energy Manager JSON API."""
from __future__ import annotations

import asyncio
import json
from types import TracebackType
from typing import Any, TypeVar

import aiohttp

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DEFAULT_TIMEOUT = 10.0
SESSION_COOKIE = "PHPSESSID"

TQDATA_ACTIVE_POWER_PURCHASE = "active_power_purchase"
TQDATA_ACTIVE_ENERGY_PURCHASE = "active_energy_purchase"
TQDATA_ACTIVE_POWER_FEEDIN = "active_power_feedin"
TQDATA_ACTIVE_ENERGY_FEEDIN = "active_energy_feedin"
TQDATA_SUPPLY_FREQUENCY = "supply_frequency"

# OBIS codes of an EM100, EM210 and EM300 as described in the docs at
# https://www.tq-group.com/filedownloads/files/products/automation/manuals/EM300_sensorbars/spezifikationen/TQ_EM_JSON-API.0104.pdf
_OBIS_FIELDS = {
    TQDATA_ACTIVE_POWER_PURCHASE: "1-0:1.4.0*255",
    TQDATA_ACTIVE_ENERGY_PURCHASE: "1-0:1.8.0*255",
    TQDATA_ACTIVE_POWER_FEEDIN: "1-0:2.4.0*255",
    TQDATA_ACTIVE_ENERGY_FEEDIN: "1-0:2.8.0*255",
    TQDATA_SUPPLY_FREQUENCY: "1-0:14.4.0*255",
}

# Not measured by an EM100
_OPTIONAL_FIELDS = {TQDATA_ACTIVE_POWER_FEEDIN, TQDATA_ACTIVE_ENERGY_FEEDIN}

# Known locations of the token based API of an EM420, see
# https://tq-group.com/filedownloads/files/products/automation_new/spezifikationen/de/EM420/EM420.TPB.JSON.TQ-Systems.v2.4.0.pdf
# https://www.tq-group.com/filedownloads/files/products/automation/manuals/EM420_EM410_EM400_sensorbars/spezifikationen/EM420.TPB.SW.TQ-Systems.3.0.0.pdf
_TOKEN_API_PATHS = ("api/json/local", "api/json/gdr/local")

# Factors to convert to W, Wh and Hz
_UNIT_FACTORS = {
    "mW": 0.001,
    "W": 1.0,
    "mWh": 0.001,
    "Wh": 1.0,
    "mHz": 0.001,
    "Hz": 1.0,
}

_ClientT = TypeVar("_ClientT", bound="_BaseClient")


class TqEnergyManagerError(Exception):
    """Base class for all errors raised by this library."""


class TqEnergyManagerConnectionError(TqEnergyManagerError):
    """The device could not be reached or answered with an HTTP error."""


class TqEnergyManagerAuthenticationError(TqEnergyManagerError):
    """The device rejected the serial number or password."""


class TqEnergyManagerResponseError(TqEnergyManagerError):
    """The device answered with a payload this library does not understand."""


class _BaseClient:
    """Connection handling shared by the clients of all device types."""

    def __init__(
        self,
        hostname: str,
        session: aiohttp.ClientSession | None,
        timeout: float,
    ) -> None:
        self.hostname = hostname
        self.timeout = timeout
        self._session = session
        self._close_session = False
        self._lock = asyncio.Lock()

    async def __aenter__(self: _ClientT) -> _ClientT:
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

    def _check_response(self, response: aiohttp.ClientResponse) -> None:
        """Handle the cookies and the status of a response."""
        response.raise_for_status()

    async def _request_json(
        self,
        method: str,
        path: str,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a request and decode the JSON object in the response."""
        try:
            async with self._get_session().request(
                method,
                f"http://{self.hostname}/{path}",
                headers={**HEADERS, **(headers or {})},
                cookies=cookies,
                data=data,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            ) as response:
                self._check_response(response)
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


class TqEnergyManagerJsonClient(_BaseClient):
    """Async client to access the JSON API of an Energy Manager 100, 210 or 300.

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
        super().__init__(hostname, session, timeout)
        self.serialNumber = serialNumber
        self.password = password
        self._session_id: str | None = None
        self._logged_in = False

    def _check_response(self, response: aiohttp.ClientResponse) -> None:
        if (cookie := response.cookies.get(SESSION_COOKIE)) is not None:
            self._session_id = cookie.value
        super()._check_response(response)

    async def _session_request(
        self, method: str, path: str, data: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Send a request within the device session."""
        cookies = {SESSION_COOKIE: self._session_id} if self._session_id else None
        return await self._request_json(method, path, data=data, cookies=cookies)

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
        await self._session_request("GET", "start.php")
        result = await self._session_request(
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
        data = await self._session_request("GET", "mum-webservice/data.php")
        if data.get("authentication") is False:
            return None
        return data

    async def fetch_data(self) -> dict[str, float]:
        """Fetch data from the Energy Manager, logging in when needed.

        The feed-in values are left out if the device does not measure them.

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
            return {
                key: float(data[obis])
                for key, obis in _OBIS_FIELDS.items()
                if obis in data or key not in _OPTIONAL_FIELDS
            }
        except (KeyError, TypeError, ValueError) as err:
            raise TqEnergyManagerResponseError(
                f"Missing or invalid measurement in data from {self.hostname}: {err!r}"
            ) from err


class _NotFoundError(TqEnergyManagerResponseError):
    """The device does not know the requested path."""


class TqEnergyManagerTokenClient(_BaseClient):
    """Async client to access the JSON API of an Energy Manager 420.

    The API needs an access token, which is created and authorized in the web
    interface of the device (Profile > Access tokens).

    There are two documented variants of the API. They differ in path, envelope
    and value keys, but both describe the OBIS code and unit of every value at
    a config endpoint. The client reads that description once, so it needs no
    knowledge of the value keys. Results have the same keys and units as those
    of ``TqEnergyManagerJsonClient``.

    ``session`` works as described for ``TqEnergyManagerJsonClient``.
    """

    def __init__(
        self,
        hostname: str,
        token: str,
        session: aiohttp.ClientSession | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Create object."""
        super().__init__(hostname, session, timeout)
        self.token = token
        self._path: str | None = None
        # Measurement name -> (value key on the device, unit)
        self._fields: dict[str, tuple[str, str]] = {}

    def _check_response(self, response: aiohttp.ClientResponse) -> None:
        if response.status in (401, 403):
            raise TqEnergyManagerAuthenticationError(
                f"{self.hostname} rejected the access token"
            )
        if response.status == 404:
            raise _NotFoundError(f"{self.hostname}{response.url.path} does not exist")
        super()._check_response(response)

    async def _get(self, path: str) -> dict[str, Any]:
        return await self._request_json(
            "GET", path, headers={"Authorization": f"Bearer {self.token}"}
        )

    async def login(self) -> None:
        """Check the access token and read the description of the values.

        Raises TqEnergyManagerAuthenticationError if the token is rejected,
        TqEnergyManagerConnectionError if the device cannot be reached and
        TqEnergyManagerResponseError if it answers with something unexpected.
        """
        async with self._lock:
            await self._load_config()

    async def _load_config(self) -> None:
        self._path = None
        error: TqEnergyManagerResponseError | None = None
        for path in _TOKEN_API_PATHS:
            try:
                config = await self._get(f"{path}/config/smart-meter")
                self._fields = self._parse_config(config)
            except TqEnergyManagerResponseError as err:
                # Unknown paths may also be answered with an HTML page. Report
                # the variant that exists rather than the missing one.
                if error is None or isinstance(error, _NotFoundError):
                    error = err
                continue
            self._path = path
            return
        assert error is not None
        raise error

    def _parse_config(self, config: dict[str, Any]) -> dict[str, tuple[str, str]]:
        try:
            meter = config.get("gcrs", config)["smart-meter"]
            values = meter.get("configuration", meter)["values"]
            by_obis = {
                value.get("obis_code", value.get("obis")): (key, value["unit"])
                for key, value in values.items()
            }
            fields = {name: by_obis[obis] for name, obis in _OBIS_FIELDS.items()}
        except (AttributeError, KeyError, TypeError) as err:
            raise TqEnergyManagerResponseError(
                f"Unexpected description of values from {self.hostname}: {err!r}"
            ) from err
        for name, (_, unit) in fields.items():
            if unit not in _UNIT_FACTORS:
                raise TqEnergyManagerResponseError(
                    f"Unknown unit {unit!r} for {name} from {self.hostname}"
                )
        return fields

    async def _fetch_values(self) -> dict[str, float]:
        data = await self._get(f"{self._path}/values/smart-meter")
        try:
            values = data.get("GDRs", data)["smart-meter"]["values"]
            result = {
                name: round(float(values[key]) * _UNIT_FACTORS[unit], 3)
                for name, (key, unit) in self._fields.items()
            }
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise TqEnergyManagerResponseError(
                f"Missing or invalid measurement in data from {self.hostname}: {err!r}"
            ) from err
        # Software 3.5.0 describes the frequency as mHz, but the specifications say
        # Hz. In case older software sends mHz labelled as Hz, go by the magnitude.
        if result[TQDATA_SUPPLY_FREQUENCY] > 1000:
            result[TQDATA_SUPPLY_FREQUENCY] = round(
                result[TQDATA_SUPPLY_FREQUENCY] / 1000, 3
            )
        return result

    async def fetch_data(self) -> dict[str, float]:
        """Fetch data from the Energy Manager.

        Raises the same errors as ``login``.
        """
        async with self._lock:
            if self._path is None:
                await self._load_config()
                return await self._fetch_values()
            try:
                return await self._fetch_values()
            except TqEnergyManagerResponseError:
                # A firmware update may have changed the API: look again once.
                await self._load_config()
                return await self._fetch_values()
