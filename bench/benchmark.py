#!/usr/bin/env python3
"""Mirror State benchmark: optimistic mirror vs request-response UI.

Deterministic simulation (fixed seed) driving the real ``mirror_state``
core. If the core package is not importable this script fails loudly --
it never fabricates numbers.

What is simulated vs measured, honestly:

- Perceived latency is a *model*, stated plainly: a mirror client shows an
  edit the moment ``apply_local`` returns (verified below against
  ``visible()`` before any ack), so perceived latency is 0 simulated ms at
  any RTT; confirmation still takes one RTT. A request-response UI shows
  the edit only after the server replies, so perceived latency = RTT.
  RTTs of 20/100/300 ms are simulated ticks, not measured network time.
- Conflict rate is *measured* by running two real MirrorClients against a
  real MirrorServer with same-key contention, seeded RNG.
- Bytes are *measured* by encoding real protocol messages: op messages
  (mirror) vs a full-state snapshot fetch per op (request-response).

Writes bench/results.json and prints a table.
Run: python3 bench/benchmark.py
"""

import json
import os
import random
import sys

SEED = 42
RTTS_MS = (20, 100, 300)
STATE_KEYS = 50          # keys in the shared state (bytes scenario)
OPS = 200                # ops per client in the bytes scenario
CONTENTION_ROUNDS = 200  # rounds in the conflict scenario
HOT_KEY_PROBABILITY = 0.7  # both clients pick the same hot key this often

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

try:
    from mirror_state import MirrorClient, MirrorServer
    from mirror_state import protocol
except ImportError as exc:  # core (Slice A) not present: fail loudly
    raise SystemExit(
        "ERROR: mirror_state core is not importable "
        f"({exc}).\nThe benchmark measures the real core and refuses to "
        "fake results.\nMerge Slice A (mirror_state/) first, then re-run: "
        "python3 bench/benchmark.py"
    )


def initial_state():
    return {f"key-{i:02d}": f"value-{i:02d}-padding-padding" for i in range(STATE_KEYS)}


def latency_scenario():
    """Verify optimism is instant, then report the latency model per RTT."""
    server = MirrorServer(initial_state())
    client = MirrorClient("latency-client", *server.snapshot())
    op = client.apply_local("set", "key-00", "edited")
    # The edit must be visible before the server has even seen the op.
    assert client.visible()["key-00"] == "edited", "optimistic apply not visible"
    assert server.state["key-00"] != "edited", "server changed before ack path"
    result = server.apply(op)
    client.on_result(result)
    assert result.status == "accepted"
    return [
        {
            "rtt_ms": rtt,
            "mirror_perceived_ms": 0,
            "mirror_confirm_ms": rtt,
            "request_response_perceived_ms": rtt,
        }
        for rtt in RTTS_MS
    ]


def conflict_scenario():
    """Two clients, same base version each round, frequent same-key edits."""
    rng = random.Random(SEED)
    server = MirrorServer(initial_state())
    clients = [MirrorClient("client-a"), MirrorClient("client-b")]
    for client in clients:
        client.reconcile(*server.snapshot())
    total = conflicts = accepted = 0
    for round_no in range(CONTENTION_ROUNDS):
        # Both clients edit from the same confirmed snapshot (lag), then
        # both ops arrive at the server.
        ops = []
        for idx, client in enumerate(clients):
            if rng.random() < HOT_KEY_PROBABILITY:
                key = "hot-key"
            else:
                key = f"key-{rng.randrange(STATE_KEYS):02d}"
            ops.append(client.apply_local("set", key, f"round-{round_no}-client-{idx}"))
        for client, op in zip(clients, ops):
            result = server.apply(op)
            client.on_result(result)
            total += 1
            if result.status == "conflict":
                conflicts += 1
            elif result.status == "accepted":
                accepted += 1
        # Both clients catch up to authoritative state for the next round.
        state, version = server.snapshot()
        for client in clients:
            client.reconcile(state, version)
            client.conflicts.clear()  # counted above; resolution is out of scope here
    return {
        "rounds": CONTENTION_ROUNDS,
        "clients": 2,
        "hot_key_probability": HOT_KEY_PROBABILITY,
        "ops": total,
        "accepted": accepted,
        "conflicts": conflicts,
        "conflict_rate": conflicts / total if total else 0.0,
    }


def bytes_scenario():
    """Op messages (mirror) vs full-state fetch per op (request-response)."""
    rng = random.Random(SEED)
    server = MirrorServer(initial_state())
    client = MirrorClient("bytes-client", *server.snapshot())
    mirror_bytes = 0
    rr_bytes = 0
    for i in range(OPS):
        key = f"key-{rng.randrange(STATE_KEYS):02d}"
        op = client.apply_local("set", key, f"edited-{i}")
        # Mirror: send the op, receive the small result.
        mirror_bytes += len(protocol.encode(protocol.op_message(op)))
        result = server.apply(op)
        client.on_result(result)
        mirror_bytes += len(protocol.encode(protocol.result_message(result)))
        # Request-response: send the edit, then refetch the full state to
        # render (the pattern this protocol replaces).
        rr_bytes += len(protocol.encode(protocol.op_message(op)))
        state, version = server.snapshot()
        rr_bytes += len(protocol.encode(protocol.snapshot_message(state, version)))
    return {
        "ops": OPS,
        "state_keys": STATE_KEYS,
        "mirror_op_bytes": mirror_bytes,
        "request_response_full_state_bytes": rr_bytes,
        "ratio_rr_over_mirror": rr_bytes / mirror_bytes if mirror_bytes else None,
    }


def run_benchmark():
    return {
        "seed": SEED,
        "latency": latency_scenario(),
        "conflict": conflict_scenario(),
        "bytes": bytes_scenario(),
    }


def print_table(results):
    print("Mirror State benchmark (seed=%d, simulated RTT, real core)" % results["seed"])
    print()
    print(f"{'RTT (ms)':>9} {'mirror perceived':>17} {'mirror confirm':>15} {'req-resp perceived':>19}")
    for row in results["latency"]:
        print(
            f"{row['rtt_ms']:>9} {row['mirror_perceived_ms']:>14} ms "
            f"{row['mirror_confirm_ms']:>12} ms "
            f"{row['request_response_perceived_ms']:>16} ms"
        )
    c = results["conflict"]
    print()
    print(
        f"Conflict: {c['conflicts']}/{c['ops']} ops conflicted "
        f"(rate {c['conflict_rate']:.3f}) — 2 clients, {c['rounds']} rounds, "
        f"hot-key probability {c['hot_key_probability']}"
    )
    b = results["bytes"]
    print(
        f"Bytes: mirror op messages {b['mirror_op_bytes']:,} B vs "
        f"request-response full-state {b['request_response_full_state_bytes']:,} B "
        f"for {b['ops']} ops on a {b['state_keys']}-key state "
        f"({b['ratio_rr_over_mirror']:.1f}x)"
    )


def main():
    results = run_benchmark()
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2)
        fh.write("\n")
    print_table(results)
    print(f"\nWrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
