import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from iqos.gui.controller import DeviceController  # noqa: E402
from iqos.transport.mock import MockTransport, auto_ack  # noqa: E402

SERIAL_CHARGER = "c0890033005a000600aabbccdd05000000cb"
SERIAL_HOLDER = "088900320055000600112233440200000068"


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def iluma_transport():
    t = MockTransport().on("c0010015", SERIAL_CHARGER).on("c9010015", SERIAL_HOLDER)
    t.on("c90021e7", "088421880e0000e3")        # holder voltage 3720
    t.on("c00223c3", "c086233c00000099")        # brightness charger 0x3C
    t.on("c90024fc", "0884243c000000e2")        # brightness holder 0x3C
    t.on("c90023e9", "0884230300000010")        # vibration (fixed below in tests needing it)
    t.on("c900041c", "08840400000000c7")        # lock.get unlocked
    t.on("c0000000", "c088001000830701b88b40011101010606b7")  # fw charger
    t.on("c0000107", "c08401c23a901f76")        # device time
    t.on("c90120f5", "0885200200ff07eb")        # holder status
    return t


def collect(signal):
    seen = []
    signal.connect(lambda *a: seen.append(a if len(a) != 1 else a[0]))
    return seen


async def test_connect_emits_model(qapp):
    ctrl = DeviceController(transport_factory=lambda target: iluma_transport())
    seen = collect(ctrl.connected)
    await ctrl.connect("usb")
    assert seen and seen[0].codename == "P1V40M"
    assert ctrl.device.holder is not None


async def test_refresh_populates_snapshot(qapp):
    ctrl = DeviceController(transport_factory=lambda target: iluma_transport())
    await ctrl.connect("usb")
    seen = collect(ctrl.stateUpdated)
    await ctrl.refresh_state()
    snap = seen[-1]
    assert snap.battery_mv == 3720
    assert snap.brightness == 0x3C
    assert snap.model.codename == "P1V40M"


async def test_refresh_single_failure_goes_to_errors(qapp):
    t = iluma_transport()
    t._replies.pop("c90021e7", None)  # holder voltage won't answer
    ctrl = DeviceController(transport_factory=lambda target: t)
    await ctrl.connect("usb")
    seen = collect(ctrl.stateUpdated)
    await ctrl.refresh_state()
    snap = seen[-1]
    assert snap.battery_mv is None
    assert "holder.voltage" in snap.errors
    assert snap.brightness == 0x3C  # the rest still populated


async def test_apply_brightness_roundtrip(qapp):
    t = iluma_transport()
    t.on("c04623640000004f", auto_ack(bytes.fromhex("c04623640000004f")).hex())
    t.on("c944246400000034", auto_ack(bytes.fromhex("c944246400000034")).hex())
    t.on("c00223c3", "c0862364000000d5")  # read back high
    t.on("c90024fc", "08842464000000ae")
    ctrl = DeviceController(transport_factory=lambda target: t)
    await ctrl.connect("usb")
    applied = collect(ctrl.settingApplied)
    await ctrl.apply_brightness(0x64)
    assert applied and applied[-1][0] == "brightness"


async def test_experimental_blocked_emits_error(qapp):
    ctrl = DeviceController(transport_factory=lambda target: iluma_transport())
    await ctrl.connect("usb")
    errors = collect(ctrl.error)
    await ctrl.apply_feature_like("flexbattery", "eco")  # ILUMA i only -> Unsupported
    assert errors


async def test_error_signal_on_connect_failure(qapp):
    class Boom(MockTransport):
        async def open(self):
            from iqos.protocol.errors import DeviceNotFound
            raise DeviceNotFound("no device")

    ctrl = DeviceController(transport_factory=lambda target: Boom())
    errors = collect(ctrl.error)
    await ctrl.connect("usb")
    assert errors and "no device" in errors[-1]
