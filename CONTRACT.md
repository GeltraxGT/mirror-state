# Mirror State — CONTRACT (binding for all slices)

Owner confirmation relayed verbatim: "I confirm you may go ahead in all ten connections-2 clones despite the execution-risk check: write and run code, PRs, merge, benchmarks, deploy Pages" (2026-12-12).

GeltraxGT only. Never touch Geltrax69. Python stdlib only. No credentials in code/commits. No backdating.

## Idea
Server mirrors client state so UI never waits: optimistic local ops apply instantly to a
visible overlay, server is authoritative, reconciliation confirms or surfaces conflicts.

## Slice A — core (`mirror_state/`, `tests/test_core.py`)
`mirror_state/__init__.py` exports: `Op`, `Conflict`, `ApplyResult`, `MirrorServer`, `MirrorClient`.
`mirror_state/core.py`:
- `Op(op_id, client_id, seq, kind, key, value=None, base_version=0)` frozen dataclass;
  kind in {"set","delete","increment"}; `to_dict()`/`from_dict()`.
- `Conflict(op_id, key, local_value, server_value, server_version)` dataclass, to_dict/from_dict.
- `ApplyResult(status, op_id, server_version, conflict=None)`; status in {"accepted","conflict","duplicate"}.
- `MirrorServer(initial=None)`: `.state` dict copy, `.version` int (starts 0), `.op_log` list[Op],
  `.apply(op)->ApplyResult`:
  - duplicate op_id -> status duplicate, no state change.
  - increment: commutative, never conflicts; missing key treated 0; value must be int/float.
  - set/delete: conflict iff key was changed on server at a version > op.base_version
    (track per-key last-changed version); on conflict no state change, return Conflict with server_value (None if absent).
  - accepted: mutate state, version += 1, record key version, append op_log.
  - `.snapshot() -> (dict copy, version)`; `.changes_since(version) -> list[Op]` accepted ops after that version (op_log order; each accepted op bumps version by 1 so slice accordingly).
  - `.force_apply(op) -> ApplyResult` client-wins resolution: applies set/delete/increment unconditionally (new op_id expected), bumps version.
- `MirrorClient(client_id, initial=None, version=0)`:
  - `.confirmed` dict, `.version`, `.pending` list[Op], `.conflicts` list[Conflict], seq counter.
  - `.apply_local(kind, key, value=None) -> Op`: creates op (op_id f"{client_id}-{seq}", base_version=self.version),
    appends pending, visible state reflects it immediately.
  - `.visible() -> dict`: confirmed with pending replayed in order (set/delete/increment).
  - `.on_result(result: ApplyResult)`: accepted/duplicate -> drop pending op, fold into confirmed
    (apply its effect), version=max(version, result.server_version);
    conflict -> drop pending op, append to .conflicts (visible reverts for that key unless later pending ops touch it).
  - `.reconcile(server_state, server_version, acked_op_ids=())`: confirmed=copy, version=server_version,
    drop acked pending, keep other pending replayed on top.
  - `.resolve_conflict(op_id, strategy, server=None)`: strategy "server_wins" just drops conflict;
    "client_wins" requires server, force-applies a fresh op with local_value, updates confirmed/version, drops conflict. Returns ApplyResult or None.
`mirror_state/protocol.py`: `encode(msg:dict)->bytes` (JSON, newline-terminated), `decode(data:bytes)->dict`,
  message constructors `op_message(op)`, `result_message(result)`, `snapshot_message(state, version)`,
  parsers `parse_op(msg)->Op`, `parse_result(msg)->ApplyResult`. Types: "op","result","snapshot".
Tests: optimistic visibility before ack, ack folding, conflict detection (concurrent set same key),
no conflict different keys, increment commutativity, duplicate idempotence, delete conflict,
reconcile keeps unacked pending, resolve server/client wins, protocol round-trip, changes_since.

## Slice B — spec + benchmark + CLI (`SPEC.md`, `bench/`, `bin/mirror`, `tests/test_bench.py`)
- `SPEC.md` RFC-style: mirror protocol, optimistic ops, conflict semantics, reconciliation,
  message formats, invariants, security/limits (toy state, single server, no auth, conflict model bounds:
  per-key last-writer detection only, no CRDT merge for sets, increments commutative).
- `bench/benchmark.py`: deterministic simulation (seed fixed) vs request-response UI under latency
  (e.g. RTT 20/100/300 ms simulated ticks, N ops, 2 clients, some same-key contention).
  Metrics: perceived latency (mirror ~0/local vs RR = RTT), conflict rate, bytes transferred
  (op messages vs full-state fetch per op). Must import real `mirror_state` core if present;
  if core absent, fail loudly (do not fake). Writes `bench/results.json`, prints table.
  Runnable: `python3 bench/benchmark.py`.
- `bin/mirror` executable CLI: `demo` (scripted two-client lag/conflict scenario, prints narrative, exit 0),
  `bench` (runs benchmark), unknown -> exit 2. Shebang python3.
- `tests/test_bench.py`: benchmark run produces sane metrics (mirror perceived < RR, bytes mirror < RR full-state,
  conflict rate in [0,1]); CLI demo exit 0 via subprocess or importable main.

## Slice C — demo (`index.html`, `web/`, `tests/test_demo.py`)
- Self-contained static demo, zero external resources: two mirror panels (Client A / Server / Client B),
  simulated lag slider, edit fields, optimistic update instant on client, in-flight op packets,
  conflict banner when both edit same key during lag, resolve buttons (server wins / client wins),
  loading state first, status in words not colour alone, keyboard accessible, reduced-motion respected.
- Honest label: in-browser simulation of the protocol, not live server.
- `tests/test_demo.py`: files exist, no http:// or https:// external refs in index.html/web assets
  (except maybe none), key element ids present.

## Integration (coordinator)
README with benchmark table + screenshots/GIF, favicon, verify fresh clone + CI + Pages 200.
