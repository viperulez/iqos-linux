import json

import pytest

from iqos.cli.main import main
from iqos.transport.mock import MockTransport, auto_ack

SERIAL_CHARGER = "c0890033005a000600aabbccdd05000000cb"
SERIAL_HOLDER = "088900320055000600112233440200000068"


def iluma():
    t = MockTransport().on("c0010015", SERIAL_CHARGER).on("c9010015", SERIAL_HOLDER)
    t.on("c00021e7", "c08821f081e700d63a000000000000000043")  # charger battery voltage (0x084 hop0)
    t.on("c90021e7", "088421880e0000e3")  # holder voltage 3720 mV
    t.on("c0000309", "c08803544c3850513039514e544c31564b28")  # codentify charger
    t.on("c9000309", "08880354583654474b3258434e4738433509")  # codentify holder
    t.on("c0000000", "c088001000830701b88b40011101010606b7")  # fw charger
    t.on("c9000000", "0888000e007a0500da874001110201060673")  # fw holder
    t.on("c0000107", "c08401c23a901f76")  # device time
    t.on("c00223c3", "c086233c00000099")  # brightness charger get (0x3C)
    t.on("c90024fc", "0884243c000000e2")  # brightness holder get
    t.on("c90120f5", "0885200200ff07eb")  # holder status
    return t


def make(capsys, *argv):
    code = main(list(argv), transport_factory=lambda args: iluma())
    out = capsys.readouterr()
    return code, out.out, out.err


def test_info_text(capsys):
    code, out, _ = make(capsys, "info")
    assert code == 0
    assert "IQOS ILUMA" in out and "P1V40M" in out


def test_info_json(capsys):
    code, out, _ = make(capsys, "--json", "info")
    assert code == 0
    data = json.loads(out)
    assert data["model"]["codename"] == "P1V40M"
    assert data["model"]["name"] == "IQOS ILUMA"


def test_battery_voltage(capsys):
    code, out, _ = make(capsys, "--json", "battery")
    assert code == 0
    assert json.loads(out)["holder"]["volts"] == 3.72


def test_brightness_read(capsys):
    code, out, _ = make(capsys, "--json", "brightness")
    assert code == 0
    assert json.loads(out)["name"] == "medium"


def test_unsupported_exit_code(capsys):
    code, _, err = make(capsys, "flexbattery")  # ILUMA i only
    assert code == 4 and "support" in err.lower()


def test_experimental_blocked_without_flag(capsys):
    code, _, err = make(capsys, "gesture", "on")  # feature.set is experimental on ILUMA
    assert code == 4 and "experimental" in err.lower()


def test_usage_error(capsys):
    code, _, _ = make(capsys, "brightness", "banana")
    assert code == 2


def test_unknown_command_usage(capsys):
    code, _, _ = make(capsys, "nope")
    assert code == 2


def test_device_not_found(capsys):
    from iqos.protocol.errors import DeviceNotFound

    def boom(args):
        raise DeviceNotFound("no device")

    code = main(["info"], transport_factory=boom)
    out = capsys.readouterr()
    assert code == 3 and "no device" in out.err


def test_lock_write_with_readback(capsys):
    t = iluma()
    t.on("c9440402ff00005a", auto_ack(bytes.fromhex("c9440402ff00005a")).hex())  # lock.set
    t.on("c900041c", "08840402ff0000c0")  # lock.get -> locked
    code = main(["--experimental", "lock"], transport_factory=lambda a: t)
    out = capsys.readouterr()
    assert code == 0


def test_brightness_set_experimental_free(capsys):
    # brightness is VERIFIED on ILUMA, so no --experimental needed
    t = iluma()
    t.on("c04623640000004f", auto_ack(bytes.fromhex("c04623640000004f")).hex())
    t.on("c944246400000034", auto_ack(bytes.fromhex("c944246400000034")).hex())
    # after write, read-backs return high
    t.on("c00223c3", "c0862364000000d5")
    t.on("c90024fc", "08842464000000ae")
    code = main(["brightness", "high"], transport_factory=lambda a: t)
    out = capsys.readouterr()
    assert code == 0 and "high" in out.out


def test_firmware_status(capsys):
    t = iluma()
    t.on("c0000000", "c08800100087060067c3c001140101060692")  # fw.charger 135.6.0
    t.on("c9000000", "0888000e007c060072b2c0011402010a06fe")  # fw.holder 124.6.0
    code = main(["--experimental", "--json", "firmware-status", "--latest-charger", "135.7.0"],
                transport_factory=lambda a: t)
    out = capsys.readouterr()
    assert code == 0
    data = json.loads(out.out)
    charger = next(d for d in data if d["component"] == "charger")
    assert charger["installed"] == "135.6.0" and charger["state"] == "update_available"
