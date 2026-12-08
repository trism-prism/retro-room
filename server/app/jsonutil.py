import json
from datetime import datetime
from typing import Any
from uuid import UUID


def _default(o: Any) -> Any:
    if isinstance(o, UUID):
        return str(o)
    if isinstance(o, datetime):
        return o.isoformat()
    raise TypeError(f"not JSON serializable: {type(o).__name__}")


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=_default, separators=(",", ":"), allow_nan=False)


class BadJSON(ValueError):
    pass


def _reject_constant(name: str) -> float:
    # EDGE W2: NaN / Infinity / -Infinity are not JSON and never reach validation.
    raise BadJSON(f"non-finite number {name}")


def loads_strict(text: str) -> Any:
    return json.loads(text, parse_constant=_reject_constant)

