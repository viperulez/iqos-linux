"""DeviceController: a Qt-friendly async wrapper around IqosDevice.

The UI talks only to this object. Every async method catches IqosError and
emits `error(str)` instead of raising, so no exception reaches the widgets.
"""

import asyncio
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from ..device import IqosDevice
from ..protocol import commands as cmds
from ..protocol.errors import IqosError
from .models import StateSnapshot

TransportFactory = Callable[[str], Any]

# commands read for a full state refresh, in display order
REFRESH_READS = [
    "holder.voltage", "brightness.charger.get", "vibration.get", "lock.get",
    "holder.status", "diagnosis.telemetry", "fw.charger", "fw.holder", "time.get",
]


def _default_factory(target: str):
    import argparse

    from ..cli.main import default_transport

    args = argparse.Namespace(device=None, usb=False, address=None)
    if target == "usb":
        args.usb = True
    elif target.count(":") >= 5:
        args.address = target
    else:
        args.device = target
    return default_transport(args)


class DeviceController(QObject):
    scanFinished = Signal(list)
    connected = Signal(object)       # Model
    disconnected = Signal()
    stateUpdated = Signal(object)    # StateSnapshot
    batteryUpdated = Signal(object)  # int mV or None (quiet auto-refresh, no error surfaced)
    settingApplied = Signal(str, object)
    error = Signal(str)
    busy = Signal(bool)

    def __init__(self, transport_factory: TransportFactory | None = None,
                 allow_experimental: bool = False, parent=None):
        super().__init__(parent)
        self._factory = transport_factory or _default_factory
        self.allow_experimental = allow_experimental
        self.device: IqosDevice | None = None
        self._lock = asyncio.Lock()  # one device operation at a time (device is single-session)

    def set_experimental(self, on: bool) -> None:
        self.allow_experimental = on
        if self.device:
            self.device.allow_experimental = on

    async def scan(self) -> list:
        self.busy.emit(True)
        found: list = []
        try:
            from ..transport.usb import find_hidraw
            from ..protocol.errors import DeviceNotFound

            try:
                found.append({"transport": "usb", "address": find_hidraw(), "name": None})
            except DeviceNotFound:
                pass
            try:
                from ..transport.ble import scan as ble_scan

                for addr, name in await ble_scan(10.0):
                    found.append({"transport": "ble", "address": addr, "name": name})
            except Exception as exc:
                self.error.emit(f"BLE scan failed: {exc}")
        finally:
            self.busy.emit(False)
        self.scanFinished.emit(found)
        return found

    async def connect(self, target: str) -> None:
        self.busy.emit(True)
        try:
            async with self._lock:
                transport = self._factory(target)
                self.device = IqosDevice(transport, allow_experimental=self.allow_experimental)
                model = await self.device.connect()
            self.connected.emit(model)
        except IqosError as exc:
            self.device = None
            self.error.emit(str(exc))
        finally:
            self.busy.emit(False)

    async def disconnect(self) -> None:
        if self.device:
            try:
                await self.device.close()
            except Exception:
                pass
            self.device = None
        self.disconnected.emit()

    async def refresh_state(self, only: list[str] | None = None) -> StateSnapshot | None:
        if not self.device:
            self.error.emit("not connected")
            return None
        self.busy.emit(True)
        results: dict[str, Any] = {}
        errors: dict[str, str] = {}
        try:
            async with self._lock:
                for name in (only or REFRESH_READS):
                    try:
                        results[name] = await self.device.run(name)
                    except IqosError as exc:
                        errors[name] = str(exc)
                if self.device.describe().startswith("ble"):
                    try:
                        results["battery.percent"] = await self.device._t.read_battery_percent()
                    except Exception as exc:
                        errors["battery.percent"] = str(exc)
        finally:
            self.busy.emit(False)
        snap = StateSnapshot.from_results(self.device.model, self.device.holder, results, errors)
        self.stateUpdated.emit(snap)
        return snap

    async def refresh_battery(self) -> None:
        """Quiet battery-only refresh for the auto timer: never surfaces an error.
        Skips entirely if another operation holds the device."""
        if not self.device or self._lock.locked():
            return
        async with self._lock:
            try:
                volt = await self.device.run("holder.voltage")
                self.batteryUpdated.emit(volt.mv)
            except IqosError:
                self.batteryUpdated.emit(None)

    async def apply_brightness(self, level: int) -> None:
        await self._apply("brightness", lambda: self.device.set_brightness(level))

    async def apply_vibration(self, vibration: cmds.Vibration) -> None:
        await self._apply("vibration", lambda: self.device.set_vibration(vibration))

    async def apply_lock(self, locked: bool) -> None:
        await self._apply("lock", lambda: self.device.set_lock(locked))

    async def find(self, seconds: int) -> None:
        async def run():
            await self.device.run("find.start")
            import asyncio
            try:
                await asyncio.sleep(seconds)
            finally:
                try:
                    await self.device.run("find.stop")
                except Exception:
                    pass
            return f"{seconds}s"

        await self._apply("find", run)

    async def apply_feature_like(self, kind: str, value: str) -> None:
        async def run():
            if kind == "flexbattery":
                await self.device.run("flexbattery.set", eco=value == "eco")
                return await self.device.run("flexbattery.get")
            feat = {"autostart": cmds.Feature.AUTOSTART, "pause": cmds.Feature.PAUSE,
                    "gesture": cmds.Feature.GESTURE}[kind]
            await self.device.run("feature.set", feature=feat, on=value == "on")
            from ..device import READABLE_FEATURES

            if feat in READABLE_FEATURES:
                return await self.device.run("feature.get", feature=feat)
            return f"{kind} set {value}"

        await self._apply(kind, run)

    async def _apply(self, name: str, coro_factory) -> None:
        if not self.device:
            self.error.emit("not connected")
            return
        self.busy.emit(True)
        try:
            async with self._lock:
                result = await coro_factory()
            self.settingApplied.emit(name, result)
        except IqosError as exc:
            self.error.emit(str(exc))
        finally:
            self.busy.emit(False)
