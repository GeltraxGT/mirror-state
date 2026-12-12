"""Core mirror-state primitives.

The server is authoritative. Clients apply ops optimistically to a visible
overlay (confirmed state + pending ops replayed in order) and reconcile when
the server acknowledges, conflicts, or sends a snapshot.

Conflict model (per CONTRACT.md): ``set``/``delete`` conflict iff the key was
changed on the server at a version greater than the op's ``base_version``
(per-key last-changed version). ``increment`` is commutative and never
conflicts. This is last-writer detection, not a CRDT merge for sets.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

KINDS = frozenset({"set", "delete", "increment"})
STATUSES = frozenset({"accepted", "conflict", "duplicate"})


def _is_number(value: Any) -> bool:
    # bool is a subclass of int; True/False are not valid increments.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _apply_effect(state: Dict[str, Any], op: "Op") -> None:
    """Mutate ``state`` with ``op``'s effect. Caller validates first."""
    if op.kind == "set":
        state[op.key] = op.value
    elif op.kind == "delete":
        state.pop(op.key, None)
    elif op.kind == "increment":
        current = state.get(op.key, 0)
        if not _is_number(current):
            raise TypeError(
                "cannot increment non-numeric value at key %r: %r" % (op.key, current)
            )
        state[op.key] = current + op.value
    else:  # pragma: no cover - Op validates kind on construction
        raise ValueError("unknown op kind: %r" % (op.kind,))


def _validate_op(op: "Op") -> None:
    if op.kind == "increment" and not _is_number(op.value):
        raise ValueError("increment value must be int/float, got %r" % (op.value,))


@dataclass(frozen=True)
class Op:
    op_id: str
    client_id: str
    seq: int
    kind: str
    key: str
    value: Any = None
    base_version: int = 0

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError("kind must be one of %s, got %r" % (sorted(KINDS), self.kind))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "op_id": self.op_id,
            "client_id": self.client_id,
            "seq": self.seq,
            "kind": self.kind,
            "key": self.key,
            "value": self.value,
            "base_version": self.base_version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Op":
        return cls(
            op_id=data["op_id"],
            client_id=data["client_id"],
            seq=data["seq"],
            kind=data["kind"],
            key=data["key"],
            value=data.get("value"),
            base_version=data.get("base_version", 0),
        )


@dataclass
class Conflict:
    op_id: str
    key: str
    local_value: Any
    server_value: Any
    server_version: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "op_id": self.op_id,
            "key": self.key,
            "local_value": self.local_value,
            "server_value": self.server_value,
            "server_version": self.server_version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Conflict":
        return cls(
            op_id=data["op_id"],
            key=data["key"],
            local_value=data.get("local_value"),
            server_value=data.get("server_value"),
            server_version=data["server_version"],
        )


@dataclass
class ApplyResult:
    status: str
    op_id: str
    server_version: int
    conflict: Optional[Conflict] = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(
                "status must be one of %s, got %r" % (sorted(STATUSES), self.status)
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "op_id": self.op_id,
            "server_version": self.server_version,
            "conflict": self.conflict.to_dict() if self.conflict is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ApplyResult":
        raw_conflict = data.get("conflict")
        return cls(
            status=data["status"],
            op_id=data["op_id"],
            server_version=data["server_version"],
            conflict=Conflict.from_dict(raw_conflict) if raw_conflict else None,
        )


class MirrorServer:
    """Authoritative state plus an append-only log of accepted ops."""

    def __init__(self, initial: Optional[Dict[str, Any]] = None) -> None:
        self._state: Dict[str, Any] = dict(initial) if initial else {}
        self.version: int = 0
        self.op_log: List[Op] = []
        self._seen_op_ids = set()
        # key -> server version at which it last changed (0 = initial/absent).
        self._key_versions: Dict[str, int] = {}

    @property
    def state(self) -> Dict[str, Any]:
        """A copy of the authoritative state; mutating it affects nothing."""
        return dict(self._state)

    def apply(self, op: Op) -> ApplyResult:
        if op.op_id in self._seen_op_ids:
            return ApplyResult("duplicate", op.op_id, self.version)
        _validate_op(op)
        if op.kind in ("set", "delete"):
            last_changed = self._key_versions.get(op.key, 0)
            if last_changed > op.base_version:
                conflict = Conflict(
                    op_id=op.op_id,
                    key=op.key,
                    # For delete, local_value is None (the key should be gone).
                    local_value=op.value if op.kind == "set" else None,
                    server_value=self._state.get(op.key),
                    server_version=self.version,
                )
                # Not recorded as seen: a re-delivery re-evaluates and
                # conflicts again rather than masquerading as an ack.
                return ApplyResult("conflict", op.op_id, self.version, conflict)
        return self._accept(op)

    def force_apply(self, op: Op) -> ApplyResult:
        """Client-wins resolution: apply unconditionally (fresh op_id expected)."""
        if op.op_id in self._seen_op_ids:
            return ApplyResult("duplicate", op.op_id, self.version)
        _validate_op(op)
        return self._accept(op)

    def _accept(self, op: Op) -> ApplyResult:
        # _apply_effect raises before mutating on a non-numeric increment
        # target, so a failed op leaves state/version/log untouched.
        _apply_effect(self._state, op)
        self.version += 1
        self._key_versions[op.key] = self.version
        self.op_log.append(op)
        self._seen_op_ids.add(op.op_id)
        return ApplyResult("accepted", op.op_id, self.version)

    def snapshot(self) -> Tuple[Dict[str, Any], int]:
        return dict(self._state), self.version

    def changes_since(self, version: int) -> List[Op]:
        """Accepted ops after ``version``, in op_log order.

        Each accepted op bumps the version by exactly 1 starting from 0, so
        ops after version ``v`` are precisely ``op_log[v:]``.
        """
        if version < 0:
            raise ValueError("version must be >= 0, got %r" % (version,))
        return list(self.op_log[version:])


class MirrorClient:
    """Optimistic client: confirmed state plus a pending-op overlay."""

    def __init__(
        self,
        client_id: str,
        initial: Optional[Dict[str, Any]] = None,
        version: int = 0,
    ) -> None:
        self.client_id = client_id
        self.confirmed: Dict[str, Any] = dict(initial) if initial else {}
        self.version: int = version
        self.pending: List[Op] = []
        self.conflicts: List[Conflict] = []
        self.seq: int = 0
        # Original ops behind conflicts, so client-wins can replay the exact
        # kind (a delete and a set-to-None both have local_value None).
        self._conflict_ops: Dict[str, Op] = {}

    def apply_local(self, kind: str, key: str, value: Any = None) -> Op:
        if kind not in KINDS:
            raise ValueError("kind must be one of %s, got %r" % (sorted(KINDS), kind))
        if kind == "increment":
            if not _is_number(value):
                raise ValueError("increment value must be int/float, got %r" % (value,))
            current = self.visible().get(key, 0)
            if not _is_number(current):
                raise TypeError(
                    "cannot increment non-numeric value at key %r: %r" % (key, current)
                )
        self.seq += 1
        op = Op(
            op_id="%s-%d" % (self.client_id, self.seq),
            client_id=self.client_id,
            seq=self.seq,
            kind=kind,
            key=key,
            value=value if kind != "delete" else None,
            base_version=self.version,
        )
        self.pending.append(op)
        return op

    def visible(self) -> Dict[str, Any]:
        """Confirmed state with pending ops replayed in order."""
        state = dict(self.confirmed)
        for op in self.pending:
            _apply_effect(state, op)
        return state

    def on_result(self, result: ApplyResult) -> None:
        pending_op = None
        for index, op in enumerate(self.pending):
            if op.op_id == result.op_id:
                pending_op = self.pending.pop(index)
                break
        if result.status in ("accepted", "duplicate"):
            # Fold only if the op was still pending: a duplicate ack for an
            # already-folded op must not apply its effect (e.g. increment)
            # a second time.
            if pending_op is not None:
                _apply_effect(self.confirmed, pending_op)
            self.version = max(self.version, result.server_version)
        elif result.status == "conflict":
            if result.conflict is not None:
                if all(c.op_id != result.conflict.op_id for c in self.conflicts):
                    self.conflicts.append(result.conflict)
                if pending_op is not None:
                    self._conflict_ops[result.conflict.op_id] = pending_op
            # Deliberately do not advance self.version: confirmed does not
            # yet include the server change, so claiming its version would
            # let later ops silently overwrite unseen server values.
        else:  # pragma: no cover - ApplyResult validates status
            raise ValueError("unknown status: %r" % (result.status,))

    def reconcile(
        self,
        server_state: Dict[str, Any],
        server_version: int,
        acked_op_ids: Iterable[str] = (),
    ) -> None:
        """Adopt a server snapshot; unacked pending ops replay on top."""
        acked = set(acked_op_ids)
        self.confirmed = dict(server_state)
        self.version = server_version
        self.pending = [op for op in self.pending if op.op_id not in acked]

    def resolve_conflict(
        self,
        op_id: str,
        strategy: str,
        server: Optional[MirrorServer] = None,
    ) -> Optional[ApplyResult]:
        if strategy not in ("server_wins", "client_wins"):
            raise ValueError("strategy must be 'server_wins' or 'client_wins', got %r" % (strategy,))
        conflict = None
        for candidate in self.conflicts:
            if candidate.op_id == op_id:
                conflict = candidate
                break
        if conflict is None:
            return None
        if strategy == "server_wins":
            self.conflicts.remove(conflict)
            self._conflict_ops.pop(op_id, None)
            return None
        # client_wins
        if server is None:
            raise ValueError("client_wins resolution requires a server")
        original = self._conflict_ops.get(op_id)
        kind = original.kind if original is not None else "set"
        value = original.value if original is not None else conflict.local_value
        self.seq += 1
        fresh = Op(
            op_id="%s-%d" % (self.client_id, self.seq),
            client_id=self.client_id,
            seq=self.seq,
            kind=kind,
            key=conflict.key,
            value=value if kind != "delete" else None,
            base_version=server.version,
        )
        result = server.force_apply(fresh)
        if result.status == "accepted":
            # Adopt the server's post-resolution snapshot as confirmed so
            # other keys are current too; pending ops still replay on top.
            state, version = server.snapshot()
            self.confirmed = state
            self.version = version
            self.conflicts.remove(conflict)
            self._conflict_ops.pop(op_id, None)
        return result
