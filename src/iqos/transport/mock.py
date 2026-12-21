"""In-memory transport that replays scripted replies, keyed by request network frame."""

from collections import defaultdict

from ..protocol import frame as _frame
from ..protocol.errors import ResponseTimeout


class MockTransport:
    def __init__(self, replies: dict[str, list[str]] | None = None):
        # request-frame hex -> queue of response-frame hex (last one repeats)
        self._replies: dict[str, list[bytes]] = defaultdict(list)
        for req, reps in (replies or {}).items():
            self._replies[req] = [bytes.fromhex(r) for r in reps]
        self.sent: list[bytes] = []
        self.opened = False

    def on(self, request_hex: str, *response_hex: str) -> "MockTransport":
        self._replies[request_hex] = [bytes.fromhex(r) for r in response_hex]
        return self

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.opened = False

    async def exchange(self, frame: bytes, timeout: float = 2.0) -> bytes:
        self.sent.append(bytes(frame))
        queue = self._replies.get(bytes(frame).hex())
        if not queue:
            raise ResponseTimeout(f"no scripted reply for {bytes(frame).hex()}")
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def describe(self) -> str:
        return "mock"


def auto_ack(request: bytes) -> bytes:
    """Build a plausible write-ack response for a request frame (A=1, B=1, len 0)."""
    f = _frame.decode(request)
    hdr0 = 0x80 | (0x40 if f.write else 0) | (f.cmd & 3)
    app = bytes([hdr0, f.cmd >> 2])
    nh = _frame.net_header(f.hop, response=True)
    return bytes([nh]) + app + bytes([_frame.crc8(app)])
