"""Offline firmware-version status: compare the installed version (read from the
device's DIS Software Revision over BLE) against a reference the user supplies.

No cloud query: the reference 'latest' version comes from the user or a local
file, never from PMI's servers. Updating the firmware itself is out of scope and
must be done with the official IQOS app.
"""

import re
from dataclasses import dataclass

_V_PREFIXED = re.compile(r"\bv(\d+(?:\.\d+)+)", re.I)   # e.g. "... v135.6.0"
_ANY_DOTTED = re.compile(r"(\d+(?:\.\d+)+)")


def extract_version(dis_string: str | None) -> str | None:
    """Pull a dotted version out of a DIS Software Revision string.

    Prefers a 'v'-prefixed version (the real firmware version in IQOS strings
    like 'IQOS 4.1 SW Charger v135.6.0') over an incidental dotted number.
    """
    if not dis_string:
        return None
    m = _V_PREFIXED.search(dis_string) or _ANY_DOTTED.search(dis_string)
    return m.group(1) if m else None


def _parts(v: str) -> list[int]:
    return [int(x) for x in v.split(".")]


def compare(installed: str | None, latest: str | None) -> str:
    """Return 'update_available' | 'up_to_date' | 'ahead' | 'unknown'."""
    if not installed or not latest:
        return "unknown"
    try:
        a, b = _parts(installed), _parts(latest)
    except ValueError:
        return "unknown"
    n = max(len(a), len(b))
    a += [0] * (n - len(a))
    b += [0] * (n - len(b))
    if a < b:
        return "update_available"
    if a > b:
        return "ahead"
    return "up_to_date"


@dataclass
class FirmwareStatus:
    component: str               # "charger" | "holder"
    installed: str | None        # dotted version, e.g. "135.6.0"
    latest: str | None
    installed_raw: str | None = None

    @property
    def state(self) -> str:
        return compare(self.installed, self.latest)

    @property
    def message(self) -> str:
        s = self.state
        c = self.component
        if s == "update_available":
            return (f"[{c}] aggiornamento disponibile: installata {self.installed}, "
                    f"ultima {self.latest}. Aggiorna con l'app IQOS ufficiale.")
        if s == "up_to_date":
            return f"[{c}] firmware aggiornato (versione {self.installed})."
        if s == "ahead":
            return (f"[{c}] la versione installata ({self.installed}) è più recente "
                    f"del riferimento ({self.latest}).")
        if not self.installed:
            return f"[{c}] versione installata non leggibile."
        return (f"[{c}] versione installata {self.installed}; riferimento non noto. "
                f"Fornisci l'ultima versione con --latest o nel file di configurazione.")

    def to_dict(self) -> dict:
        return {
            "component": self.component,
            "installed_raw": self.installed_raw,
            "installed": self.installed,
            "latest": self.latest,
            "state": self.state,
            "message": self.message,
        }

    @classmethod
    def build(cls, component: str, installed: str | None, latest: str | None,
              installed_raw: str | None = None) -> "FirmwareStatus":
        return cls(component, extract_version(installed), extract_version(latest) or latest,
                   installed_raw)
