"""Declarative SCP command table (see spec §4.2)."""

import datetime as _dt
from dataclasses import dataclass, field, fields
from enum import Enum, IntEnum
from typing import Any, Callable, ClassVar

from . import frame
from .models import Family, parse_serial


class Status(str, Enum):
    VERIFIED = "verified"
    EXPERIMENTAL = "experimental"


def _plain(v: Any) -> Any:
    if hasattr(v, "to_dict"):
        return v.to_dict()
    if isinstance(v, Enum):
        return v.value if not isinstance(v, IntEnum) else v.name.lower()
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


class _Result:
    _extra: ClassVar[tuple[str, ...]] = ()

    def to_dict(self) -> dict:
        d = {f.name: _plain(getattr(self, f.name)) for f in fields(self)}  # type: ignore[arg-type]
        d.update({k: _plain(getattr(self, k)) for k in self._extra})
        return d


@dataclass(frozen=True)
class Raw(_Result):
    raw: str


@dataclass(frozen=True)
class Voltage(_Result):
    mv: int
    _extra: ClassVar = ("volts",)

    @property
    def volts(self) -> float:
        return round(self.mv / 1000, 3)


@dataclass(frozen=True)
class LockState(_Result):
    locked: bool
    raw: str


BRIGHTNESS_NAMES = {0x64: "high", 0x3C: "medium", 0x1E: "low"}
BRIGHTNESS_LEVELS = {v: k for k, v in BRIGHTNESS_NAMES.items()}


@dataclass(frozen=True)
class Brightness(_Result):
    raw: int
    _extra: ClassVar = ("name",)

    @property
    def name(self) -> str | None:
        return BRIGHTNESS_NAMES.get(self.raw)


@dataclass(frozen=True)
class Vibration(_Result):
    heating_start: bool
    starting_to_use: bool
    puff_end: bool
    manually_terminated: bool

    @property
    def register(self) -> tuple[int, int]:
        hi = (0x01 if self.heating_start else 0) | (0x10 if self.starting_to_use else 0)
        lo = (0x01 if self.puff_end else 0) | (0x10 if self.manually_terminated else 0)
        return hi, lo


TIME_EPOCH = _dt.datetime(2010, 1, 1, tzinfo=_dt.timezone.utc)


@dataclass(frozen=True)
class DeviceTime(_Result):
    seconds: int
    _extra: ClassVar = ("iso",)

    @property
    def iso(self) -> str:
        return (TIME_EPOCH + _dt.timedelta(seconds=self.seconds)).isoformat()


@dataclass(frozen=True)
class Firmware(_Result):
    raw: str
    version: str | None  # major.minor.patch, e.g. "135.6.0" (DIS-confirmed on ILUMA i)


@dataclass(frozen=True)
class HolderStatus(_Result):
    states: tuple[int, int, int, int]
    valid: tuple[bool, bool, bool, bool]
    raw: str


@dataclass(frozen=True)
class HolderCharging(_Result):
    charging: bool
    value0: int
    value1: int
    raw: str


@dataclass(frozen=True)
class HolderCell(_Result):
    field0: int
    field1: int
    value: int
    raw: str


@dataclass(frozen=True)
class HolderAvailability(_Result):
    fields: list[int]
    raw: str


class Feature(IntEnum):
    AUTOSTART = 1
    PAUSE = 2
    GESTURE = 4


@dataclass(frozen=True)
class FeatureState(_Result):
    feature: Feature
    on: bool


@dataclass(frozen=True)
class FlexBattery(_Result):
    mode: str


@dataclass(frozen=True)
class FlexPuff(_Result):
    enabled: bool


@dataclass(frozen=True)
class ChargeVibration(_Result):
    enabled: bool


@dataclass(frozen=True)
class Diagnosis(_Result):
    puff_count: int | None = None
    days_used: int | None = None


def _u16(b: bytes, off: int = 0) -> int:
    return int.from_bytes(b[off:off + 2], "little")


def _raw(p: bytes) -> Raw:
    return Raw(p.hex())


def _ascii(p: bytes) -> str:
    return p.rstrip(b"\0").decode("ascii", "replace")


def _firmware(p: bytes) -> Firmware:
    # Version = major.minor.patch at payload[2:5]. Confirmed against the DIS
    # Software Revision string on a real ILUMA i: 0x000 reply 10 00 87 06 00 ...
    # -> 135.6.0, matching "IQOS 4.1 SW Charger v135.6.0". A leading type byte
    # (0x10 charger / 0x0e holder) precedes it; trailing bytes are build data.
    version = f"{p[2]}.{p[3]}.{p[4]}" if len(p) >= 5 else None
    return Firmware(p.hex(), version)


def _holder_status(p: bytes) -> HolderStatus:
    p0, p2 = p[0], (p[2] if len(p) > 2 else 0)
    states = tuple((p0 >> s) & 3 for s in (0, 2, 4, 6))
    valid = tuple(bool((p2 >> s) & 3) for s in (0, 2, 4, 6))
    return HolderStatus(states, valid, p.hex())  # type: ignore[arg-type]


def _holder_charging(p: bytes) -> HolderCharging:
    p2, p3 = (p[2] if len(p) > 2 else 0), (p[3] if len(p) > 3 else 0)
    return HolderCharging(bool(p2 & 1), _u16(p), (p2 & 0xFE) | (p3 << 8), p.hex())


def _holder_cell(p: bytes) -> HolderCell:
    return HolderCell(p[0], p[1] if len(p) > 1 else 0, _u16(p, 2), p.hex())


def _holder_availability(p: bytes) -> HolderAvailability:
    return HolderAvailability(list(p), p.hex())


def _vibration(p: bytes) -> Vibration:
    hi, lo = p[2], p[3]
    return Vibration(bool(hi & 0x01), bool(hi & 0x10), bool(lo & 0x01), bool(lo & 0x10))


def _telemetry(p: bytes) -> Diagnosis:
    puffs = days = None
    for off in range(2, len(p) - 7, 8):
        block = p[off:off + 8]
        if block[7] == 0x8E:
            puffs = _u16(block, 4)
        elif block[7] == 0x17:
            days = _u16(block, 4)
    return Diagnosis(puffs, days)


def _flexpuff(p: bytes) -> FlexPuff:
    if len(p) >= 2 and p[0] == 0x03:
        return FlexPuff(bool(p[1]))
    return FlexPuff(False)


def _charge_vibration(p: bytes) -> ChargeVibration:
    # Response is 14-byte payload: [0x04, ...]. Marker 0x09 at byte[5] = off, 0x00 = on.
    if len(p) >= 6 and p[0] == 0x04:
        return ChargeVibration(p[5] != 0x09)
    return ChargeVibration(False)


def _level(level: int) -> bytes:
    if not 0 <= level <= 0x7F:
        raise ValueError(f"brightness level out of range: {level}")
    return bytes([level, 0, 0, 0])


ALL = frozenset(Family)
ILUMA_ALL = frozenset({Family.ILUMA, Family.ILUMA_I})
WITH_HOLDER = frozenset({Family.GEN2_4, Family.GEN3, Family.ILUMA, Family.ILUMA_I})
HW_ILUMA = frozenset({Family.ILUMA})  # verified on a real ILUMA P1V40M over USB, 2026-10-18
# reads also verified on a real ILUMA i P1V41M over USB, 2026-10-18
HW_ILUMA_BOTH = frozenset({Family.ILUMA, Family.ILUMA_I})
FEATURE_FAMILIES = {Feature.AUTOSTART: frozenset({Family.ILUMA_I}), Feature.PAUSE: frozenset({Family.ILUMA_I}),
                    Feature.GESTURE: ILUMA_ALL}


@dataclass(frozen=True)
class CommandSpec:
    name: str
    cmd: int
    hop: int
    write: bool
    families: frozenset[Family]
    verified: frozenset[Family] = frozenset()
    build: Callable[..., bytes] | None = None
    parse: Callable[[bytes], Any] = field(default=_raw)
    raw_request: bytes | None = None

    def supports(self, family: Family) -> bool:
        return family in self.families

    def status_for(self, family: Family) -> Status:
        return Status.VERIFIED if family in self.verified else Status.EXPERIMENTAL

    def request(self, **kwargs: Any) -> bytes:
        if self.raw_request is not None:
            return self.raw_request
        payload = self.build(**kwargs) if self.build else b""
        return frame.encode(self.cmd, self.hop, payload, write=self.write)


def _spec(name, cmd, hop, write, families, verified=frozenset(), **kw) -> CommandSpec:
    return CommandSpec(name, cmd, hop, write, families, verified, **kw)


REGISTRY: dict[str, CommandSpec] = {s.name: s for s in [
    _spec("serial.charger", 0x001, 0, False, ALL, ALL, parse=parse_serial),
    _spec("serial.holder", 0x001, 1, False, WITH_HOLDER, HW_ILUMA, parse=parse_serial),
    _spec("fw.charger", 0x000, 0, False, ALL, HW_ILUMA_BOTH, parse=_firmware),
    _spec("fw.holder", 0x000, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=_firmware),
    _spec("codentify.charger", 0x00C, 0, False, ALL, HW_ILUMA_BOTH, parse=_ascii),
    _spec("codentify.holder", 0x00C, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=_ascii),
    _spec("time.get", 0x004, 0, False, ALL, HW_ILUMA_BOTH, parse=lambda p: DeviceTime(int.from_bytes(p[:4], "little"))),
    _spec("time.set", 0x004, 0, True, ALL, build=lambda seconds: int(seconds).to_bytes(4, "little")),
    _spec("lock.get", 0x010, 1, False, ILUMA_ALL, HW_ILUMA_BOTH,
          parse=lambda p: LockState(p[0] != 0, p[:4].hex())),
    _spec("lock.set", 0x010, 1, True, ILUMA_ALL, HW_ILUMA_BOTH,
          build=lambda locked: bytes.fromhex("02ff0000" if locked else "00000000")),
    _spec("holder.voltage", 0x084, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=lambda p: Voltage(_u16(p))),
    _spec("holder.status", 0x081, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=_holder_status),
    _spec("holder.charging", 0x08D, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=_holder_charging),
    _spec("holder.availability", 0x087, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=_holder_availability),
    _spec("holder.cell", 0x091, 1, False, WITH_HOLDER, HW_ILUMA_BOTH, parse=_holder_cell),
    _spec("brightness.charger.get", 0x08E, 0, False, ILUMA_ALL, HW_ILUMA_BOTH, parse=lambda p: Brightness(p[0])),
    _spec("brightness.charger.set", 0x08E, 0, True, ILUMA_ALL, HW_ILUMA_BOTH, build=_level),
    _spec("brightness.holder.get", 0x090, 1, False, ILUMA_ALL, HW_ILUMA_BOTH, parse=lambda p: Brightness(p[0] & 0x7F)),
    _spec("brightness.holder.set", 0x090, 1, True, ILUMA_ALL, HW_ILUMA_BOTH, build=_level),
    _spec("vibration.get", 0x08C, 1, False, ILUMA_ALL, HW_ILUMA_BOTH, parse=_vibration),
    _spec("vibration.set", 0x08C, 1, True, ILUMA_ALL, HW_ILUMA_BOTH,
          build=lambda vibration: bytes([0x10, 0x00, *vibration.register])),
    _spec("find.start", 0x089, 0, True, ILUMA_ALL, HW_ILUMA, build=lambda: bytes.fromhex("011e0000")),
    _spec("find.stop", 0x089, 0, True, ILUMA_ALL, HW_ILUMA, build=lambda: bytes.fromhex("001e0000")),
    _spec("feature.get", 0x093, 1, False, ILUMA_ALL, build=lambda feature: bytes([int(feature), 0, 0, 0]),
          parse=lambda p: FeatureState(Feature(p[0]), bool(p[1]))),
    _spec("feature.set", 0x093, 1, True, ILUMA_ALL, build=lambda feature, on: bytes([int(feature), int(on), 0, 0])),
    _spec("flexbattery.get", 0x094, 1, False, frozenset({Family.ILUMA_I}), frozenset({Family.ILUMA_I}),
          parse=lambda p: FlexBattery("eco" if p[0] else "performance")),
    _spec("flexbattery.set", 0x094, 1, True, frozenset({Family.ILUMA_I}), frozenset({Family.ILUMA_I}),
          build=lambda eco: bytes([int(eco), 0, 0, 0])),
    _spec("flexpuff.get", 0x089, 2, False, frozenset({Family.ILUMA_I}),
          build=lambda: bytes([0x03, 0, 0, 0]), parse=_flexpuff),
    _spec("flexpuff.set", 0x089, 2, True, frozenset({Family.ILUMA_I}),
          build=lambda enabled: bytes([0x03, int(enabled), 0, 0])),
    _spec("charge-vibration.get", 0x013, 1, False, ILUMA_ALL,
          build=lambda: bytes([0x04, 0, 0, 0]), parse=_charge_vibration),
    _spec("voltage.charger", 0x084, 0, False, ILUMA_ALL, parse=lambda p: Voltage(_u16(p))),
    _spec("diagnosis.telemetry", 0x008, 1, False, frozenset({Family.ILUMA_I}), frozenset({Family.ILUMA_I}), parse=_telemetry,
          raw_request=bytes.fromhex("c91002010175d6")),
    _spec("diagnosis.timestamp", 0x008, 0, False, frozenset({Family.ILUMA_I}),
          parse=lambda p: Diagnosis(days_used=_u16(p)), raw_request=bytes.fromhex("c01002000438ef")),
]}
