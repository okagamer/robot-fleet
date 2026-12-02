"""Strict tagged JSON codec with a closed registry; never import types from input."""

import json
import math
from dataclasses import fields, is_dataclass
from enum import StrEnum
from typing import Any

from robot_fleet.communication.messages import (
    AcceptPayload,
    AnnouncementPayload,
    AwardPayload,
    BidPayload,
    GrantPayload,
    Message,
    MessageType,
    ProtocolReason,
    RejectPayload,
    ReleasePayload,
    StatusPayload,
    SyncPayload,
    TerminalPayload,
    TerminalVotePayload,
)
from robot_fleet.models import CommunicationStatus, RobotState, Task, TaskState
from robot_fleet.task_allocation.records import (
    LeaseCertificate,
    LeaseProposal,
    OwnershipRecord,
    TerminalIntent,
)

_CLASSES: dict[str, type[Any]] = {
    cls.__name__: cls
    for cls in (
        Message,
        StatusPayload,
        AnnouncementPayload,
        BidPayload,
        AwardPayload,
        AcceptPayload,
        GrantPayload,
        RejectPayload,
        ReleasePayload,
        TerminalPayload,
        TerminalVotePayload,
        SyncPayload,
        Task,
        LeaseProposal,
        LeaseCertificate,
        OwnershipRecord,
        TerminalIntent,
    )
}
_ENUMS: dict[str, type[StrEnum]] = {
    cls.__name__: cls
    for cls in (
        MessageType,
        ProtocolReason,
        RobotState,
        TaskState,
        CommunicationStatus,
    )
}


def _encode(value: object) -> Any:
    if isinstance(value, StrEnum):
        return {"$enum": type(value).__name__, "value": value.value}
    if is_dataclass(value) and not isinstance(value, type):
        return {
            "$type": type(value).__name__,
            **{f.name: _encode(getattr(value, f.name)) for f in fields(value)},
        }
    if isinstance(value, tuple):
        return {"$tuple": [_encode(v) for v in value]}
    if value is None or type(value) in (str, int, float, bool):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non-finite JSON number")
        return value
    raise ValueError("unsupported wire value")


def _decode(value: object) -> Any:
    if value is None or type(value) in (str, int, float, bool):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non-finite JSON number")
        return value
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError("wire objects must use known tags")
    if "$enum" in value:
        if set(value) != {"$enum", "value"} or not isinstance(value["$enum"], str):
            raise ValueError("invalid enum object")
        enum = _ENUMS.get(value["$enum"])
        if enum is None or not isinstance(value["value"], str):
            raise ValueError("unknown enum/value")
        return enum(value["value"])
    if "$tuple" in value:
        if set(value) != {"$tuple"} or not isinstance(value["$tuple"], list):
            raise ValueError("invalid tuple object")
        return tuple(_decode(v) for v in value["$tuple"])
    tag = value.get("$type")
    if not isinstance(tag, str) or tag not in _CLASSES:
        raise ValueError("unknown wire type")
    cls = _CLASSES[tag]
    expected = {f.name for f in fields(cls)}
    optional = (
        {"previous"}
        if cls is AcceptPayload
        else ({"bid_deadline"} if cls is AnnouncementPayload else set())
    )
    supplied = set(value) - {"$type"}
    if supplied - expected or (expected - supplied) - optional:
        raise ValueError("missing or unknown wire fields")
    return cls(**{k: _decode(v) for k, v in value.items() if k != "$type"})


def encode_message(message: Message) -> dict[str, Any]:
    result: dict[str, Any] = _encode(message)
    return result


def decode_message(value: object) -> Message:
    result = _decode(value)
    if not isinstance(result, Message):
        raise ValueError("wire root must be Message")
    return result


def dumps(message: Message) -> str:
    return json.dumps(
        encode_message(message), sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate wire key: {key}")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def loads(value: str) -> Message:
    return decode_message(json.loads(value, object_pairs_hook=_object, parse_constant=_constant))
