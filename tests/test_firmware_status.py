import pytest

from iqos.firmware import FirmwareStatus, extract_version, compare


def test_extract_version_from_dis_string():
    # real ILUMA i DIS Software Revision captured over BLE, 2026-10-18
    assert extract_version("IQOS 4.1 SW Charger v135.6.0") == "135.6.0"
    assert extract_version("Charger v1.2.3.24") == "1.2.3.24"
    assert extract_version("135.6.0") == "135.6.0"
    assert extract_version("no version here") is None


def test_compare_versions():
    assert compare("135.6.0", "135.6.1") == "update_available"
    assert compare("135.6.0", "135.6.0") == "up_to_date"
    assert compare("135.7.0", "135.6.0") == "ahead"
    assert compare("1.2", "1.2.0") == "up_to_date"
    assert compare("135.6.0", None) == "unknown"
    assert compare(None, "135.6.0") == "unknown"


def test_charger_status_message():
    s = FirmwareStatus.build("charger", "135.6.0", "135.7.0")
    assert s.state == "update_available"
    assert "[charger]" in s.message and "135.6.0" in s.message and "135.7.0" in s.message
    assert s.to_dict()["component"] == "charger"


def test_holder_up_to_date():
    s = FirmwareStatus.build("holder", "124.6.0", "124.6.0")
    assert s.state == "up_to_date" and "[holder]" in s.message


def test_unknown_reference():
    s = FirmwareStatus.build("charger", "135.6.0", None)
    assert s.state == "unknown"
    assert "riferimento non noto" in s.message


def test_installed_missing():
    s = FirmwareStatus.build("holder", None, "124.6.0")
    assert s.state == "unknown" and "non leggibile" in s.message


def test_build_accepts_dis_string_for_installed():
    s = FirmwareStatus.build("charger", "IQOS 4.1 SW Charger v135.6.0", "135.6.0")
    assert s.installed == "135.6.0" and s.state == "up_to_date"
