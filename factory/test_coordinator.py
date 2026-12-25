import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from coordinator import Coordinator, LEASE_SECONDS


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.c = Coordinator(":memory:", now=self.clock)

    def test_code_order_runs_through_all_stages(self):
        oid = self.c.submit("code", "add a thing")
        self.assertIsNone(self.c.claim("verifier-1", "verifier"))
        self.assertEqual(self.c.claim("builder-1", "builder")["id"], oid)
        self.assertIsNone(self.c.claim("builder-2", "builder"))
        self.assertEqual(self.c.report(oid, "builder-1", "pass"), "queued")
        self.assertEqual(self.c.claim("verifier-1", "verifier")["id"], oid)
        self.assertEqual(self.c.report(oid, "verifier-1", "pass"), "queued")
        self.assertEqual(self.c.claim("integrator-1", "integrator")["id"], oid)
        self.assertEqual(self.c.report(oid, "integrator-1", "pass"), "done")

    def test_failure_goes_back_to_maker_and_third_failure_blocks(self):
        oid = self.c.submit("code", "x")
        for expected in ("queued", "queued", "blocked"):
            self.c.claim("builder-1", "builder")
            self.c.report(oid, "builder-1", "pass")
            self.c.claim("verifier-1", "verifier")
            self.assertEqual(self.c.report(oid, "verifier-1", "fail", "two faults"), expected)
        self.assertIsNone(self.c.claim("builder-1", "builder"))
        self.c.unblock(oid, "try again")
        self.assertEqual(self.c.claim("builder-1", "builder")["id"], oid)

    def test_crash_costs_no_attempt(self):
        oid = self.c.submit("code", "x")
        self.c.claim("builder-1", "builder")
        self.assertEqual(self.c.report(oid, "builder-1", "crash"), "queued")
        self.assertEqual(self.c.list()[0]["failures"], 0)

    def test_five_crashes_in_a_row_block_the_order_but_retries_do_not(self):
        oid = self.c.submit("code", "x")
        for _ in range(10):
            self.c.claim("i", "builder")
            self.assertEqual(self.c.report(oid, "i", "retry", "not ready"), "queued")
        for expected in ("queued",) * 4 + ("blocked",):
            self.c.claim("b", "builder")
            self.assertEqual(self.c.report(oid, "b", "crash", "boom"), expected)
        self.assertIn("crashed 5 times in a row", self.c.list()[0]["note"])
        self.c.unblock(oid)
        self.c.claim("b", "builder")
        self.assertEqual(self.c.report(oid, "b", "crash", "boom"), "queued")

    def test_a_pass_clears_the_crash_count(self):
        oid = self.c.submit("code", "x")
        for _ in range(4):
            self.c.claim("b", "builder")
            self.c.report(oid, "b", "crash")
        self.c.claim("b", "builder")
        self.c.report(oid, "b", "pass")
        self.assertEqual(self.c.list()[0]["crashes"], 0)

    def test_an_older_queue_file_gains_the_crash_column(self):
        import sqlite3, tempfile, shutil
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "queue.db")
        from coordinator import SCHEMA
        db = sqlite3.connect(path)
        db.executescript(SCHEMA.replace("crashes", "crashes_removed"))
        db.execute("INSERT INTO orders (type, title, created_at, updated_at) VALUES ('code', 'old', 1, 1)")
        db.commit()
        db.close()
        c = Coordinator(path)
        self.assertEqual(c.list()[0]["crashes"], 0)

    def test_lost_lease_requeues_and_stops_old_worker(self):
        oid = self.c.submit("code", "x")
        self.c.claim("builder-1", "builder")
        self.clock.t += LEASE_SECONDS - 1
        self.assertTrue(self.c.heartbeat(oid, "builder-1"))
        self.clock.t += LEASE_SECONDS + 1
        self.assertEqual(self.c.claim("builder-2", "builder")["id"], oid)
        self.assertFalse(self.c.heartbeat(oid, "builder-1"))
        with self.assertRaises(RuntimeError):
            self.c.report(oid, "builder-1", "pass")

    def test_a_lapsed_lease_can_be_taken_back_and_the_work_reported(self):
        oid = self.c.submit("code", "x")
        order = self.c.claim("builder-1", "builder")
        self.clock.t += LEASE_SECONDS + 1
        self.assertEqual(self.c.list()[0]["state"], "queued")  # the lease lapsed
        self.assertFalse(self.c.heartbeat(oid, "builder-1"))  # old behaviour without a stage
        self.assertTrue(self.c.heartbeat(oid, "builder-1", order["stage"]))
        self.assertEqual(self.c.list()[0]["state"], "running")
        self.clock.t += LEASE_SECONDS + 1
        self.c.list()
        self.assertEqual(self.c.report(oid, "builder-1", "pass", "done", 2.5, order["stage"]), "queued")
        row = self.c.list()[0]
        self.assertEqual((row["stage"], row["cost_usd"]), (1, 2.5))

    def test_a_lapsed_lease_is_not_taken_back_once_someone_else_has_the_order(self):
        oid = self.c.submit("code", "x")
        order = self.c.claim("builder-1", "builder")
        self.clock.t += LEASE_SECONDS + 1
        self.assertEqual(self.c.claim("builder-2", "builder")["id"], oid)
        self.assertFalse(self.c.heartbeat(oid, "builder-1", order["stage"]))
        with self.assertRaises(RuntimeError):
            self.c.report(oid, "builder-1", "pass", "", 0, order["stage"])

    def test_a_lapsed_lease_is_not_taken_back_at_a_later_stage(self):
        oid = self.c.submit("code", "x")
        order = self.c.claim("builder-1", "builder")
        self.clock.t += LEASE_SECONDS + 1
        self.c.claim("builder-2", "builder")
        self.c.report(oid, "builder-2", "pass")  # now waiting for a verifier
        with self.assertRaises(RuntimeError):
            self.c.report(oid, "builder-1", "pass", "", 0, order["stage"])

    def test_cancel(self):
        oid = self.c.submit("plan", "x")
        self.c.cancel(oid)
        self.assertIsNone(self.c.claim("planner-1", "planner"))


if __name__ == "__main__":
    unittest.main()
