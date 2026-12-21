"""High-level device API: identification, command gating, retry and read-back."""

import sys
from typing import Any

from .protocol import commands as cmds
from .protocol import frame
from .protocol.errors import (
    DeviceError,
    ExperimentalError,
    FramingError,
    IqosError,
    ResponseTimeout,
    UnsupportedError,
    VerificationError,
)
from .protocol.commands import Feature, Status
from .protocol.models import Family, Model, Role, identify
from .transport.base import Transport

FEATURE_FAMILIES = {
    Feature.AUTOSTART: frozenset({Family.ILUMA_I}),
    Feature.PAUSE: frozenset({Family.ILUMA_I}),
    Feature.GESTURE: frozenset({Family.ILUMA, Family.ILUMA_I}),
}
# Smart Gesture is write-only on 0x093 (the device rejects a read with 0x0301,
# and the official app tracks it from a cached value) — verified on a real ILUMA i.
READABLE_FEATURES = frozenset({Feature.AUTOSTART, Feature.PAUSE})
HOLDER_ONLY = frozenset({"lock.get", "lock.set", "vibration.get", "vibration.set",
                         "holder.status", "holder.charging", "holder.availability", "holder.cell"})


class IqosDevice:
    def __init__(self, transport: Transport, allow_experimental: bool = False, trace: bool = False,
                 timeout: float = 2.0):
        self._t = transport
        self.allow_experimental = allow_experimental
        self.trace = trace
        self.timeout = timeout
        self.model: Model | None = None
        self.holder: Model | None = None

    async def connect(self) -> Model:
        await self._t.open()
        try:
            serial = await self.run("serial.charger", _identifying=True)
            self.model = identify(serial)
            if self.model.has_holder:
                try:
                    self.holder = identify(await self.run("serial.holder", _identifying=True))
                except (ResponseTimeout, DeviceError, FramingError):
                    self.holder = None
        except BaseException:
            await self._t.close()
            raise
        return self.model

    async def close(self) -> None:
        await self._t.close()

    async def run(self, name: str, *, _identifying: bool = False, timeout: float | None = None,
                  **args: Any) -> Any:
        spec = cmds.REGISTRY[name]
        if not _identifying and self.model is not None:
            self._gate(spec, args)
        request = spec.request(**args)
        reply = await self._exchange(request, timeout if timeout is not None else self.timeout)
        try:
            return spec.parse(reply.payload)
        except (ValueError, IndexError, KeyError) as exc:
            raise IqosError(f"cannot decode {name} reply {reply.payload.hex()}: {exc}") from exc

    def _gate(self, spec: cmds.CommandSpec, args: dict) -> None:
        family = self.model.family
        if not spec.supports(family):
            raise UnsupportedError(f"{spec.name} is not supported on {self.model.name}")
        if spec.name.startswith("feature.") and (feat := args.get("feature")) is not None:
            if family not in FEATURE_FAMILIES[feat]:
                raise UnsupportedError(f"{feat.name.lower()} is not supported on {self.model.name}")
            if spec.name == "feature.get" and feat not in READABLE_FEATURES:
                raise UnsupportedError(f"{feat.name.lower()} state cannot be read (write-only)")
        if spec.name in HOLDER_ONLY and self.model.role is Role.MONO:
            raise UnsupportedError(f"{spec.name} needs a holder; {self.model.name} has none")
        if spec.status_for(family) is Status.EXPERIMENTAL and not self.allow_experimental:
            raise ExperimentalError(f"{spec.name} is experimental; pass --experimental to run it")

    async def _exchange(self, request: bytes, timeout: float) -> frame.Frame:
        reply_bytes = await self._send_with_retry(request, timeout)
        reply = frame.decode(reply_bytes)
        if reply.error:
            raise DeviceError(reply.cmd, reply.error_code)
        return reply

    async def _send_with_retry(self, request: bytes, timeout: float) -> bytes:
        if self.trace:
            print(f"--> {request.hex()}", file=sys.stderr)
        for attempt in (1, 2):
            raw = await self._t.exchange(request, timeout)
            if self.trace:
                print(f"<-- {raw.hex()}", file=sys.stderr)
            try:
                frame.decode(raw)
                return raw
            except FramingError:
                if attempt == 2:
                    raise
        raise FramingError("unreachable")

    # --- high-level helpers with read-back verification ---

    async def set_brightness(self, level: int) -> cmds.Brightness:
        await self.run("brightness.charger.set", level=level)
        await self.run("brightness.holder.set", level=level)
        charger = await self.run("brightness.charger.get")
        holder = await self.run("brightness.holder.get")
        if charger.raw != level or holder.raw != level:
            raise VerificationError(
                f"brightness read-back mismatch: wrote {level:#x}, "
                f"charger={charger.raw:#x} holder={holder.raw:#x}"
            )
        return charger

    async def set_lock(self, locked: bool) -> cmds.LockState:
        await self.run("lock.set", locked=locked)
        state = await self.run("lock.get")
        if state.locked != locked:
            raise VerificationError(f"lock read-back mismatch: wanted {locked}, got {state.locked}")
        return state

    async def set_vibration(self, new: cmds.Vibration) -> cmds.Vibration:
        await self.run("vibration.set", vibration=new)
        state = await self.run("vibration.get")
        if state != new:
            raise VerificationError(f"vibration read-back mismatch: wrote {new}, got {state}")
        return state

    async def set_charge_vibration(self, enabled: bool) -> cmds.ChargeVibration:
        """Multi-frame charge-vibration write (Sphere protocol: 2 slot writes + commit + 2 reads)."""
        marker = 0x00 if enabled else 0x09
        slot4, slot5 = (0x5B, 0x72) if enabled else (0x64, 0x4D)

        def _slot(slot: int, index: int) -> bytes:
            return bytes([slot, index, 0x00, 0xFF, 0xFF, 0xFF, marker]) + b"\x00" * 17

        await self._exchange(frame.encode(0x013, 1, _slot(slot4, 0x04), write=True), self.timeout)
        await self._exchange(frame.encode(0x013, 1, _slot(slot5, 0x05), write=True), self.timeout)
        await self._exchange(frame.encode(0x013, 1, bytes([0x00, 0xFF, 0xFF, 0x00]), write=True), self.timeout)
        state = await self.run("charge-vibration.get")
        await self._exchange(frame.encode(0x013, 1, bytes([0x05, 0x00, 0x00, 0x00])), self.timeout)
        if state.enabled != enabled:
            raise VerificationError(
                f"charge-vibration read-back mismatch: wanted {enabled}, got {state.enabled}"
            )
        return state

    async def set_time(self, seconds: int) -> cmds.DeviceTime:
        await self.run("time.set", seconds=seconds)
        state = await self.run("time.get")
        if abs(state.seconds - seconds) > 5:
            raise VerificationError(f"time read-back off by {state.seconds - seconds}s")
        return state

    def describe(self) -> str:
        return self._t.describe()
