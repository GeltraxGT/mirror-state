# Mirror State Protocol — Specification

Status: Experimental (toy / research prototype)
Version: 1
This document specifies the Mirror State protocol as implemented by the
`mirror_state` package in this repository. It is a specification of a small,
single-server optimistic-state system, not a production sync engine. The
limits in §10 are part of the specification, not footnotes.

The key words **MUST**, **MUST NOT**, **SHOULD**, and **MAY** are to be
interpreted as in RFC 2119.

## 1. Overview

Mirror State exists to remove network latency from the user's perceived
interaction loop. In a conventional request–response UI, an edit is not
visible until the server acknowledges it, so perceived latency equals the
round-trip time (RTT) — 20 ms on a good link, 300 ms or more on a poor one.
Mirror State instead:

1. applies the edit **optimistically** to a local overlay, so it is visible
   immediately (perceived latency ≈ 0, local computation only);
2. sends the edit to the server as an **operation** (op);
3. lets the authoritative server accept the op, or reject it as a
   **conflict** if the same key changed underneath the client;
4. **reconciles** the client: confirmed state is replaced by server state,
   acknowledged ops are dropped, and still-unacknowledged ops are replayed
   on top so in-flight work never flickers away.

The server is the single source of truth. Clients hold a *mirror* of server
state plus a queue of pending ops. There is no peer-to-peer merging and no
CRDT: conflicts on `set`/`delete` are detected and surfaced, never silently
merged (§6, §10).

## 2. Model and terminology

- **State**: a flat map from string keys to JSON-representable values
  (`dict[str, Any]`). There is no nesting semantics; a nested value is an
  opaque leaf replaced wholesale by `set`.
- **Version**: a non-negative integer held by the server, starting at 0,
  incremented by exactly 1 for every accepted op. A client's version is the
  server version its confirmed state corresponds to.
- **Confirmed state**: the client's copy of server state at its version.
- **Pending ops**: ops the client has applied locally but for which no
  result has been received, in the order they were created.
- **Visible state**: confirmed state with pending ops replayed in order.
  This is what the UI renders. It is derived, never stored authoritatively.
- **Base version** of an op: the client version at the moment the op was
  created. It records "the server state I was looking at when I made this
  edit" and is the entire basis of conflict detection.
- **Per-key last-changed version**: the server version at which a key was
  last mutated by an accepted op.

## 3. Operations

An op is an immutable record:

```
Op(op_id, client_id, seq, kind, key, value=None, base_version=0)
```

| Field          | Type        | Meaning |
|----------------|-------------|---------|
| `op_id`        | string      | Globally unique id, conventionally `"{client_id}-{seq}"`. The deduplication key (§5.1). |
| `client_id`    | string      | Originating client. Informational; not authenticated (§10). |
| `seq`          | integer     | Per-client monotonically increasing sequence number. |
| `kind`         | string      | One of `"set"`, `"delete"`, `"increment"`. |
| `key`          | string      | The state key the op touches. Every op touches exactly one key. |
| `value`        | any / number| New value for `set`; numeric delta for `increment`; ignored (`None`) for `delete`. |
| `base_version` | integer     | Client version when the op was created. |

Op kinds:

- **`set`** — replace `state[key]` with `value` (creating the key if absent).
- **`delete`** — remove `key` if present. Deleting an absent key is still an
  accepted mutation if it does not conflict; it bumps the version.
- **`increment`** — add `value` (which MUST be an `int` or `float`) to the
  current numeric value of `key`, treating a missing key as 0. Increments
  are **commutative**: applying increments in any order yields the same
  result, so they never conflict (§6.2).

Ops serialise to and from plain dicts (`to_dict()` / `from_dict()`) with the
field names above, so they can cross any JSON transport unchanged.

## 4. Optimistic client behaviour

A client (`MirrorClient`) holds `confirmed`, `version`, `pending`, and
`conflicts`.

### 4.1 Applying locally

`apply_local(kind, key, value=None)` MUST:

1. mint an op with `op_id = f"{client_id}-{seq}"` (seq then increments) and
   `base_version = ` the client's current version;
2. append the op to `pending`;
3. return the op for transmission.

From that instant, `visible()` MUST reflect the op. The UI never waits for
the network: this is the whole point of the protocol, and the benchmark
(`bench/benchmark.py`) measures perceived latency on exactly this basis.

Note that consecutive local ops share the same `base_version` until a result
or reconciliation advances the client version. That is correct: they were
all made against the same confirmed snapshot. A client MUST NOT treat its
own pending ops as conflicts with each other; `visible()` replays them in
creation order, so later ops on a key win locally.

### 4.2 Visible state

`visible()` returns a fresh dict: a copy of `confirmed` with each pending op
applied in order (`set` assigns, `delete` removes if present, `increment`
adds, missing key = 0). Mutating the returned dict MUST NOT affect the
client.

## 5. Server behaviour

The server (`MirrorServer`) holds `state`, `version`, an append-only
`op_log` of accepted ops, the set of seen op ids, and per-key last-changed
versions. `apply(op)` returns an `ApplyResult(status, op_id, server_version,
conflict=None)` where `status` is `"accepted"`, `"conflict"`, or
`"duplicate"`, and `server_version` is the server version after processing
(unchanged unless accepted).

### 5.1 Deduplication

If `op_id` has been seen before — accepted *or* conflicted — the server
MUST return `duplicate` and MUST NOT change state or version. This makes
retries safe: a client that never received a result may resend the identical
op. (A *resolution* is a new op with a new id, §7 — never a resend with
different content under the same id; see §10.)

### 5.2 Acceptance

An op that does not conflict (§6) is accepted: the server mutates state,
increments `version` by exactly 1, records the key's last-changed version as
the new version, appends the op to `op_log`, and returns `accepted` with the
new `server_version`.

### 5.3 Snapshots and catch-up

- `snapshot()` returns `(state_copy, version)`. The copy MUST be safe for
  the caller to mutate.
- `changes_since(version)` returns the accepted ops with server version
  greater than the argument, in acceptance order. Because every accepted op
  bumps the version by exactly 1, this is a suffix of `op_log`. A client
  that is behind by *k* versions can catch up by replaying these *k* ops
  instead of fetching a full snapshot; a client that is too far behind, or
  new, takes a snapshot.

## 6. Conflict semantics

### 6.1 `set` / `delete`: per-key last-writer detection

A `set` or `delete` op **conflicts if and only if** the key's last-changed
version on the server is **greater than** the op's `base_version` — i.e. the
key changed on the server after the snapshot the client was editing. On
conflict the server MUST NOT change state or version, and MUST return a
`Conflict(op_id, key, local_value, server_value, server_version)` where
`local_value` is the op's value (`None` for `delete`), `server_value` is the
current server value (`None` if the key is absent), and `server_version` is
the current server version.

Consequences, all intentional:

- Edits to **different keys never conflict**, however stale the client.
  Staleness alone is not a conflict; only same-key interference is.
- Two clients editing the **same key from the same base version**: the first
  op to arrive is accepted, the second conflicts. Arrival order, not wall
  clock, decides.
- A client editing a key it has already seen change (base version ≥
  last-changed version) never conflicts with that change.
- There is **no value comparison**: setting a key to the value it already
  has still conflicts if the key changed since the base version. Detection
  is version-based, not diff-based.
- There is **no merge**: concurrent `set`s of structured values are not
  combined. One wins, the other is surfaced (§7). This is the protocol's
  principal bound (§10).

### 6.2 `increment`: commutative, never conflicts

`increment` ops MUST always be accepted (subject to deduplication and a
numeric `value`), regardless of base version. Two clients incrementing the
same counter concurrently both take effect; the total is order-independent.
This is the one place the protocol gets CRDT-like behaviour, and it works
precisely because addition commutes. Clients SHOULD prefer `increment` over
read-modify-`set` for counters: `set` of a computed total both conflicts
under contention and loses concurrent updates even when it does not.

### 6.3 Client handling of results

`on_result(result)`:

- **`accepted` / `duplicate`**: drop the pending op and fold its effect into
  `confirmed`; advance `version` to `max(version, result.server_version)`.
  The visible state does not change — the optimistic value simply becomes
  confirmed. (`duplicate` folds the same way: the op is already in server
  state, and folding it locally is idempotent for `set`/`delete`; for
  `increment`, folding a duplicate would double-count, so a client that
  resends an increment SHOULD reconcile from a snapshot rather than trusting
  local folding — see §10.)
- **`conflict`**: drop the pending op and append the `Conflict` to
  `conflicts`. The visible value for that key reverts to the confirmed
  value, unless a later pending op also touches the key, in which case that
  op's optimistic value remains visible. The conflict MUST be surfaced to
  the user or application; silently discarding it defeats the protocol.

## 7. Conflict resolution

`resolve_conflict(op_id, strategy, server=None)`:

- **`"server_wins"`**: drop the conflict. Confirmed (server) state already
  shows through; nothing else changes. Returns `None`.
- **`"client_wins"`**: requires the server. A **fresh op** (new `op_id`,
  current base version) carrying the conflict's `local_value` is applied via
  `force_apply`, which applies `set`/`delete`/`increment` unconditionally —
  no conflict check — and bumps the version. The client folds the result
  into `confirmed`/`version` and drops the conflict. Returns the
  `ApplyResult`.

`force_apply` is an explicit override, not a normal path: it asserts "my
value wins regardless of what changed". Applications SHOULD reserve it for
a deliberate user choice (the demo's "keep mine" button), never apply it
automatically on conflict — automatic client-wins is just last-writer-wins
with extra steps, and silently loses the other client's edit.

## 8. Reconciliation

`reconcile(server_state, server_version, acked_op_ids=())`:

1. `confirmed` becomes a copy of `server_state`; `version` becomes
   `server_version`.
2. Pending ops whose ids are in `acked_op_ids` are dropped (they are already
   reflected in `server_state`).
3. All other pending ops are **kept** and replayed on top by `visible()`.

Reconciliation is how a client absorbs other clients' accepted work (from a
snapshot or `changes_since`) without losing its own in-flight edits. A kept
pending op may now be doomed to conflict when it reaches the server (its
base version predates a same-key change) — that is fine; it stays visible
until the conflict result arrives and is surfaced. Implementations MUST NOT
pre-emptively drop kept ops during reconciliation.

Typical loop: apply locally → send op → on result, fold or surface → 
periodically (or on reconnect) snapshot + reconcile with the ids the server
has acknowledged.

## 9. Wire format

Messages are single JSON objects, UTF-8, newline-terminated
(`encode(msg) -> bytes`, `decode(data) -> dict`). The newline is the frame
delimiter, so a stream transport can split on `\n`; JSON string escaping
guarantees no raw newline appears inside a message. Three message types:

```json
{"type": "op",       "op":       { ...op dict (§3)... }}
{"type": "result",   "result":   { ...result dict... }}
{"type": "snapshot", "state":    { ...state... }, "version": 12}
```

A result dict is `{"status": ..., "op_id": ..., "server_version": ...,
"conflict": null | {conflict dict}}`; a conflict dict is `{"op_id": ...,
"key": ..., "local_value": ..., "server_value": ..., "server_version": ...}`.
Constructors `op_message(op)`, `result_message(result)`,
`snapshot_message(state, version)` and parsers `parse_op(msg)`,
`parse_result(msg)` convert between objects and messages. Parsers SHOULD
reject messages whose `type` does not match what they parse.

Bandwidth note: an op message is O(size of one value); a snapshot is
O(size of whole state). A request–response UI that refetches full state per
edit pays the snapshot cost per op; Mirror State pays the op cost. The
benchmark quantifies this on a 50-key state.

## 10. Invariants

1. **Single authority.** Server state changes only via accepted ops (or
   `force_apply`); version increases by exactly 1 per accepted op and never
   decreases.
2. **Visible = confirmed + pending replay**, always, in creation order.
3. **Optimism is instant.** A locally applied op is visible before any
   network round trip; confirmation latency never gates the UI.
4. **No silent loss.** An op ends in exactly one of: accepted (in server
   state), duplicate (already there), or conflict (surfaced in
   `client.conflicts` for explicit resolution).
5. **Different keys never conflict; increments never conflict.** Conflict
   requires same-key `set`/`delete` interference after the base version.
6. **Retries are safe.** Resending an identical op yields `duplicate` and
   no state change.
7. **Reconciliation preserves unacked work.** Kept pending ops remain
   visible on top of fresh confirmed state.
8. **`op_log` is the history.** `changes_since(v)` plus state at `v`
   reconstructs current state.

## 11. Security and limits

This is a toy protocol. Specifically:

- **No authentication or authorisation.** `client_id` is self-asserted;
  any client can write any key, and `force_apply` lets any client override
  any value. A real deployment MUST authenticate clients and authorise ops
  server-side before `apply`, and MUST NOT expose `force_apply` as a raw
  client capability.
- **No transport security.** Messages are plaintext JSON. Use TLS (or an
  equivalent) in any real deployment; values in ops are as sensitive as the
  state itself.
- **Single server.** There is one authoritative `MirrorServer` in one
  process. No replication, no failover, no partition tolerance: if the
  server is unreachable, clients accumulate pending ops that may all
  conflict on reconnect. Multi-server ordering (consensus, vector clocks)
  is out of scope.
- **Conflict model is per-key last-writer detection only.** No CRDT merge
  for `set` values, no operational transform, no semantic merging of
  structured values. Concurrent same-key edits always cost a human (or
  application-policy) decision. Workloads with hot keys will see high
  conflict rates — the benchmark's contention scenario demonstrates this
  rather than hiding it.
- **Flat state.** Keys are strings, values opaque. No schema, no
  validation beyond `increment` requiring a number; a malicious or buggy
  client can store arbitrary JSON values under arbitrary keys. Real
  deployments need size limits per value, per key count, and per op rate —
  none are enforced here, and unbounded state growth is possible.
- **Op-id trust.** Deduplication trusts `op_id` uniqueness. Two different
  ops sharing an id: the second is dropped as `duplicate`. Clients MUST
  mint ids as specified (§4.1); the server does not verify the format.
- **Duplicate-increment folding.** As noted in §6.3, folding a `duplicate`
  increment result locally can double-count if the original acceptance was
  never folded. Reconcile from a snapshot after ambiguous retries.
- **Memory.** `op_log` and the seen-id set grow without bound; there is no
  compaction or snapshotting policy. Fine for a demo, fatal for a service.
- **No ordering across clients.** Ops are applied in arrival order. There
  is no fairness, priority, or causal-delivery guarantee beyond each
  client's own seq order if the transport preserves it.

Within those bounds the protocol is honest: it makes the common case
(no same-key contention) feel instantaneous, and makes the contended case
visible instead of silently wrong.
