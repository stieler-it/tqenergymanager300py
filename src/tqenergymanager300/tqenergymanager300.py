"""Client for TQ Energy Manager JSON API."""
from __future__ import annotations

from typing import Any

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DEFAULT_TIMEOUT = 10.0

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
    """Client to access JSON API of Energy Manager 300.

    The device keeps a server-side session. When it has expired, the device
    answers data requests with ``{"authentication": false}``; ``fetch_data``
    then logs in again once and retries, so callers do not handle expiry.
    """

    def __init__(
        self,
        hostname: str,
        serialNumber: str,
        password: str,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Create object."""
        self.hostname = hostname
        self.serialNumber = serialNumber
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()
        self._logged_in = False

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """Send a request and return the decoded JSON object."""
        try:
            response = self.session.request(
                method,
                f"http://{self.hostname}/{path}",
                headers=HEADERS,
                timeout=self.timeout,
                **kwargs,
            )
            response.raise_for_status()
        except requests.exceptions.RequestException as err:
            raise TqEnergyManagerConnectionError(
                f"Error communicating with {self.hostname}: {err}"
            ) from err
        try:
            data = response.json()
        except ValueError as err:
            raise TqEnergyManagerResponseError(
                f"Invalid JSON from {self.hostname}/{path}"
            ) from err
        if not isinstance(data, dict):
            raise TqEnergyManagerResponseError(
                f"Unexpected JSON from {self.hostname}/{path}: {data!r}"
            )
        return data

    def login(self) -> None:
        """Log in to the JSON API with a new session.

        Raises TqEnergyManagerAuthenticationError if the credentials are rejected,
        TqEnergyManagerConnectionError if the device cannot be reached and
        TqEnergyManagerResponseError if it answers with something unexpected.
        """
        self.session = requests.Session()
        self._logged_in = False

        # Opens the session; the device expects it before accepting the login.
        self._request_json("GET", "start.php")
        result = self._request_json(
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

    def _fetch_raw(self) -> dict[str, Any] | None:
        """Return the raw data, or None if the session is not valid (anymore)."""
        data = self._request_json("GET", "mum-webservice/data.php")
        if data.get("authentication") is False:
            return None
        return data

    def fetch_data(self) -> dict[str, float]:
        """Fetch data from the Energy Manager, logging in when needed.

        Raises the same errors as ``login``.
        """
        if not self._logged_in:
            self.login()
        data = self._fetch_raw()
        if data is None:
            # The session expired on the device: log in again and retry once.
            self.login()
            data = self._fetch_raw()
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
