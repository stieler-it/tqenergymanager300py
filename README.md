# TQ-Automation Energy Manager 300

Python library to request data from TQ-Automation Energy Manager EM300 (aka B-control Energy Manager EM-300 aka Kostal EM300LR).

Usage:
```python
from tqenergymanager300 import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerError,
    TqEnergyManagerJsonClient,
)

client = TqEnergyManagerJsonClient("192.168.251.22", "12345678", "Password")
try:
    print(client.fetch_data())
except TqEnergyManagerAuthenticationError:
    print("Serial number or password rejected")
except TqEnergyManagerError as err:
    print(f"Could not read data: {err}")
```

`fetch_data()` logs in on first use and logs in again automatically when the
device reports that the session expired. Call `login()` yourself only to check
credentials up front.

Errors (all subclasses of `TqEnergyManagerError`):

| Exception | Meaning |
| --- | --- |
| `TqEnergyManagerConnectionError` | Device unreachable, timeout or HTTP error |
| `TqEnergyManagerAuthenticationError` | Serial number or password rejected |
| `TqEnergyManagerResponseError` | Malformed or incomplete payload |

### Upgrading from 1.x

`login()` no longer returns `False` on failure; it raises one of the errors
above. `fetch_data()` no longer needs a prior `login()` and raises these errors
instead of `requests`/`json` exceptions or `KeyError`.

Special thanks to Kilian Knoll for an [example project](https://github.com/kilianknoll/EM300) how to access the API.

This project is not affiliated with TQ-Systems GmbH or any of its affiliates.
