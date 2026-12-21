"""SCP network framing shared by the USB HID and BLE transports.

network frame: [net_hdr][hdr0][hdr1][payload 0|4|14|24][CRC8]
special frame (hdr0 bit4): [net_hdr][hdr0][len][payload len][CRC16 LE]
"""

from dataclasses import dataclass

from .errors import ForbiddenCommandError, FramingError

NET_TABLE = bytes.fromhex(
    "c0008040408000c000c040808040c0008040c00000c04080408000c0"
    "c0008040408000c0c00080408040c00000c0408000c040808040c000"
    "c0008040408000c0"
)

PAYLOAD_SIZES = (0, 4, 14, 24)
BLE_CHUNK = 19
USB_REPORT_ID = 0x3F
USB_REPORT_LEN = 64

# All commands unlocked (2026-12-10). Previously restricted heater/heating/self-test/firmware
# commands are now allowed — the user authorizes full RE and implementation on their devices.
FORBIDDEN_ANY: frozenset[int] = frozenset()
FORBIDDEN_WRITE: frozenset[int] = frozenset()


def _crc8_table() -> bytes:
    table = bytearray()
    for byte in range(256):
        c = byte
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
        table.append(c)
    return bytes(table)


_CRC8 = _crc8_table()


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c = _CRC8[c ^ b]
    return c


def crc16(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x755B) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def net_header(hop: int, response: bool = False) -> int:
    v = ((hop & 7) << 3) | (0 if response else hop & 7)
    return NET_TABLE[v] | v


def check_allowed(cmd: int, hop: int, write: bool) -> None:
    if cmd in FORBIDDEN_ANY or (write and cmd in FORBIDDEN_WRITE):
        raise ForbiddenCommandError(f"cmd 0x{cmd:03X} hop {hop} is out of scope")


def _len_code(n: int) -> int:
    for code, size in enumerate(PAYLOAD_SIZES):
        if n <= size:
            return code
    raise ValueError(f"payload too long: {n} bytes (max 24)")


def encode(cmd: int, hop: int, payload: bytes = b"", write: bool = False) -> bytes:
    if not 0 <= cmd < 0x400 or not 0 <= hop < 8:
        raise ValueError(f"invalid cmd/hop: 0x{cmd:X}/{hop}")
    check_allowed(cmd, hop, write)
    lc = _len_code(len(payload))
    hdr0 = (write << 6) | (lc << 2) | (cmd & 3)
    app = bytes([hdr0, cmd >> 2]) + bytes(payload).ljust(PAYLOAD_SIZES[lc], b"\0")
    return bytes([net_header(hop)]) + app + bytes([crc8(app)])


@dataclass(frozen=True)
class Frame:
    hop: int
    cmd: int
    response: bool
    write: bool
    error: bool
    special: bool
    payload: bytes

    @property
    def error_code(self) -> int | None:
        if not self.error or len(self.payload) < 2:
            return None
        return int.from_bytes(self.payload[:2], "big")


def decode(net: bytes) -> Frame:
    net = bytes(net)
    if len(net) < 4:
        raise FramingError(f"frame too short: {net.hex()}")
    nh = net[0]
    if NET_TABLE[nh & 0x3F] != nh & 0xC0:
        raise FramingError(f"bad network header 0x{nh:02X}")
    hop = (nh >> 3) & 7
    hdr0 = net[1]
    response, write, error = bool(hdr0 & 0x80), bool(hdr0 & 0x40), bool(hdr0 & 0x20)
    if hdr0 & 0x10:
        n = net[2]
        if len(net) < 3 + n + 2:
            raise FramingError(f"special frame truncated: {net.hex()}")
        body, crc = net[1:3 + n], net[3 + n:5 + n]
        if crc16(body).to_bytes(2, "little") != crc:
            raise FramingError(f"CRC16 mismatch: {net.hex()}")
        return Frame(hop, 0x008, response, write, error, True, net[3:3 + n])
    size = PAYLOAD_SIZES[(hdr0 >> 2) & 3]
    if len(net) < 4 + size:
        raise FramingError(f"frame truncated: {net.hex()}")
    app = net[1:3 + size]
    if crc8(app) != net[3 + size]:
        raise FramingError(f"CRC8 mismatch: {net.hex()}")
    cmd = (hdr0 & 3) | (net[2] << 2)
    return Frame(hop, cmd, response, write, error, False, net[3:3 + size])


def ble_chunks(net: bytes) -> list[bytes]:
    parts = [net[i:i + BLE_CHUNK] for i in range(0, len(net), BLE_CHUNK)]
    return [bytes([len(parts) - 1 - i]) + p for i, p in enumerate(parts)]


class BleReassembler:
    """Joins SCP notifications into network frames."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, notification: bytes) -> bytes | None:
        if not notification:
            return None
        if notification[0] >= 0xC0 and not self._buf:
            return bytes(notification)
        self._buf += notification[1:]
        if notification[0] == 0:
            out, self._buf = bytes(self._buf), bytearray()
            return out
        return None


def usb_report(net: bytes) -> bytes:
    if len(net) > USB_REPORT_LEN - 2:
        raise ValueError("frame too long for one USB report")
    return (bytes([USB_REPORT_ID, len(net)]) + net).ljust(USB_REPORT_LEN, b"\0")


def usb_unwrap(report: bytes) -> bytes:
    if len(report) < 2 or report[0] != USB_REPORT_ID or report[1] > len(report) - 2:
        raise FramingError(f"unexpected USB report: {bytes(report[:8]).hex()}")
    return bytes(report[2:2 + report[1]])
