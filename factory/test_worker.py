"""End-to-end tests for the worker, with a fake Claude session and a fake GitHub.

Git is real: a bare repository stands in for GitHub and each slot has a clone.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from coordinator import Coordinator
from worker import Worker

FAKE_CLAUDE = r'''
import json, os, sys
prompt = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "good")
if "is exactly `VERDICT: pass`" in prompt:
    open("scratch.txt", "w").write("verifier scribble")
    text = "Looked at it.\nVERDICT: " + ("fail" if mode == "reject" else "pass")
elif "```json block" in prompt:
    text = "Plan.\n```json\n" + json.dumps([] if mode == "empty_plan" else [{"type": "code", "title": "planned", "body": "b"}]) + "\n```"
else:
    os.makedirs("scripts", exist_ok=True)
    open("scripts/feature.gd", "w").write("extends Node\n" + ("BROKEN\n" if mode == "broken" else ""))
    if mode == "banned":
        os.makedirs(".github", exist_ok=True)
        open(".github/x.yml", "w").write("x")
    text = "Done."
print(json.dumps({"result": text, "total_cost_usd": 1.5, "is_error": False}))
'''

CHECK = "import sys,os; p='scripts/feature.gd'; sys.exit(1 if os.path.exists(p) and 'BROKEN' in open(p).read() else 0)"


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class FakeGitHub:
    """Pull requests kept in memory; merge is a real git merge pushed to the bare repository."""

    def __init__(self, clone):
        self.clone, self.prs, self.reviews = clone, {}, []

    def find_pr(self, branch):
        return self.prs.get(branch)

    def ensure_pr(self, branch, base, title, body):
        return self.prs.setdefault(branch, len(self.prs) + 1)

    def review(self, number, body):
        self.reviews.append((number, body))

    def merge(self, number):
        branch = [b for b, n in self.prs.items() if n == number][0]
        git(self.clone, "fetch", "origin")
        git(self.clone, "checkout", "-B", "factory/main", "origin/factory/main")
        git(self.clone, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "--no-ff", "--no-edit", "origin/" + branch)
        git(self.clone, "push", "origin", "factory/main")
        del self.prs[branch]
        return True, ""


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(os.environ.pop, "FAKE_MODE", None)
        bare = os.path.join(self.tmp, "remote.git")
        seed = os.path.join(self.tmp, "seed")
        git(self.tmp, "init", "-q", "--bare", "-b", "factory/main", bare)
        git(self.tmp, "init", "-q", "-b", "factory/main", seed)
        os.makedirs(os.path.join(seed, "hub", "roles"))
        for name in ("hub/README.md", "hub/roles/builder.md", "hub/roles/verifier.md", "hub/roles/planner.md"):
            with open(os.path.join(seed, name), "w") as f:
                f.write("rules\n")
        git(seed, "add", "-A")
        git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "seed")
        git(seed, "remote", "add", "origin", bare)
        git(seed, "push", "-q", "origin", "factory/main")
        fake = os.path.join(self.tmp, "fake_claude.py")
        with open(fake, "w") as f:
            f.write(FAKE_CLAUDE)
        with open(os.path.join(HERE, "config.json")) as f:
            self.cfg = json.load(f)
        self.cfg.update(claude=[sys.executable, fake], checks=[["{python}", "-c", CHECK]], heartbeat_seconds=600)
        self.db = os.path.join(self.tmp, "queue.db")
        self.c = Coordinator(self.db)
        self.bare = bare
        self.gh = None

    def worker(self, name, role):
        clone = os.path.join(self.tmp, name)
        if not os.path.exists(clone):
            git(self.tmp, "clone", "-q", self.bare, clone)
        if self.gh is None:
            self.gh = FakeGitHub(clone + "-gh")
            git(self.tmp, "clone", "-q", self.bare, clone + "-gh")
        return Worker(name, role, clone, self.cfg, Coordinator(self.db), github=self.gh, log=lambda *_: None)

    def order(self):
        return self.c.list()[0]

    def test_code_order_is_built_reviewed_and_merged(self):
        self.c.submit("code", "add feature", "make scripts/feature.gd")
        self.assertEqual(self.worker("builder-1", "builder").step(), "queued")
        self.assertEqual(self.gh.prs, {"order/1": 1})
        verifier = self.worker("verifier-1", "verifier")
        self.assertEqual(verifier.step(), "queued")
        self.assertIn("**pass**", self.gh.reviews[0][1])
        self.assertFalse(os.path.exists(os.path.join(verifier.clone, "scratch.txt")))
        self.assertEqual(self.worker("integrator-1", "integrator").step(), "done")
        out = subprocess.run(["git", "--git-dir", self.bare, "ls-tree", "-r", "--name-only", "factory/main"],
                             stdout=subprocess.PIPE, text=True).stdout
        self.assertIn("scripts/feature.gd", out)
        self.assertIn("hub/ledger/order-1.md", out)
        self.assertAlmostEqual(self.order()["cost_usd"], 3.0)

    def test_banned_file_fails_the_order_and_nothing_is_pushed(self):
        os.environ["FAKE_MODE"] = "banned"
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        o = self.order()
        self.assertEqual((o["state"], o["failures"]), ("queued", 1))
        self.assertIn(".github/x.yml", o["note"])
        self.assertEqual(self.gh.prs, {})

    def test_failing_checks_fail_the_order(self):
        os.environ["FAKE_MODE"] = "broken"
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        self.assertEqual(self.order()["failures"], 1)
        self.assertEqual(self.gh.prs, {})

    def test_rejection_goes_back_to_the_builder_with_reasons(self):
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        os.environ["FAKE_MODE"] = "reject"
        self.worker("verifier-1", "verifier").step()
        o = self.order()
        self.assertEqual((o["state"], o["stage"], o["failures"]), ("queued", 0, 1))
        self.assertIn("VERDICT: fail", o["note"])
        os.environ["FAKE_MODE"] = "good"
        self.assertEqual(self.worker("builder-1", "builder").step(), "queued")
        self.assertEqual(self.order()["stage"], 1)

    def test_a_repair_is_not_blamed_for_what_other_orders_merged_meanwhile(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        os.environ["FAKE_MODE"] = "reject"
        self.worker("verifier-1", "verifier").step()  # sent back for repair
        other = os.path.join(self.tmp, "other")  # meanwhile another order lands on the base branch
        git(self.tmp, "clone", "-q", self.bare, other)
        os.makedirs(os.path.join(other, "hub", "ledger"))
        with open(os.path.join(other, "hub", "ledger", "order-99.md"), "w") as f:
            f.write("another order\n")
        git(other, "add", "-A")
        git(other, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "order 99")
        git(other, "push", "-q", "origin", "factory/main")
        os.environ["FAKE_MODE"] = "good"
        self.assertEqual(self.worker("builder-1", "builder").step(), "queued")
        o = self.order()
        self.assertEqual((o["stage"], o["failures"]), (1, 1))  # repaired and back with the verifier

    def test_plan_adds_orders(self):
        self.c.submit("plan", "plan the next step")
        self.assertEqual(self.worker("planner-1", "planner").step(), "done")
        self.assertEqual([o["title"] for o in self.c.list()], ["plan the next step", "planned"])

    def test_an_empty_plan_passes_and_says_nothing_is_left(self):
        os.environ["FAKE_MODE"] = "empty_plan"
        self.c.submit("plan", "plan")
        self.assertEqual(self.worker("planner-1", "planner").step(), "done")
        self.assertTrue(self.order()["note"].startswith("no orders"))
        self.assertEqual(len(self.c.list()), 1)

    def test_a_paused_factory_claims_nothing_but_still_checks_in(self):
        self.c.submit("code", "x")
        self.c.set_paused(True)
        self.assertIsNone(self.worker("builder-1", "builder").step())
        self.assertEqual(self.order()["state"], "queued")
        self.assertIn("builder", self.c.active_roles())
        self.c.set_paused(False)
        self.assertEqual(self.worker("builder-1", "builder").step(), "queued")
        self.assertEqual(self.order()["stage"], 1)

    def test_a_usage_limit_is_a_retry_with_a_wait_not_a_crash(self):
        self.cfg["claude"] = [sys.executable, "-c",
                              "import json; print(json.dumps({'result': 'Claude usage limit reached. Resets at 5pm', 'is_error': True}))"]
        self.c.submit("code", "x")
        worker = self.worker("builder-1", "builder")
        self.assertEqual(worker.step(), "queued")
        o = self.order()
        self.assertEqual((o["failures"], o["crashes"]), (0, 0))
        self.assertEqual(worker.wait_seconds, 600)

    def test_the_five_hour_limit_message_is_a_retry_too(self):
        text = "You've hit your 5-hour limit \u00b7 resets 9:20am (America/Los_Angeles)"
        self.cfg["claude"] = [sys.executable, "-c", "import json; print(json.dumps(%r))" % {"result": text, "is_error": True}]
        self.c.submit("code", "x")
        worker = self.worker("builder-1", "builder")
        self.assertEqual(worker.step(), "queued")
        o = self.order()
        self.assertEqual((o["failures"], o["crashes"]), (0, 0))
        self.assertEqual(worker.wait_seconds, 600)

    def test_a_pull_request_merged_by_hand_counts_as_done(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        self.worker("verifier-1", "verifier").step()
        self.gh.merge(self.gh.find_pr("order/1"))  # a person merges it on GitHub
        self.assertEqual(self.worker("integrator-1", "integrator").step(), "done")
        o = self.order()
        self.assertEqual(o["failures"], 0)
        self.assertIn("already merged", o["note"])

    def test_an_ai_pause_stops_makers_but_not_the_integrator(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        self.worker("verifier-1", "verifier").step()
        self.c.submit("code", "second")
        self.c.set_paused("ai")
        self.assertIsNone(self.worker("builder-1", "builder").step())
        self.assertEqual(self.worker("integrator-1", "integrator").step(), "done")
        self.c.set_paused(False)

    def test_finished_work_is_reported_even_if_the_lease_lapsed_meanwhile(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        verifier = self.worker("verifier-1", "verifier")
        real_session = verifier.run_session

        def slow_session(order):  # the lease lapses while the review is being written
            result = real_session(order)
            db = Coordinator(self.db)
            db.db.execute("UPDATE orders SET lease_until=0 WHERE id=?", (order["id"],))
            db.list()
            self.assertEqual(db.list()[0]["state"], "queued")
            return result

        verifier.run_session = slow_session
        self.assertEqual(verifier.step(), "queued")
        o = self.order()
        self.assertEqual(o["stage"], 2)  # on to the integrator, not back to the verifier
        self.assertEqual(len(self.gh.reviews), 1)

    def test_the_heartbeat_runs_through_the_whole_order_and_survives_a_database_error(self):
        import time
        self.cfg["heartbeat_seconds"] = 0.05
        self.c.submit("code", "add feature")
        builder = self.worker("builder-1", "builder")
        seen = []
        real_checks = builder.run_checks

        def slow_checks():  # after the session: the lease must still be kept alive here
            db = Coordinator(self.db)
            db.db.execute("UPDATE orders SET lease_until=1")
            time.sleep(0.4)
            seen.append(db.list()[0]["lease_until"] > time.time())
            return real_checks()

        builder.run_checks = slow_checks
        self.assertEqual(builder.step(), "queued")
        self.assertEqual(seen, [True])
        self.assertEqual(self.order()["stage"], 1)

    def test_a_missing_program_is_named_in_the_note(self):
        self.cfg["claude"] = ["no-such-program-xyz"]
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        o = self.order()
        self.assertEqual((o["state"], o["failures"]), ("queued", 0))
        self.assertIn("no-such-program-xyz", o["note"])

    def test_preflight_lists_what_is_missing(self):
        self.cfg["godot"] = "no-such-godot-xyz"
        problems = self.worker("builder-1", "builder").preflight()
        self.assertTrue(any("no-such-godot-xyz" in p and "FACTORY_GODOT" in p for p in problems), problems)
        self.cfg["godot"] = sys.executable
        self.cfg["claude"] = [sys.executable]
        leftover = [p for p in self.worker("builder-1", "builder").preflight() if "'gh'" not in p]
        self.assertEqual(leftover, [])

    def test_missing_claude_is_a_crash_not_a_failure(self):
        self.cfg["claude"] = [sys.executable, "-c", "import sys; sys.exit(3)"]
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        o = self.order()
        self.assertEqual((o["state"], o["failures"]), ("queued", 0))


if __name__ == "__main__":
    unittest.main()
