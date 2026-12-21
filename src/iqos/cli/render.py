"""Format command results as human text or JSON."""

import dataclasses
import json
from enum import Enum
from typing import Any


def _to_plain(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "to_dict"):
        return _to_plain(value.to_dict())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _to_plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    return value


def as_json(value: Any) -> str:
    return json.dumps(_to_plain(value), indent=2, ensure_ascii=False)


def as_text(value: Any) -> str:
    plain = _to_plain(value)
    if isinstance(plain, dict):
        width = max((len(k) for k in plain), default=0)
        return "\n".join(f"{k.rjust(width)}: {_fmt(v)}" for k, v in plain.items())
    if isinstance(plain, list):
        return "\n".join(_fmt(v) for v in plain)
    return _fmt(plain)


def _fmt(v: Any) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if v is None:
        return "-"
    if isinstance(v, dict):
        return ", ".join(f"{k}={_fmt(val)}" for k, val in v.items())
    return str(v)
