"""Protect resumable promotion when an operation fails after fencing."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from uas import ops


class PromotionTests(unittest.TestCase):
    def test_resumes_after_promoting_only_one_database(self):
        active = set(ops.INITIAL_ROUTES.values())
        candidates = {"pg-b0": False, "pg-b1": False, "redis-b": False}
        attempts = []
        injected = True

        def compose(*arguments, **_options):
            nonlocal injected
            if arguments[:2] == ("ps", "-q"):
                return arguments[2] if arguments[2] in active else ""
            if arguments[0] == "stop":
                active.difference_update(arguments[3:])
            if "pg_ctl" in arguments:
                server = arguments[4]
                attempts.append(server)
                if server == "pg-b1" and injected:
                    injected = False
                    raise RuntimeError("interrupted")
                candidates[server] = True
            return ""

        def redis(service, *arguments):
            if arguments == ("REPLICAOF", "NO", "ONE"):
                candidates[service] = True

        with TemporaryDirectory() as temp, patch.multiple(
            ops, RUNTIME=Path(temp), compose=compose, redis=redis,
            is_primary=lambda resource, service: candidates[service], reconcile=lambda: None,
            probes=lambda: {}, mark_fenced=lambda resource, service: None,
        ):
            ops.save_state("routes", ops.INITIAL_ROUTES)
            ops.save_state("mode", {key: True for key in ops.INACTIVE})
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                ops.failover("zone-a")
            self.assertEqual(ops.state("failover")["promoted"], ["shard0"])
            self.assertTrue(ops.state("failover")["fenced"])
            self.assertEqual(ops.state("mode"), ops.INACTIVE)
            with self.assertRaisesRegex(RuntimeError, "Promosi tertunda"):
                ops.rejoin("zone-a")
            with self.assertRaisesRegex(RuntimeError, "target dan zona yang sama"):
                ops.failover("shard0")
            proof = ops.failover("zone-a")
            self.assertEqual(attempts, ["pg-b0", "pg-b1", "pg-b1"])
            self.assertEqual(proof["routes"], {"shard0": "pg-b0", "shard1": "pg-b1", "session": "redis-b"})
            self.assertFalse((Path(temp) / "failover.json").exists())


if __name__ == "__main__":
    unittest.main()
