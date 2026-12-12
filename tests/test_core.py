import unittest

from mirror_state import ApplyResult, Conflict, MirrorClient, MirrorServer, Op
from mirror_state.protocol import (
    decode,
    encode,
    op_message,
    parse_op,
    parse_result,
    result_message,
    snapshot_message,
)


def make_op(op_id="a-1", client_id="a", seq=1, kind="set", key="k", value=1, base_version=0):
    return Op(op_id, client_id, seq, kind, key, value, base_version)


class TestOptimisticAndAck(unittest.TestCase):
    def test_optimistic_visibility_before_ack(self):
        client = MirrorClient("a", initial={"name": "old"})
        op = client.apply_local("set", "name", "new")
        self.assertEqual(client.visible(), {"name": "new"})
        self.assertEqual(client.confirmed, {"name": "old"})
        self.assertEqual(client.pending, [op])
        self.assertEqual(op.op_id, "a-1")
        self.assertEqual(op.base_version, 0)

    def test_optimistic_delete_and_increment_visible(self):
        client = MirrorClient("a", initial={"x": 1, "y": 2})
        client.apply_local("increment", "x", 5)
        client.apply_local("increment", "z", 3)  # missing key treated as 0
        client.apply_local("delete", "y")
        self.assertEqual(client.visible(), {"x": 6, "z": 3})
        self.assertEqual(client.confirmed, {"x": 1, "y": 2})

    def test_ack_folding(self):
        server = MirrorServer()
        client = MirrorClient("a")
        op = client.apply_local("set", "k", "v")
        result = server.apply(op)
        self.assertEqual(result.status, "accepted")
        self.assertEqual(result.server_version, 1)
        client.on_result(result)
        self.assertEqual(client.pending, [])
        self.assertEqual(client.confirmed, {"k": "v"})
        self.assertEqual(client.visible(), {"k": "v"})
        self.assertEqual(client.version, 1)

    def test_duplicate_ack_does_not_double_fold_increment(self):
        server = MirrorServer()
        client = MirrorClient("a")
        op = client.apply_local("increment", "n", 10)
        client.on_result(server.apply(op))
        client.on_result(server.apply(op))  # duplicate delivery
        self.assertEqual(client.confirmed, {"n": 10})
        self.assertEqual(client.visible(), {"n": 10})


class TestServerConflicts(unittest.TestCase):
    def test_conflict_concurrent_set_same_key(self):
        server = MirrorServer()
        a, b = MirrorClient("a"), MirrorClient("b")
        op_a = a.apply_local("set", "k", "a-value")
        op_b = b.apply_local("set", "k", "b-value")  # same base_version 0
        self.assertEqual(server.apply(op_a).status, "accepted")
        result_b = server.apply(op_b)
        self.assertEqual(result_b.status, "conflict")
        self.assertEqual(server.state, {"k": "a-value"})
        self.assertEqual(server.version, 1)
        conflict = result_b.conflict
        self.assertIsInstance(conflict, Conflict)
        self.assertEqual(conflict.op_id, op_b.op_id)
        self.assertEqual(conflict.key, "k")
        self.assertEqual(conflict.local_value, "b-value")
        self.assertEqual(conflict.server_value, "a-value")
        self.assertEqual(conflict.server_version, 1)

    def test_no_conflict_different_keys(self):
        server = MirrorServer()
        self.assertEqual(server.apply(make_op("a-1", key="x", value=1)).status, "accepted")
        # Stale base_version, but a different key: no conflict.
        result = server.apply(make_op("b-1", "b", 1, "set", "y", 2, base_version=0))
        self.assertEqual(result.status, "accepted")
        self.assertEqual(server.state, {"x": 1, "y": 2})
        self.assertEqual(server.version, 2)

    def test_no_conflict_when_base_version_current(self):
        server = MirrorServer()
        server.apply(make_op("a-1", key="k", value=1))
        result = server.apply(make_op("b-1", "b", 1, "set", "k", 2, base_version=1))
        self.assertEqual(result.status, "accepted")
        self.assertEqual(server.state, {"k": 2})

    def test_delete_conflict(self):
        server = MirrorServer(initial={"k": "v"})
        server.apply(make_op("a-1", key="k", value="newer"))
        result = server.apply(make_op("b-1", "b", 1, "delete", "k", None, base_version=0))
        self.assertEqual(result.status, "conflict")
        self.assertIsNone(result.conflict.local_value)
        self.assertEqual(result.conflict.server_value, "newer")
        self.assertEqual(server.state, {"k": "newer"})

    def test_conflict_server_value_none_if_absent(self):
        server = MirrorServer(initial={"k": "v"})
        server.apply(make_op("a-1", kind="delete", key="k", value=None))
        result = server.apply(make_op("b-1", "b", 1, "set", "k", "x", base_version=0))
        self.assertEqual(result.status, "conflict")
        self.assertIsNone(result.conflict.server_value)

    def test_conflicted_op_redelivery_conflicts_again(self):
        server = MirrorServer()
        server.apply(make_op("a-1", key="k", value=1))
        stale = make_op("b-1", "b", 1, "set", "k", 2, base_version=0)
        self.assertEqual(server.apply(stale).status, "conflict")
        self.assertEqual(server.apply(stale).status, "conflict")
        self.assertEqual(server.version, 1)
        self.assertEqual(len(server.op_log), 1)

    def test_client_conflict_reverts_visible_unless_later_pending(self):
        server = MirrorServer()
        a, b = MirrorClient("a"), MirrorClient("b")
        a_op = a.apply_local("set", "k", "a")
        b_op = b.apply_local("set", "k", "b")
        server.apply(a_op)
        b.on_result(server.apply(b_op))
        self.assertEqual(b.pending, [])
        self.assertEqual(len(b.conflicts), 1)
        self.assertEqual(b.visible(), {})  # reverted; confirmed never had k

        # A later pending op on the same key still shows on top.
        server2 = MirrorServer()
        c, d = MirrorClient("c"), MirrorClient("d")
        server2.apply(c.apply_local("set", "k", "c"))
        first = d.apply_local("set", "k", "d1")
        d.apply_local("set", "k", "d2")
        d.on_result(server2.apply(first))
        self.assertEqual(d.visible(), {"k": "d2"})


class TestIncrementAndDuplicate(unittest.TestCase):
    def test_increment_commutativity(self):
        def run(order):
            server = MirrorServer(initial={"n": 100})
            ops = [
                make_op("a-1", "a", 1, "increment", "n", 5, base_version=0),
                make_op("b-1", "b", 1, "increment", "n", -3, base_version=0),
                make_op("c-1", "c", 1, "increment", "n", 2.5, base_version=0),
            ]
            for i in order:
                self.assertEqual(server.apply(ops[i]).status, "accepted")
            return server.state["n"]

        self.assertEqual(run([0, 1, 2]), 104.5)
        self.assertEqual(run([2, 1, 0]), 104.5)
        self.assertEqual(run([1, 2, 0]), 104.5)

    def test_increment_missing_key_and_stale_base_never_conflicts(self):
        server = MirrorServer()
        server.apply(make_op("a-1", key="other", value=1))
        result = server.apply(
            make_op("b-1", "b", 1, "increment", "n", 7, base_version=0)
        )
        self.assertEqual(result.status, "accepted")
        self.assertEqual(server.state["n"], 7)

    def test_increment_rejects_non_numeric(self):
        server = MirrorServer()
        with self.assertRaises(ValueError):
            server.apply(make_op(kind="increment", value="lots"))
        with self.assertRaises(ValueError):
            server.apply(make_op(kind="increment", value=True))
        self.assertEqual(server.version, 0)
        self.assertEqual(server.state, {})

    def test_duplicate_idempotence(self):
        server = MirrorServer()
        op = make_op(kind="increment", key="n", value=4)
        self.assertEqual(server.apply(op).status, "accepted")
        dup = server.apply(op)
        self.assertEqual(dup.status, "duplicate")
        self.assertEqual(dup.server_version, 1)
        self.assertEqual(server.state, {"n": 4})
        self.assertEqual(server.version, 1)
        self.assertEqual(len(server.op_log), 1)


class TestReconcileAndResolve(unittest.TestCase):
    def _conflicted_client(self):
        server = MirrorServer()
        a, b = MirrorClient("a"), MirrorClient("b")
        server.apply(a.apply_local("set", "k", "server"))
        b_op = b.apply_local("set", "k", "local")
        b.on_result(server.apply(b_op))
        return server, b

    def test_reconcile_keeps_unacked_pending(self):
        server = MirrorServer()
        client = MirrorClient("a")
        acked = client.apply_local("set", "x", 1)
        client.apply_local("set", "y", 2)
        server.apply(acked)
        state, version = server.snapshot()
        client.reconcile(state, version, acked_op_ids=[acked.op_id])
        self.assertEqual(client.confirmed, {"x": 1})
        self.assertEqual(client.version, 1)
        self.assertEqual([op.key for op in client.pending], ["y"])
        self.assertEqual(client.visible(), {"x": 1, "y": 2})

    def test_reconcile_copies_state(self):
        client = MirrorClient("a")
        state = {"x": 1}
        client.reconcile(state, 3)
        state["x"] = 99
        self.assertEqual(client.confirmed, {"x": 1})
        self.assertEqual(client.version, 3)

    def test_resolve_server_wins(self):
        server, b = self._conflicted_client()
        result = b.resolve_conflict(b.conflicts[0].op_id, "server_wins")
        self.assertIsNone(result)
        self.assertEqual(b.conflicts, [])
        self.assertEqual(server.state, {"k": "server"})
        self.assertEqual(server.version, 1)

    def test_resolve_client_wins(self):
        server, b = self._conflicted_client()
        result = b.resolve_conflict(b.conflicts[0].op_id, "client_wins", server=server)
        self.assertIsInstance(result, ApplyResult)
        self.assertEqual(result.status, "accepted")
        self.assertEqual(server.state, {"k": "local"})
        self.assertEqual(b.conflicts, [])
        self.assertEqual(b.confirmed, {"k": "local"})
        self.assertEqual(b.version, server.version)
        self.assertEqual(b.visible(), {"k": "local"})

    def test_resolve_client_wins_delete_actually_deletes(self):
        server = MirrorServer(initial={"k": "v"})
        a, b = MirrorClient("a", initial={"k": "v"}), MirrorClient("b", initial={"k": "v"})
        server.apply(a.apply_local("set", "k", "newer"))
        b_op = b.apply_local("delete", "k")
        b.on_result(server.apply(b_op))
        self.assertEqual(len(b.conflicts), 1)
        b.resolve_conflict(b_op.op_id, "client_wins", server=server)
        self.assertEqual(server.state, {})
        self.assertEqual(b.visible(), {})

    def test_resolve_client_wins_requires_server(self):
        _, b = self._conflicted_client()
        with self.assertRaises(ValueError):
            b.resolve_conflict(b.conflicts[0].op_id, "client_wins")
        self.assertEqual(len(b.conflicts), 1)  # not dropped on failure

    def test_resolve_unknown_conflict_returns_none(self):
        client = MirrorClient("a")
        self.assertIsNone(client.resolve_conflict("nope-1", "server_wins"))

    def test_force_apply_unconditional(self):
        server = MirrorServer()
        server.apply(make_op("a-1", key="k", value=1))
        result = server.force_apply(
            make_op("b-9", "b", 9, "set", "k", 2, base_version=0)
        )
        self.assertEqual(result.status, "accepted")
        self.assertEqual(server.state, {"k": 2})
        self.assertEqual(server.version, 2)


class TestSnapshotAndChangesSince(unittest.TestCase):
    def test_snapshot_is_copy(self):
        server = MirrorServer(initial={"x": 1})
        state, version = server.snapshot()
        state["x"] = 99
        self.assertEqual(server.state, {"x": 1})
        self.assertEqual(version, 0)
        server.state["x"] = 42  # .state is a copy too
        self.assertEqual(server.state, {"x": 1})

    def test_changes_since(self):
        server = MirrorServer()
        ops = [make_op("a-%d" % i, seq=i, key="k%d" % i, value=i) for i in (1, 2, 3)]
        for op in ops:
            server.apply(op)
        self.assertEqual(server.changes_since(0), ops)
        self.assertEqual(server.changes_since(1), ops[1:])
        self.assertEqual(server.changes_since(3), [])
        self.assertEqual(server.changes_since(99), [])
        with self.assertRaises(ValueError):
            server.changes_since(-1)

    def test_changes_since_excludes_conflicts_and_duplicates(self):
        server = MirrorServer()
        accepted = make_op("a-1", key="k", value=1)
        server.apply(accepted)
        server.apply(accepted)  # duplicate
        server.apply(make_op("b-1", "b", 1, "set", "k", 2, base_version=0))  # conflict
        self.assertEqual(server.changes_since(0), [accepted])


class TestSerializationAndProtocol(unittest.TestCase):
    def test_op_dict_round_trip_and_frozen(self):
        op = make_op(value={"nested": [1, 2]}, base_version=7)
        self.assertEqual(Op.from_dict(op.to_dict()), op)
        with self.assertRaises(Exception):
            op.key = "other"  # frozen dataclass

    def test_conflict_and_result_dict_round_trip(self):
        conflict = Conflict("b-1", "k", "local", "server", 3)
        self.assertEqual(Conflict.from_dict(conflict.to_dict()), conflict)
        result = ApplyResult("conflict", "b-1", 3, conflict)
        self.assertEqual(ApplyResult.from_dict(result.to_dict()), result)
        ok = ApplyResult("accepted", "a-1", 1)
        self.assertEqual(ApplyResult.from_dict(ok.to_dict()), ok)

    def test_protocol_round_trip(self):
        op = make_op(value="v", base_version=2)
        wire = encode(op_message(op))
        self.assertTrue(wire.endswith(b"\n"))
        self.assertEqual(parse_op(decode(wire)), op)

        conflict = Conflict(op.op_id, "k", "local", "server", 4)
        result = ApplyResult("conflict", op.op_id, 4, conflict)
        self.assertEqual(parse_result(decode(encode(result_message(result)))), result)

        snapshot = decode(encode(snapshot_message({"k": "v"}, 4)))
        self.assertEqual(snapshot, {"type": "snapshot", "state": {"k": "v"}, "version": 4})

    def test_protocol_rejects_wrong_type(self):
        with self.assertRaises(ValueError):
            parse_op({"type": "result", "result": {}})
        with self.assertRaises(ValueError):
            parse_result({"type": "op", "op": {}})
        with self.assertRaises(ValueError):
            decode(b"[1, 2]\n")

    def test_invalid_kind_and_status_rejected(self):
        with self.assertRaises(ValueError):
            make_op(kind="upsert")
        with self.assertRaises(ValueError):
            ApplyResult("maybe", "a-1", 0)
        client = MirrorClient("a")
        with self.assertRaises(ValueError):
            client.apply_local("upsert", "k", 1)
        self.assertEqual(client.pending, [])


if __name__ == "__main__":
    unittest.main()
