"""Device labels and last-used device, stored in ~/.config/iqos/config.toml."""

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

LABEL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def valid_label(label: str) -> bool:
    return bool(LABEL_RE.match(label))


def default_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "iqos" / "config.toml"


@dataclass
class DeviceEntry:
    transport: str  # "usb" | "ble"
    address: str
    dusn: str
    model: str


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Config:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else default_path()
        self.last: str | None = None
        self.devices: dict[str, DeviceEntry] = {}

    def load(self) -> "Config":
        if not self.path.exists():
            return self
        try:
            data = tomllib.loads(self.path.read_text())
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"malformed config at {self.path}: {exc}") from exc
        self.last = data.get("last")
        for label, entry in (data.get("devices") or {}).items():
            self.devices[label] = DeviceEntry(
                transport=entry.get("transport", "usb"),
                address=entry.get("address", ""),
                dusn=entry.get("dusn", ""),
                model=entry.get("model", ""),
            )
        return self

    def set_last(self, label: str) -> None:
        self.last = label

    def save_device(self, label: str, entry: DeviceEntry) -> None:
        if not valid_label(label):
            raise ValueError(f"invalid device label {label!r}: use letters, digits, '-' or '_'")
        self.devices[label] = entry

    def get_device(self, label: str) -> DeviceEntry | None:
        return self.devices.get(label)

    def remove_device(self, label: str) -> None:
        self.devices.pop(label, None)
        if self.last == label:
            self.last = None

    def write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines: list[str] = []
        if self.last:
            lines.append(f"last = {_quote(self.last)}")
            lines.append("")
        for label, e in self.devices.items():
            lines.append(f"[devices.{label}]")
            lines.append(f"transport = {_quote(e.transport)}")
            lines.append(f"address = {_quote(e.address)}")
            lines.append(f"dusn = {_quote(e.dusn)}")
            lines.append(f"model = {_quote(e.model)}")
            lines.append("")
        self.path.write_text("\n".join(lines))
