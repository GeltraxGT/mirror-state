"""Wire protocol: newline-terminated JSON messages.

Message shapes:
    {"type": "op", "op": {...}}
    {"type": "result", "result": {...}}
    {"type": "snapshot", "state": {...}, "version": int}
"""

import json
from typing import Any, Dict

from .core import ApplyResult, Op


def encode(msg: Dict[str, Any]) -> bytes:
    return (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")


def decode(data: bytes) -> Dict[str, Any]:
    text = data.decode("utf-8").strip()
    msg = json.loads(text)
    if not isinstance(msg, dict):
        raise ValueError("message must be a JSON object, got %r" % (msg,))
    return msg


def op_message(op: Op) -> Dict[str, Any]:
    return {"type": "op", "op": op.to_dict()}


def result_message(result: ApplyResult) -> Dict[str, Any]:
    return {"type": "result", "result": result.to_dict()}


def snapshot_message(state: Dict[str, Any], version: int) -> Dict[str, Any]:
    return {"type": "snapshot", "state": dict(state), "version": version}


def _require_type(msg: Dict[str, Any], expected: str) -> None:
    actual = msg.get("type")
    if actual != expected:
        raise ValueError("expected message type %r, got %r" % (expected, actual))


def parse_op(msg: Dict[str, Any]) -> Op:
    _require_type(msg, "op")
    return Op.from_dict(msg["op"])


def parse_result(msg: Dict[str, Any]) -> ApplyResult:
    _require_type(msg, "result")
    return ApplyResult.from_dict(msg["result"])
