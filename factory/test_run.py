import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from coordinator import Coordinator
from run import Factory, role_of, OWNER_DOCS, REPO, UNFILLED


class FakeProc:
    def __init__(self, cmd, alive=True):
        self.cmd, self.returncode, self.stdout, self.pid = cmd, None if alive else 1, iter(()), 0
        self.killed = False

    def poll(self):
        return self.returncode


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "state", "queue.db")
        self.lines, self.started, self.alive = [], [], True
        self.cfg = {"slots": ["planner-1", "builder-1", "verifier-1"]}
        for slot in self.cfg["slots"]:
            os.makedirs(os.path.join(self.tmp, "slots", slot, ".git"))

    def popen(self, cmd, **kw):
        proc = FakeProc(cmd, self.alive)
        self.started.append(proc)
        return proc

    def factory(self, sleep=lambda s: None):
        f = Factory(self.cfg, self.db, os.path.join(self.tmp, "slots"), log=self.lines.append,
                    popen=self.popen, sleep=sleep)
        f.kill = lambda proc: setattr(proc, "killed", True)
        f.repo_dir = os.path.join(self.tmp, "game")
        for name in OWNER_DOCS:
            path = os.path.join(f.repo_dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as doc:
                doc.write("# written by the owner\n")
        return f

    def test_slots_default_to_a_folder_named_after_this_repository(self):
        f = Factory(self.cfg, self.db, log=self.lines.append, popen=self.popen)
        self.assertEqual(os.path.dirname(f.slots_dir), os.path.dirname(REPO))
        self.assertEqual(os.path.basename(f.slots_dir), os.path.basename(REPO) + "-slots")

    def test_planning_does_not_start_while_a_hub_document_is_still_the_template(self):
        f = self.factory()
        with open(os.path.join(f.repo_dir, "hub", "roadmap.md"), "w", encoding="utf-8") as doc:
            doc.write("<!-- %s -->\n# Roadmap\n" % UNFILLED)
        os.remove(os.path.join(f.repo_dir, "hub", "gdd.md"))
        self.assertEqual(f.run(rounds=1, budget=1, hours=1, poll_seconds=0), 1)
        self.assertEqual(self.started, [])
        self.assertIn("hub/gdd.md, hub/roadmap.md", self.lines[-1])
        self.assertNotIn("decisions", self.lines[-1])

    def test_role_comes_from_the_slot_name(self):
        self.assertEqual(role_of("builder-2"), "builder")

    def test_starts_every_slot_with_its_own_clone_and_role(self):
        f = self.factory()
        self.assertTrue(f.start_all())
        self.assertEqual(len(self.started), 3)
        cmd = self.started[1].cmd
        self.assertEqual(cmd[cmd.index("--worker") + 1], "builder-1")
        self.assertEqual(cmd[cmd.index("--role") + 1], "builder")
        self.assertTrue(cmd[cmd.index("--clone") + 1].endswith(os.path.join("slots", "builder-1")))

    def test_a_worker_that_dies_at_once_stops_the_run(self):
        self.alive = False
        self.assertEqual(self.factory().run(rounds=1, budget=1, hours=1, poll_seconds=0), 1)
        self.assertTrue(any("stopped straight away" in line for line in self.lines))
        self.assertFalse(Coordinator(self.db).paused())

    def test_a_dead_worker_is_restarted_a_few_times_only(self):
        f = self.factory()
        f.start_all()
        for _ in range(6):
            self.started[-1].returncode = 1 if self.started[-1].cmd[4] == "builder-1" else None
            for p in self.started:
                if p.cmd[4] == "builder-1":
                    p.returncode = 1
            f.check_workers()
        builders = [p for p in self.started if p.cmd[4] == "builder-1"]
        self.assertEqual(len(builders), 4)  # the first start and three restarts
        self.assertTrue(any("will not be restarted" in line for line in self.lines))

    def test_stop_pauses_waits_for_running_orders_then_kills(self):
        c = Coordinator(self.db)
        oid = c.submit("code", "x")
        c.claim("builder-1", "builder")
        seen = []

        def sleep(seconds):
            seen.append(c.paused())
            if len(seen) == 3:
                c.report(oid, "builder-1", "pass")

        f = self.factory(sleep)
        f.start_all()
        del seen[:]
        f.stop()
        self.assertEqual(seen, [True, True, True])
        self.assertTrue(all(p.killed for p in self.started))
        self.assertFalse(c.paused())

    def test_stop_lets_the_integrator_merge_reviewed_work_first(self):
        c = Coordinator(self.db)
        oid = c.submit("code", "x")
        for role in ("builder", "verifier"):
            c.claim(role, role)
            c.report(oid, role, "pass")
        modes = []

        def sleep(seconds):  # stands in for the integrator worker
            modes.append(c.pause_mode())
            if len(modes) == 2:
                c.claim("integrator-1", "integrator")
                c.report(oid, "integrator-1", "pass")

        f = self.factory(sleep)
        f.start_all()
        del modes[:]
        f.stop()
        self.assertEqual(modes, ["ai", "ai"])
        self.assertEqual(c.list()[0]["state"], "done")
        self.assertEqual(c.pause_mode(), "")

    def test_stop_gives_up_on_merges_after_the_drain_time(self):
        c = Coordinator(self.db)
        oid = c.submit("code", "x")
        for role in ("builder", "verifier"):
            c.claim(role, role)
            c.report(oid, role, "pass")
        f = self.factory()
        f.start_all()
        f.stop(drain_seconds=15)
        self.assertTrue(any("next run will merge it" in line for line in self.lines))
        self.assertTrue(all(p.killed for p in self.started))

    def test_a_run_stops_at_the_round_limit_and_prints_a_summary(self):
        c = Coordinator(self.db)

        def sleep(seconds):  # stands in for the planner: finish any queued plan order
            order = c.claim("planner-1", "planner")
            if order:
                c.report(order["id"], "planner-1", "pass", "no orders: nothing left")

        self.assertEqual(self.factory(sleep).run(rounds=2, budget=5, hours=1, poll_seconds=0), 0)
        text = "\n".join(self.lines)
        self.assertIn("nothing left to plan", text)
        self.assertIn("Autoplan stopped", text)
        self.assertTrue(all(p.killed for p in self.started))


if __name__ == "__main__":
    unittest.main()
