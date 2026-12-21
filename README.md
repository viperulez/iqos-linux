# iqos-linux

Native Python library and tools for communicating with IQOS devices on Linux via USB HID and BLE.

## Supported devices

| Family | Models | Transport | Status |
|---|---|---|---|
| ILUMA i | ILUMA i, i PRIME, i ONE | USB, BLE | Verified |
| ILUMA | ILUMA, PRIME, ONE | USB, BLE | Verified |
| Gen 3 | IQOS 3, 3 DUO, 3 MULTI, ORIGINALS DUO/ONE | USB | Experimental |

## Install

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .          # library + CLI
pip install -e '.[gui]'   # + GUI (PySide6)
pip install -e '.[dev]'   # + tests
```

Requires Python 3.12+. USB HID needs a udev rule:

```bash
# /etc/udev/rules.d/70-iqos.rules
SUBSYSTEM=="usb", ATTR{idVendor}=="2759", MODE="0666", TAG+="uaccess"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="2759", MODE="0666", TAG+="uaccess"
```

## Usage

### CLI

```bash
iqos                        # interactive REPL
iqos identify               # one-shot: identify connected device
iqos battery                # battery level
iqos brightness [high|low]  # read or set LED brightness
iqos lock / unlock          # parental lock
iqos flexpuff [on|off]      # FlexPuff (ILUMA i only)
iqos firmware-status        # installed firmware version
iqos --json identify        # JSON output
iqos --experimental ...     # enable experimental commands
iqos --trace ...            # show raw SCP frames
```

### GUI

```bash
iqos-gui
```

PySide6 panel: connect view, device status, safe settings, experimental section.

### Library

```python
from iqos.transport.usb import UsbTransport
from iqos.device import IqosDevice

transport = UsbTransport()
device = IqosDevice(transport)
device.connect()
info = device.identify()
print(info)
```

## Protocol

The SCP (Smart Communication Protocol) is documented in [`docs/protocol.md`](docs/protocol.md), including:

- Frame encoding (standard + extended, CRC-8/CRC-16)
- Net header hop routing (charger / holder / engine)
- Full command table with register map
- Device identification via DUSN
- Firmware update protocol (cloud MQTT + SCP flash)
- Firmware encryption analysis (AES-128, non-ECB)

## RE tools

`re/scripts/` contains standalone tools used during reverse engineering:

- `mqtt_bridge.py` — MQTT↔USB bridge for cloud firmware operations
- `firmware_check.py` — cloud firmware availability probe

`re/captures/` contains captured firmware payloads (encrypted).

## Tests

```bash
pytest                              # unit tests
pytest tests/test_hardware.py -v    # hardware tests (device must be connected)
```

## Acknowledgments

This project builds on the reverse engineering work of others:

- **[V-VX/iqos](https://github.com/V-VX/iqos)** (Rust, GPL-3.0) — the primary reference for the ILUMA SCP protocol. Provided the full command table, frame encoding, net header table, CRC-8 polynomial, and working byte vectors for most commands. Three CRC bugs in the crate were identified and fixed during cross-validation.
- **[hauntedfail/Sphere](https://github.com/hauntedfail/Sphere)** (TypeScript, GPL-3.0) — independent Web Bluetooth implementation of the same protocol. Used for cross-reference validation, and as source for FlexPuff, charge-vibration, and charger voltage commands not present in the Rust crate. Confirmed the hop address map (C0→C0, C9→08, D2→90).
- **[olegkrutskih/iQOS](https://github.com/olegkrutskih/iQOS)** (Kotlin) — early IQOS 2.4/3 reverse engineering. Same SCP service/characteristic UUIDs, plus holder/charger state parsers that informed the gen 3 command mapping.

Static analysis of the official IQOS Connect APK (`libiqos-core-multiplatform.so`, `libiqos-jni.so`) and Windows DLLs (`scp_cloud_sdk_core.dll`, `iqos_core_io.dll`) provided the cloud MQTT protocol, firmware update format, and USB segmentation details not covered by any public source.

## License

GPL-3.0-or-later.
