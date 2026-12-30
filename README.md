# TQ-Automation Energy Manager

Python library to request data from TQ-Automation Energy Manager EM100, EM210, EM300 and EM420.

The EM100, EM210 and EM300 are also known as B-control Energy Manager, and the
EM300 as Kostal EM300LR.

The client is async and based on `aiohttp`.

Usage (see [Devices](#devices) for the client that fits your device):
```python
import asyncio

from tqenergymanager import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerError,
    TqEnergyManagerJsonClient,
)


async def main() -> None:
    async with TqEnergyManagerJsonClient(
        "192.168.251.22", "12345678", "Password"
    ) as client:
        try:
            print(await client.fetch_data())
        except TqEnergyManagerAuthenticationError:
            print("Serial number or password rejected")
        except TqEnergyManagerError as err:
            print(f"Could not read data: {err}")


asyncio.run(main())
```

`fetch_data()` returns a dictionary with these values:

| Key | Unit |
| --- | --- |
| `active_power_purchase` | W |
| `active_energy_purchase` | Wh |
| `active_power_feedin` | W |
| `active_energy_feedin` | Wh |
| `supply_frequency` | Hz |

## Devices

### EM100

- Client: `TqEnergyManagerJsonClient` with serial number and password.
- Only measures purchase: the result has no `active_power_feedin` and
  `active_energy_feedin`.
- Also sold as B-control Energy Manager EM100.
- Follows the specification, not tested on a real device.

### EM210

- Client: `TqEnergyManagerJsonClient` with serial number and password.
- Returns all values.
- Also sold as B-control Energy Manager EM210.
- Follows the specification, not tested on a real device.

### EM300

- Client: `TqEnergyManagerJsonClient` with serial number and password.
- Returns all values.
- Also sold as B-control Energy Manager EM-300 and Kostal EM300LR.

### EM420

- Client: `TqEnergyManagerTokenClient` with an access token. Create and authorize
  the token in the web interface of the device (Profile > Access tokens).
- Returns all values.
- Checked against data recorded from a device with software 3.5.0.

```python
async with TqEnergyManagerTokenClient("192.168.251.22", "eyJ...") as client:
    print(await client.fetch_data())
```

## Sessions and errors

To reuse connections, pass your own `aiohttp.ClientSession` as `session=`. The
client then never closes it. With
`TqEnergyManagerJsonClient`, the device session cookie (`PHPSESSID`) is tracked
by the client itself, so the session's cookie jar is not needed: aiohttp's
default jar ignores cookies from IP addresses, and a shared jar could mix up
several devices.

`fetch_data()` of this client logs in on first use and logs in again
automatically when the device reports that the session expired. Call `login()`
yourself only to check credentials up front. Concurrent calls on one client are serialized.

Errors (all subclasses of `TqEnergyManagerError`):

| Exception | Meaning |
| --- | --- |
| `TqEnergyManagerConnectionError` | Device unreachable, timeout or HTTP error |
| `TqEnergyManagerAuthenticationError` | Serial number and password, or access token, rejected |
| `TqEnergyManagerResponseError` | Malformed or incomplete payload |

## Upgrading from tqenergymanager300 3.x

The package was called `tqenergymanager300` before it supported the EM420. That
package gets no further updates. Install `tqenergymanager` instead and change the
import from `tqenergymanager300` to `tqenergymanager`. The classes and their
behavior are the same.

## Upgrading from 2.x

The client is async now: `await client.login()` and `await client.fetch_data()`.
It uses `aiohttp` instead of `requests` and accepts an optional `session`.
Close a client without an injected session with `await client.close()` or use
it as an async context manager. Python 3.10 or newer is required.

## Upgrading from 1.x

`login()` no longer returns `False` on failure; it raises one of the errors
above. `fetch_data()` no longer needs a prior `login()` and raises these errors
instead of `requests`/`json` exceptions or `KeyError`.

Special thanks to Kilian Knoll for an [example project](https://github.com/kilianknoll/EM300) how to access the API.

This project is not affiliated with TQ-Systems GmbH or any of its affiliates.
