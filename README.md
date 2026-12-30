# TQ-Automation Energy Manager 300

Python library to request data from TQ-Automation Energy Manager EM300 (aka B-control Energy Manager EM-300 aka Kostal EM300LR) and EM420.

The client is async and based on `aiohttp`.

Usage:
```python
import asyncio

from tqenergymanager300 import (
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

### Energy Manager EM420

The EM420 has a different API. Use `TqEnergyManagerTokenClient` with an access
token instead of the serial number and password. Create and authorize the token
in the web interface of the device (Profile > Access tokens):

```python
async with TqEnergyManagerTokenClient("192.168.251.22", "eyJ...") as client:
    print(await client.fetch_data())
```

It returns the same keys and units (W, Wh, Hz) and raises the same errors.
EM420 support follows the specifications of TQ-Systems and has not been
confirmed on a real device yet.

### Sessions and errors

To reuse connections, pass your own `aiohttp.ClientSession` as `session=`. The
client then never closes it. The device session cookie (`PHPSESSID`) is tracked
by the client itself, so the session's cookie jar is not needed: aiohttp's
default jar ignores cookies from IP addresses, and a shared jar could mix up
several devices.

`fetch_data()` logs in on first use and logs in again automatically when the
device reports that the session expired. Call `login()` yourself only to check
credentials up front. Concurrent calls on one client are serialized.

Errors (all subclasses of `TqEnergyManagerError`):

| Exception | Meaning |
| --- | --- |
| `TqEnergyManagerConnectionError` | Device unreachable, timeout or HTTP error |
| `TqEnergyManagerAuthenticationError` | Serial number and password, or access token, rejected |
| `TqEnergyManagerResponseError` | Malformed or incomplete payload |

### Upgrading from 2.x

The client is async now: `await client.login()` and `await client.fetch_data()`.
It uses `aiohttp` instead of `requests` and accepts an optional `session`.
Close a client without an injected session with `await client.close()` or use
it as an async context manager. Python 3.10 or newer is required.

### Upgrading from 1.x

`login()` no longer returns `False` on failure; it raises one of the errors
above. `fetch_data()` no longer needs a prior `login()` and raises these errors
instead of `requests`/`json` exceptions or `KeyError`.

Special thanks to Kilian Knoll for an [example project](https://github.com/kilianknoll/EM300) how to access the API.

This project is not affiliated with TQ-Systems GmbH or any of its affiliates.
