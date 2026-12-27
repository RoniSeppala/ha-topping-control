"""Faster replies through an ESPHome Bluetooth proxy.

The proxy connects with a short interval, but accepts the slower one that the DX5 II
asks for. This asks the proxy once for its own interval again. It is only an
optimisation: whatever goes wrong here, the connection stays as it is.
"""

import asyncio
import logging
from typing import Any

from bleak import BleakClient

_LOGGER = logging.getLogger(__name__)

# What ESPHome itself sets once a connection is ready (MEDIUM_* in ble_client_state.h):
# 8.75 to 11.25 ms in units of 1.25 ms, no latency, and 8 s in units of 10 ms. The
# longer interval for local adapters would slow down a connection that still has these.
MIN_INTERVAL = 7
MAX_INTERVAL = 9
LATENCY = 0
SUPERVISION_TIMEOUT = 800

# CONNECTION_PARAMS_SETTING of the ESPHome API, reported since ESPHome 2026.3. Without
# it, the library would log a warning for the user.
FEATURE = 1 << 7
LIBRARY = "bleak_esphome"

# The library itself would wait for 30 seconds.
REQUEST_TIMEOUT = 10
# How long the end of the connection waits for a request that was cancelled.
CANCEL_TIMEOUT = 1


class ProxyInterval:
    """Extend Home Assistant's client: end the request before the connection.

    Every name here must be new to the client, unless replacing its member is intended.
    """

    _interval_request: asyncio.Task[None] | None = None

    async def _end_interval_request(self) -> None:
        task = self._interval_request
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait((task,), timeout=CANCEL_TIMEOUT)

    async def stop_notify(self, *args: Any, **kwargs: Any) -> None:
        """End the request first, because this is the first step of the end."""
        await self._end_interval_request()
        parent: Any = super()
        await parent.stop_notify(*args, **kwargs)

    async def disconnect(self) -> None:
        """End the request first, also if there was no subscription to end."""
        await self._end_interval_request()
        parent: Any = super()
        await parent.disconnect()


def _supported(client: Any) -> bool:
    """Tell whether an ESPHome proxy that knows the request holds the connection."""
    backend = client._backend
    if type(backend).__module__.partition(".")[0] != LIBRARY:
        return False
    flags = backend._feature_flags
    return (
        type(flags) is int
        and bool(flags & FEATURE)
        and callable(backend.set_connection_params)
        and client.is_connected is True
    )


async def _request(client: Any) -> None:
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            await client.set_connection_params(
                MIN_INTERVAL, MAX_INTERVAL, LATENCY, SUPERVISION_TIMEOUT
            )
    except Exception as error:
        # Only the type, because the text contains the address.
        _LOGGER.debug(
            "The proxy did not shorten the connection interval: %s",
            type(error).__name__,
        )
    else:
        # The proxy replies before the device has agreed.
        _LOGGER.debug("The proxy was asked for a shorter connection interval")


def ask(client: BleakClient) -> None:
    """Ask in the background, once per connection. Other connections do not change."""
    if not isinstance(client, ProxyInterval) or client._interval_request is not None:
        return
    try:
        supported = _supported(client)
    except Exception:
        # The library is different, so do not ask.
        supported = False
    if supported:
        client._interval_request = asyncio.get_running_loop().create_task(
            _request(client)
        )
