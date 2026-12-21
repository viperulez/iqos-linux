"""Device identification from the 0x001 serial reply (platform/product pairs from the official app)."""

from dataclasses import dataclass
from enum import Enum


class Family(str, Enum):
    GEN2_4 = "gen2.4"
    GEN3 = "gen3"
    GEN3_MONO = "gen3-mono"
    ILUMA = "iluma"
    ILUMA_I = "iluma-i"
    UNKNOWN = "unknown"


class Role(str, Enum):
    CHARGER = "charger"
    HOLDER = "holder"
    MONO = "mono"


@dataclass(frozen=True)
class Model:
    codename: str
    name: str
    family: Family
    role: Role

    @property
    def has_holder(self) -> bool:
        return self.role is Role.CHARGER


@dataclass(frozen=True)
class Serial:
    platform: int
    product: int
    f3: int
    f4: int

    @property
    def dusn(self) -> str:
        return f"0x{self.platform:04X}{self.product:04X}{self.f3:04X}{self.f4:08X}"


def parse_serial(payload: bytes) -> Serial:
    if len(payload) < 10:
        raise ValueError(f"serial payload too short: {payload.hex()}")
    u16 = lambda off: int.from_bytes(payload[off:off + 2], "little")  # noqa: E731
    return Serial(u16(0), u16(2), u16(4), int.from_bytes(payload[6:10], "little"))


def _m(codename, name, family, role):
    return Model(codename, name, family, role)


_C, _H, _M = Role.CHARGER, Role.HOLDER, Role.MONO
_GEN3_HOLDER = {"SOYUZ": _m("HOLDER_3_0_SOYUZ", "IQOS 3 DUO holder", Family.GEN3, _H),
                "CORTEZ": _m("HOLDER_3_0_CORTEZ", "IQOS 3 holder", Family.GEN3, _H)}

_TABLE: dict[tuple[int, int], Model] = {}
for pairs, model in [
    ([(35, 67), (46, 76), (36, 69), (26, 67)], _m("ORDINARY_2_4", "IQOS 2.4 PLUS", Family.GEN2_4, _C)),
    ([(24, 68), (29, 53), (31, 57), (32, 64)], _m("HOLDER_2_4_PLUS", "IQOS 2.4 PLUS holder", Family.GEN2_4, _H)),
    ([(24, 51)], _m("HOLDER_2_4_THS", "IQOS 2.4 holder", Family.GEN2_4, _H)),
    ([(40, 71)], _m("CORTEZ", "IQOS 3", Family.GEN3, _C)),
    ([(40, 83), (40, 96), (55, 97), (55, 98)], _m("SOYUZ", "IQOS 3 DUO", Family.GEN3, _C)),
    ([(27, 55)], _GEN3_HOLDER["CORTEZ"]),
    ([(54, 94)], _m("P1V31M", "IQOS ORIGINALS ONE", Family.GEN3_MONO, _M)),
    ([(45, 73)], _m("VESPUCCI", "IQOS 3 MULTI", Family.GEN3_MONO, _M)),
    ([(51, 90)], _m("P1V40M", "IQOS ILUMA", Family.ILUMA, _C)),
    ([(51, 87)], _m("P1V40", "IQOS ILUMA PRIME", Family.ILUMA, _C)),
    ([(52, 92)], _m("P1V40D", "IQOS ILUMA ONE", Family.ILUMA, _M)),
    ([(50, 85), (95, 85)], _m("HOLDER_P1V40", "IQOS ILUMA holder", Family.ILUMA, _H)),
    ([(51, 106)], _m("P1V41M", "IQOS ILUMA i", Family.ILUMA_I, _C)),
    ([(51, 105)], _m("P1V41P", "IQOS ILUMA i PRIME", Family.ILUMA_I, _C)),
    ([(52, 104)], _m("P1V41J", "IQOS ILUMA i ONE", Family.ILUMA_I, _M)),
    ([(58, 114)], _m("P1V41A", "IQOS ILUMA i (variant A)", Family.ILUMA_I, _C)),
    ([(66, 123)], _m("P1V41B", "IQOS ILUMA i (variant B)", Family.ILUMA_I, _C)),
    ([(50, 102), (57, 102), (65, 122)], _m("HOLDER_P1V41", "IQOS ILUMA i holder", Family.ILUMA_I, _H)),
]:
    for pair in pairs:
        _TABLE[pair] = model

UNKNOWN = Model("UNKNOWN", "unknown IQOS device", Family.UNKNOWN, Role.MONO)


def identify(serial: Serial) -> Model:
    if (serial.platform, serial.product) == (39, 72):
        d = int(serial.dusn[14], 16)
        return _GEN3_HOLDER["SOYUZ"] if d in (12, 4) else _GEN3_HOLDER["CORTEZ"]
    return _TABLE.get((serial.platform, serial.product), UNKNOWN)
