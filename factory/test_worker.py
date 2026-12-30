"""End-to-end tests for the worker, with a fake Claude session and a fake GitHub.

Git is real: a bare repository stands in for GitHub and each slot has a clone.
"""
import datetime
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
from autoplan import Autoplan
from worker import Worker, cannot_reason, limit_wait

FAKE_CLAUDE = r'''
import json, os, sys
prompt = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "good")
if "is exactly `VERDICT: pass`" in prompt:
    open("scratch.txt", "w").write("verifier scribble")
    text = "Looked at it.\n" + ("## For the planner\n\nThe hidden button still acts.\n\n" if mode == "note" else "") \
        + "VERDICT: " + ("fail" if mode == "reject" else "pass")
elif "```json block" in prompt:
    open(os.environ.get("FAKE_PROMPT_COPY", os.devnull), "w").write(prompt)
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

    def test_godot_import_files_beside_assets_do_not_break_the_file_rules(self):
        w = self.worker("builder-1", "builder")
        files = ["scripts/a.gd", "audio/music/title.mp3.import", "audio/music/title.mp3", "factory/state/x.import"]
        self.assertEqual(w.file_rule_violations("code", files), ["audio/music/title.mp3", "factory/state/x.import"])

    def test_plan_adds_orders(self):
        self.c.submit("plan", "plan the next step")
        self.assertEqual(self.worker("planner-1", "planner").step(), "done")
        self.assertEqual([o["title"] for o in self.c.list()], ["plan the next step", "planned"])

    def test_a_fault_reported_for_the_planner_reaches_the_next_plan_once(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        os.environ["FAKE_MODE"] = "note"
        self.assertEqual(self.worker("verifier-1", "verifier").step(), "queued")  # it still passes
        self.assertEqual(self.order()["stage"], 2)
        os.environ["FAKE_MODE"] = "good"
        seen = os.path.join(self.tmp, "prompt.txt")
        os.environ["FAKE_PROMPT_COPY"] = seen
        self.addCleanup(os.environ.pop, "FAKE_PROMPT_COPY", None)
        self.c.submit("plan", "plan")
        self.assertEqual(self.worker("planner-1", "planner").step(), "done")
        prompt = open(seen).read()
        self.assertIn("# Faults reported for the planner", prompt)
        self.assertIn("From the review of order #1 (add feature)", prompt)
        self.assertIn("The hidden button still acts.", prompt)
        self.c.submit("plan", "plan again")
        self.assertEqual(self.worker("planner-1", "planner").step(), "done")
        self.assertNotIn("Faults reported for the planner", open(seen).read())

    def test_the_planner_section_is_read_from_a_review(self):
        from worker import planner_section
        self.assertEqual(planner_section("x\n## For the planner\n\n- one\n- two\n\n## Checked\nok\nVERDICT: pass"), "- one\n- two")
        self.assertEqual(planner_section("x\n## For the planner\nNone.\nVERDICT: pass"), "")
        self.assertEqual(planner_section("no such heading\nVERDICT: fail"), "")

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

    def says(self, text):
        """A stand-in for Claude that fails with this message."""
        self.cfg["claude"] = [sys.executable, "-c",
                              "import json; print(json.dumps({'result': %r, 'is_error': True}))" % text]

    def test_a_usage_limit_is_a_retry_with_a_wait_not_a_crash(self):
        self.says("Claude usage limit reached.")
        self.c.submit("code", "x")
        worker = self.worker("builder-1", "builder")
        self.assertEqual(worker.step(), "queued")
        o = self.order()
        self.assertEqual((o["failures"], o["crashes"]), (0, 0))
        self.assertEqual(worker.wait_seconds, 600)

    def test_the_five_hour_limit_blocks_nothing_however_often_it_is_met(self):
        # The message that blocked order 210: five quick tries were counted as five crashes.
        self.says("You've hit your 5-hour limit \u00b7 resets 11:10am (America/Los_Angeles)")
        self.c.submit("code", "x")
        worker = self.worker("builder-1", "builder")
        for _ in range(7):
            self.assertEqual(worker.step(), "queued")
        o = self.order()
        self.assertEqual((o["state"], o["failures"], o["crashes"]), ("queued", 0, 0))
        self.assertGreater(worker.wait_seconds, 0)
        self.assertEqual(self.c.halt_reason(), "")

    def test_the_wait_for_a_limit_is_read_from_its_reset_time(self):
        at = datetime.datetime(2026, 12, 29, 10, 0, 0)
        self.assertEqual(limit_wait("hit your 5-hour limit, resets 11:10am (America/Los_Angeles)", 600, at), 70 * 60 + 60)
        self.assertEqual(limit_wait("Usage limit reached. Resets at 5pm", 600, at), 6 * 3600)  # seven hours away, capped
        self.assertEqual(limit_wait("resets 9am", 600, at), 6 * 3600)  # tomorrow, capped at six hours
        self.assertEqual(limit_wait("rate limit, try later", 600, at), 600)

    def test_being_signed_out_stops_the_run_and_blocks_nothing(self):
        # The message that blocked orders 164 and 166.
        self.says("Failed to authenticate: this login reached its time limit and cannot be renewed. "
                  "Run `claude auth login` to sign in again")
        self.c.submit("code", "x")
        worker = self.worker("builder-1", "builder")
        for _ in range(6):
            self.assertEqual(worker.step(), "queued")
        o = self.order()
        self.assertEqual((o["state"], o["failures"], o["crashes"]), ("queued", 0, 0))
        self.assertIn("claude auth login", self.c.halt_reason())

    def test_an_ordinary_failure_is_still_a_crash(self):
        self.says("something else went wrong")
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        self.assertEqual(self.order()["crashes"], 1)
        self.assertEqual(self.c.halt_reason(), "")

    def answers(self, text):
        """A stand-in for Claude that succeeds with this reply and changes one file."""
        self.cfg["claude"] = [sys.executable, "-c",
                              "import json, os, sys; sys.stdin.read(); os.makedirs('scripts', exist_ok=True); "
                              "open('scripts/half.gd', 'w').write('x'); "
                              "print(json.dumps({'result': %r, 'total_cost_usd': 0.5}))" % text]

    def test_a_maker_who_says_cannot_ends_the_order_and_tells_the_planner(self):
        self.answers("I read the order.\nCANNOT: it asks me to fill rows in hub/specs/turn.md, which a code "
                     "order may not change. A spec order should fill them.")
        self.c.submit("code", "build the rule and fill the spec rows")
        worker = self.worker("builder-1", "builder")
        self.assertEqual(worker.step(), "cancelled")
        o = self.order()
        self.assertEqual((o["state"], o["failures"], o["crashes"]), ("cancelled", 0, 0))
        left = subprocess.run(["git", "status", "--porcelain"], cwd=worker.clone, stdout=subprocess.PIPE, text=True).stdout
        self.assertEqual(left.strip(), "", "nothing of the attempt is kept")
        notes = self.c.planner_notes()
        self.assertEqual(len(notes), 1)
        self.assertIn("could not be done as it was written", notes[0]["text"])
        self.assertIn("A spec order should fill them", notes[0]["text"])
        self.assertIsNone(Autoplan(self.c, log=lambda *_: None).step(), "a cancelled order does not stop the run")

    def test_a_verifier_can_say_the_order_itself_is_at_fault(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        self.answers("The code is right.\nCANNOT: the order demands a file its type may not touch.\nVERDICT: cannot")
        self.assertEqual(self.worker("verifier-1", "verifier").step(), "cancelled")
        self.assertEqual(len(self.c.planner_notes()), 1)

    def test_the_word_cannot_in_a_normal_reply_changes_nothing(self):
        self.c.submit("code", "add feature")
        self.worker("builder-1", "builder").step()
        self.assertEqual(self.order()["stage"], 1)  # the usual stand-in says nothing of the kind
        self.assertEqual(cannot_reason("The player cannot move. CANNOT is a word.\nVERDICT: pass"), "")
        self.assertEqual(cannot_reason("x\nCANNOT: needs hub/specs\nmore"), "needs hub/specs\nmore")

    def test_prompt_adds_the_rules_of_this_game_when_there_are_any(self):
        self.c.submit("code", "t", "b")
        w = self.worker("builder-1", "builder")
        order = self.c.claim("builder-1", "builder")
        self.assertNotIn("# Rules for this game", w.prompt(order))
        os.makedirs(os.path.join(w.clone, "hub", "roles", "local"))
        with open(os.path.join(w.clone, "hub", "roles", "local", "builder.md"), "w", encoding="utf-8") as f:
            f.write("- Never edit the prototype.\n")
        text = w.prompt(order)
        self.assertIn("# Rules for this game\n\n- Never edit the prototype.", text)
        self.assertLess(text.index("# Rules for this game"), text.index("# Your order"))

    def test_the_planner_and_the_makers_are_told_what_each_order_may_change(self):
        self.c.submit("plan", "plan")
        planner = self.worker("planner-1", "planner")
        text = planner.prompt(self.c.claim("planner-1", "planner"))
        self.assertIn("- code: scenes/, scripts/, tests/, assets/, project.godot", text)
        self.assertIn("- spec: hub/specs/", text)
        self.assertIn("Never, whatever the type", text)
        made = self.worker("builder-1", "builder").prompt(
            {"id": 9, "type": "code", "title": "t", "body": "b", "note": ""})
        self.assertIn("You may change only: scenes/, scripts/, tests/, assets/, project.godot", made)
        self.assertIn("CANNOT:", made)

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

    def test_session_gets_its_own_temp_folder_emptied_around_it(self):
        seen = os.path.join(self.tmp, "seen.json")
        self.cfg["claude"] = [sys.executable, "-c",
                              "import json, os, sys, tempfile; sys.stdin.read(); "
                              "d = tempfile.mkdtemp(); open(os.path.join(d, 'copy.bin'), 'w').write('x' * 10); "
                              "json.dump({'temp': os.environ['TEMP'], 'tmp': os.environ['TMP'], 'made': d, "
                              "'old': os.path.exists(os.path.join(os.environ['TEMP'], 'left_over.txt'))}, "
                              "open(%r, 'w')); print(json.dumps({'result': 'VERDICT: pass', 'total_cost_usd': 0}))" % seen]
        w = self.worker("verifier-1", "verifier")
        scratch = w.scratch_dir()
        self.assertEqual(scratch, os.path.join(os.path.dirname(w.clone), "_scratch", "verifier-1"))
        os.makedirs(scratch)
        with open(os.path.join(scratch, "left_over.txt"), "w") as f:
            f.write("from an earlier session")
        w.run_session({"id": 1, "stage": 0, "type": "code", "title": "t", "body": "b", "note": "", "attempts": 0})
        with open(seen) as f:
            got = json.load(f)
        self.assertEqual(os.path.normcase(got["temp"]), os.path.normcase(scratch))
        self.assertEqual(got["tmp"], got["temp"])
        self.assertFalse(got["old"], "the folder was not emptied before the session")
        self.assertTrue(os.path.normcase(got["made"]).startswith(os.path.normcase(scratch)))
        self.assertEqual(os.listdir(scratch), [], "the folder was not emptied after the session")

    def test_scratch_folder_can_be_put_elsewhere(self):
        elsewhere = os.path.join(self.tmp, "other-drive")
        os.environ["FACTORY_SCRATCH"] = elsewhere
        self.addCleanup(os.environ.pop, "FACTORY_SCRATCH", None)
        w = self.worker("builder-1", "builder")
        self.assertEqual(w.scratch_dir(), os.path.join(elsewhere, "builder-1"))

    def test_missing_claude_is_a_crash_not_a_failure(self):
        self.cfg["claude"] = [sys.executable, "-c", "import sys; sys.exit(3)"]
        self.c.submit("code", "x")
        self.worker("builder-1", "builder").step()
        o = self.order()
        self.assertEqual((o["state"], o["failures"]), ("queued", 0))


if __name__ == "__main__":
    unittest.main()
