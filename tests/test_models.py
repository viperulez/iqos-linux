import pytest

from iqos.protocol.models import Family, Role, Serial, identify, parse_serial

REAL_CHARGER = bytes.fromhex("33005a000600aabbccdd050000")  # ILUMA P1V40M, serial anonymized
REAL_HOLDER = bytes.fromhex("320055000600" "11223344" "02000000")


def test_parse_real_charger_serial():
    s = parse_serial(REAL_CHARGER)
    assert s == Serial(platform=0x33, product=0x5A, f3=0x0006, f4=0xDDCCBBAA)
    assert s.dusn == "0x0033005A0006DDCCBBAA"


def test_identify_real_iluma():
    m = identify(parse_serial(REAL_CHARGER))
    assert (m.codename, m.name, m.family, m.role) == ("P1V40M", "IQOS ILUMA", Family.ILUMA, Role.CHARGER)
    assert m.has_holder


def test_identify_real_iluma_holder():
    m = identify(parse_serial(REAL_HOLDER))
    assert (m.codename, m.family, m.role) == ("HOLDER_P1V40", Family.ILUMA, Role.HOLDER)


@pytest.mark.parametrize(
    "platform,product,codename,family,role",
    [
        (40, 71, "CORTEZ", Family.GEN3, Role.CHARGER),
        (40, 83, "SOYUZ", Family.GEN3, Role.CHARGER),
        (55, 98, "SOYUZ", Family.GEN3, Role.CHARGER),
        (54, 94, "P1V31M", Family.GEN3_MONO, Role.MONO),
        (45, 73, "VESPUCCI", Family.GEN3_MONO, Role.MONO),
        (51, 87, "P1V40", Family.ILUMA, Role.CHARGER),
        (52, 92, "P1V40D", Family.ILUMA, Role.MONO),
        (51, 106, "P1V41M", Family.ILUMA_I, Role.CHARGER),
        (51, 105, "P1V41P", Family.ILUMA_I, Role.CHARGER),
        (52, 104, "P1V41J", Family.ILUMA_I, Role.MONO),
        (50, 102, "HOLDER_P1V41", Family.ILUMA_I, Role.HOLDER),
        (35, 67, "ORDINARY_2_4", Family.GEN2_4, Role.CHARGER),
    ],
)
def test_identify_table(platform, product, codename, family, role):
    m = identify(Serial(platform, product, 0, 0))
    assert (m.codename, m.family, m.role) == (codename, family, role)


@pytest.mark.parametrize("f4,codename", [(0xC0000000, "HOLDER_3_0_SOYUZ"), (0x40000000, "HOLDER_3_0_SOYUZ"),
                                          (0x80000000, "HOLDER_3_0_CORTEZ"), (0x00000001, "HOLDER_3_0_CORTEZ")])
def test_gen3_holder_discriminant(f4, codename):
    assert identify(Serial(39, 72, 0, f4)).codename == codename


def test_identify_real_iluma_i():
    # real ILUMA i (P1V41M) serial capture over USB, 2026-10-18
    s = parse_serial(bytes.fromhex("33006a000400792532000500"))
    m = identify(s)
    assert (s.platform, s.product) == (0x33, 0x6A)
    assert (m.codename, m.name, m.family) == ("P1V41M", "IQOS ILUMA i", Family.ILUMA_I)


def test_identify_unknown():
    m = identify(Serial(0x99, 0x99, 0, 0))
    assert m.family is Family.UNKNOWN and m.codename == "UNKNOWN"


def test_parse_serial_too_short():
    with pytest.raises(ValueError):
        parse_serial(b"\x33\x00\x5a")
