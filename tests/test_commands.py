import pytest

from iqos.protocol import commands as c
from iqos.protocol.models import Family


def test_registry_names_unique_and_complete():
    expected = {
        "serial.charger", "serial.holder", "fw.charger", "fw.holder", "codentify.charger",
        "codentify.holder", "time.get", "time.set", "lock.get", "lock.set", "holder.voltage",
        "holder.status", "holder.charging", "holder.availability", "holder.cell",
        "brightness.charger.get", "brightness.charger.set", "brightness.holder.get",
        "brightness.holder.set", "vibration.get", "vibration.set", "find.start", "find.stop",
        "feature.get", "feature.set", "flexbattery.get", "flexbattery.set",
        "flexpuff.get", "flexpuff.set", "charge-vibration.get", "voltage.charger",
        "diagnosis.telemetry", "diagnosis.timestamp",
    }
    assert set(c.REGISTRY) == expected


def test_status_depends_on_family():
    # find was validated on ILUMA, not yet on ILUMA i
    spec = c.REGISTRY["find.start"]
    assert spec.status_for(Family.ILUMA) is c.Status.VERIFIED
    assert spec.status_for(Family.ILUMA_I) is c.Status.EXPERIMENTAL
    # brightness validated on both
    assert c.REGISTRY["brightness.charger.set"].status_for(Family.ILUMA_I) is c.Status.VERIFIED


def test_supported_families():
    assert c.REGISTRY["flexbattery.get"].supports(Family.ILUMA_I)
    assert not c.REGISTRY["flexbattery.get"].supports(Family.ILUMA)
    assert c.REGISTRY["serial.charger"].supports(Family.GEN3)


def test_request_frames_match_crate():
    assert c.REGISTRY["lock.set"].request(locked=True).hex() == "c9440402ff00005a"
    assert c.REGISTRY["lock.set"].request(locked=False).hex() == "c94404000000005d"
    assert c.REGISTRY["find.start"].request().hex() == "c04522011e0000c3"
    assert c.REGISTRY["find.stop"].request().hex() == "c04522001e0000d5"
    assert c.REGISTRY["feature.get"].request(feature=c.Feature.AUTOSTART).hex() == "c907240100000022"
    assert c.REGISTRY["feature.set"].request(feature=c.Feature.PAUSE, on=True).hex() == "c947240201000005"
    assert c.REGISTRY["flexbattery.set"].request(eco=True).hex() == "c94425010000004d"
    assert c.REGISTRY["brightness.holder.set"].request(level=0x64).hex() == "c944246400000034"
    assert c.REGISTRY["diagnosis.telemetry"].request().hex() == "c91002010175d6"


def test_vibration_set_matches_crate_register_layout():
    v = c.Vibration(heating_start=True, starting_to_use=False, puff_end=True, manually_terminated=False)
    assert c.REGISTRY["vibration.set"].request(vibration=v)[3:7] == bytes([0x10, 0x00, 0x01, 0x01])


def test_parse_real_payloads():
    assert c.REGISTRY["codentify.charger"].parse(bytes.fromhex("544c3850513039514e544c31564b")) == "TL8PQ09QNTL1VK"
    assert c.REGISTRY["holder.voltage"].parse(bytes.fromhex("880e0000")) == c.Voltage(mv=3720)
    assert c.REGISTRY["lock.get"].parse(bytes.fromhex("00000000")) == c.LockState(locked=False, raw="00000000")
    assert c.REGISTRY["lock.get"].parse(bytes.fromhex("02ff0000")).locked
    b = c.REGISTRY["brightness.charger.get"].parse(bytes.fromhex("3c000000"))
    assert (b.raw, b.name) == (0x3C, "medium")
    assert c.REGISTRY["brightness.holder.get"].parse(bytes.fromhex("64000000")).name == "high"
    assert c.REGISTRY["brightness.holder.get"].parse(bytes.fromhex("1e000000")).name == "low"
    assert c.REGISTRY["brightness.holder.get"].parse(bytes.fromhex("50000000")).name is None


def test_parse_vibration_real_and_crate():
    off = c.REGISTRY["vibration.get"].parse(bytes.fromhex("03000000"))
    assert off == c.Vibration(False, False, False, False)
    crate = c.REGISTRY["vibration.get"].parse(bytes.fromhex("10000110"))
    assert crate == c.Vibration(heating_start=True, starting_to_use=False, puff_end=False, manually_terminated=True)


def test_parse_device_time():
    t = c.REGISTRY["time.get"].parse(bytes.fromhex("c23a901f"))
    assert t.seconds == 0x1F903AC2
    assert t.iso.startswith("2026-10-13T")


def test_time_set_payload():
    assert c.REGISTRY["time.set"].request(seconds=0x1F903AC2)[3:7] == bytes.fromhex("c23a901f")


def test_parse_firmware_version_and_raw():
    # ILUMA i charger 0x000 reply; version 135.6.0 confirmed by DIS "SW Charger v135.6.0"
    fw = c.REGISTRY["fw.charger"].parse(bytes.fromhex("100087060067c3c0011401010606"))
    assert fw.version == "135.6.0"
    assert fw.raw == "100087060067c3c0011401010606"
    # ILUMA charger
    assert c.REGISTRY["fw.charger"].parse(bytes.fromhex("1000830701b88b4001110101060 6".replace(" ", ""))).version == "131.7.1"
    # ILUMA (P1V40M) holder capture
    assert c.REGISTRY["fw.holder"].parse(bytes.fromhex("0e007a0500da874001110201060 6".replace(" ", ""))).version == "122.5.0"


def test_feature_get_parse():
    assert c.REGISTRY["feature.get"].parse(bytes.fromhex("01010000")) == c.FeatureState(c.Feature.AUTOSTART, True)


def test_flexbattery_parse():
    assert c.REGISTRY["flexbattery.get"].parse(bytes.fromhex("01000000")).mode == "eco"
    assert c.REGISTRY["flexbattery.get"].parse(bytes.fromhex("00000000")).mode == "performance"


def test_holder_status_structured():
    st = c.REGISTRY["holder.status"].parse(bytes.fromhex("0200ff07"))  # real ILUMA capture
    assert st.states == (2, 0, 0, 0)
    assert st.valid == (True, True, True, True)
    assert st.raw == "0200ff07"
    assert st.to_dict()["states"] == [2, 0, 0, 0]


def test_holder_charging_structured():
    ch = c.REGISTRY["holder.charging"].parse(bytes.fromhex("d007390e"))  # real capture
    assert ch.charging is True
    assert ch.value0 == 2000
    assert ch.raw == "d007390e"


def test_holder_cell_structured():
    cell = c.REGISTRY["holder.cell"].parse(bytes.fromhex("4662aa00"))  # real capture
    assert cell.field0 == 70 and cell.field1 == 98
    assert cell.raw == "4662aa00"


def test_holder_availability_structured():
    av = c.REGISTRY["holder.availability"].parse(bytes.fromhex("0000001002000010000000000000"))
    assert av.fields[:4] == [0, 0, 0, 16]
    assert av.raw.startswith("00000010")


def test_firmware_version_too_short():
    assert c.REGISTRY["fw.charger"].parse(bytes.fromhex("1000")).version is None


def test_raw_parsers_return_hex():
    assert isinstance(c.REGISTRY["holder.status"].parse(bytes.fromhex("0200ff07")), c.HolderStatus)


def test_to_dict():
    assert c.Voltage(mv=3720).to_dict() == {"mv": 3720, "volts": 3.72}


def test_bad_brightness_level():
    with pytest.raises(ValueError):
        c.REGISTRY["brightness.charger.set"].request(level=300)


def test_diagnosis_telemetry_real_iluma_i():
    # real ILUMA i telemetry payload captured over USB, 2026-10-18
    payload = bytes.fromhex("0101000000004a11008e01000000970d00200200000059030017030000000f000018")
    d = c.REGISTRY["diagnosis.telemetry"].parse(payload)
    assert d.puff_count == 4426 and d.days_used == 857


def test_raw_request_commands_are_reads():
    from iqos.protocol import frame

    for name in ("diagnosis.telemetry", "diagnosis.timestamp"):
        req = c.REGISTRY[name].request()
        assert frame.decode(req).write is False
