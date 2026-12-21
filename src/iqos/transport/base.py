from typing import Protocol, runtime_checkable


@runtime_checkable
class Transport(Protocol):
    """Exchanges complete SCP network frames with a device."""

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    async def exchange(self, frame: bytes, timeout: float = 2.0) -> bytes:
        """Send a request network frame, return the first matching response network frame."""
        ...

    def describe(self) -> str: ...
