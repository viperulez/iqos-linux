from iqos.config import Config, DeviceEntry


def test_roundtrip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = Config(path)
    cfg.save_device("iluma", DeviceEntry(transport="usb", address="", dusn="0xDEADBEEF", model="P1V40M"))
    cfg.set_last("iluma")
    cfg.write()

    again = Config(path)
    again.load()
    assert again.last == "iluma"
    entry = again.get_device("iluma")
    assert entry.transport == "usb" and entry.model == "P1V40M" and entry.dusn == "0xDEADBEEF"


def test_list_and_remove(tmp_path):
    cfg = Config(tmp_path / "c.toml")
    cfg.save_device("a", DeviceEntry(transport="ble", address="AA:BB", dusn="", model="SOYUZ"))
    cfg.save_device("b", DeviceEntry(transport="usb", address="", dusn="", model="P1V40M"))
    assert set(cfg.devices) == {"a", "b"}
    cfg.remove_device("a")
    assert set(cfg.devices) == {"b"}


def test_missing_file_is_empty(tmp_path):
    cfg = Config(tmp_path / "nope.toml")
    cfg.load()
    assert cfg.devices == {} and cfg.last is None


def test_get_missing_device(tmp_path):
    cfg = Config(tmp_path / "c.toml")
    assert cfg.get_device("x") is None


def test_invalid_label_rejected(tmp_path):
    import pytest

    cfg = Config(tmp_path / "c.toml")
    for bad in ["my iqos", "a.b", 'x"y', "we/ird"]:
        with pytest.raises(ValueError):
            cfg.save_device(bad, DeviceEntry("usb", "", "", "X"))


def test_malformed_config_raises_valueerror(tmp_path):
    import pytest

    path = tmp_path / "c.toml"
    path.write_text("this is = not = valid toml [[[")
    with pytest.raises(ValueError):
        Config(path).load()


def test_ble_address_with_special_chars_preserved(tmp_path):
    path = tmp_path / "c.toml"
    cfg = Config(path)
    cfg.save_device("d", DeviceEntry(transport="ble", address="AA:BB:CC:DD:EE:FF", dusn="", model="X"))
    cfg.write()
    reloaded = Config(path)
    reloaded.load()
    assert reloaded.get_device("d").address == "AA:BB:CC:DD:EE:FF"
