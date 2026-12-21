"""UI-facing snapshot of device state, built from command results."""

from dataclasses import dataclass, field
from typing import Any

from ..protocol import commands as cmds
from ..protocol.models import Model


@dataclass
class StateSnapshot:
    model: Model
    holder: Model | None
    battery_mv: int | None = None
    battery_percent: int | None = None
    brightness: int | None = None
    vibration: cmds.Vibration | None = None
    locked: bool | None = None
    holder_status: cmds.HolderStatus | None = None
    diagnosis: cmds.Diagnosis | None = None
    fw_charger: str | None = None
    fw_holder: str | None = None
    device_time: str | None = None
    errors: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_results(cls, model: Model, holder: Model | None,
                     results: dict[str, Any], errors: dict[str, str]) -> "StateSnapshot":
        def get(name):
            return results.get(name)

        volt = get("holder.voltage")
        bright = get("brightness.charger.get")
        lock = get("lock.get")
        fwc = get("fw.charger")
        fwh = get("fw.holder")
        time = get("time.get")
        return cls(
            model=model,
            holder=holder,
            battery_mv=volt.mv if volt else None,
            battery_percent=results.get("battery.percent"),
            brightness=bright.raw if bright else None,
            vibration=get("vibration.get"),
            locked=lock.locked if lock else None,
            holder_status=get("holder.status"),
            diagnosis=get("diagnosis.telemetry"),
            fw_charger=fwc.version if fwc else None,
            fw_holder=fwh.version if fwh else None,
            device_time=time.iso if time else None,
            errors=dict(errors),
        )

    def to_dict(self) -> dict:
        def plain(v):
            if v is None:
                return None
            if hasattr(v, "to_dict"):
                return v.to_dict()
            return v

        return {
            "model": self.model.__dict__ | {"family": self.model.family.value,
                                            "role": self.model.role.value},
            "holder": (self.holder.codename if self.holder else None),
            "battery_mv": self.battery_mv,
            "battery_percent": self.battery_percent,
            "brightness": self.brightness,
            "vibration": plain(self.vibration),
            "locked": self.locked,
            "holder_status": plain(self.holder_status),
            "fw_charger": self.fw_charger,
            "fw_holder": self.fw_holder,
            "diagnosis": plain(self.diagnosis),
            "device_time": self.device_time,
            "errors": self.errors,
        }
