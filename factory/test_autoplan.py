import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from autoplan import Autoplan
from coordinator import Coordinator


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class AutoplanTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.c = Coordinator(":memory:", now=self.clock)
        self.lines = []

    def auto(self, **kw):
        return Autoplan(self.c, now=self.clock, log=self.lines.append, **kw)

    def finish(self, order_id, role, note="", cost=1.0):
        self.c.claim("w", role)
        return self.c.report(order_id, "w", "pass", note, cost)

    def test_submits_a_plan_only_when_the_queue_is_empty(self):
        busy = self.c.submit("plan", "earlier work")
        auto = self.auto()
        self.assertIsNone(auto.step())
        self.assertEqual(auto.submitted, [])
        self.finish(busy, "planner")
        self.assertIsNone(auto.step())
        self.assertEqual(len(auto.submitted), 1)
        self.assertIsNone(auto.step())  # its own plan is now queued, so it waits
        self.assertEqual(len(auto.submitted), 1)

    def test_stops_after_the_round_limit(self):
        auto = self.auto(rounds=2)
        for _ in range(2):
            self.assertIsNone(auto.step())
            self.finish(auto.submitted[-1], "planner", "added orders 9")
        self.assertIn("2 planning rounds", auto.step())
        self.assertEqual(len(auto.submitted), 2)

    def test_stops_when_the_planner_has_nothing_left(self):
        auto = self.auto()
        auto.step()
        self.finish(auto.submitted[-1], "planner", "no orders: the planner found nothing left to plan in the current stage")
        self.assertIn("nothing left to plan", auto.step())
        self.assertEqual(len(auto.submitted), 1)

    def test_stops_on_budget_counting_only_new_spending(self):
        old = self.c.submit("plan", "old")
        self.finish(old, "planner", cost=50.0)
        auto = self.auto(budget=5.0)
        self.assertIsNone(auto.step())
        self.finish(auto.submitted[-1], "planner", "added orders 9", cost=6.0)
        self.assertIn("budget", auto.step())

    def test_stops_when_a_worker_says_the_run_cannot_go_on(self):
        auto = self.auto()
        self.assertIsNone(auto.step())
        self.c.set_halt("Claude is signed out on this computer. Run `claude auth login`.")
        self.assertIn("claude auth login", auto.step())
        self.c.set_halt("")
        self.assertEqual(self.c.halt_reason(), "")

    def test_stops_on_time_and_on_a_blocked_order(self):
        auto = self.auto(hours=1.0)
        self.clock.t += 3601
        self.assertIn("time limit", auto.step())
        oid = self.c.submit("code", "x")
        for _ in range(3):
            self.c.claim("b", "builder")
            self.c.report(oid, "b", "fail", "broken")
        reason = self.auto().step()
        self.assertIn("blocked", reason)
        self.assertIn("Why: broken", reason)
        self.assertIn("unblock --order %d" % oid, reason)

    def test_warns_when_no_worker_covers_a_waiting_role(self):
        self.c.submit("spec", "revise a spec")
        auto = self.auto()
        self.c.checkin("builder-1", "builder")
        self.assertIsNone(auto.step())
        self.assertEqual(self.lines, [])  # it has only just been queued
        self.clock.t += 130
        self.c.checkin("builder-1", "builder")
        auto.step()
        self.assertEqual(len(self.lines), 1)
        self.assertIn("1 order is waiting for a analyst", self.lines[0].replace("an analyst", "a analyst"))
        auto.step()
        self.assertEqual(len(self.lines), 1)  # not repeated straight away
        self.c.checkin("analyst-1", "analyst")
        self.clock.t += 700
        self.c.checkin("analyst-1", "analyst")
        auto.step()
        self.assertEqual(len(self.lines), 1)  # covered now

    def test_summary_lists_unfinished_orders(self):
        auto = self.auto()
        auto.step()
        text = auto.summary("test")
        self.assertIn("still queued: order 1", text)
        self.assertIn("run it again", text)


if __name__ == "__main__":
    unittest.main()
