#!/usr/bin/env python3
"""Run the whole factory from one window.

Starts every worker slot listed in config.json, shows their output together,
and runs autoplan. When autoplan reaches one of its limits, or you press
Ctrl+C, the workers finish the orders they hold, claim nothing new, and stop.

  python factory/run.py
  python factory/run.py --rounds 3 --budget 15 --hours 2
  python factory/run.py --rounds 0        (no planning: just work the queue, until Ctrl+C)

Each slot gets its own clone under --slots (default: a folder beside this
repository named after it, such as "mygame-slots", so two games never share
clones). Missing clones are made for you. Each worker's output is also
kept in factory/state/logs/.
"""
import argparse
import os
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import update  # noqa: E402
from autoplan import Autoplan  # noqa: E402
from coordinator import Coordinator, DEFAULT_DB  # noqa: E402
from worker import load_config  # noqa: E402

WINDOWS = os.name == "nt"
UNFILLED = "TEMPLATE-NOT-FILLED-IN"
OWNER_DOCS = ("hub/gdd.md", "hub/roadmap.md", "hub/decisions.md")


def unfilled_docs(repo=REPO):
    """The owner's hub documents that are missing or still hold the template's marker line."""
    found = []
    for name in OWNER_DOCS:
        try:
            with open(os.path.join(repo, name), encoding="utf-8") as f:
                if UNFILLED in f.read():
                    found.append(name)
        except OSError:
            found.append(name)
    return found
MAX_RESTARTS = 3


def role_of(slot):
    return slot.rsplit("-", 1)[0]


class Factory:
    def __init__(self, cfg, db=DEFAULT_DB, slots_dir=None, config_path=None, hidden_checks=None,
                 log=print, popen=subprocess.Popen, sleep=time.sleep):
        self.cfg, self.db, self.config_path, self.hidden_checks = cfg, db, config_path, hidden_checks
        self.slots_dir = os.path.abspath(slots_dir or os.path.join(os.path.dirname(REPO), os.path.basename(REPO) + "-slots"))
        self.log, self.popen, self.sleep = log, popen, sleep
        self.repo_dir = REPO
        self.c = Coordinator(db)
        self.procs = {}
        self.restarts = {}
        self.logs_dir = os.path.join(os.path.dirname(os.path.abspath(db)), "logs")
        self._print_lock = threading.Lock()

    # -- slots -----------------------------------------------------------
    def ensure_slots(self):
        """Make a clone for every slot that does not have one yet."""
        os.makedirs(self.slots_dir, exist_ok=True)
        url = None
        for slot in self.cfg["slots"]:
            path = os.path.join(self.slots_dir, slot)
            if os.path.isdir(os.path.join(path, ".git")):
                continue
            if url is None:
                url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=REPO, check=True,
                                     stdout=subprocess.PIPE, text=True).stdout.strip()
            self.log("Making a clone for %s ..." % slot)
            subprocess.run(["git", "clone", "--quiet", url, path], check=True)

    # -- workers ---------------------------------------------------------
    def command(self, slot):
        cmd = [sys.executable, "-u", os.path.join(HERE, "worker.py"), "--worker", slot, "--role", role_of(slot),
               "--clone", os.path.join(self.slots_dir, slot), "--db", self.db]
        if self.config_path:
            cmd += ["--config", self.config_path]
        if self.hidden_checks and role_of(slot) == "verifier":
            cmd += ["--hidden-checks", self.hidden_checks]
        return cmd

    def start(self, slot):
        # Its own process group, so Ctrl+C reaches only this launcher and the stop can be orderly.
        extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
        proc = self.popen(self.command(slot), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace", **extra)
        self.procs[slot] = proc
        threading.Thread(target=self._pump, args=(slot, proc), daemon=True).start()

    def _pump(self, slot, proc):
        os.makedirs(self.logs_dir, exist_ok=True)
        with open(os.path.join(self.logs_dir, slot + ".log"), "a", encoding="utf-8") as f:
            for line in proc.stdout:
                line = line.rstrip()
                f.write(line + "\n")
                f.flush()
                if line.startswith("GitHub sign-in:"):
                    continue  # the same line from every worker
                with self._print_lock:
                    self.log(line if line.startswith(slot + ":") else "%s: %s" % (slot, line))

    def start_all(self):
        for slot in self.cfg["slots"]:
            self.start(slot)
        self.sleep(4)
        dead = [s for s, p in self.procs.items() if p.poll() is not None]
        if dead:
            self.log("These workers stopped straight away: %s. Their messages are above." % ", ".join(dead))
            return False
        self.log("Running: %s." % ", ".join(self.cfg["slots"]))
        return True

    def check_workers(self):
        """Restart a worker that has died, a few times at most."""
        for slot, proc in list(self.procs.items()):
            if proc.poll() is None:
                continue
            count = self.restarts.get(slot, 0)
            if count >= MAX_RESTARTS:
                if count == MAX_RESTARTS:
                    self.restarts[slot] = count + 1
                    self.log("WARNING: %s keeps stopping and will not be restarted again. See factory/state/logs/%s.log"
                             % (slot, slot))
                continue
            self.restarts[slot] = count + 1
            self.log("WARNING: %s stopped (exit %s). Restarting it." % (slot, proc.returncode))
            self.start(slot)

    def kill(self, proc):
        if proc.poll() is not None:
            return
        try:
            if WINDOWS:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.kill()

    def running_orders(self):
        return [o for o in self.c.list() if o["state"] == "running"]

    def stop(self, drain_seconds=600):
        """Stop in an orderly way. AI workers claim nothing new and finish what they hold.
        The integrator, which costs nothing, goes on merging work that has passed review,
        for ten minutes at most. Ctrl+C here stops everything at once."""
        self.c.set_paused("ai")
        try:
            held, to_merge = self.running_orders(), self.c.queued_for("integrator")
            if held or to_merge:
                self.log("Stopping. Finishing %d order%s in progress and merging %d that passed review. "
                         "Press Ctrl+C to stop now." % (len(held), "" if len(held) == 1 else "s", len(to_merge)))
            waited = 0
            while (self.running_orders() or self.c.queued_for("integrator")) \
                    and any(p.poll() is None for p in self.procs.values()) and waited < drain_seconds:
                self.sleep(5)
                waited += 5
            if self.c.queued_for("integrator"):
                self.log("Some reviewed work is still waiting to merge; the next run will merge it.")
        except KeyboardInterrupt:
            self.log("Stopping now. Orders in progress go back to the queue in about five minutes.")
        finally:
            for proc in self.procs.values():
                self.kill(proc)
            self.c.set_paused(False)

    # -- the run ---------------------------------------------------------
    def run(self, rounds, budget, hours, poll_seconds=30):
        def interrupt(signum, frame):  # closing or ending the launcher stops the workers too
            raise KeyboardInterrupt
        for name in ("SIGTERM", "SIGBREAK"):
            if hasattr(signal, name) and threading.current_thread() is threading.main_thread():
                signal.signal(getattr(signal, name), interrupt)
        todo = unfilled_docs(self.repo_dir) if rounds > 0 else []
        if todo:  # a planner reading an empty template would spend money planning nothing useful
            self.log("Not starting, because the game has not been described yet. Write %s, remove the "
                     "line containing %s from each, and merge them into the base branch."
                     % (", ".join(todo), UNFILLED))
            return 1
        self.c.set_paused(False)
        self.c.set_halt("")  # a reason left by the last run has been read by now
        self.ensure_slots()
        if not self.start_all():
            self.stop()
            return 1
        auto = Autoplan(self.c, rounds, budget, hours, log=self.log)
        if rounds > 0:
            self.log("Autoplan: up to %d rounds, $%.2f, %g hours. Press Ctrl+C to stop sooner." % (rounds, budget, hours))
        else:
            self.log("No planning rounds: working the queue until you press Ctrl+C.")
        reason = None
        try:
            while reason is None:
                self.check_workers()
                if rounds > 0:
                    reason = auto.step()
                else:
                    auto.warn_about_missing_workers()
                    reason = self.c.halt_reason() or None
                if reason is None:
                    self.sleep(poll_seconds)
        except KeyboardInterrupt:
            reason = "you pressed Ctrl+C"
        self.stop()
        self.log(auto.summary(reason))
        return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Run every worker and autoplan from one window")
    p.add_argument("--rounds", type=int, default=3, help="plan orders to submit before stopping; 0 for none (default 3)")
    p.add_argument("--budget", type=float, default=20.0, help="dollars the new orders may cost (default 20)")
    p.add_argument("--hours", type=float, default=3.0, help="hours to run before stopping (default 3)")
    p.add_argument("--slots", default=None, help="folder holding one clone per worker (default: ../<this folder's name>-slots)")
    p.add_argument("--hidden-checks", default=None, help="folder of extra checks shown only to verifiers")
    p.add_argument("--db", default=DEFAULT_DB)
    p.add_argument("--config", default=None)
    a = p.parse_args(argv)
    factory = Factory(load_config(a.config), a.db, a.slots, a.config, a.hidden_checks)
    behind = update.behind_line(REPO)  # one short fetch of the template; silent when it cannot be reached
    if behind:
        factory.log(behind)
    return factory.run(a.rounds, a.budget, a.hours)


if __name__ == "__main__":
    sys.exit(main())
