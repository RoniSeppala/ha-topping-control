"""Connect through a local adapter with the real client and a simulated kernel."""

import asyncio
import errno
import json
import logging
import socket
import time
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from inspect import signature
from itertools import pairwise
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import bleak
import pytest
from bleak.backends.bluezdbus.client import BleakClientBlueZDBus
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection
from habluetooth import BaseHaScanner, HaBluetoothConnector, get_manager
from habluetooth.channels.att import ATTClient
from habluetooth.channels.bluez import MGMTBluetoothCtl
from habluetooth.channels.l2cap import L2CAPSocket
from habluetooth.client_mgmt import HaMgmtClient, MgmtClientData
from habluetooth.const import ConnectParams
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.components.bluetooth import (  # type: ignore[import-untyped]
    FakeRemoteScanner,
    generate_advertisement_data,
    generate_ble_device,
    inject_advertisement_with_source,
)

from custom_components.topping_control import (
    coordinator,
    local_adapter,
    persistent,
    transport,
)
from custom_components.topping_control.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODE,
    CONF_USB,
    CONNECTION_FRESH,
    DOMAIN,
)
from custom_components.topping_control.transport import BLUETOOTH, USB

from .conftest import (
    ADDRESS,
    FRAME,
    REQUEST,
    SERVICE_UUID,
    WIRE_PARTS,
    Simulation,
    advertise,
    decode_request,
    entity_ids,
    event_frame,
    response_frame,
    wait_until,
)
from .test_control import ControlDevice
from .test_failover import add_entry, failed, state_of, states
from .test_input_level import LEFT, SILENCE, question
from .test_usb_link import fingerprint
from .usb_dac import UsbPorts

ADAPTER = "AA:BB:CC:DD:00:09"
# In dx5_ii_status_wire.json, the independent decoding of the recorded reply.
RECORDED_VOLUME = 147
# The simulation accepts only what the library accepts, whose interface can change.
OPEN = signature(L2CAPSocket.create_connection)
LOAD = signature(MGMTBluetoothCtl.load_conn_params_explicit)
# Attribute handles of the simulated device.
FEATURES, WRITE, NOTIFY, SUBSCRIPTION = 0x0003, 0x0012, 0x0014, 0x0015


class LocalScanner(BaseHaScanner):
    """An adapter of this computer that has seen the device."""

    def __init__(self, device: BLEDevice, advertisement: AdvertisementData) -> None:
        super().__init__(ADAPTER, "hci0", connectable=True)
        self.seen = {device.address: (device, advertisement)}

    @property
    def discovered_devices(self) -> list[BLEDevice]:
        return [device for device, _ in self.seen.values()]

    @property
    def discovered_devices_and_advertisement_data(
        self,
    ) -> dict[str, tuple[BLEDevice, AdvertisementData]]:
        return self.seen

    def get_discovered_device_advertisement_data(
        self, address: str
    ) -> tuple[BLEDevice, AdvertisementData] | None:
        return self.seen.get(address)


class Kernel:
    """A kernel socket with a device behind it which is a GATT client as well."""

    # Service range and UUID, and characteristic handles, properties and UUID.
    SERVICES = ((0x0001, 0x0003, 0x1801), (0x0010, 0x0015, 0x90FB))
    CHARACTERISTICS = (
        (0x0002, 0x0A, FEATURES, 0x2B29),
        (0x0011, 0x0C, WRITE, 0x8EFA),
        (0x0013, 0x10, NOTIFY, 0x9CF1),
    )

    def __init__(self) -> None:
        self.events: list[object] = []
        self.sent: list[bytes] = []
        self.connect_errors: list[Exception] = []
        self.usable = True
        self.answers = True
        # The largest packet that the device agrees to.
        self.mtu = 263
        self.closed = 0
        self.ended: AsyncMock
        self.scanner: LocalScanner
        self.remove_adapter: Callable[[], None]
        self.on_data: Callable[[bytes], None]
        self.on_close: Callable[[Exception | None], None]

    def load(self, *args: object) -> bool:
        LOAD.bind(None, *args)
        self.events.append(args)
        return True

    @property
    def accepted_maximum(self) -> object:
        """The largest interval that the device can ask for without a refusal.

        Linux takes it from the values that were loaded last before the connection, and
        no later load changes it (hci_le_create_conn_sync, load_conn_param).
        """
        opened = max(i for i, event in enumerate(self.events) if event == CONNECTION)
        before = self.events[opened - 1]
        assert isinstance(before, tuple)
        return before[4]

    async def create_connection(self, **kwargs: Any) -> Kernel:
        OPEN.bind(**kwargs)
        self.events.append(
            (kwargs["source"], kwargs["address"], kwargs["address_type"])
        )
        if self.connect_errors:
            raise self.connect_errors.pop(0)
        self.on_data, self.on_close = kwargs["on_data"], kwargs["on_close"]
        # The device asks for the MTU before it answers our request.
        self.receive(b"\x02" + self.mtu.to_bytes(2, "little"))
        return self

    def receive(self, data: str | bytes) -> None:
        data = bytes.fromhex(data) if isinstance(data, str) else data
        asyncio.get_running_loop().call_soon(self.on_data, data)

    def close(self) -> None:
        self.closed += 1

    async def send(self, data: bytes) -> None:
        self.sent.append(data)
        if not self.answers:
            return
        match data[0]:
            case 0x02:
                self.receive(b"\x03" + self.mtu.to_bytes(2, "little"))
                # Discovery by the device overlaps ours.
                self.receive("10 0100 ffff 0028")
            case 0x04:
                start, end = self.range(data)
                found = start <= SUBSCRIPTION <= end
                self.receive("05 01 1500 0229" if found else self.none(data))
            case 0x08:
                start, end = self.range(data)
                for handle, properties, value, uuid in self.CHARACTERISTICS:
                    if start <= handle <= end:
                        self.receive(
                            b"\x09\x07"
                            + handle.to_bytes(2, "little")
                            + bytes([properties])
                            + value.to_bytes(2, "little")
                            + uuid.to_bytes(2, "little")
                        )
                        return
                self.receive(self.none(data))
            case 0x10:
                start, _ = self.range(data)
                entries = [
                    b"".join(part.to_bytes(2, "little") for part in service)
                    for service in self.SERVICES
                    if service[0] >= start
                ]
                self.receive(
                    b"\x11\x06" + b"".join(entries) if entries else self.none(data)
                )
            case 0x12:
                self.receive("13")
            case 0x52:
                assert data[3:] == REQUEST
                for part in WIRE_PARTS:
                    self.receive(b"\x1b" + NOTIFY.to_bytes(2, "little") + part)

    @staticmethod
    def range(data: bytes) -> tuple[int, int]:
        return int.from_bytes(data[1:3], "little"), int.from_bytes(data[3:5], "little")

    @staticmethod
    def none(data: bytes) -> bytes:
        """Report that no attribute is left."""
        return b"\x01" + data[:3] + b"\x0a"

    @property
    def written(self) -> list[int]:
        """List the handles that were written."""
        return [
            int.from_bytes(data[1:3], "little")
            for data in self.sent
            if data[0] in (0x12, 0x52)
        ]


@pytest.fixture
async def kernel(hass: HomeAssistant, mock_bluetooth: None) -> AsyncIterator[Kernel]:
    """Provide a local adapter and record what reaches the kernel."""
    async with local(hass, Kernel()) as simulated:
        yield simulated


@asynccontextmanager
async def local[K: Kernel](hass: HomeAssistant, simulated: K) -> AsyncIterator[K]:
    """Put a simulated kernel behind the only adapter."""
    assert await async_setup_component(hass, "bluetooth", {})
    simulated.ended = AsyncMock()
    control: Any = get_manager().get_bluez_mgmt_ctl()
    control.load_conn_params_explicit.side_effect = simulated.load
    control.protocol = Mock()
    device = generate_ble_device(
        ADDRESS,
        "TOPPING-DX5-II",
        {
            "path": f"/org/bluez/hci0/dev_{ADDRESS.replace(':', '_')}",
            "props": {"AddressType": "public"},
        },
    )
    advertisement = generate_advertisement_data(local_name=device.name, rssi=-50)
    scanner = simulated.scanner = LocalScanner(device, advertisement)
    remove = bluetooth.async_register_scanner(hass, scanner)
    simulated.remove_adapter = remove
    inject_advertisement_with_source(hass, device, advertisement, ADAPTER)
    with (
        patch.object(L2CAPSocket, "create_connection", simulated.create_connection),
        patch.object(local_adapter, "can_use_l2cap", lambda: simulated.usable),
        patch.object(local_adapter, "wait_for_disconnect", simulated.ended),
        patch.object(local_adapter, "_warned", set()),
    ):
        yield simulated
    if get_manager().async_scanner_by_source(ADAPTER) is scanner:
        remove()


INTERVAL = (0, ADDRESS, 1, 24, 100, 0, 1000)
SHORTER = (0, ADDRESS, 1, 24, 40, 0, 1000)
CONNECTION = (ADAPTER, ADDRESS, 1)
# The device asks for 90 to 110 ms, in units of 1.25 ms.
DEVICE_MAXIMUM = 88


def persistent_session() -> transport.PersistentSession:
    return transport.PersistentSession(lambda _: None, lambda: None)


async def test_status_through_a_local_adapter(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    status = await transport.async_get_status(hass, ADDRESS)
    assert status.raw["volume"] == RECORDED_VOLUME
    # The interval that the device asks for is allowed before the connection, and
    # nothing replaces it afterwards.
    assert kernel.events == [INTERVAL, CONNECTION, INTERVAL]
    control: Any = get_manager().get_bluez_mgmt_ctl()
    control.load_conn_params.assert_not_called()
    # The device's own requests are answered and not taken for responses.
    assert bytes.fromhex("03 0701") in kernel.sent
    assert bytes.fromhex("02 0701") in kernel.sent
    assert bytes.fromhex("01 10 0000 06") in kernel.sent
    # The write by BlueZ which silences the device is absent.
    assert kernel.written == [SUBSCRIPTION, WRITE, SUBSCRIPTION]
    assert kernel.closed == 1
    # The kernel ends the connection later than the channel.
    kernel.ended.assert_awaited_once()
    assert not hass.data[transport._TRANSACTIONS]
    # Only the characteristics of the control service were read.
    ranges = {kernel.range(data)[0] for data in kernel.sent if data[0] == 0x08}
    assert min(ranges) == 0x0010


@pytest.mark.parametrize("mtu", [100, 247, 263, 517])
async def test_the_smaller_packet_size_applies(
    hass: HomeAssistant, kernel: Kernel, mtu: int
) -> None:
    """A device that offers less still works, but a whole PEQ profile needs 260 bytes."""
    kernel.mtu = mtu
    session = transport.PersistentSession(lambda _: None, lambda: None)
    async with transport.async_persistent_session(hass, ADDRESS, session):
        status = await session.read_status()
        assert status.raw["volume"] == RECORDED_VOLUME
        assert session._write is not None
        capacity = session._write.max_write_without_response_size
        assert capacity == min(mtu, 263) - 3
        assert {"write", "write-without-response"} <= set(session._write.properties)
        assert session.client is not None
        # The longest write that needs no preparation, which BlueZ would add.
        await session.client.write_gatt_char(
            session._write, bytes(capacity), response=True
        )
        assert kernel.sent[-1] == b"\x12\x12\x00" + bytes(capacity)


async def test_first_advertisement(hass: HomeAssistant, kernel: Kernel) -> None:
    """The setup starts before the adapter lists the device that it reports."""
    seen, kernel.scanner.seen = kernel.scanner.seen, {}

    async def wait(*_: object) -> None:
        kernel.scanner.seen = seen

    with patch("bleak_retry_connector.wait_for_disconnect", wait):
        status = await transport.async_get_status(hass, ADDRESS)
    assert status.raw["volume"] == RECORDED_VOLUME
    assert kernel.events == [INTERVAL, CONNECTION, INTERVAL]


async def test_proxy_alone_keeps_the_client(
    hass: HomeAssistant, simulation: Simulation
) -> None:
    advertise(hass, source="proxy")
    base = bleak.BleakClient
    with patch.object(local_adapter, "can_use_l2cap") as probe:
        assert local_adapter.client_class(hass, base, SERVICE_UUID) is base
        await transport.async_get_status(hass, ADDRESS)
    probe.assert_not_called()
    (connection,) = simulation.connect.call_args_list
    assert not issubclass(connection.args[0], local_adapter.KernelRoute)


async def test_proxy_beside_a_local_adapter(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    """The path that Home Assistant chooses decides, and a proxy is not changed."""
    client = local_adapter.client_class(hass, bleak.BleakClient, SERVICE_UUID)
    assert issubclass(client, local_adapter.KernelRoute)
    device = generate_ble_device(ADDRESS, "TOPPING-DX5-II", {"source": "proxy"})
    connector = Mock()
    scanner = Mock(connector=connector, adapter_idx=0)
    instance: Any = client(device, _is_retry_client=True)
    # An earlier attempt went through the local adapter.
    instance._kernel = True
    route = instance._async_get_backend_for_ble_device(Mock(), scanner, device)
    assert route.client is connector.client
    instance._load_conn_params(scanner, device, ConnectParams.FAST, False, "")
    control: Any = get_manager().get_bluez_mgmt_ctl()
    control.load_conn_params.assert_called_once()
    assert kernel.events == []


async def test_missing_permission(
    hass: HomeAssistant, kernel: Kernel, caplog: pytest.LogCaptureFixture
) -> None:
    kernel.usable = False
    device = bluetooth.async_ble_device_from_address(hass, ADDRESS)
    assert device is not None
    client = local_adapter.client_class(hass, bleak.BleakClient, SERVICE_UUID)
    instance: Any = client(device, _is_retry_client=True)
    for _ in range(2):
        route = instance._async_get_backend_for_ble_device(
            get_manager(), kernel.scanner, device
        )
        assert issubclass(route.client, BleakClientBlueZDBus)
    assert [record.levelno for record in warnings(caplog)] == [logging.WARNING]
    assert "NET_ADMIN" in caplog.text


@pytest.mark.parametrize("missing", ["module", "method"])
async def test_changed_library(
    hass: HomeAssistant,
    kernel: Kernel,
    caplog: pytest.LogCaptureFixture,
    missing: str,
) -> None:
    """The library is not declared stable, and a change must not break proxies."""
    base: Any = type("Client", (), {}) if missing == "method" else bleak.BleakClient
    with patch.object(local_adapter, "AVAILABLE", missing != "module"):
        for _ in range(2):
            assert local_adapter.client_class(hass, base, SERVICE_UUID) is base
    assert [record.levelno for record in warnings(caplog)] == [logging.WARNING]


@pytest.mark.parametrize(
    ("owner", "member"),
    [
        (local_adapter, "MgmtClientData"),
        (local_adapter, "KernelClient"),
        (local_adapter, "PeerClient"),
        (local_adapter, "get_manager"),
        (ATTClient, "exchange_mtu"),
        (HaMgmtClient, "_build_services"),
    ],
)
@pytest.mark.parametrize("change", ["missing", "signature"])
async def test_changed_private_member(
    hass: HomeAssistant,
    kernel: Kernel,
    caplog: pytest.LogCaptureFixture,
    owner: Any,
    member: str,
    change: str,
) -> None:
    """Without a member of the library, the connection takes the normal way."""
    error: Exception = (
        AttributeError(f"no attribute '{member}'")
        if change == "missing"
        else TypeError(f"{member}() got an unexpected keyword argument")
    )
    normal = AsyncMock()
    with (
        patch.object(owner, member, Mock(side_effect=error)),
        patch.object(BleakClientBlueZDBus, "connect", normal),
    ):
        client: Any = await connect(hass)
    normal.assert_awaited_once()
    assert isinstance(client._backend, BleakClientBlueZDBus)
    # Nothing was written to the device, and the channel is closed again.
    assert kernel.written == []
    assert kernel.closed == kernel.events.count(CONNECTION)
    assert kernel.scanner.connecting_count == 0
    assert [record.levelno for record in warnings(caplog)] == [logging.WARNING]
    assert "is not supported" in caplog.text
    # The next connection tries the preferred way again.
    status = await transport.async_get_status(hass, ADDRESS)
    assert status.raw["volume"] == RECORDED_VOLUME


async def test_changed_scanner_with_a_proxy(
    hass: HomeAssistant, simulation: Simulation, caplog: pytest.LogCaptureFixture
) -> None:
    """A proxy still works if scanners no longer tell which of them are local."""
    advertise(hass, source="proxy")
    base = bleak.BleakClient
    with patch.object(
        bluetooth, "async_current_scanners", return_value=[object(), object()]
    ):
        assert local_adapter.client_class(hass, base, SERVICE_UUID) is base
        await transport.async_get_status(hass, ADDRESS)
    assert [record.levelno for record in warnings(caplog)] == [logging.WARNING]


async def test_unrelated_error_of_a_proxy_is_kept(
    hass: HomeAssistant, kernel: Kernel, caplog: pytest.LogCaptureFixture
) -> None:
    """Only a connection through the local adapter has another way."""
    client = local_adapter.client_class(hass, bleak.BleakClient, SERVICE_UUID)
    device = generate_ble_device(ADDRESS, "TOPPING-DX5-II", {"source": "proxy"})
    instance: Any = client(device, _is_retry_client=True)
    with (
        patch.object(bleak.BleakClient, "connect", side_effect=TypeError("other")),
        pytest.raises(TypeError, match="other"),
    ):
        await instance.connect()
    assert warnings(caplog) == []


def warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == local_adapter.__name__ and record.levelno > logging.DEBUG
    ]


async def test_interval_that_cannot_be_loaded(
    hass: HomeAssistant, kernel: Kernel, caplog: pytest.LogCaptureFixture
) -> None:
    """The status is still read, and the log explains the later disconnections."""
    with patch.object(local_adapter, "get_manager") as manager:
        manager.return_value.get_bluez_mgmt_ctl.return_value = None
        status = await transport.async_get_status(hass, ADDRESS)
    assert status.raw["volume"] == RECORDED_VOLUME
    assert caplog.text.count("will disconnect after about 50 seconds") == 1


@pytest.mark.parametrize(
    "error", [OSError(errno.EBUSY, "Device or resource busy"), TimeoutError()]
)
async def test_connection_is_tried_again(
    hass: HomeAssistant, kernel: Kernel, error: Exception
) -> None:
    kernel.connect_errors = [error]
    assert (await transport.async_get_status(hass, ADDRESS)).raw[
        "volume"
    ] == RECORDED_VOLUME
    assert kernel.events.count(CONNECTION) == 2


async def test_device_disconnects(hass: HomeAssistant, kernel: Kernel) -> None:
    client: Any = await connect(hass)
    lost = Mock()
    client.set_disconnected_callback(lost)
    kernel.on_close(ConnectionResetError())
    assert not client.is_connected
    with pytest.raises(BleakError):
        await client.write_gatt_char(WRITE, b"\x00", response=False)
    await client.disconnect()
    lost.assert_called_once_with(client)
    assert kernel.closed == 1


async def test_device_disconnects_during_discovery(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    kernel.answers = False
    task = asyncio.create_task(transport.async_get_status(hass, ADDRESS))
    await wait_until(lambda: len(kernel.sent) >= 2)
    kernel.answers = True
    kernel.on_close(None)
    assert (await task).raw["volume"] == RECORDED_VOLUME
    assert kernel.events.count(CONNECTION) == 2
    assert kernel.closed == 2


async def test_adapter_removed_during_the_connection_attempt(
    hass: HomeAssistant, kernel: Kernel, caplog: pytest.LogCaptureFixture
) -> None:
    """This is no sign of a changed library, so the preferred way stays in use."""
    device = bluetooth.async_ble_device_from_address(hass, ADDRESS)
    assert device is not None
    client = local_adapter.client_class(hass, bleak.BleakClient, SERVICE_UUID)
    instance: Any = client(device, _is_retry_client=True)
    open_channel = kernel.create_connection

    async def remove_adapter(**kwargs: Any) -> Kernel:
        kernel.remove_adapter()
        return await open_channel(**kwargs)

    with (
        patch.object(L2CAPSocket, "create_connection", remove_adapter),
        pytest.raises(BleakError, match="unregistered during connect"),
    ):
        await instance.connect()
    assert not instance.is_connected
    assert instance._backend is None
    assert kernel.closed == 1
    assert not instance._unsupported
    assert warnings(caplog) == []


async def test_adapter_removed_and_the_disconnection_fails(
    hass: HomeAssistant, kernel: Kernel, caplog: pytest.LogCaptureFixture
) -> None:
    """The library then gives the connection up and reports its end.

    A proxy that is gone behaves like this, and its connections use the same class if
    there is a local adapter as well.
    """
    client: Any = await connect(hass)
    lost = Mock()
    client.set_disconnected_callback(lost)
    with patch.object(
        client._backend, "disconnect", AsyncMock(side_effect=BleakError("gone"))
    ) as disconnect:
        kernel.remove_adapter()
        await wait_until(lambda: lost.called or "Background task" in caplog.text)
    disconnect.assert_awaited_once()
    lost.assert_called_once_with(client)
    assert not client.is_connected
    assert "Background task" not in caplog.text


def test_no_other_member_of_the_library_is_replaced(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    """A private member with the same name by accident would break the library."""
    base: Any = bleak.BleakClient
    ours = set(vars(local_adapter.KernelRoute)) | {"_service", "_hass"}
    theirs = set(dir(base(ADDRESS)))
    assert {name for name in ours & theirs if not name.startswith("__")} == {
        "connect",
        "_async_get_backend_for_ble_device",
        "_load_conn_params",
    }


async def test_cancelled_connection_is_released(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    kernel.answers = False
    task = asyncio.create_task(transport.async_get_status(hass, ADDRESS))
    await wait_until(lambda: len(kernel.sent) >= 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert kernel.closed == 1
    assert kernel.scanner.connecting_count == 0
    assert not hass.data[transport._TRANSACTIONS]


async def test_unexpected_messages(hass: HomeAssistant, kernel: Kernel) -> None:
    """Commands, confirmations and empty messages get no answer and do no harm."""
    client: Any = await connect(hass)
    sent = len(kernel.sent)
    for message in ("", "52 0100 00", "d2 0100 00", "1e", "13", "1b", "0a 0100"):
        kernel.receive(message)
    await wait_until(lambda: len(kernel.sent) > sent)
    await asyncio.sleep(0)
    assert kernel.sent[sent:] == [bytes.fromhex("01 0a 0000 06")]
    assert client.is_connected
    await client.disconnect()


def test_address_type() -> None:
    for name, number in (("public", 1), ("random", 2)):
        device = generate_ble_device(ADDRESS, "", {"props": {"AddressType": name}})
        assert local_adapter.address_type(device) == number


async def connect(hass: HomeAssistant) -> Any:
    device = bluetooth.async_ble_device_from_address(hass, ADDRESS)
    assert device is not None
    client = local_adapter.client_class(hass, bleak.BleakClient, SERVICE_UUID)
    return await establish_connection(client, device, "test", use_services_cache=False)


def test_interval_values() -> None:
    """The limits of the Bluetooth specification, in the units of the kernel."""
    _, _, _, low, high, latency, timeout = SHORTER
    assert 6 <= low <= high <= 3200
    assert 10 <= timeout <= 3200
    assert timeout * 10 > (1 + latency) * high * 1.25 * 2


async def test_shorter_interval_once_per_connection(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    """The device asks first, and a later request of the device is still accepted."""
    with patch.object(transport, "SHORTEN_DELAY", 0.05):
        for _ in range(2):
            kernel.events.clear()
            session = persistent_session()
            async with transport.async_persistent_session(hass, ADDRESS, session):
                assert kernel.events == [INTERVAL, CONNECTION, INTERVAL]
                await wait_until(lambda: SHORTER in kernel.events)
                await asyncio.sleep(0.15)
                # Nothing is sent again, and nothing makes the connection slow again.
                assert kernel.events == [INTERVAL, CONNECTION, INTERVAL, SHORTER]
                assert kernel.accepted_maximum == 100 >= DEVICE_MAXIMUM
                status = await session.read_status()
                assert status.raw["volume"] == RECORDED_VOLUME


async def test_shorter_interval_reaches_the_kernel_socket(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    """With the real control of the library, whose private parts can change."""
    client: Any = await connect(hass)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    ours.setblocking(False)
    theirs.setblocking(False)
    control: Any = MGMTBluetoothCtl(5, {})
    with (
        theirs,
        patch("btsocket.btmgmt_socket.open", return_value=ours),
        patch("btsocket.btmgmt_socket.close"),
        patch.object(local_adapter, "get_manager") as manager,
    ):
        await control._establish_connection()
        manager.return_value.get_bluez_mgmt_ctl.return_value = control
        try:
            local_adapter.shorten_interval(client)
            await asyncio.sleep(0)
            sent = theirs.recv(100)
        finally:
            control.close()
            await asyncio.sleep(0)
    # Load Connection Parameters for hci0 with 15 bytes after the count: address,
    # type, 30 ms, 50 ms, latency 0 and 10 s, all little-endian.
    assert sent.hex() == ("350000001100010001eeddccbbaa01180028000000e803")
    await client.disconnect()


def test_the_device_has_time_to_ask_first() -> None:
    # Recorded 0.2 to 1.7 s after connecting.
    assert transport.SHORTEN_DELAY >= 2


def test_a_drag_waits_for_the_shorter_interval() -> None:
    # Recorded: in use 8 to 11 s after connecting, which itself takes a second or more.
    assert transport.SHORTEN_DELAY + transport.SHORTEN_SETTLE >= 10


def test_a_short_pause_does_not_end_a_drag() -> None:
    # A step waits for less than a status takes, which was recorded as 1.3 s.
    assert coordinator.MOVE_DEADLINE < 1.3
    assert persistent.MOVE_DEBOUNCE >= 1.5 > persistent.EVENT_DEBOUNCE


@pytest.mark.parametrize("ended_by", ["device", "home_assistant"])
async def test_no_shorter_interval_after_the_connection_ended(
    hass: HomeAssistant, kernel: Kernel, ended_by: str
) -> None:
    with patch.object(transport, "SHORTEN_DELAY", 0.05):
        session = persistent_session()
        async with transport.async_persistent_session(hass, ADDRESS, session):
            if ended_by == "device":
                kernel.on_close(ConnectionResetError())
        await asyncio.sleep(0.15)
    assert kernel.events == [INTERVAL, CONNECTION, INTERVAL]
    assert session._shorten_timer is None


async def test_fresh_connection_keeps_its_interval(
    hass: HomeAssistant, kernel: Kernel
) -> None:
    with (
        patch.object(transport, "SHORTEN_DELAY", 0),
        patch.object(local_adapter, "shorten_interval") as shorten,
    ):
        await transport.async_get_status(hass, ADDRESS)
        await asyncio.sleep(0.05)
    shorten.assert_not_called()
    assert kernel.events == [INTERVAL, CONNECTION, INTERVAL]


async def test_proxy_keeps_its_interval(
    hass: HomeAssistant, kernel: Kernel, simulation: Simulation
) -> None:
    """Neither the kernel nor the proxy is asked, also beside a local adapter."""
    client = local_adapter.client_class(hass, bleak.BleakClient, SERVICE_UUID)
    device = generate_ble_device(ADDRESS, "TOPPING-DX5-II", {"source": "proxy"})
    instance: Any = client(device, _is_retry_client=True)
    instance._backend = Mock(is_connected=True)
    # An earlier attempt of the same client went through the local adapter.
    instance._interval_target = SHORTER[:3]
    local_adapter.shorten_interval(instance)
    instance._backend.set_connection_params.assert_not_called()
    other = Mock(is_connected=True)
    local_adapter.shorten_interval(other)
    other.set_connection_params.assert_not_called()
    assert kernel.events == []


@pytest.mark.parametrize(
    "problem",
    [
        "refused",
        "raises",
        "no_method",
        "no_control",
        "no_socket",
        "lost_socket",
        "lost_socket_new",
    ],
)
async def test_interval_that_cannot_be_shortened(
    hass: HomeAssistant,
    kernel: Kernel,
    caplog: pytest.LogCaptureFixture,
    problem: str,
) -> None:
    """The connection stays as it is, with one line in the debug log."""
    caplog.set_level(logging.DEBUG)
    session = persistent_session()
    control: Any = Mock()
    match problem:
        case "refused":
            control.load_conn_params_explicit.return_value = False
        case "raises":
            control.load_conn_params_explicit.side_effect = OSError()
        case "no_method":
            del control.load_conn_params_explicit
        case "no_control":
            control = None
        case "no_socket":
            control.protocol = None
        case "lost_socket":
            # The library keeps the protocol until it has connected again.
            control.protocol = Mock(spec=["transport"], transport=None)
        case "lost_socket_new":
            control.protocol = Mock(spec=["connected"], connected=False)
    with patch.object(transport, "SHORTEN_DELAY", 0.05):
        async with transport.async_persistent_session(hass, ADDRESS, session):
            caplog.clear()
            with patch.object(local_adapter, "get_manager") as manager:
                manager.return_value.get_bluez_mgmt_ctl.return_value = control
                await wait_until(lambda: "not shortened" in caplog.text)
                await asyncio.sleep(0.15)
            ours = [r for r in caplog.records if r.name == local_adapter.__name__]
            assert [record.levelno for record in ours] == [logging.DEBUG]
            if "socket" in problem:
                control.load_conn_params_explicit.assert_not_called()
            status = await session.read_status()
            assert status.raw["volume"] == RECORDED_VOLUME
    assert SHORTER not in kernel.events


# The volume that follows a slider or dial (#304)
#
# Measured on 29 December 2026 through a local adapter: the reply to a volume comes after
# 134 ms (median), and a status after 1.3 s. A turn of the knob is reported by itself, often
# between our write and its reply. The simulated device is ten times as fast.

REPLY = 0.013
STATUS = 0.13
VOLUME, MUTE, READ = 258, 260, 278
PROXY = "AA:BB:CC:DD:00:08"


class KernelDac(Kernel):
    """A DAC behind the kernel socket that takes changes and answers one by one."""

    def __init__(self) -> None:
        super().__init__()
        self.settings: dict[str, Any] = {
            **decode_status(),
            **ControlDevice().settings,
            "is_on": 1,
            "is_mute": 0,
            "input_type": 0,
            "volume": 180,
            "volume_memory_mode": 2,
            "input_options": 15,
            "output_options": 127,
        }
        self.reply_after = REPLY
        self.status_after = STATUS
        # The first command of each connection.
        self.first: dict[int, int] = {}
        # Every command, with the number of its connection.
        self.log: list[tuple[int, int, dict[str, Any]]] = []
        self.written_at: list[float] = []
        # What happens between a volume and its reply.
        self.meanwhile: Callable[[], None] = lambda: None
        # Whether the reply to the next volume is lost.
        self.lost_reply = False
        self.unanswered = 0
        # The integration would catch an assertion.
        self.hurried = False
        self.timers: list[asyncio.TimerHandle] = []

    @property
    def changes(self) -> list[tuple[int, int]]:
        return [
            (command, *data.values())
            for _, command, data in self.log
            if command not in (READ, 413)
        ]

    @property
    def reads(self) -> int:
        return sum(command == READ for _, command, _ in self.log)

    @property
    def opened(self) -> int:
        return self.events.count(CONNECTION) + self.events.count((PROXY, ADDRESS, 1))

    def emit(self, frame: bytes) -> None:
        # At most 260 bytes fit into one packet.
        for start in range(0, len(frame), 260):
            self.on_data(
                b"\x1b" + NOTIFY.to_bytes(2, "little") + frame[start : start + 260]
            )

    def turn(self, volume: int) -> None:
        """Somebody turns the knob."""
        self.settings["volume"] = volume
        self.emit(event_frame(VOLUME, volume=volume))

    async def send(self, data: bytes) -> None:
        if data[0] != 0x52:
            await super().send(data)
            return
        self.sent.append(data)
        request = decode_request(data[3:])
        command, connection = request["cmd"], self.opened
        self.first.setdefault(connection, command)
        self.log.append((connection, command, request["data"]))
        if command == 413:
            return
        self.hurried |= self.unanswered > 0
        self.unanswered += 1
        reply = {**request, "type": 1}
        if command != READ:
            self.settings |= request["data"]
        if command == VOLUME:
            self.written_at.append(time.monotonic())

        def answer() -> None:
            if connection != self.opened:
                return
            self.unanswered = 0
            if command == READ:
                reply["data"] = self.settings
            elif command == VOLUME:
                self.meanwhile()
                if self.lost_reply:
                    self.lost_reply = False
                    return
            self.emit(response_frame(reply))

        self.timers.append(
            asyncio.get_running_loop().call_later(
                self.status_after if command == READ else self.reply_after, answer
            )
        )

    async def create_connection(self, **kwargs: Any) -> Kernel:
        self.unanswered = 0
        return await super().create_connection(**kwargs)


def decode_status() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(zlib.decompress(FRAME[6:-4], wbits=-15))["data"]
    return data


@pytest.fixture
async def dac(hass: HomeAssistant, mock_bluetooth: None) -> AsyncIterator[KernelDac]:
    async with local(hass, KernelDac()) as device:
        with (
            patch.multiple(
                persistent,
                BACKOFF=(0.05,),
                EVENT_DEBOUNCE=0.02,
                MOVE_DEBOUNCE=0.1,
                MIN_REQUEST_INTERVAL=0,
                PRESENCE_INTERVAL=0.02,
                RECALL_SETTLE=0.01,
            ),
            patch.multiple(
                transport, SHORTEN_DELAY=0.01, SHORTEN_SETTLE=0.01, RESPONSE_TIMEOUT=1
            ),
        ):
            yield device
            for entry in hass.config_entries.async_entries(DOMAIN):
                if entry.state is ConfigEntryState.LOADED:
                    assert await hass.config_entries.async_unload(entry.entry_id)
            for timer in device.timers:
                timer.cancel()
        # Never a change before a status, and never two requests at once.
        assert set(device.first.values()) <= {READ}
        assert not device.hurried


@pytest.fixture
def slow_status(dac: KernelDac) -> Iterator[None]:
    """As in reality, a status takes longer than a step may wait."""
    dac.status_after = 0.6
    with patch.object(coordinator, "MOVE_DEADLINE", 0.5):
        yield


async def connected(hass: HomeAssistant, dac: KernelDac, **options: Any) -> ConfigEntry:
    """Set up an entry, and wait until the interval is the shorter one."""
    entry = add_entry(
        hass, {CONF_ADDRESS: ADDRESS}, **{CONF_CONNECTION: BLUETOOTH, **options}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_until(lambda: entry.runtime_data.follows_drag)
    dac.log.clear()
    return entry


async def is_checked(dac: KernelDac) -> None:
    """Wait for the one status after the last step."""
    reads = dac.reads
    await wait_until(lambda: dac.reads > reads)
    await asyncio.sleep(dac.status_after + 0.05)


async def test_a_drag_down_and_up(hass: HomeAssistant, dac: KernelDac) -> None:
    entry = await connected(hass, dac)
    entity = entity_ids(hass, entry)["volume_control"]
    assert state_of(hass, entity).attributes["follows_drag"] is True
    seen = states(hass, entity)
    levels = [-90, -91.5, -95, -94, -94.5]
    for before, after in pairwise(levels):
        await entry.runtime_data.async_move_volume(before, after)
        assert float(state_of(hass, entity).state) == after
    # The reply confirms each step, and nothing is read in between.
    assert dac.changes == [(VOLUME, raw) for raw in (183, 190, 188, 189)]
    assert dac.reads == 0
    await is_checked(dac)
    assert dac.reads == 1 and dac.opened == 1
    assert seen == [(str(float(level)), False) for level in levels[1:]]
    # The release is an ordinary change.
    await entry.runtime_data.async_set_volume(-97)
    assert dac.settings["volume"] == 194


async def test_a_drag_gets_louder_slowly_and_only_to_the_limit(
    hass: HomeAssistant, dac: KernelDac
) -> None:
    dac.settings["volume"] = 100
    entry = await connected(hass, dac)
    move = entry.runtime_data.async_move_volume
    assert entry.runtime_data.effective_volume_limit == -45
    await failed(move(-50, -48.5))
    assert dac.changes == []
    started = time.monotonic()
    for level in range(-50, -45):
        await move(level, level + 1)
    # 10 dB a second, although the device replies faster.
    assert len(dac.written_at) == 5
    for step, written_at in enumerate(dac.written_at):
        assert written_at - started >= step * 0.1
    await failed(move(-45, -44.5))
    await move(-45, -46)
    # Quieter needs no wait, also directly after a step that the next louder one would
    # wait 10 s for. So the speed of the computer does not matter.
    with patch.object(coordinator, "LOUDER_PER_SECOND", 0.1):
        await move(-46, -45)
    async with asyncio.timeout(5):
        await move(-45, -60)
    assert dac.changes == [(VOLUME, raw) for raw in (98, 96, 94, 92, 90, 92, 90, 120)]


@pytest.mark.parametrize("stage", ["waiting", "sent", "replied"])
async def test_the_knob_wins_against_a_drag(
    hass: HomeAssistant, dac: KernelDac, stage: str
) -> None:
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    if stage == "sent":
        # Recorded: the report arrives between our write and its reply.
        dac.meanwhile = lambda: dac.turn(185)
        error = await failed(runtime.async_move_volume(-90, -91))
        dac.meanwhile = lambda: None
    else:
        await runtime.async_move_volume(-90, -89)
        if stage == "waiting":
            step = asyncio.create_task(runtime.async_move_volume(-89, -88))
            await asyncio.sleep(0.01)
            dac.turn(185)
            error = await failed(step)
        else:
            dac.turn(185)
            error = await failed(runtime.async_move_volume(-89, -90))
    assert "changed" in error
    entity = entity_ids(hass, entry)["volume_control"]
    assert hass.states.is_state(entity, "-92.5")
    assert dac.changes == [(VOLUME, 182 if stage == "sent" else 178)]
    await is_checked(dac)
    # Nothing is wrong with the connection, and the next drag begins at the new level.
    await runtime.async_move_volume(-92.5, -93)
    assert dac.settings["volume"] == 186 and dac.opened == 1


@pytest.mark.parametrize("where", ["device", "home_assistant"])
async def test_mute_ends_a_drag(
    hass: HomeAssistant, dac: KernelDac, where: str
) -> None:
    entry = await connected(hass, dac)
    runtime = entry.runtime_data

    def mute() -> None:
        dac.settings["is_mute"] = 1
        dac.emit(event_frame(MUTE, is_mute=True))

    if where == "device":
        dac.meanwhile = mute
        await failed(runtime.async_move_volume(-90, -91))
    else:
        step = asyncio.create_task(runtime.async_move_volume(-90, -91))
        await wait_until(lambda: dac.changes)
        await runtime.async_set_mute(1)
        await step
    await failed(runtime.async_move_volume(-91, -92))
    assert dac.settings["is_mute"] == 1
    written = [(VOLUME, 182), (MUTE, 1)]
    assert dac.changes == written[: 1 if where == "device" else 2]


async def test_a_lost_reply_ends_the_connection(
    hass: HomeAssistant, dac: KernelDac
) -> None:
    """Whether the step was made is only known from the next connection."""
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    dac.lost_reply = True
    await failed(runtime.async_move_volume(-90, -91))
    assert not runtime.follows_drag
    await failed(runtime.async_move_volume(-90, -91))
    await wait_until(lambda: runtime.follows_drag)
    assert dac.opened == 2
    assert runtime.data.raw["volume"] == 182
    assert dac.changes == [(VOLUME, 182)]


async def test_a_disconnection_ends_a_drag(hass: HomeAssistant, dac: KernelDac) -> None:
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    dac.meanwhile = lambda: dac.on_close(ConnectionResetError())
    await failed(runtime.async_move_volume(-90, -91))
    dac.meanwhile = lambda: None
    assert not runtime.last_update_success and not runtime.follows_drag
    await failed(runtime.async_move_volume(-90, -91))
    # A step that waited for its time does not go out on the next connection.
    await wait_until(lambda: runtime.follows_drag)
    await runtime.async_move_volume(-91, -90)
    waiting = asyncio.create_task(runtime.async_move_volume(-90, -89))
    await asyncio.sleep(0.01)
    dac.on_close(ConnectionResetError())
    await failed(waiting)
    assert dac.changes == [(VOLUME, 182), (VOLUME, 180)]


async def test_from_usb_to_the_adapter_during_a_drag(
    hass: HomeAssistant, dac: KernelDac, usb_ports: UsbPorts
) -> None:
    usb = usb_ports.add()
    usb.settings |= {"volume": 180, "is_mute": 0, "step": 0}
    entry = add_entry(hass, {CONF_ADDRESS: ADDRESS, CONF_USB: await fingerprint(hass)})
    with patch.object(transport, "SHORTEN_SETTLE", 0.3):
        assert await hass.config_entries.async_setup(entry.entry_id)
        runtime = entry.runtime_data
        assert runtime.target.kind == USB and runtime.follows_drag
        await runtime.async_move_volume(-90, -91)
        # It is one device.
        dac.settings["volume"] = 182
        usb.on_change = lambda *_: usb.unplug()
        await failed(runtime.async_move_volume(-91, -92))
        assert not runtime.follows_drag
        await wait_until(
            lambda: runtime.target.kind == BLUETOOTH and runtime.last_update_success
        )
        # Not before the shorter interval.
        entity = entity_ids(hass, entry)["volume_control"]
        assert state_of(hass, entity).attributes["follows_drag"] is False
        await failed(runtime.async_move_volume(-91, -92))
        assert dac.changes == []
        await wait_until(lambda: state_of(hass, entity).attributes["follows_drag"])
    await runtime.async_move_volume(-91, -92)
    assert dac.changes == [(VOLUME, 184)]


@pytest.mark.parametrize("adapter", ["removed", "present"])
async def test_from_the_adapter_to_a_proxy_during_a_drag(
    hass: HomeAssistant, dac: KernelDac, adapter: str
) -> None:
    """Home Assistant chooses the proxy, and the client can be of the same class."""
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    await runtime.async_move_volume(-90, -91)
    data = MgmtClientData(adapter_address=PROXY, scanner=Mock(connecting=MagicMock()))
    connector = HaBluetoothConnector(
        client=partial(  # type: ignore[arg-type]
            local_adapter.KernelClient, client_data=data, service=SERVICE_UUID
        ),
        source=PROXY,
        can_connect=lambda: True,
    )
    proxy = FakeRemoteScanner(PROXY, "proxy", connector, True)
    stop = proxy.async_setup()
    remove = bluetooth.async_register_scanner(hass, proxy)
    try:
        proxy.inject_advertisement(
            generate_ble_device(ADDRESS, "TOPPING-DX5-II"),
            generate_advertisement_data(local_name="TOPPING-DX5-II", rssi=-50),
        )
        # Out of the reach of the adapter.
        dac.scanner.seen = {}
        if adapter == "removed":
            dac.remove_adapter()
        else:
            dac.on_close(ConnectionResetError())
        await wait_until(lambda: not runtime.last_update_success)
        await failed(runtime.async_move_volume(-91, -92))
        await wait_until(lambda: runtime.last_update_success)
        assert dac.events[-1] == (PROXY, ADDRESS, 1)
        client = runtime.monitor._session.client
        assert isinstance(client, local_adapter.KernelRoute) is (adapter == "present")
        # Longer than the adapter needs for its shorter interval.
        await asyncio.sleep(0.1)
        entity = entity_ids(hass, entry)["volume_control"]
        assert state_of(hass, entity).attributes["follows_drag"] is False
        await failed(runtime.async_move_volume(-91, -92))
        assert dac.changes == [(VOLUME, 182)]
        # An ordinary change works.
        await runtime.async_set_volume(-92)
        assert dac.settings["volume"] == 184
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        remove()
        stop()


async def test_a_drag_while_the_input_level_is_read(
    hass: HomeAssistant, dac: KernelDac
) -> None:
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    shown: list[Any] = []
    leave = runtime.levels.subscribe(shown.append)
    # Between every write and its reply: levels, and the question whether to go on.
    number = 0

    def levels() -> None:
        nonlocal number
        number += 1
        dac.emit(LEFT)
        dac.emit(question(number))
        dac.emit(SILENCE)

    dac.meanwhile = levels
    for half in range(180, 160, -1):
        await runtime.async_move_volume(-half / 2, -(half - 1) / 2)
    for half in range(160, 180):
        await runtime.async_move_volume(-half / 2, -(half + 1) / 2)
    leave()
    assert dac.changes == [
        (VOLUME, raw) for raw in (*range(179, 159, -1), *range(161, 181))
    ]
    answers = [data for _, command, data in dac.log if command == 413]
    assert len(answers) >= 30
    assert sum(event["state"] == "running" for event in shown) >= 80
    assert dac.reads == 0 and dac.opened == 1


@pytest.mark.usefixtures("slow_status")
async def test_a_pause_during_a_drag(hass: HomeAssistant, dac: KernelDac) -> None:
    """A status takes longer than a step waits, so it does not begin at once."""
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    await runtime.async_move_volume(-90, -91)
    await asyncio.sleep(0.06)
    await runtime.async_move_volume(-91, -92)
    assert dac.reads == 0
    await is_checked(dac)
    assert dac.reads == 1
    # As recorded, a status takes longer than a step waits. The step is not sent late.
    await runtime.async_move_volume(-92, -93)
    reads = dac.reads
    await wait_until(lambda: dac.reads > reads)
    await failed(runtime.async_move_volume(-93, -94))
    await asyncio.sleep(dac.status_after)
    assert dac.settings["volume"] == 186 and dac.opened == 1


@pytest.mark.parametrize("problem", ["early", "refused", "fresh"])
async def test_no_drag_without_the_shorter_interval(
    hass: HomeAssistant, dac: KernelDac, problem: str
) -> None:
    options = {CONF_CONNECTION_MODE: CONNECTION_FRESH} if problem == "fresh" else {}
    entry = add_entry(hass, {CONF_ADDRESS: ADDRESS}, **options)
    delay = 60 if problem == "early" else 0
    control: Any = get_manager().get_bluez_mgmt_ctl()
    if problem == "refused":
        control.load_conn_params_explicit.side_effect = lambda *args: args != SHORTER
    with patch.object(transport, "SHORTEN_SETTLE", delay):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await asyncio.sleep(0.05)
        entity = entity_ids(hass, entry)["volume_control"]
        assert state_of(hass, entity).attributes["follows_drag"] is False
        await failed(entry.runtime_data.async_move_volume(-90, -91))
        assert dac.changes == []


async def test_a_connection_that_becomes_slow(
    hass: HomeAssistant, dac: KernelDac
) -> None:
    """The kernel or the device can go back to the longer interval without a report."""
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    entity = entity_ids(hass, entry)["volume_control"]
    with patch.object(transport, "SLOW_REPLY", 0.05):
        dac.reply_after = 0.06
        for level in range(-90, -93, -1):
            assert state_of(hass, entity).attributes["follows_drag"] is True
            # Quieter steps, which are not held back, do not pile up either.
            step = asyncio.create_task(runtime.async_move_volume(level, level - 1))
            await asyncio.sleep(0)
            await failed(runtime.async_move_volume(level, level - 2))
            await step
        assert state_of(hass, entity).attributes["follows_drag"] is False
        await failed(runtime.async_move_volume(-93, -94))
        assert dac.changes == [(VOLUME, 182), (VOLUME, 184), (VOLUME, 186)]
        # At the longer interval, some replies are quick too. So one is not enough.
        for delay in (REPLY, 0.06, REPLY, REPLY):
            dac.reply_after = delay
            volume = -96 if dac.settings["volume"] == 190 else -95
            await runtime.async_set_volume(volume)
            assert state_of(hass, entity).attributes["follows_drag"] is False
        dac.reply_after = REPLY
        await runtime.async_set_volume(-95)
        assert state_of(hass, entity).attributes["follows_drag"] is True
        await runtime.async_move_volume(-95, -96)
    assert dac.opened == 1


@pytest.mark.usefixtures("slow_status")
async def test_a_drag_with_an_old_status(hass: HomeAssistant, dac: KernelDac) -> None:
    """Without polling, a step would have to wait for a status, and be refused."""
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    entity = entity_ids(hass, entry)["volume_control"]
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)

    def follows() -> bool:
        return state_of(hass, entity).attributes["follows_drag"] is True

    with patch.object(persistent.PersistentMonitor, "_baseline_max_age", 0.7):
        # A change without any other news, so that the monitor looks at the time again.
        await runtime.async_set_volume(-91)
        runtime._persistent_monitor._wake.set()
        assert follows()
        # The entity shows it, so that the card sends one change on the release instead.
        await wait_until(lambda: not follows())
        await failed(runtime.async_move_volume(-91, -92))
        assert dac.changes == [(VOLUME, 182)]
        await runtime.async_set_volume(-92)
        # The status after this change is new enough for the next drag.
        assert follows()
        await runtime.async_move_volume(-92, -93)
        assert dac.changes == [(VOLUME, 182), (VOLUME, 184), (VOLUME, 186)]
    assert dac.opened == 1


@pytest.mark.parametrize("kind", [USB, BLUETOOTH])
async def test_the_monitor_rests_after_the_status_is_too_old(
    hass: HomeAssistant, dac: KernelDac, kind: str
) -> None:
    """Over USB, a drag stays possible then, which is no reason to look again."""
    entry = await connected(hass, dac)
    monitor = entry.runtime_data._persistent_monitor
    hass.config_entries.async_update_entry(entry, pref_disable_polling=True)
    target = replace(monitor.target, kind=kind)
    waits = 0
    wait = monitor._wait

    async def counted(delay: float) -> None:
        nonlocal waits
        waits += 1
        await wait(delay)

    with (
        patch.object(persistent.PersistentMonitor, "_baseline_max_age", 0.1),
        patch.object(monitor, "target", target),
        patch.object(monitor, "targets", (target,)),
        patch.object(monitor, "_wait", counted),
    ):
        monitor._wake.set()
        await asyncio.sleep(0.6)
        assert monitor.follows_drag is (kind == USB)
    assert waits <= 4


@pytest.mark.usefixtures("slow_status")
async def test_a_drag_that_outlasts_the_status(
    hass: HomeAssistant, dac: KernelDac
) -> None:
    """The periodic status waits for the end of a drag, and the last one gets too old."""
    entry = await connected(hass, dac)
    runtime = entry.runtime_data
    entity = entity_ids(hass, entry)["volume_control"]
    level = -90.0
    with patch.object(persistent.PersistentMonitor, "_baseline_max_age", 0.7):
        await runtime.async_set_volume(-91)
        level = -91
        dac.log.clear()
        while state_of(hass, entity).attributes["follows_drag"]:
            try:
                await runtime.async_move_volume(level, level - 0.5)
            except HomeAssistantError:
                # The status can become too old just before a step.
                assert not runtime.follows_drag
                break
            level -= 0.5
            await asyncio.sleep(0.03)
        assert dac.settings["volume"] == level * -2
        assert dac.reads == 0 and len(dac.changes) > 3
        # The release still works, and the status after the drag allows the next one.
        await runtime.async_set_volume(-91)
        assert dac.settings["volume"] == 182
        assert state_of(hass, entity).attributes["follows_drag"] is True
    assert dac.opened == 1


@pytest.mark.usefixtures("slow_status")
async def test_a_drag_right_after_the_mute_ends(
    hass: HomeAssistant, dac: KernelDac
) -> None:
    """The status that confirms the end of the mute comes first."""
    dac.settings["is_mute"] = 1
    entry = add_entry(hass, {CONF_ADDRESS: ADDRESS}, **{CONF_CONNECTION: BLUETOOTH})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = entry.runtime_data
    await wait_until(lambda: runtime.follows_drag)
    entity = entity_ids(hass, entry)["volume_control"]
    await runtime.async_set_mute(0)
    assert state_of(hass, entity).attributes["follows_drag"] is False
    await wait_until(lambda: state_of(hass, entity).attributes["follows_drag"] is True)
    await runtime.async_move_volume(-90, -91)
    assert dac.changes == [(MUTE, 0), (VOLUME, 182)]
