"""Connect through a local adapter with the real client and a simulated kernel."""

import asyncio
import errno
import logging
import socket
from collections.abc import AsyncIterator, Callable
from inspect import signature
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import bleak
import pytest
from bleak.backends.bluezdbus.client import BleakClientBlueZDBus
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection
from habluetooth import BaseHaScanner, get_manager
from habluetooth.channels.att import ATTClient
from habluetooth.channels.bluez import MGMTBluetoothCtl
from habluetooth.channels.l2cap import L2CAPSocket
from habluetooth.client_mgmt import HaMgmtClient
from habluetooth.const import ConnectParams
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.components.bluetooth import (  # type: ignore[import-untyped]
    generate_advertisement_data,
    generate_ble_device,
    inject_advertisement_with_source,
)

from custom_components.topping_control import local_adapter, transport
from custom_components.topping_control.proxy_interval import ProxyInterval

from .conftest import (
    ADDRESS,
    REQUEST,
    SERVICE_UUID,
    WIRE_PARTS,
    Simulation,
    advertise,
    wait_until,
)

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
    assert await async_setup_component(hass, "bluetooth", {})
    simulated = Kernel()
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
        assert is_kept(local_adapter.client_class(hass, base, SERVICE_UUID), base)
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
            assert is_kept(local_adapter.client_class(hass, base, SERVICE_UUID), base)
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
        assert is_kept(local_adapter.client_class(hass, base, SERVICE_UUID), base)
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


def is_kept(client: type, base: type) -> bool:
    """Tell whether only the request to a proxy was added to the given client."""
    return client.__bases__ == (ProxyInterval, base)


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


async def test_other_proxy_keeps_its_interval(
    hass: HomeAssistant, kernel: Kernel, simulation: Simulation
) -> None:
    """Neither the kernel nor a proxy that is not from ESPHome is asked."""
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
