from iqos.gui.models import StateSnapshot
from iqos.protocol import commands as cmds
from iqos.protocol.models import Family, Role, Model

ILUMA = Model("P1V40M", "IQOS ILUMA", Family.ILUMA, Role.CHARGER)
HOLDER = Model("HOLDER_P1V40", "IQOS ILUMA holder", Family.ILUMA, Role.HOLDER)


def test_from_results_full():
    snap = StateSnapshot.from_results(
        ILUMA, HOLDER,
        {
            "holder.voltage": cmds.Voltage(3720),
            "brightness.charger.get": cmds.Brightness(0x64),
            "vibration.get": cmds.Vibration(True, False, False, False),
            "lock.get": cmds.LockState(False, "00000000"),
            "fw.charger": cmds.Firmware("1000", None),
            "time.get": cmds.DeviceTime(529547242),
        },
        errors={},
    )
    assert snap.battery_mv == 3720
    assert snap.brightness == 0x64
    assert snap.vibration.heating_start is True
    assert snap.locked is False
    assert snap.device_time.startswith("2026-")
    assert snap.errors == {}


def test_from_results_tolerates_missing_and_errors():
    snap = StateSnapshot.from_results(
        ILUMA, None, {"holder.voltage": cmds.Voltage(3700)},
        errors={"brightness.charger.get": "timed out"},
    )
    assert snap.battery_mv == 3700
    assert snap.brightness is None
    assert snap.locked is None
    assert snap.errors == {"brightness.charger.get": "timed out"}


def test_to_dict_is_json_friendly():
    snap = StateSnapshot.from_results(ILUMA, None, {}, errors={})
    d = snap.to_dict()
    assert d["model"]["codename"] == "P1V40M"
    assert d["battery_mv"] is None
