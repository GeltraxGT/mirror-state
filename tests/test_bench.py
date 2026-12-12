"""Slice B tests: benchmark metrics sanity + CLI demo.

The core (Slice A, ``mirror_state/``) may not be merged yet. When it is
absent these tests skip, so CI on this branch stays green; the benchmark
script itself still fails loudly without the core (no fake numbers).
"""

import importlib.util
import os
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

try:
    import mirror_state  # noqa: F401

    CORE_AVAILABLE = True
except ImportError:
    CORE_AVAILABLE = False


def load_benchmark():
    path = os.path.join(REPO_ROOT, "bench", "benchmark.py")
    spec = importlib.util.spec_from_file_location("mirror_benchmark", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(CORE_AVAILABLE, "mirror_state core (Slice A) not merged yet")
class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = load_benchmark().run_benchmark()

    def test_mirror_perceived_latency_beats_request_response(self):
        self.assertEqual([row["rtt_ms"] for row in self.results["latency"]],
                         [20, 100, 300])
        for row in self.results["latency"]:
            self.assertLess(row["mirror_perceived_ms"],
                            row["request_response_perceived_ms"])

    def test_conflict_rate_in_range_and_contention_is_real(self):
        conflict = self.results["conflict"]
        self.assertGreaterEqual(conflict["conflict_rate"], 0.0)
        self.assertLessEqual(conflict["conflict_rate"], 1.0)
        self.assertEqual(conflict["ops"],
                         conflict["accepted"] + conflict["conflicts"])
        # Same-key contention is deliberately frequent; some conflicts
        # must actually occur or the scenario is not exercising anything.
        self.assertGreater(conflict["conflicts"], 0)

    def test_op_messages_cheaper_than_full_state_fetch(self):
        byte_counts = self.results["bytes"]
        self.assertGreater(byte_counts["mirror_op_bytes"], 0)
        self.assertLess(byte_counts["mirror_op_bytes"],
                        byte_counts["request_response_full_state_bytes"])

    def test_benchmark_is_deterministic(self):
        again = load_benchmark().run_benchmark()
        self.assertEqual(self.results, again)


@unittest.skipUnless(CORE_AVAILABLE, "mirror_state core (Slice A) not merged yet")
class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "mirror"), *args],
            capture_output=True, text=True, timeout=60,
        )

    def test_demo_exits_zero_and_narrates_conflict(self):
        proc = self.run_cli("demo")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Conflict surfaced", proc.stdout)

    def test_unknown_command_exits_two(self):
        proc = self.run_cli("frobnicate")
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
