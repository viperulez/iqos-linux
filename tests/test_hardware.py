"""Hardware tests — run only with a real IQOS attached: IQOS_HW=usb .venv/bin/pytest -m hardware -s"""

import os

import pytest

from iqos.device import IqosDevice
from iqos.protocol.models import Role

pytestmark = pytest.mark.hardware

HW = os.environ.get("IQOS_HW")


@pytest.fixture
async def device():
    if HW != "usb":
        pytest.skip("set IQOS_HW=usb to run hardware tests")
    from iqos.transport.usb import UsbTransport

    dev = IqosDevice(UsbTransport(), allow_experimental=True)
    await dev.connect()
    yield dev
    await dev.close()


async def test_identify(device):
    assert device.model.codename != "UNKNOWN"
    print(f"\nmodel: {device.model.name} ({device.model.codename})")


async def test_reads(device):
    volt = await device.run("holder.voltage")
    print(f"\nholder voltage: {volt.volts} V")
    assert 2.0 < volt.volts < 5.0
    code = await device.run("codentify.charger")
    assert code and code.isprintable()


async def test_brightness_roundtrip_reversible(device):
    """Set high, verify, restore to the original value."""
    original = (await device.run("brightness.charger.get")).raw
    try:
        result = await device.set_brightness(0x64)
        assert result.raw == 0x64
    finally:
        await device.set_brightness(original)
    assert (await device.run("brightness.charger.get")).raw == original
