#!/usr/bin/env python3
"""Factory worker: one slot that claims orders and works them.

Plain code around one AI session. For a maker the loop is:
claim -> clean copy -> Claude session -> file rules -> checks -> push -> report.
A verifier runs the same way but its changes are thrown away and its verdict
is posted on the pull request. The integrator runs no AI at all.

Each slot needs its own clone of the repository:

  python factory/worker.py --worker builder-1 --role builder --clone ../<game>-slots/builder-1

Roles: planner, analyst, builder, player, verifier, integrator.
Run with --once to work a single order and exit.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from coordinator import Coordinator, DEFAULT_DB  # noqa: E402
from app_token import AppAuth, repo_name  # noqa: E402

MAKER_ROLES = ("analyst", "builder", "player")
# How Claude Code words running out of plan usage or being rate limited.
# What Claude Code says when the plan's allowance is used up. Wide on purpose: a limit
# mistaken for a crash blocks an order after five tries, each of which fails in a second.
LIMIT_WORDS = re.compile(r"(hit your|usage|rate|session|weekly|\d+-hour) .{0,20}limit|limit reached"
                         r"|out of extra usage|overloaded|\b429\b", re.I)
# What it says when it is signed out. No order can be worked until the owner signs in again.
SIGN_IN_WORDS = re.compile(r"failed to authenticate|auth login|not logged in|invalid api key|please run /login"
                           r"|authentication_error|oauth token (has )?expired", re.I)
MAX_LIMIT_WAIT = 6 * 3600


def limit_wait(text, default_seconds, now=None):
    """Seconds to wait for a usage limit to reset. Read from a phrase such as "resets
    11:10am" or "resets at 5pm" when there is one, with a minute to spare; otherwise the
    default. Never more than six hours, so a misread time cannot stop the factory for a day."""
    m = re.search(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d\d))?\s*(am|pm)", text, re.I)
    if not m:
        return default_seconds
    now = now or datetime.datetime.now()
    hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
    at = now.replace(hour=hour, minute=int(m.group(2) or 0), second=0, microsecond=0)
    if at <= now:
        at += datetime.timedelta(days=1)
    return int(min((at - now).total_seconds() + 60, MAX_LIMIT_WAIT))


def cannot_reason(text):
    """What follows a line starting `CANNOT:` in a session's reply, or "" if there is none."""
    m = re.search(r"^CANNOT:[ \t]*(.*)", text, flags=re.M | re.S)
    return (m.group(1).strip() or "no reason given") if m else ""



def load_config(path=None):
    with open(path or os.path.join(HERE, "config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["godot"] = os.environ.get("FACTORY_GODOT", cfg["godot"])
    cfg["repo"] = repo_name(cfg.get("repo"), HERE)  # empty means: the repository this clone came from
    return cfg


def resolve(cmd):
    """Swap the program name for its full path, or say plainly which program is missing.

    On Windows this also finds .cmd and .bat launchers, which a bare name does not.
    """
    found = shutil.which(cmd[0])
    if found is None:
        raise RuntimeError("cannot find the program %r. Install it, or put its folder on the PATH, "
                           "then open a new terminal." % cmd[0])
    return [found, *cmd[1:]]


def run(cmd, cwd, check=True, timeout=None, env=None):
    """Run a command, return (exit code, combined output)."""
    if not os.path.isdir(cwd):
        raise RuntimeError("the folder %s does not exist" % cwd)
    cmd = resolve(cmd)
    p = subprocess.run(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError("%s failed (%d):\n%s" % (" ".join(cmd), p.returncode, p.stdout[-2000:]))
    return p.returncode, p.stdout


class GitHub:
    """The few GitHub calls the factory needs, through the gh CLI."""

    def __init__(self, repo, cwd, auth=None):
        self.repo, self.cwd, self.auth = repo, cwd, auth

    def _env(self):
        return self.auth.env() if self.auth else None

    def _api(self, *args):
        _, out = run(["gh", "api", *args], self.cwd, env=self._env())
        return json.loads(out) if out.strip() else None

    def find_pr(self, branch):
        owner = self.repo.split("/")[0]
        prs = self._api("repos/%s/pulls?state=open&head=%s:%s" % (self.repo, owner, branch))
        return prs[0]["number"] if prs else None

    def ensure_pr(self, branch, base, title, body):
        number = self.find_pr(branch)
        if number:
            return number
        pr = self._api("repos/%s/pulls" % self.repo, "-f", "title=" + title, "-f", "head=" + branch,
                       "-f", "base=" + base, "-f", "body=" + body)
        return pr["number"]

    def review(self, number, body):
        self._api("repos/%s/pulls/%d/reviews" % (self.repo, number), "-f", "event=COMMENT", "-f", "body=" + body)

    def merge(self, number):
        """Merge the pull request. GitHub refuses if the required checks have not passed."""
        code, out = run(["gh", "api", "-X", "PUT", "repos/%s/pulls/%d/merge" % (self.repo, number),
                         "-f", "merge_method=merge"], self.cwd, check=False, env=self._env())
        return code == 0, out[-500:]


def planner_section(text):
    """What a verifier wrote under the heading "## For the planner", or "" if there is nothing."""
    m = re.search(r"^##\s+For the planner\s*$(.*?)(?=^##\s|^VERDICT:|\Z)", text, flags=re.M | re.S | re.I)
    body = m.group(1).strip() if m else ""
    return "" if re.fullmatch(r"(none|nothing|n/a|-)\.?", body, flags=re.I) else body


class Worker:
    _proc = None
    _note_ids = ()
    _lease_lost = threading.Event()

    def __init__(self, name, role, clone, cfg, coordinator, github=None, hidden_checks=None, log=print, auth=None):
        self.name, self.role, self.cfg, self.c, self.log = name, role, cfg, coordinator, log
        self.clone = os.path.abspath(clone)
        self.auth = auth
        self.gh = github or GitHub(cfg["repo"], self.clone, auth)
        self.hidden_checks = hidden_checks

    # -- git -------------------------------------------------------------
    def git(self, *args, check=True):
        # Only git gets the app's token. The AI session is started without it.
        return run(["git", *args], self.clone, check=check, env=self.auth.env() if self.auth else None)

    def author(self):
        name, email = self.auth.identity() if self.auth else (self.cfg["git_user"], self.cfg["git_email"])
        return ["-c", "user.name=" + name, "-c", "user.email=" + email]

    def clean_copy(self, branch):
        """Reset the clone to the order's branch if it exists, else to the base branch."""
        base = self.cfg["base_branch"]
        self.git("fetch", "--prune", "origin")
        self.git("reset", "--hard")
        self.git("clean", "-fd")  # keeps ignored files, so the Godot import cache survives
        code, _ = self.git("rev-parse", "--verify", "--quiet", "origin/" + branch, check=False)
        start = "origin/" + (branch if code == 0 else base)
        self.git("checkout", "-B", branch, start)
        return code == 0

    def changed_files(self):
        """Every file this branch has changed since it left the base branch, committed or not.

        Compared with the point where the branch started, not with the base branch as it
        is now: on a repair attempt the base has usually moved on, and what other orders
        merged meanwhile is not this order's doing.
        """
        self.git("add", "-A")
        base = "origin/" + self.cfg["base_branch"]
        code, fork = self.git("merge-base", base, "HEAD", check=False)
        start = fork.strip() if code == 0 and fork.strip() else base
        _, out = self.git("diff", "--cached", "--name-only", start)
        return [line.strip() for line in out.splitlines() if line.strip()]

    # -- rules and checks --------------------------------------------------
    def file_rule_violations(self, order_type, files):
        allowed = self.cfg["allowed_paths"].get(order_type, [])
        banned = self.cfg["banned_paths"]
        bad = []
        for f in files:
            if f.endswith(".uid") and f[:-4] in files:
                continue  # Godot's id file for a script that is itself checked
            if any(f.startswith(b) for b in banned):
                if not (order_type == "tool" and f.startswith("factory/") and not f.startswith("factory/state/")):
                    bad.append(f)
            elif f.endswith(".import"):
                continue  # Godot writes these beside every asset when it imports; no session chose to
            elif not any(f == a or f.startswith(a) for a in allowed):
                bad.append(f)
        return bad

    def run_checks(self):
        for cmd in self.cfg["checks"]:
            cmd = [part.format(godot=self.cfg["godot"], python=sys.executable) for part in cmd]
            code, out = run(cmd, self.clone, check=False, timeout=30 * 60)
            if code != 0:
                return False, "%s failed:\n%s" % (" ".join(cmd), out[-1500:])
        return True, ""

    # -- the AI session ----------------------------------------------------
    def read(self, relative):
        path = os.path.join(self.clone, relative)
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def prompt(self, order):
        # hub/roles/local/ holds the rules of this one game; an update of the factory leaves it alone
        local = self.read("hub/roles/local/%s.md" % self.role)
        parts = [self.read("hub/README.md"), self.read("hub/roles/%s.md" % self.role),
                 *(["# Rules for this game\n\n" + local] if local.strip() else []),
                 "# Your order (#%d, type %s)\n\n## %s\n\n%s" % (order["id"], order["type"], order["title"], order["body"])]
        if order["note"]:
            parts.append("# Notes from the last attempt or review\n\n" + order["note"])
        if self.role == "verifier":
            if self.hidden_checks:
                path = os.path.join(self.hidden_checks, order["type"] + ".md")
                if os.path.exists(path):
                    with open(path, encoding="utf-8") as f:
                        parts.append("# Extra checks (the maker has not seen these)\n\n" + f.read())
            parts.append("The work is on this branch; compare it with origin/%s. End your reply with a line that "
                         "is exactly `VERDICT: pass` or `VERDICT: fail`. If the order itself is at fault, so that "
                         "no attempt could pass, write a line starting `CANNOT:` with the reason and what the "
                         "order should have said, and end with `VERDICT: cannot`." % self.cfg["base_branch"])
        elif self.role == "planner":
            notes = self.c.planner_notes()
            self._note_ids = [n["id"] for n in notes]
            if notes:
                parts.append("# Faults reported for the planner\n\nVerifiers found these while reviewing "
                             "other orders. They were already in the game, so they did not fail those "
                             "orders. Your role file says what to do with them.\n\n" + "\n\n".join(
                                 "## From the review of order #%d (%s)\n\n%s" % (n["order_id"], n["title"], n["text"])
                                 for n in notes))
            parts.append('End your reply with one ```json block holding a list of at most 10 orders, each '
                         '{"type": "spec|code|tool|game_session", "title": "...", "body": "..."}. '
                         'If every acceptance line of the current stage is already met, give an empty list.')
            parts.append("# What each type of order may change\n\nAn order that needs any other file cannot be "
                         "done, so never write one.\n\n" + "\n".join(
                             "- %s: %s" % (kind, ", ".join(paths) or "nothing")
                             for kind, paths in sorted(self.cfg["allowed_paths"].items()))
                         + ("\n- Never, whatever the type: %s" % ", ".join(self.cfg["banned_paths"])
                            if self.cfg.get("banned_paths") else ""))
        else:
            parts.append("Do not commit, push or open pull requests. Leave your changes in the working tree; "
                         "the factory commits them.")
            parts.append("You may change only: %s. If the order cannot be finished by any attempt as it is "
                         "written (it needs a file you may not change, an input that is not in the repository, "
                         "or two of its demands exclude each other), do not work around it and do not hand in "
                         "part of it. End your reply with a line starting `CANNOT:` that gives the reason and "
                         "what the order should have said. A hard order is not one that cannot be done."
                         % (", ".join(self.cfg["allowed_paths"].get(order["type"], [])) or "nothing"))
        return "\n\n---\n\n".join(p for p in parts if p)

    def _heartbeat(self, order, stop):
        """Keep the lease for as long as this worker holds the order: through the session,
        the checks and the push, not only while Claude runs. A database hiccup is retried at
        the next beat. If the order really has gone to someone else, stop the session."""
        db = None
        while not stop.wait(self.cfg["heartbeat_seconds"]):
            try:
                if db is None:
                    db = Coordinator(self.c.path)  # sqlite connections cannot be shared between threads
                db.checkin(self.name, self.role)
                if not db.heartbeat(order["id"], self.name, order["stage"]):
                    self._lease_lost.set()
                    proc = self._proc
                    if proc is not None:
                        proc.kill()
                    break
            except Exception:
                if db is not None:
                    try:
                        db.db.close()
                    except Exception:
                        pass
                db = None
        if db is not None:
            db.db.close()

    # -- scratch -----------------------------------------------------------
    def scratch_dir(self):
        """Where this worker's session puts its temporary files.

        Sessions copy the project to try things out, and Windows never clears its temp
        folder. So each worker gets a folder of its own, emptied around every session:
        beside its clone by default, or under FACTORY_SCRATCH (say, on another drive).
        """
        base = os.environ.get("FACTORY_SCRATCH") or os.path.join(os.path.dirname(self.clone), "_scratch")
        return os.path.join(os.path.abspath(base), self.name)

    def empty_scratch(self):
        """Empty the scratch folder, leaving it in place. Returns its path."""
        path = self.scratch_dir()

        def writable(func, target, _exc):  # git marks its files read-only on Windows
            try:
                os.chmod(target, 0o700)
                func(target)
            except OSError:
                pass

        if os.path.isdir(path):
            shutil.rmtree(path, onerror=writable)
        os.makedirs(path, exist_ok=True)
        return path

    def run_session(self, order):
        """Run one Claude session. Returns (ok, text, cost)."""
        cmd = resolve(list(self.cfg["claude"]) + ["--max-budget-usd", str(self.cfg["max_budget_usd"])])
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITHUB_TOKEN", "FACTORY_APP_ID", "FACTORY_APP_KEY")}
        try:
            scratch = self.empty_scratch()
            env.update(TEMP=scratch, TMP=scratch, TMPDIR=scratch)
        except OSError as e:  # a full or missing drive must not stop the work
            self.log("%s: no scratch folder (%s); the session uses the system's temp folder" % (self.name, e))
        try:
            return self._run_session(order, cmd, env)
        finally:
            try:
                self.empty_scratch()
            except OSError:
                pass

    def _run_session(self, order, cmd, env):
        proc = subprocess.Popen(cmd, cwd=self.clone, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        self._proc = proc  # so that the heartbeat can stop the session if the order is taken away
        try:
            out, err = proc.communicate(self.prompt(order), timeout=self.cfg["session_timeout_minutes"] * 60)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            return False, "session timed out", 0.0
        finally:
            self._proc = None
        if self._lease_lost.is_set():
            return False, "lease lost", 0.0
        try:
            data = json.loads(out)
        except ValueError:
            return False, "session gave no JSON (exit %s): %s" % (proc.returncode, (err or out)[-500:]), 0.0
        cost = float(data.get("total_cost_usd") or data.get("cost_usd") or 0.0)
        if proc.returncode != 0 or data.get("is_error"):
            return False, str(data.get("result", ""))[-500:], cost
        return True, str(data.get("result", "")), cost

    # -- one order, by role --------------------------------------------------
    def work(self, order):
        """Work one claimed order. Returns (result, note, cost)."""
        if self.role == "integrator":
            return self.integrate(order)
        had_branch = self.clean_copy(order["branch"])
        if self.role == "verifier" and not had_branch:
            return "fail", "there is no branch %s to verify" % order["branch"], 0.0
        ok, text, cost = self.run_session(order)
        if not ok:
            self.clean_copy(order["branch"])
            if SIGN_IN_WORDS.search(text):
                # No order can be worked until the owner signs in, so stop the run and say so.
                self.c.set_halt("Claude is signed out on this computer. Run `claude auth login`, "
                                "then start the factory again. No order was blocked.")
                return "retry", "signed out: " + text, cost
            if LIMIT_WORDS.search(text):
                # Not the order's fault: wait for the limit to reset instead of counting a crash.
                self.wait_seconds = limit_wait(text, self.cfg.get("limit_wait_minutes", 10) * 60)
                return "retry", "usage limit: " + text, cost
            return "crash", text, cost
        if self.role != "planner":
            reason = cannot_reason(text)
            if reason and (self.role != "verifier" or re.search(r"^VERDICT:\s*cannot\s*$", text, flags=re.M)):
                self.clean_copy(order["branch"])  # nothing of the attempt is kept
                return "cannot", "%s (%s) says this order cannot be done as written: %s" % (
                    self.name, self.role, reason[-2500:]), cost
        if self.role == "planner":
            outcome = self.finish_plan(text, cost)
            if outcome[0] == "pass":  # the plan has seen them; do not hand them over twice
                self.c.mark_planner_notes(self._note_ids)
            return outcome
        if self.role == "verifier":
            return self.finish_review(order, text, cost)
        return self.finish_make(order, text, cost)

    def finish_make(self, order, text, cost):
        own_ledger = "hub/ledger/order-%d.md" % order["id"]  # written by the factory on an earlier attempt
        files = [f for f in self.changed_files() if f != own_ledger]
        if not files:
            return "fail", "the session changed no files", cost
        bad = self.file_rule_violations(order["type"], files)
        if bad:
            return "fail", "files outside this order's allowed folders: " + ", ".join(bad), cost
        ok, why = self.run_checks()
        if not ok:
            return "fail", why, cost
        self.write_ledger(order)
        self.git("add", "-A")
        code, _ = self.git("diff", "--cached", "--quiet", check=False)
        if code != 0:
            self.git(*self.author(), "commit", "-m", "Order %d: %s" % (order["id"], order["title"]))
        self.git("push", "--force-with-lease", "-u", "origin", order["branch"])
        number = self.gh.ensure_pr(order["branch"], self.cfg["base_branch"],
                                   "Order %d: %s" % (order["id"], order["title"]),
                                   "%s\n\n---\nMaker's report (%s):\n\n%s" % (order["body"], self.name, text[-3000:]))
        return "pass", "pull request #%s" % number, cost

    def write_ledger(self, order):
        """One small file per order, so orders built side by side never conflict."""
        folder = os.path.join(self.clone, "hub", "ledger")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "order-%d.md" % order["id"]), "w", encoding="utf-8", newline="\n") as f:
            f.write("# Order %d: %s\n\n- Type: %s\n- Maker: %s\n\n%s\n" % (
                order["id"], order["title"], order["type"], self.name, order["body"].strip()))

    def finish_review(self, order, text, cost):
        self.git("reset", "--hard")  # a verifier's changes are thrown away
        self.git("clean", "-fd")
        verdicts = re.findall(r"^VERDICT:\s*(pass|fail)\s*$", text, flags=re.M)
        if not verdicts:
            return "crash", "the verifier gave no verdict line", cost
        verdict = verdicts[-1]
        if verdict == "pass":
            ok, why = self.run_checks()  # plain code has the last word
            if not ok:
                verdict, text = "fail", "The verifier passed it, but the checks fail.\n\n" + why
        for_planner = planner_section(text)
        if for_planner:
            self.c.add_planner_note(order["id"], for_planner)
        number = self.gh.find_pr(order["branch"])
        if number:
            self.gh.review(number, "Verifier %s: **%s**\n\n%s" % (self.name, verdict, text[-6000:]))
        return verdict, text[-3000:], cost

    def finish_plan(self, text, cost):
        blocks = re.findall(r"```json\s*(.*?)```", text, flags=re.S)
        try:
            orders = json.loads(blocks[-1])
        except (IndexError, ValueError):
            return "fail", "the plan had no valid json block of orders", cost
        if orders == []:
            return "pass", "no orders: the planner found nothing left to plan in the current stage", cost
        added = []
        for o in orders[:10]:
            if isinstance(o, dict) and o.get("type") != "plan" and o.get("title"):
                try:
                    added.append(self.c.submit(o.get("type", ""), o["title"], o.get("body", "")))
                except ValueError:
                    continue
        if not added:
            return "fail", "the plan held no usable orders", cost
        return "pass", "added orders " + ", ".join(str(i) for i in added), cost

    def integrate(self, order):
        """No AI: bring the branch up to date, run the checks, merge the pull request."""
        if not self.clean_copy(order["branch"]):
            return "fail", "there is no branch %s to merge" % order["branch"], 0.0
        base = self.cfg["base_branch"]
        already, _ = self.git("merge-base", "--is-ancestor", "HEAD", "origin/" + base, check=False)
        if already == 0:
            # Someone merged the pull request by hand. The work is in; there is nothing left to do.
            return "pass", "already merged into %s outside the factory" % base, 0.0
        _, before = self.git("rev-parse", "HEAD")
        code, out = self.git(*self.author(), "merge", "--no-edit", "origin/" + base, check=False)
        if code != 0:
            self.git("merge", "--abort", check=False)
            return "fail", "merge conflict with %s:\n%s" % (base, out[-1000:]), 0.0
        ok, why = self.run_checks()
        if not ok:
            return "fail", "checks fail after merging %s:\n%s" % (base, why), 0.0
        _, after = self.git("rev-parse", "HEAD")
        if before != after:
            self.git("push", "origin", order["branch"])
            return "retry", "branch updated from %s; waiting for its checks before merging" % base, 0.0
        number = self.gh.find_pr(order["branch"])
        if not number:
            return "fail", "no open pull request for %s" % order["branch"], 0.0
        merged, out = self.gh.merge(number)
        if not merged:
            return "retry", "GitHub did not merge #%s yet: %s" % (number, out), 0.0
        return "pass", "merged pull request #%s" % number, 0.0

    def preflight(self):
        """Everything this slot needs, checked before it claims an order. Returns a list of problems."""
        problems = []
        if not os.path.isdir(os.path.join(self.clone, ".git")):
            problems.append("--clone %s is not a clone of the repository" % self.clone)
        needed = ["git", "gh"]
        if self.role != "integrator":
            needed.append(self.cfg["claude"][0])
        if self.role != "planner":
            needed.append(self.cfg["godot"])
        for program in needed:
            if shutil.which(program) is None:
                hint = " (set FACTORY_GODOT to the Godot console executable)" if program == self.cfg["godot"] else ""
                problems.append("cannot find the program %r%s" % (program, hint))
        return problems

    # -- the loop ------------------------------------------------------------
    def step(self):
        """Claim and work one order. Returns the order's new state, or None if the queue had nothing."""
        self.wait_seconds = 0
        self.c.checkin(self.name, self.role)
        mode = self.c.pause_mode()
        if mode == "all" or (mode == "ai" and self.role != "integrator"):
            return None
        order = self.c.claim(self.name, self.role)
        if order is None:
            return None
        self.log("%s: order %d (%s) %s" % (self.name, order["id"], order["type"], order["title"]))
        self._lease_lost, self._proc = threading.Event(), None
        stop = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(order, stop), daemon=True)
        beat.start()
        try:
            result, note, cost = self.work(order)
        except Exception as e:  # a wrapper fault must not cost the order an attempt
            result, note, cost = "crash", "worker error: %s" % e, 0.0
        finally:
            stop.set()
            beat.join(timeout=10)
        try:
            # Passing the stage lets a finished order be reported even if its lease lapsed
            # meanwhile, as long as nobody else has taken it.
            state = self.c.report(order["id"], self.name, result, note, cost, order["stage"])
        except RuntimeError:
            state = "lease lost"
        self.log("%s: order %d %s -> %s. %s" % (self.name, order["id"], result, state, note.splitlines()[0][:150] if note else ""))
        return state

    def loop(self, once=False):
        while True:
            state = self.step()
            if once:
                return state
            if getattr(self, "wait_seconds", 0):
                self.log("%s: waiting %d minutes for the usage limit to reset" % (self.name, self.wait_seconds // 60))
                time.sleep(self.wait_seconds)
            elif state is None or state == "queued":
                time.sleep(self.cfg["idle_seconds"])


def main(argv=None):
    p = argparse.ArgumentParser(description="Factory worker slot")
    p.add_argument("--worker", required=True, help="slot name, such as builder-1")
    p.add_argument("--role", required=True, choices=["planner", "integrator", "verifier", *MAKER_ROLES])
    p.add_argument("--clone", required=True, help="this slot's own clone of the repository")
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--config", default=None)
    p.add_argument("--hidden-checks", default=None, help="folder outside the repository with <order type>.md files")
    p.add_argument("--once", action="store_true")
    a = p.parse_args(argv)
    cfg = load_config(a.config)
    auth = AppAuth.from_env(cfg["repo"])
    print("GitHub sign-in: %s" % ("app %s" % auth.identity()[0] if auth else "the gh login on this PC"))
    worker = Worker(a.worker, a.role, a.clone, cfg, Coordinator(a.db), hidden_checks=a.hidden_checks, auth=auth)
    problems = worker.preflight()
    if problems:
        print("Not starting, because:")
        for problem in problems:
            print("  - " + problem)
        return 1
    try:
        worker.loop(once=a.once)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
