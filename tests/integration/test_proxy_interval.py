"""Ask an ESPHome proxy for faster replies, with the real client and a simulated proxy.

The simulated client follows bleak_esphome 4.0.0 where the request depends on it: the
name of its module, the flags that the proxy reported, the warning without the flag, and
the errors that it raises.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import ExitStack
from typing import Any
from unittest.mock import patch

import bleak
import pytest
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.client import BaseBleakClient
from bleak.backends.service import BleakGATTService, BleakGATTServiceCollection
from bleak.exc import BleakError
from habluetooth import HaBluetoothConnector
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.components.bluetooth import (  # type: ignore[import-untyped]
    FakeRemoteScanner,
    generate_advertisement_data,
    generate_ble_device,
)

from custom_components.topping_control import (
    local_adapter,
    proxy_interval,
    transport,
)

from .conftest import (
    ADDRESS,
    NOTIFY_UUID,
    REQUEST,
    SERVICE_UUID,
    WIRE_PARTS,
    WRITE_UUID,
    reached,
    wait_until,
)
from .test_local_adapter import (
    INTERVAL,
    RECORDED_VOLUME,
    SHORTER,
    Kernel,
    kernel,
    persistent_session,
)

__all__ = ["kernel"]

PROXY = "AA:BB:CC:DD:00:08"
LIBRARY = logging.getLogger("bleak_esphome.backend.client")
# The flags of an ESPHome proxy with active connections before 2026.3, and since.
OLD_FLAGS = 0b0111_1111
NEW_FLAGS = 0b1111_1111
# What ESPHome 2026.12.2 itself sets after the discovery of the services.
STEADY = (7, 9, 0, 800)


class Proxy:
    """A proxy and what its connections did, in order."""

    def __init__(self) -> None:
        self.events: list[object] = []
        self.clients: list[Any] = []
        self.flags: object = NEW_FLAGS
        # How it answers the request: "ok", "silent", "stubborn" or an error.
        self.answer: str | Exception = "ok"
        self.asked = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def requests(self) -> list[object]:
        return [event for event in self.events if isinstance(event, tuple)]


class ESPHomeClient(BaseBleakClient):
    """The client of the library, reduced to one device."""

    proxy: Proxy

    def __init__(self, device: Any, **kwargs: Any) -> None:
        super().__init__(device, **kwargs)
        self._feature_flags: Any = self.proxy.flags
        self._connected = False
        self._notify: Any = None
        self.proxy.clients.append(self)

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def mtu_size(self) -> int:
        return 263

    async def connect(self, pair: bool, **kwargs: Any) -> None:
        assert pair is False
        services = BleakGATTServiceCollection()
        service = BleakGATTService(None, 16, SERVICE_UUID)
        services.add_service(service)
        for handle, uuid, properties in (
            (18, WRITE_UUID, ["write-without-response", "write"]),
            (20, NOTIFY_UUID, ["notify"]),
        ):
            services.add_characteristic(
                BleakGATTCharacteristic(
                    None,
                    handle,
                    uuid,
                    properties,  # type: ignore[arg-type]
                    lambda: 260,
                    service,
                )
            )
        self.services = services
        self._connected = True
        self.proxy.events.append("connect")

    async def disconnect(self) -> None:
        self.proxy.events.append("disconnect")
        self.lose()

    def lose(self) -> None:
        """End the connection, also when the device or the proxy does it."""
        if self._connected:
            self._connected = False
            if self._disconnected_callback is not None:
                self._disconnected_callback()

    async def set_connection_params(
        self, min_interval: int, max_interval: int, latency: int, timeout: int
    ) -> None:
        if not self._feature_flags & 1 << 7:
            LIBRARY.warning("Setting connection parameters is not available")
            return
        assert self._connected
        self.proxy.events.append((min_interval, max_interval, latency, timeout))
        self.proxy.asked.set()
        try:
            if isinstance(self.proxy.answer, Exception):
                raise self.proxy.answer
            if self.proxy.answer != "ok":
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.proxy.events.append("cancelled")
            if self.proxy.answer == "stubborn":
                await self.proxy.release.wait()
            raise

    async def start_notify(
        self, characteristic: Any, callback: Any, **kwargs: Any
    ) -> None:
        self._notify = callback

    async def stop_notify(self, characteristic: Any) -> None:
        self.proxy.events.append("stop_notify")

    async def write_gatt_char(
        self, characteristic: Any, data: Any, response: bool
    ) -> None:
        assert bytes(data) == REQUEST
        for part in WIRE_PARTS:
            asyncio.get_running_loop().call_soon(self._notify, bytearray(part))

    async def pair(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError

    async def unpair(self) -> None:
        raise AssertionError

    async def read_gatt_char(self, *args: Any, **kwargs: Any) -> bytearray:
        raise AssertionError

    async def read_gatt_descriptor(self, *args: Any, **kwargs: Any) -> bytearray:
        raise AssertionError

    async def write_gatt_descriptor(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError


def add_proxy(hass: HomeAssistant, stack: ExitStack, rssi: int = -40) -> Proxy:
    proxy = Proxy()
    client = type(
        "ESPHomeClient",
        (ESPHomeClient,),
        {"proxy": proxy, "__module__": LIBRARY.name},
    )
    scanner = FakeRemoteScanner(
        PROXY, PROXY, HaBluetoothConnector(client, PROXY, lambda: True), True
    )
    stack.callback(scanner.async_setup())
    stack.callback(bluetooth.async_register_scanner(hass, scanner))
    scanner.inject_advertisement(
        generate_ble_device(address=ADDRESS, name="TOPPING-DX5-II"),
        generate_advertisement_data(local_name="TOPPING-DX5-II", rssi=rssi),
    )
    return proxy


@pytest.fixture
async def proxy(hass: HomeAssistant, mock_bluetooth: None) -> AsyncIterator[Proxy]:
    assert await async_setup_component(hass, "bluetooth", {})
    with ExitStack() as stack:
        yield add_proxy(hass, stack)


@pytest.fixture(autouse=True)
def short_delay() -> Iterator[None]:
    with patch.object(transport, "SHORTEN_DELAY", 0.02):
        yield


def ours(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == proxy_interval.__name__]


def no_warnings(caplog: pytest.LogCaptureFixture) -> bool:
    return all(record.levelno < logging.WARNING for record in caplog.records)


async def check_status(session: transport.PersistentSession) -> None:
    status = await session.read_status()
    assert status.raw["volume"] == RECORDED_VOLUME


async def test_asked_once_per_connection(
    hass: HomeAssistant, proxy: Proxy, caplog: pytest.LogCaptureFixture
) -> None:
    """Also after a new connection, and nothing is asked before the delay."""
    caplog.set_level(logging.DEBUG)
    for number in range(1, 3):
        session = persistent_session()
        async with transport.async_persistent_session(hass, ADDRESS, session):
            assert len(proxy.requests) == number - 1
            proxy.asked.clear()
            await reached(proxy.asked)
            await asyncio.sleep(0.1)
            assert proxy.requests == [STEADY] * number
            await check_status(session)
    assert proxy.events == ["connect", STEADY, "stop_notify", "disconnect"] * 2
    assert [record.levelno for record in ours(caplog)] == [logging.DEBUG] * 2
    assert no_warnings(caplog)
    assert ADDRESS not in "".join(record.getMessage() for record in ours(caplog))


async def test_a_second_call_does_not_ask_again(
    hass: HomeAssistant, proxy: Proxy
) -> None:
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        await reached(proxy.asked)
        assert session.client is not None
        local_adapter.shorten_interval(session.client)
        await asyncio.sleep(0.05)
    assert proxy.requests == [STEADY]


@pytest.mark.parametrize("flags", [OLD_FLAGS, 0, None, "255", True])
async def test_proxy_without_the_feature(
    hass: HomeAssistant,
    proxy: Proxy,
    caplog: pytest.LogCaptureFixture,
    flags: object,
) -> None:
    """Not asked, because the library would log a warning for the user."""
    proxy.flags = flags
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        await asyncio.sleep(0.1)
        await check_status(session)
    assert proxy.requests == []
    assert ours(caplog) == []
    assert no_warnings(caplog)


@pytest.mark.parametrize("change", ["flags", "method", "module", "backend", "wrapper"])
async def test_changed_library(
    hass: HomeAssistant,
    proxy: Proxy,
    caplog: pytest.LogCaptureFixture,
    change: str,
) -> None:
    """Whatever is missing or different, the connection works as before."""
    caplog.set_level(logging.DEBUG)
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        client: Any = session.client
        backend = proxy.clients[0]
        with ExitStack() as stack:
            match change:
                case "flags":
                    del backend._feature_flags
                case "method":
                    backend.set_connection_params = None
                case "module":
                    stack.enter_context(
                        patch.object(type(backend), "__module__", "other.client")
                    )
                case "backend":
                    del client._backend
                    stack.callback(setattr, client, "_backend", backend)
                case "wrapper":
                    stack.enter_context(
                        patch.object(
                            bleak.BleakClient, "set_connection_params", lambda self: 0
                        )
                    )
            await asyncio.sleep(0.1)
        await check_status(session)
    assert proxy.requests == []
    assert [r.levelno for r in ours(caplog)] == [logging.DEBUG] * (change == "wrapper")
    assert no_warnings(caplog)


@pytest.mark.parametrize(
    "error",
    [BleakError(f"refused by {ADDRESS}"), TimeoutError(), ValueError(), OSError()],
)
async def test_refused(
    hass: HomeAssistant,
    proxy: Proxy,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """One line in the debug log without the address, and no second attempt."""
    caplog.set_level(logging.DEBUG)
    proxy.answer = error
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        await reached(proxy.asked)
        await asyncio.sleep(0.05)
        await check_status(session)
    (line,) = ours(caplog)
    assert line.levelno == logging.DEBUG
    assert type(error).__name__ in line.getMessage()
    assert ADDRESS not in line.getMessage()
    assert proxy.requests == [STEADY]


async def test_commands_do_not_wait_for_a_silent_proxy(
    hass: HomeAssistant, proxy: Proxy, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    proxy.answer = "silent"
    session = persistent_session()
    with patch.object(proxy_interval, "REQUEST_TIMEOUT", 0.2):
        async with transport.async_persistent_session(hass, ADDRESS, session):
            await reached(proxy.asked)
            await check_status(session)
            assert "cancelled" not in proxy.events
            await wait_until(lambda: ours(caplog))
            # The timeout ended only the request.
            assert proxy.clients[0].is_connected
            assert session.failure is None
    (line,) = ours(caplog)
    assert "TimeoutError" in line.getMessage()


async def test_the_end_of_the_session_ends_the_request_first(
    hass: HomeAssistant, proxy: Proxy, caplog: pytest.LogCaptureFixture
) -> None:
    """The request never overlaps the end of the connection."""
    caplog.set_level(logging.DEBUG)
    proxy.answer = "silent"
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        await reached(proxy.asked)
        client: Any = session.client
    assert proxy.events == [
        *("connect", STEADY, "cancelled", "stop_notify", "disconnect")
    ]
    assert client._interval_request.cancelled()
    assert ours(caplog) == []


async def test_a_request_that_cannot_be_cancelled_does_not_block_the_end(
    hass: HomeAssistant, proxy: Proxy
) -> None:
    proxy.answer = "stubborn"
    session = persistent_session()
    with patch.object(proxy_interval, "CANCEL_TIMEOUT", 0.02):
        async with transport.async_persistent_session(hass, ADDRESS, session):
            await reached(proxy.asked)
            client: Any = session.client
    assert proxy.events[-1] == "disconnect"
    assert not client.is_connected
    proxy.release.set()
    await asyncio.wait((client._interval_request,))


async def test_cancelled_while_the_request_is_ending(
    hass: HomeAssistant, proxy: Proxy
) -> None:
    """The connection is still released if its owner is cancelled again meanwhile."""
    proxy.answer = "stubborn"
    session = persistent_session()

    async def own() -> None:
        async with transport.async_persistent_session(hass, ADDRESS, session):
            await asyncio.Event().wait()

    owner = asyncio.create_task(own())
    await reached(proxy.asked)
    client: Any = session.client
    with patch.object(proxy_interval, "CANCEL_TIMEOUT", 0.05):
        owner.cancel()
        await wait_until(lambda: "cancelled" in proxy.events)
        assert "disconnect" not in proxy.events
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
    assert proxy.events[-1] == "disconnect"
    assert session.resolved
    assert ADDRESS not in hass.data[transport._TRANSACTIONS]
    proxy.release.set()
    await asyncio.wait((client._interval_request,))


@pytest.mark.parametrize("ended_by", ["device", "home_assistant"])
async def test_connection_that_ends_before_the_request(
    hass: HomeAssistant, proxy: Proxy, ended_by: str
) -> None:
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        if ended_by == "device":
            proxy.clients[0].lose()
            await asyncio.sleep(0.1)
    await asyncio.sleep(0.1)
    assert proxy.requests == []


async def test_connection_lost_during_the_request(
    hass: HomeAssistant, proxy: Proxy
) -> None:
    """The request ends with the session, and the next connection asks again."""
    proxy.answer = "silent"
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        await reached(proxy.asked)
        proxy.clients[0].lose()
        assert session.failure is not None
        client: Any = session.client
    assert client._interval_request.cancelled()
    proxy.answer = "ok"
    proxy.asked.clear()
    session = persistent_session()
    async with transport.async_persistent_session(hass, ADDRESS, session):
        await reached(proxy.asked)
        await check_status(session)
    assert proxy.requests == [STEADY] * 2


async def test_fresh_connection_does_not_ask(hass: HomeAssistant, proxy: Proxy) -> None:
    with patch.object(transport, "SHORTEN_DELAY", 0):
        status = await transport.async_get_status(hass, ADDRESS)
        await asyncio.sleep(0.05)
    assert status.raw["volume"] == RECORDED_VOLUME
    assert proxy.requests == []


@pytest.mark.parametrize("chosen", ["proxy", "adapter"])
async def test_beside_a_local_adapter(
    hass: HomeAssistant,
    kernel: Kernel,
    chosen: str,
) -> None:
    """Only the path that Home Assistant chose is asked, each with its own values."""
    with ExitStack() as stack:
        proxy = add_proxy(hass, stack, rssi=-20 if chosen == "proxy" else -90)
        session = persistent_session()
        async with transport.async_persistent_session(hass, ADDRESS, session):
            await wait_until(lambda: proxy.requests or SHORTER in kernel.events)
            await asyncio.sleep(0.05)
            await check_status(session)
    if chosen == "proxy":
        assert proxy.requests == [STEADY]
        assert kernel.events == []
    else:
        assert proxy.events == []
        assert kernel.events[0] == INTERVAL
        assert kernel.events[-1] == SHORTER


def test_values() -> None:
    """Valid for the Bluetooth specification, and never slower than what ESPHome sets."""
    low, high, latency, timeout = (
        proxy_interval.MIN_INTERVAL,
        proxy_interval.MAX_INTERVAL,
        proxy_interval.LATENCY,
        proxy_interval.SUPERVISION_TIMEOUT,
    )
    assert (low, high, latency, timeout) == STEADY
    assert 6 <= low <= high <= 3200
    assert timeout * 4 > (1 + latency) * high


async def test_no_other_member_of_the_library_is_replaced(
    hass: HomeAssistant, proxy: Proxy
) -> None:
    """A private member with the same name by accident would break the library."""
    ours = set(vars(proxy_interval.ProxyInterval))
    theirs = set(dir(bleak.BleakClient(ADDRESS)))
    assert {name for name in ours & theirs if not name.startswith("__")} == {
        "stop_notify",
        "disconnect",
    }
