"""JSON encoding of gateway records. Decimals travel as strings so nothing is rounded."""

from __future__ import annotations

import dataclasses
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, TypeVar

T = TypeVar("T")


def to_json(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_json(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, list | tuple):
        return [to_json(v) for v in value]
    return value


def from_json(cls: type[T], data: dict[str, Any]) -> T:
    """Rebuild a dataclass from ``to_json`` output using its field types."""
    hints = {f.name: f.type for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    kwargs: dict[str, Any] = {}
    for name, raw in data.items():
        kind = str(hints[name])
        if raw is None:
            kwargs[name] = None
        elif "Decimal" in kind:
            kwargs[name] = Decimal(raw)
        elif "datetime" in kind:
            kwargs[name] = datetime.fromisoformat(raw)
        else:
            enum = _ENUMS.get(kind.replace(" | None", ""))
            kwargs[name] = enum(raw) if enum else raw
    return cls(**kwargs)


def _enums() -> dict[str, type[Enum]]:
    from carter.broker import models as bm
    from carter.gateway import models as gm

    return {e.__name__: e for e in (bm.Side, bm.DealType, bm.DealEntry, bm.DealReason,
                                    bm.AccountTradeMode, gm.SymbolTradeMode)}


_ENUMS = _enums()
