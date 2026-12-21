class IqosError(Exception):
    """Base class for all library errors."""


class TransportError(IqosError):
    pass


class DeviceNotFound(TransportError):
    pass


class ConnectionLost(TransportError):
    pass


class ResponseTimeout(TransportError):
    pass


class FramingError(IqosError):
    pass


class DeviceError(IqosError):
    def __init__(self, cmd: int, code: int | None):
        self.cmd = cmd
        self.code = code
        detail = f" (code 0x{code:04X})" if code is not None else ""
        super().__init__(f"device rejected cmd 0x{cmd:03X}{detail}")


class UnsupportedError(IqosError):
    pass


class ExperimentalError(IqosError):
    pass


class VerificationError(IqosError):
    pass


class ForbiddenCommandError(IqosError):
    pass
