# Mirror State

**Server mirrors client state so UI never waits.** Edits apply optimistically and
instantly to a client-side overlay; the server stays authoritative; reconciliation
confirms each operation — or surfaces a conflict for a human (or a policy) to resolve.

**Live demo:** https://geltraxgt.github.io/mirror-state/ — two clients and a server
through simulated lag. Edit the same key on both clients at high lag and watch the
second op conflict, revert, and offer server-wins / client-wins resolution.
Honest label: the demo is an in-browser simulation of the protocol, not a live server.

![Conflict surfaced](docs/screenshots/demo-conflict.png)
![Demo](docs/screenshots/demo.gif)

## How it works

- **Optimistic ops.** `MirrorClient.apply_local(kind, key, value)` applies to the
  visible overlay immediately (`visible()` = confirmed state + pending ops replayed).
  The UI never blocks on the network.
- **Authoritative server.** `MirrorServer` holds state, a version counter, a per-key
  last-changed version, and an op log. `apply(op)` accepts, dedupes by `op_id`, or
  returns a `Conflict` when a `set`/`delete` targets a key changed after the op's
  `base_version`.
- **Commutative increments.** `increment` never conflicts — concurrent counters merge
  by construction. This is the one CRDT-flavoured operation; sets are not merged.
- **Reconciliation.** Acks fold pending ops into confirmed state. Conflicts drop the
  pending op (visible state reverts for that key) and are surfaced, never silently
  overwritten. `reconcile(server_state, version, acked)` resyncs while keeping
  unacked pending ops replayed on top.
- **Resolution.** `resolve_conflict(..., "server_wins")` accepts the server value;
  `"client_wins"` force-applies a fresh op. The choice is explicit in the protocol.

Full protocol: [SPEC.md](SPEC.md). Slice contract: [CONTRACT.md](CONTRACT.md).

## Quickstart

```python
from mirror_state import MirrorServer, MirrorClient

server = MirrorServer({"title": "Hello", "count": 0})
a = MirrorClient("A", {"title": "Hello", "count": 0})
b = MirrorClient("B", {"title": "Hello", "count": 0})

op = a.apply_local("set", "title", "Alpha")   # visible on A instantly
print(a.visible()["title"])                    # "Alpha" — before any network
a.on_result(server.apply(op))                  # ack folds it into confirmed

op_b = b.apply_local("set", "title", "Beta")   # B based on stale version
result = server.apply(op_b)                    # -> conflict, surfaced on B
b.on_result(result)
print(b.conflicts[0].server_value)             # "Alpha"
b.resolve_conflict(op_b.op_id, "client_wins", server=server)
```

CLI:

```bash
./bin/mirror demo    # scripted two-client lag/conflict/resolve narrative
./bin/mirror bench   # benchmark below
python3 -m unittest discover -s tests -v
```

## Benchmark

Deterministic simulation (seed 42), real core, simulated RTT — reproduce with
`python3 bench/benchmark.py` (writes `bench/results.json`).

| RTT | Mirror perceived | Mirror confirm | Request-response perceived |
|---:|---:|---:|---:|
| 20 ms | **0 ms** | 20 ms | 20 ms |
| 100 ms | **0 ms** | 100 ms | 100 ms |
| 300 ms | **0 ms** | 300 ms | 300 ms |

- **Conflicts:** 99/400 ops conflicted (**24.7%**) — 2 clients, 200 rounds, 0.7
  hot-key probability. That is deliberately adversarial contention; disjoint keys
  never conflict, and increments never do.
- **Bytes:** mirror op messages **52,548 B** vs request-response full-state
  **288,539 B** for 200 ops on a 50-key state (**5.5× less**).

Honest reading: perceived latency is zero by construction (the overlay is local) —
the cost moves to confirmation latency and conflict handling. If your workload is
hot-key write contention, you will surface conflicts constantly and this model is
the wrong tool; commutative ops and disjoint keys are where it shines.

## Honest limits

- Toy state (flat key/value), single authoritative server, no auth/encryption.
- Conflict model is per-key last-changed detection only — no CRDT merge for sets,
  no operational transform, no multi-server consensus.
- Op log grows unbounded in this reference; production needs compaction/snapshots.
- Python stdlib reference implementation; demo is a labelled simulation.
- Optimism can lie briefly: a reverted value was visible to the user. The protocol
  surfaces that; product design still has to handle it.

## Future work

CRDT set types (LWW/OR-set per key), op-log compaction, multi-server replication,
presence/awareness channel, persistence, second implementation against SPEC.md.

MIT licensed. Part of the connections slate: new ways of connecting, each with a
spec, a working implementation, and an honest benchmark.
