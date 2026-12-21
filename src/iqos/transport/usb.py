"""USB HID transport over /dev/hidrawN for the IQOS vendor (0x2759)."""

import asyncio
import os

from ..protocol import frame
from ..protocol.errors import ConnectionLost, DeviceNotFound, FramingError, ResponseTimeout

VENDOR_ID = "00002759"


def find_hidraw() -> str:
    base = "/sys/class/hidraw"
    try:
        names = sorted(os.listdir(base))
    except FileNotFoundError as exc:
        raise DeviceNotFound("no hidraw subsystem") from exc
    for name in names:
        try:
            with open(f"{base}/{name}/device/uevent") as f:
                if VENDOR_ID in f.read():
                    return f"/dev/{name}"
        except OSError:
            continue
    raise DeviceNotFound("no IQOS USB device (vendor 2759) found")


class UsbTransport:
    def __init__(self, path: str | None = None):
        self._path = path
        self._fd: int | None = None

    async def open(self) -> None:
        path = self._path or find_hidraw()
        try:
            self._fd = os.open(path, os.O_RDWR)
        except PermissionError as exc:
            raise DeviceNotFound(
                f"cannot open {path}: permission denied (install the udev rule 70-iqos.rules)"
            ) from exc
        except OSError as exc:
            raise DeviceNotFound(f"cannot open {path}: {exc}") from exc
        self._path = path

    async def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    async def exchange(self, request: bytes, timeout: float = 2.0) -> bytes:
        if self._fd is None:
            raise ConnectionLost("USB transport not open")
        want = frame.decode(request)
        # Flush any late reply to an earlier request so it can't satisfy this one.
        self._drain()
        try:
            os.write(self._fd, frame.usb_report(request))
        except OSError as exc:
            raise ConnectionLost(f"USB write failed: {exc}") from exc
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ResponseTimeout(f"no USB reply for cmd 0x{want.cmd:03X}")
            report = await self._read(loop, remaining)
            try:
                reply = frame.decode(frame.usb_unwrap(report))
            except FramingError:
                continue  # discard corrupt or unrelated report, keep waiting
            if reply.cmd == want.cmd and reply.hop == want.hop and reply.response:
                return frame.usb_unwrap(report)

    def _drain(self) -> None:
        os.set_blocking(self._fd, False)
        try:
            while True:
                try:
                    if not os.read(self._fd, frame.USB_REPORT_LEN):
                        break
                except BlockingIOError:
                    break
        finally:
            os.set_blocking(self._fd, True)

    async def _read(self, loop: asyncio.AbstractEventLoop, timeout: float) -> bytes:
        fut: asyncio.Future[bytes] = loop.create_future()

        def _on_readable() -> None:
            loop.remove_reader(self._fd)
            if fut.done():
                return
            try:
                fut.set_result(os.read(self._fd, frame.USB_REPORT_LEN))
            except OSError as exc:
                fut.set_exception(ConnectionLost(f"USB read failed: {exc}"))

        loop.add_reader(self._fd, _on_readable)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            raise ResponseTimeout("USB read timed out") from exc
        finally:
            loop.remove_reader(self._fd)

    def describe(self) -> str:
        return f"usb:{self._path}"
