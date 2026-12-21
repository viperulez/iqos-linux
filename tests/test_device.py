import pytest

from iqos.device import IqosDevice
from iqos.protocol.errors import (
    DeviceError,
    ExperimentalError,
    ResponseTimeout,
    UnsupportedError,
    VerificationError,
)
from iqos.protocol.models import Family, Role
from iqos.transport.mock import MockTransport, auto_ack

SERIAL_CHARGER = "c0890033005a000600aabbccdd05000000cb"  # ILUMA P1V40M
SERIAL_HOLDER = "088900320055000600112233440200000068"


def iluma_transport() -> MockTransport:
    return MockTransport().on("c0010015", SERIAL_CHARGER).on("c9010015", SERIAL_HOLDER)


async def connected() -> IqosDevice:
    dev = IqosDevice(iluma_transport())
    await dev.connect()
    return dev


async def test_identify_charger_and_holder():
    dev = await connected()
    assert dev.model.codename == "P1V40M"
    assert dev.model.role is Role.CHARGER
    assert dev.holder is not None and dev.holder.role is Role.HOLDER


async def test_identify_tolerates_absent_holder():
    t = MockTransport().on("c0010015", SERIAL_CHARGER)  # holder read times out
    dev = IqosDevice(t)
    await dev.connect()
    assert dev.model.codename == "P1V40M" and dev.holder is None


async def test_run_read_command():
    t = iluma_transport().on("c00223c3", "c0862364000000d5")
    dev = IqosDevice(t)
    await dev.connect()
    result = await dev.run("brightness.charger.get")
    assert result.raw == 0x64 and result.name == "high"


async def test_unsupported_family():
    dev = await connected()
    with pytest.raises(UnsupportedError):
        await dev.run("flexbattery.get")  # ILUMA i only


async def test_experimental_requires_flag():
    from iqos.protocol.commands import Feature

    dev = await connected()  # feature.set (gesture) is experimental on ILUMA
    with pytest.raises(ExperimentalError):
        await dev.run("feature.set", feature=Feature.GESTURE, on=True)
    t = iluma_transport().on("c90023e9", "0884231000011088")
    dev2 = IqosDevice(t, allow_experimental=True)
    await dev2.connect()
    assert (await dev2.run("vibration.get")).manually_terminated is True


async def test_error_reply_raises():
    t = iluma_transport().on("c90021e7", "08a4210101020022")  # holder.voltage, E=1
    dev = IqosDevice(t)
    await dev.connect()
    with pytest.raises(DeviceError) as exc:
        await dev.run("holder.voltage")
    assert exc.value.code == 0x0101


async def test_write_with_readback_ok():
    t = iluma_transport()
    t.on("c04623640000004f", auto_ack(bytes.fromhex("c04623640000004f")).hex())
    t.on("c944246400000034", auto_ack(bytes.fromhex("c944246400000034")).hex())
    t.on("c00223c3", "c0862364000000d5")
    t.on("c90024fc", "08842464000000ae")
    dev = IqosDevice(t, allow_experimental=True)
    await dev.connect()
    result = await dev.set_brightness(0x64)
    assert result.raw == 0x64


async def test_write_readback_mismatch_raises():
    t = iluma_transport()
    t.on("c04623640000004f", auto_ack(bytes.fromhex("c04623640000004f")).hex())
    t.on("c944246400000034", auto_ack(bytes.fromhex("c944246400000034")).hex())
    t.on("c00223c3", "c086231e0000007b")  # charger reads back LOW, not HIGH
    t.on("c90024fc", "08842464000000ae")
    dev = IqosDevice(t, allow_experimental=True)
    await dev.connect()
    with pytest.raises(VerificationError):
        await dev.set_brightness(0x64)


async def test_retry_on_framing_error():
    class FlakyTransport(MockTransport):
        def __init__(self):
            super().__init__()
            self.on("c0010015", SERIAL_CHARGER).on("c9010015", SERIAL_HOLDER)
            self._first = True

        async def exchange(self, frame, timeout=2.0):
            if bytes(frame).hex() == "c00223c3" and self._first:
                self._first = False
                return bytes.fromhex("c0862364000000ff")  # bad CRC
            if bytes(frame).hex() == "c00223c3":
                return bytes.fromhex("c0862364000000d5")
            return await super().exchange(frame, timeout)

    dev = IqosDevice(FlakyTransport())
    await dev.connect()
    assert (await dev.run("brightness.charger.get")).raw == 0x64


async def test_unknown_command():
    dev = await connected()
    with pytest.raises(KeyError):
        await dev.run("does.not.exist")


async def test_feature_family_gating_on_iluma():
    from iqos.protocol.commands import Feature

    dev = IqosDevice(iluma_transport(), allow_experimental=True)
    await dev.connect()
    # gesture is allowed on ILUMA; autostart/pause are ILUMA i only
    with pytest.raises(UnsupportedError):
        await dev.run("feature.get", feature=Feature.AUTOSTART)
    with pytest.raises(UnsupportedError):
        await dev.run("feature.get", feature=Feature.PAUSE)
    # gesture is write-only: feature.get must be refused even where gesture is supported
    with pytest.raises(UnsupportedError):
        await dev.run("feature.get", feature=Feature.GESTURE)


async def test_holder_command_blocked_on_monoblock():
    import iqos.protocol.frame as f
    # platform 52/product 92 = ILUMA ONE (mono); 14-byte serial payload
    payload = bytes.fromhex("34005c000600aabbccdd050000")
    app = bytes([0x89, 0x00]) + payload.ljust(14, b"\0")
    net = bytes([f.net_header(0, True)]) + app + bytes([f.crc8(app)])
    t = MockTransport().on("c0010015", net.hex())
    dev = IqosDevice(t, allow_experimental=True)
    await dev.connect()
    assert dev.model.codename == "P1V40D" and dev.model.role.value == "mono"
    with pytest.raises(UnsupportedError):
        await dev.run("lock.get")


async def test_connect_closes_transport_on_failure():
    class FailingOpen(MockTransport):
        async def exchange(self, frame, timeout=2.0):
            raise ResponseTimeout("no serial")

    t = FailingOpen()
    dev = IqosDevice(t)
    with pytest.raises(ResponseTimeout):
        await dev.connect()
    assert t.opened is False


async def test_vibration_set_verifies_readback():
    t = iluma_transport()
    # vibration.set then vibration.get returns the written register (puff_end on)
    import iqos.protocol.frame as f
    setreq = f.encode(0x08C, 1, bytes([0x10, 0, 0x00, 0x01]), write=True)
    t.on(setreq.hex(), auto_ack(setreq).hex())
    getreq = f.encode(0x08C, 1).hex()
    good = bytes([f.net_header(1, True), 0x84, 0x23]) + bytes([0x03, 0x00, 0x00, 0x01])
    good += bytes([f.crc8(good[1:])])
    t.on(getreq, good.hex())
    dev = IqosDevice(t, allow_experimental=True)
    await dev.connect()
    from iqos.protocol.commands import Vibration
    res = await dev.set_vibration(Vibration(False, False, True, False))
    assert res.puff_end is True
