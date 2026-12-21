"""IQOS command-line interface: one-shot commands and an interactive REPL."""

import argparse
import asyncio
import sys
from typing import Any, Callable

from ..config import Config, DeviceEntry
from ..device import IqosDevice
from .. import device as device_module
from ..protocol import commands as cmds
from ..protocol.errors import (
    DeviceError,
    ExperimentalError,
    IqosError,
    TransportError,
    UnsupportedError,
)
from . import render

TransportFactory = Callable[[argparse.Namespace], Any]

EXIT_OK, EXIT_DEVICE, EXIT_USAGE, EXIT_CONN, EXIT_UNSUPPORTED = 0, 1, 2, 3, 4
BRIGHTNESS = {"low": 0x1E, "medium": 0x3C, "high": 0x64}


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message)

    def exit(self, status: int = 0, message: str | None = None) -> None:  # type: ignore[override]
        if message:
            raise UsageError(message)
        raise UsageError("")


def build_parser() -> _Parser:
    p = _Parser(prog="iqos", description="Control IQOS devices over USB or BLE.")
    p.add_argument("--device", help="saved device label")
    p.add_argument("--usb", action="store_true", help="use the USB-attached device")
    p.add_argument("--address", help="BLE MAC address")
    p.add_argument("--json", action="store_true", help="JSON output")
    p.add_argument("--trace", action="store_true", help="dump raw frames to stderr")
    p.add_argument("--experimental", action="store_true", help="allow experimental commands")
    p.add_argument("--timeout", type=float, default=2.0)
    sub = p.add_subparsers(dest="cmd")
    for name in ("scan", "info", "battery", "status", "lock", "unlock", "diagnosis"):
        sub.add_parser(name)
    br = sub.add_parser("brightness")
    br.add_argument("level", nargs="?", choices=list(BRIGHTNESS))
    vib = sub.add_parser("vibration")
    vib.add_argument("flags", nargs="*", help="FLAG on|off ... (heating starting puffend terminated)")
    fm = sub.add_parser("find")
    fm.add_argument("--seconds", type=int, default=10)
    for name in ("autostart", "pause", "gesture"):
        s = sub.add_parser(name)
        s.add_argument("state", nargs="?", choices=["on", "off"])
    fb = sub.add_parser("flexbattery")
    fb.add_argument("mode", nargs="?", choices=["performance", "eco"])
    fp = sub.add_parser("flexpuff")
    fp.add_argument("state", nargs="?", choices=["on", "off"])
    cv = sub.add_parser("charge-vibration")
    cv.add_argument("state", nargs="?", choices=["on", "off"])
    sub.add_parser("voltage")
    tm = sub.add_parser("time")
    tm.add_argument("--sync", action="store_true")
    fw = sub.add_parser("firmware-status")
    fw.add_argument("--latest-charger", help="reference latest charger version, e.g. 135.7.0")
    fw.add_argument("--latest-holder", help="reference latest holder version")
    dv = sub.add_parser("device")
    dv.add_argument("action", choices=["list", "save", "remove"])
    dv.add_argument("label", nargs="?")
    return p


def default_transport(args: argparse.Namespace):
    from ..transport.usb import UsbTransport

    if args.address:
        from ..transport.ble import BleTransport

        return BleTransport(args.address)
    if args.usb:
        return UsbTransport()
    cfg = Config().load()
    label = args.device or cfg.last
    if label and (entry := cfg.get_device(label)):
        if entry.transport == "ble" and entry.address:
            from ..transport.ble import BleTransport

            return BleTransport(entry.address)
        return UsbTransport()
    return UsbTransport()


FEATURE = {"autostart": cmds.Feature.AUTOSTART, "pause": cmds.Feature.PAUSE, "gesture": cmds.Feature.GESTURE}
VIB_FLAGS = {"heating": "heating_start", "starting": "starting_to_use",
             "puffend": "puff_end", "terminated": "manually_terminated"}


async def _dispatch(device: IqosDevice, args: argparse.Namespace) -> Any:
    cmd = args.cmd
    if cmd == "info":
        info = {
            "model": device.model,
            "holder": device.holder,
            "dusn": (await device.run("serial.charger")).dusn,
            "codentify": await device.run("codentify.charger"),
            "firmware": await device.run("fw.charger"),
            "time": await device.run("time.get"),
        }
        return info
    if cmd == "battery":
        out: dict[str, Any] = {"holder": await device.run("holder.voltage")}
        if device.describe().startswith("ble"):
            out["percent"] = await device._t.read_battery_percent()  # type: ignore[attr-defined]
        return out
    if cmd == "status":
        return {"holder_status": await device.run("holder.status"),
                "lock": await device.run("lock.get")}
    if cmd == "brightness":
        if args.level is None:
            return await device.run("brightness.charger.get")
        return await device.set_brightness(BRIGHTNESS[args.level])
    if cmd in ("lock", "unlock"):
        return await device.set_lock(cmd == "lock")
    if cmd == "vibration":
        return await _vibration(device, args.flags)
    if cmd == "find":
        return await _find(device, args.seconds)
    if cmd in FEATURE:
        feat = FEATURE[cmd]
        if args.state is None:
            if feat not in device_module.READABLE_FEATURES:
                return {cmd: "write-only (on|off); current state cannot be read"}
            return await device.run("feature.get", feature=feat)
        await device.run("feature.set", feature=feat, on=args.state == "on")
        if feat in device_module.READABLE_FEATURES:
            return await device.run("feature.get", feature=feat)
        return {cmd: f"set {args.state} (write-only, not read back)"}
    if cmd == "flexbattery":
        if args.mode is None:
            return await device.run("flexbattery.get")
        await device.run("flexbattery.set", eco=args.mode == "eco")
        return await device.run("flexbattery.get")
    if cmd == "flexpuff":
        if args.state is None:
            return await device.run("flexpuff.get")
        await device.run("flexpuff.set", enabled=args.state == "on")
        return await device.run("flexpuff.get")
    if cmd == "charge-vibration":
        if args.state is None:
            return await device.run("charge-vibration.get")
        return await device.set_charge_vibration(args.state == "on")
    if cmd == "voltage":
        return {"charger": await device.run("voltage.charger"),
                "holder": await device.run("holder.voltage")}
    if cmd == "diagnosis":
        return await device.run("diagnosis.telemetry")
    if cmd == "time":
        if args.sync:
            import time as _t

            return await device.set_time(int(_t.time() - cmds.TIME_EPOCH.timestamp()))
        return await device.run("time.get")
    if cmd == "firmware-status":
        return await _firmware_status(device, args)
    raise UsageError(f"unknown command: {cmd}")


async def _vibration(device: IqosDevice, flags: list[str]) -> Any:
    if not flags:
        return await device.run("vibration.get")
    current = await device.run("vibration.get")
    values = {f.name: getattr(current, f.name) for f in current.__dataclass_fields__.values()}  # type: ignore[attr-defined]
    if len(flags) % 2 != 0:
        raise UsageError("vibration expects FLAG on|off pairs")
    for name, state in zip(flags[::2], flags[1::2]):
        if name not in VIB_FLAGS or state not in ("on", "off"):
            raise UsageError(f"bad vibration flag: {name} {state}")
        values[VIB_FLAGS[name]] = state == "on"
    return await device.set_vibration(cmds.Vibration(**values))


async def _firmware_status(device: IqosDevice, args: argparse.Namespace) -> Any:
    from ..firmware import FirmwareStatus

    out = []
    fc = await device.run("fw.charger")
    out.append(FirmwareStatus.build("charger", fc.version, args.latest_charger, fc.raw).to_dict())
    if device.model.has_holder:
        try:
            fh = await device.run("fw.holder")
            out.append(FirmwareStatus.build("holder", fh.version, args.latest_holder, fh.raw).to_dict())
        except IqosError as exc:
            out.append({"component": "holder", "error": str(exc)})
    return out


async def _find(device: IqosDevice, seconds: int) -> Any:
    try:
        await device.run("find.start")
        await asyncio.sleep(seconds)
    finally:
        try:
            await device.run("find.stop")
        except Exception:
            pass
    return {"find": f"vibrated {seconds}s"}


def _device_cmd(args: argparse.Namespace, out) -> int:
    cfg = Config().load()
    if args.action == "list":
        for label, e in cfg.devices.items():
            mark = " *" if label == cfg.last else ""
            print(f"{label}{mark}: {e.model} ({e.transport} {e.address})".rstrip(), file=out)
        return EXIT_OK
    if not args.label:
        raise UsageError("device save/remove needs a label")
    if args.action == "remove":
        cfg.remove_device(args.label)
        cfg.write()
        return EXIT_OK
    raise UsageError("device save requires a connected device (not yet implemented in one-shot without connect)")


async def _connect_and_run(args: argparse.Namespace, factory: TransportFactory, out, err) -> int:
    transport = factory(args)
    device = IqosDevice(transport, allow_experimental=args.experimental, trace=args.trace,
                        timeout=args.timeout)
    await device.connect()
    try:
        if args.cmd == "device" and args.action == "save":
            cfg = Config().load()
            serial = await device.run("serial.charger")
            cfg.save_device(args.label, DeviceEntry(
                transport="ble" if device.describe().startswith("ble") else "usb",
                address=args.address or "", dusn=serial.dusn, model=device.model.codename))
            cfg.set_last(args.label)
            cfg.write()
            print(f"saved {args.label} = {device.model.name}", file=out)
            return EXIT_OK
        result = await _dispatch(device, args)
    finally:
        await device.close()
    text = render.as_json(result) if args.json else render.as_text(result)
    print(text, file=out)
    return EXIT_OK


def main(argv: list[str] | None = None, transport_factory: TransportFactory | None = None,
         out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    factory = transport_factory or default_transport
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        if str(exc):
            print(f"iqos: {exc}", file=err)
        return EXIT_USAGE

    if args.cmd is None:
        from .repl import run_repl

        return run_repl(args, factory, parser, out, err)
    if args.cmd == "scan":
        return _scan(args, out, err)
    if args.cmd == "device" and args.action != "save":
        try:
            return _device_cmd(args, out)
        except UsageError as exc:
            print(f"iqos: {exc}", file=err)
            return EXIT_USAGE

    try:
        return asyncio.run(_connect_and_run(args, factory, out, err))
    except (UsageError, ValueError) as exc:
        print(f"iqos: {exc}", file=err)
        return EXIT_USAGE
    except (UnsupportedError, ExperimentalError) as exc:
        print(f"iqos: {exc}", file=err)
        return EXIT_UNSUPPORTED
    except TransportError as exc:
        print(f"iqos: {exc}", file=err)
        return EXIT_CONN
    except (DeviceError, IqosError) as exc:
        print(f"iqos: {exc}", file=err)
        return EXIT_DEVICE


def _scan(args: argparse.Namespace, out, err) -> int:
    from ..transport.usb import find_hidraw
    from ..protocol.errors import DeviceNotFound

    found = []
    try:
        found.append(("usb", find_hidraw(), None))
    except DeviceNotFound:
        pass
    try:
        from ..transport.ble import scan

        for addr, name in asyncio.run(scan(float(args.timeout if args.timeout > 2 else 10))):
            found.append(("ble", addr, name))
    except Exception as exc:  # BLE optional
        print(f"iqos: BLE scan failed: {exc}", file=err)
    if args.json:
        print(render.as_json([{"transport": t, "address": a, "name": n} for t, a, n in found]), file=out)
    else:
        for t, a, n in found:
            print(f"{t}: {a} {n or ''}".rstrip(), file=out)
        if not found:
            print("no IQOS devices found", file=out)
    return EXIT_OK
