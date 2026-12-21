import pytest

from iqos.protocol import frame
from iqos.protocol.errors import ForbiddenCommandError, FramingError

# Request vectors from the V-VX/iqos crate (leading BLE chunk counter stripped).
CRATE_REQUESTS = [
    ("c00223c3", 0x08E, 0, False, ""),
    ("c00021e7", 0x084, 0, False, ""),
    ("c0000309", 0x00C, 0, False, ""),
    ("c9000309", 0x00C, 1, False, ""),
    ("c0000000", 0x000, 0, False, ""),
    ("c9000000", 0x000, 1, False, ""),
    ("c90025fb", 0x094, 1, False, ""),
    ("c94425010000004d", 0x094, 1, True, "01000000"),
    ("c94425000000005b", 0x094, 1, True, "00000000"),
    ("c907240200000018", 0x093, 1, False, "02000000"),
    ("c947240201000005", 0x093, 1, True, "02010000"),
    ("c94724020000006e", 0x093, 1, True, "02000000"),
    ("c907240100000022", 0x093, 1, False, "01000000"),
    ("c94724010100003f", 0x093, 1, True, "01010000"),
    ("c947240100000054", 0x093, 1, True, "01000000"),
    ("c9440402ff00005a", 0x010, 1, True, "02ff0000"),
    ("c94404000000005d", 0x010, 1, True, "00000000"),
    ("c900041c", 0x010, 1, False, ""),
    ("c90023e9", 0x08C, 1, False, ""),
    ("c907040400000008", 0x013, 1, False, "04000000"),
    ("c04522011e0000c3", 0x089, 0, True, "011e0000"),
    ("c04522001e0000d5", 0x089, 0, True, "001e0000"),
    ("c04623640000004f", 0x08E, 0, True, "64000000"),
    ("c046231e000000e1", 0x08E, 0, True, "1e000000"),
    ("c944246400000034", 0x090, 1, True, "64000000"),
    ("c944241e0000009a", 0x090, 1, True, "1e000000"),
]


@pytest.mark.parametrize("expected,cmd,hop,write,payload", CRATE_REQUESTS)
def test_encode_matches_crate(expected, cmd, hop, write, payload):
    assert frame.encode(cmd, hop, bytes.fromhex(payload), write=write).hex() == expected


@pytest.mark.parametrize("expected,cmd,hop,write,payload", CRATE_REQUESTS)
def test_decode_roundtrip_request(expected, cmd, hop, write, payload):
    f = frame.decode(bytes.fromhex(expected))
    assert (f.cmd, f.hop, f.write, f.response) == (cmd, hop, write, False)
    assert f.payload == bytes.fromhex(payload).ljust(len(f.payload), b"\0")


def test_decode_real_serial_reply():
    f = frame.decode(bytes.fromhex("c0890033005a000600c5f01a00050000003a"))
    assert (f.cmd, f.hop, f.response, f.error) == (0x001, 0, True, False)
    assert f.payload[:4] == bytes.fromhex("33005a00")


def test_decode_real_holder_reply_hop():
    f = frame.decode(bytes.fromhex("0884243c000000e2"))
    assert (f.cmd, f.hop, f.response) == (0x090, 1, True)
    assert f.payload == bytes.fromhex("3c000000")


def test_decode_real_write_ack():
    f = frame.decode(bytes.fromhex("c0c2232e"))
    assert (f.cmd, f.response, f.write, f.payload) == (0x08E, True, True, b"")


def test_decode_rejects_bad_crc():
    with pytest.raises(FramingError):
        frame.decode(bytes.fromhex("0884243c000000e3"))


def test_decode_rejects_bad_net_header():
    with pytest.raises(FramingError):
        frame.decode(bytes.fromhex("0984243c000000e2"))


def test_decode_rejects_truncated():
    with pytest.raises(FramingError):
        frame.decode(bytes.fromhex("c0890033"))


def test_special_frames_crc16():
    req = frame.decode(bytes.fromhex("c91002010175d6"))
    assert req.special and req.payload == bytes.fromhex("0101") and req.hop == 1
    rep = frame.decode(bytes.fromhex("08b00401010200222a"))
    assert rep.special and rep.response and rep.error
    assert rep.payload == bytes.fromhex("01010200")


def test_special_frame_bad_crc16():
    with pytest.raises(FramingError):
        frame.decode(bytes.fromhex("08b00401010200222b"))


def test_error_code_from_error_reply():
    f = frame.decode(bytes.fromhex("08b00401010200222a"))
    assert f.error_code == 0x0101


def test_all_commands_unlocked():
    frame.encode(0x089, 2, b"\x03\x00\x00\x00")
    frame.encode(0x089, 2, b"\x03\x01\x00\x00", write=True)
    frame.encode(0x081, 1)
    frame.encode(0x08D, 1)


def test_payload_too_long():
    with pytest.raises(ValueError):
        frame.encode(0x000, 0, bytes(25))


def test_ble_chunks_short_frame():
    assert frame.ble_chunks(bytes.fromhex("c900041c")) == [bytes.fromhex("00c900041c")]


def test_ble_chunks_and_reassembly_long_frame():
    net = frame.encode(0x013, 1, bytes(range(1, 25)))
    assert len(net) == 28
    chunks = frame.ble_chunks(net)
    assert [c[0] for c in chunks] == [1, 0]
    assert all(len(c) <= 20 for c in chunks)
    r = frame.BleReassembler()
    assert r.feed(chunks[0]) is None
    assert r.feed(chunks[1]) == net


def test_ble_reassembly_crate_style_response():
    r = frame.BleReassembler()
    raw = bytes.fromhex("00088b04040000000000000000000000000056")
    net = r.feed(raw)
    assert frame.decode(net).cmd == 0x013


def test_ble_reassembly_unprefixed_notification():
    r = frame.BleReassembler()
    assert r.feed(bytes.fromhex("c0c2232e")) == bytes.fromhex("c0c2232e")


def test_ble_reassembly_resets_after_complete_frame():
    r = frame.BleReassembler()
    assert r.feed(bytes.fromhex("00c900041c")) == bytes.fromhex("c900041c")
    assert r.feed(bytes.fromhex("00c90023e9")) == bytes.fromhex("c90023e9")


def test_usb_report_wrap_and_unwrap():
    net = bytes.fromhex("c0010015")
    rep = frame.usb_report(net)
    assert len(rep) == 64 and rep[:6] == bytes.fromhex("3f04c0010015")
    assert frame.usb_unwrap(rep) == net


def test_usb_unwrap_rejects_garbage():
    with pytest.raises(FramingError):
        frame.usb_unwrap(bytes([0x40, 3, 1, 2, 3]).ljust(64, b"\0"))
