"""Unit tests for the BLE transport's framing/reassembly, with a fake bleak client."""

import asyncio

import pytest

from iqos.protocol.errors import ResponseTimeout
from iqos.transport import ble


class FakeClient:
    def __init__(self, address):
        self.address = address
        self._notify = None
        self.written: list[bytes] = []
        self.battery = bytes.fromhex("0000550000")  # byte[2] = 0x55 = 85%
        self.reply: bytes | None = None

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def start_notify(self, uuid, cb):
        self._notify = cb

    async def stop_notify(self, uuid):
        self._notify = None

    async def write_gatt_char(self, uuid, data, response=True):
        self.written.append(bytes(data))
        if self.reply is not None and data[0] == 0:  # last chunk sent
            for chunk in _chunks(self.reply):
                self._notify(None, bytearray(chunk))

    async def read_gatt_char(self, uuid):
        return self.battery


def _chunks(net: bytes):
    from iqos.protocol import frame

    return frame.ble_chunks(net)


@pytest.fixture
def patched(monkeypatch):
    holder = {}

    def make(address):
        c = FakeClient(address)
        holder["client"] = c
        return c

    monkeypatch.setattr(ble, "BleakClient", make, raising=False)
    # BleakClient is imported inside open(); patch the module attribute it binds to
    import bleak

    monkeypatch.setattr(bleak, "BleakClient", make)
    return holder


async def test_exchange_roundtrip(patched):
    t = ble.BleTransport("AA:BB:CC:DD:EE:FF")
    await t.open()
    patched["client"].reply = bytes.fromhex("c0862364000000d5")  # brightness.get reply
    net = await t.exchange(bytes.fromhex("c00223c3"))
    assert net == bytes.fromhex("c0862364000000d5")
    await t.close()


async def test_exchange_times_out_without_reply(patched):
    t = ble.BleTransport("AA:BB:CC:DD:EE:FF")
    await t.open()
    with pytest.raises(ResponseTimeout):
        await t.exchange(bytes.fromhex("c00223c3"), timeout=0.1)
    await t.close()


async def test_multi_chunk_reply_reassembled(patched):
    t = ble.BleTransport("AA:BB:CC:DD:EE:FF")
    await t.open()
    from iqos.protocol import frame

    long_reply = frame.encode(0x013, 1, bytes(range(1, 25)))
    long_reply = bytes([frame.net_header(1, True)]) + _resp_app(long_reply)
    patched["client"].reply = long_reply
    net = await t.exchange(frame.encode(0x013, 1, b"\x04\0\0\0"))
    assert net == long_reply
    await t.close()


def _resp_app(net: bytes) -> bytes:
    # turn a request frame body into a response (set A bit, recompute CRC)
    from iqos.protocol import frame

    f = frame.decode(net)
    size = len(f.payload)
    hdr0 = 0x80 | ((2 if size == 14 else 3 if size == 24 else 1 if size else 0) << 2) | (f.cmd & 3)
    app = bytes([hdr0, f.cmd >> 2]) + f.payload
    return app + bytes([frame.crc8(app)])


async def test_battery_percent(patched):
    t = ble.BleTransport("AA:BB:CC:DD:EE:FF")
    await t.open()
    assert await t.read_battery_percent() == 0x55
    await t.close()


async def test_corrupt_frame_is_discarded_then_good_one_accepted(patched):
    t = ble.BleTransport("AA:BB:CC:DD:EE:FF")
    await t.open()
    client = patched["client"]

    async def write(uuid, data, response=True):
        client.written.append(bytes(data))
        if data[0] == 0:
            client._notify(None, bytearray.fromhex("c0862364000000ff"))  # bad CRC
            client._notify(None, bytearray.fromhex("c0862364000000d5"))  # good

    client.write_gatt_char = write
    net = await t.exchange(bytes.fromhex("c00223c3"), timeout=1.0)
    assert net == bytes.fromhex("c0862364000000d5")
    await t.close()


async def test_stale_reassembler_reset_between_exchanges(patched):
    t = ble.BleTransport("AA:BB:CC:DD:EE:FF")
    await t.open()
    client = patched["client"]
    # leave a dangling partial chunk (remaining=1, never completed)
    client._notify(None, bytearray.fromhex("0100112233"))
    client.reply = bytes.fromhex("c0862364000000d5")
    net = await t.exchange(bytes.fromhex("c00223c3"), timeout=1.0)
    assert net == bytes.fromhex("c0862364000000d5")
    await t.close()
