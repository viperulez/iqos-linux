"""BLE transport via bleak: SCP over the RRP control characteristic."""

import asyncio

from ..protocol import frame
from ..protocol.errors import ConnectionLost, DeviceNotFound, ResponseTimeout

SERVICE_UUID = "daebb240-b041-11e4-9e45-0002a5d5c51b"
SCP_UUID = "e16c6e20-b041-11e4-a4c3-0002a5d5c51b"
BATTERY_UUID = "f8a54120-b041-11e4-9be7-0002a5d5c51b"


async def scan(timeout: float = 10.0) -> list[tuple[str, str | None]]:
    """Return (address, name) of devices advertising the IQOS service."""
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, service_uuids=[SERVICE_UUID])
    return [(d.address, d.name) for d in found]


class BleTransport:
    def __init__(self, address: str):
        self._address = address
        self._client = None
        self._reassembler = frame.BleReassembler()
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def open(self) -> None:
        from bleak import BleakClient

        self._client = BleakClient(self._address)
        try:
            await self._client.connect()
        except Exception as exc:  # bleak raises its own error types
            self._client = None
            raise DeviceNotFound(f"cannot connect to {self._address}: {exc}") from exc
        try:
            await self._client.start_notify(SCP_UUID, self._on_notify)
        except Exception as exc:
            await self._client.disconnect()
            self._client = None
            raise ConnectionLost(f"cannot subscribe to SCP channel: {exc}") from exc

    def _on_notify(self, _char, data: bytearray) -> None:
        net = self._reassembler.feed(bytes(data))
        if net is not None:
            self._queue.put_nowait(net)

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.stop_notify(SCP_UUID)
            except Exception:
                pass
            await self._client.disconnect()
            self._client = None

    async def exchange(self, request: bytes, timeout: float = 2.0) -> bytes:
        if self._client is None:
            raise ConnectionLost("BLE transport not open")
        want = frame.decode(request)
        self._reassembler = frame.BleReassembler()  # drop any partial frame from before
        while not self._queue.empty():
            self._queue.get_nowait()
        try:
            for chunk in frame.ble_chunks(request):
                await self._client.write_gatt_char(SCP_UUID, chunk, response=True)
        except Exception as exc:
            raise ConnectionLost(f"BLE write failed: {exc}") from exc
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ResponseTimeout(f"no BLE reply for cmd 0x{want.cmd:03X}")
            try:
                net = await asyncio.wait_for(self._queue.get(), remaining)
            except (asyncio.TimeoutError, TimeoutError) as exc:
                raise ResponseTimeout(f"no BLE reply for cmd 0x{want.cmd:03X}") from exc
            try:
                reply = frame.decode(net)
            except frame.FramingError:
                continue  # discard corrupt or unrelated frame, keep waiting
            if reply.cmd == want.cmd and reply.hop == want.hop and reply.response:
                return net

    async def read_battery_percent(self) -> int:
        if self._client is None:
            raise ConnectionLost("BLE transport not open")
        data = await self._client.read_gatt_char(BATTERY_UUID)
        if len(data) < 3:
            raise ConnectionLost("battery characteristic too short")
        return data[2]

    def describe(self) -> str:
        return f"ble:{self._address}"
