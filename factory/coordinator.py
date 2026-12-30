#!/usr/bin/env python3
"""Factory coordinator: one order queue in SQLite.

Plain code, no AI. Workers call it to claim an order, send heartbeats while
they work, and report the result. State lives in factory/state/queue.db,
which is local to the PC that runs the factory and is not committed.

Usage:
  python factory/coordinator.py submit --type code --title "..." --body "..."
  python factory/coordinator.py claim --worker builder-1 --role builder
  python factory/coordinator.py heartbeat --order 1 --worker builder-1
  python factory/coordinator.py report --order 1 --worker builder-1 --result pass
  python factory/coordinator.py unblock --order 1 --note "..."
  python factory/coordinator.py cancel --order 1
  python factory/coordinator.py list
"""
import argparse
import json
import os
import sqlite3
import sys
import time

LEASE_SECONDS = 5 * 60
MAX_ATTEMPTS = 3
MAX_CRASHES = 5  # crashes in a row on one order before it is blocked
DEFAULT_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "queue.db")

# The stages each order type passes through, and the role that works each one.
PIPELINES = {
    "plan": ["planner"],
    "spec": ["analyst", "verifier", "integrator"],
    "code": ["builder", "verifier", "integrator"],
    "tool": ["builder", "verifier", "integrator"],
    "game_session": ["player", "verifier", "integrator"],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'queued',
    stage INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    worker TEXT,
    lease_until REAL,
    cost_usd REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workers (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    at REAL NOT NULL,
    worker TEXT,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS planner_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    at REAL NOT NULL,
    text TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0
);
"""


class Coordinator:
    def __init__(self, path=DEFAULT_DB, now=time.time):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(orders)")}
        if "crashes" not in columns:  # queues made before crash counting
            self.db.execute("ALTER TABLE orders ADD COLUMN crashes INTEGER NOT NULL DEFAULT 0")
        self.now = now

    # -- helpers ---------------------------------------------------------
    def _event(self, order_id, worker, kind, detail=""):
        self.db.execute(
            "INSERT INTO events (order_id, at, worker, kind, detail) VALUES (?,?,?,?,?)",
            (order_id, self.now(), worker, kind, detail),
        )

    def _get(self, order_id):
        row = self.db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if row is None:
            raise KeyError("no order %s" % order_id)
        return row

    def _expire_leases(self):
        """A lost lease puts the order back in the queue without costing an attempt."""
        rows = self.db.execute(
            "SELECT id, worker FROM orders WHERE state='running' AND lease_until < ?",
            (self.now(),),
        ).fetchall()
        for row in rows:
            self.db.execute(
                "UPDATE orders SET state='queued', worker=NULL, lease_until=NULL, updated_at=? WHERE id=?",
                (self.now(), row["id"]),
            )
            self._event(row["id"], row["worker"], "lease_lost")

    # -- workers and pausing ---------------------------------------------
    def checkin(self, worker, role):
        """A worker says it is alive. Lets autoplan notice a role nobody is covering."""
        self.db.execute(
            "INSERT INTO workers (name, role, last_seen) VALUES (?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET role=excluded.role, last_seen=excluded.last_seen",
            (worker, role, self.now()),
        )

    def active_roles(self, within_seconds=180):
        rows = self.db.execute("SELECT DISTINCT role FROM workers WHERE last_seen >= ?",
                               (self.now() - within_seconds,))
        return {r["role"] for r in rows}

    def _pause_file(self):
        return None if self.path == ":memory:" else os.path.join(os.path.dirname(os.path.abspath(self.path)), "PAUSE")

    def pause_mode(self):
        """"" when running; "all" when no worker may claim; "ai" when only the integrator may,
        so that work which has already passed review still gets merged."""
        f = self._pause_file()
        if f is None:
            return getattr(self, "_paused", "")
        if not os.path.exists(f):
            return ""
        with open(f, encoding="utf-8") as fh:
            return fh.read().strip() or "all"

    def _halt_file(self):
        return None if self.path == ":memory:" else os.path.join(os.path.dirname(os.path.abspath(self.path)), "HALT")

    def halt_reason(self):
        """Why the whole run must stop until the owner has done something, or "". Set by a
        worker that found a fault no order can be blamed for, such as Claude being signed out."""
        f = self._halt_file()
        if f is None:
            return getattr(self, "_halt", "")
        if not os.path.exists(f):
            return ""
        with open(f, encoding="utf-8") as fh:
            return fh.read().strip()

    def set_halt(self, reason):
        """A reason to stop the run, or "" to clear it."""
        f = self._halt_file()
        if f is None:
            self._halt = reason
        elif reason:
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(reason)
        elif os.path.exists(f):
            os.remove(f)

    def paused(self):
        """While paused, workers finish what they hold and claim nothing new."""
        return self.pause_mode() != ""

    def set_paused(self, value):
        """False to run, True to pause every worker, "ai" to pause all but the integrator."""
        mode = "" if not value else ("ai" if value == "ai" else "all")
        f = self._pause_file()
        if f is None:
            self._paused = mode
        elif mode:
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(mode)
        elif os.path.exists(f):
            os.remove(f)

    def queued_for(self, role):
        """Queued orders whose next stage belongs to this role."""
        self._expire_leases()
        return [dict(o) for o in self.db.execute("SELECT * FROM orders WHERE state='queued' ORDER BY id")
                if PIPELINES[o["type"]][o["stage"]] == role]

    def waiting_roles(self, waited_seconds=120):
        """Roles that queued orders have been waiting on for a while, with how many orders each."""
        self._expire_leases()
        waiting = {}
        for o in self.db.execute("SELECT * FROM orders WHERE state='queued' AND updated_at <= ?",
                                 (self.now() - waited_seconds,)):
            role = PIPELINES[o["type"]][o["stage"]]
            waiting[role] = waiting.get(role, 0) + 1
        return waiting

    # -- operations ------------------------------------------------------
    def submit(self, type, title, body=""):
        if type not in PIPELINES:
            raise ValueError("unknown order type %r (known: %s)" % (type, ", ".join(PIPELINES)))
        t = self.now()
        cur = self.db.execute(
            "INSERT INTO orders (type, title, body, created_at, updated_at) VALUES (?,?,?,?,?)",
            (type, title, body, t, t),
        )
        order_id = cur.lastrowid
        self.db.execute("UPDATE orders SET branch=? WHERE id=?", ("order/%d" % order_id, order_id))
        self._event(order_id, None, "submitted")
        return order_id

    def claim(self, worker, role):
        """Give the oldest queued order whose current stage needs this role, or None."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._expire_leases()
            rows = self.db.execute("SELECT * FROM orders WHERE state='queued' ORDER BY id").fetchall()
            for row in rows:
                if PIPELINES[row["type"]][row["stage"]] != role:
                    continue
                self.db.execute(
                    "UPDATE orders SET state='running', worker=?, lease_until=?, updated_at=? WHERE id=?",
                    (worker, self.now() + LEASE_SECONDS, self.now(), row["id"]),
                )
                self._event(row["id"], worker, "claimed", role)
                self.db.execute("COMMIT")
                return dict(self._get(row["id"]))
            self.db.execute("COMMIT")
            return None
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def _still_theirs(self, row, worker, stage):
        """True if this worker holds the order, or held it, lost the lease, and nobody has
        taken it since. A lapsed lease alone must not throw finished work away."""
        if row["state"] == "running" and row["worker"] == worker:
            return True
        return stage is not None and row["state"] == "queued" and row["stage"] == stage

    def heartbeat(self, order_id, worker, stage=None):
        """Extend the lease. False means another worker has the order, or it is no longer
        waiting at the stage this worker was given, and the worker must stop. Pass the
        stage the order was claimed at so that a lapsed lease can be taken back."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self._get(order_id)
            if not self._still_theirs(row, worker, stage):
                self.db.execute("COMMIT")
                return False
            if row["state"] != "running":
                self._event(order_id, worker, "lease_retaken")
            self.db.execute(
                "UPDATE orders SET state='running', worker=?, lease_until=?, updated_at=? WHERE id=?",
                (worker, self.now() + LEASE_SECONDS, self.now(), order_id),
            )
            self.db.execute("COMMIT")
            return True
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def report(self, order_id, worker, result, note="", cost_usd=0.0, stage=None):
        """result: pass, fail (costs an attempt), crash (costs no attempt, but five in a
        row block the order), retry (not ready yet; try again later) or cannot (the order
        cannot be done as it is written: it is cancelled and the planner is told why)."""
        if result not in ("pass", "fail", "crash", "retry", "cannot"):
            raise ValueError("result must be pass, fail, crash, retry or cannot")
        row = self._get(order_id)
        if not self._still_theirs(row, worker, stage):
            raise RuntimeError("order %s is not held by %s" % (order_id, worker))
        stages = PIPELINES[row["type"]]
        state, stage, failures = "queued", row["stage"], row["failures"]
        crashes = row["crashes"] + 1 if result == "crash" else 0 if result in ("pass", "fail") else row["crashes"]
        if crashes >= MAX_CRASHES:
            state = "blocked"
            note = "crashed %d times in a row. Last: %s" % (crashes, note)
        if result == "cannot":
            # No attempt can finish it, so none is spent. The planner reads why, once, and
            # plans work that can be done in its place.
            state = "cancelled"
            self.add_planner_note(order_id, "Order #%d could not be done as it was written, and was "
                                  "cancelled. Plan work that can be done in its place.\n\n%s" % (order_id, note))
        elif result == "pass":
            if stage + 1 >= len(stages):
                state = "done"
            else:
                stage += 1
        elif result == "fail":
            failures += 1
            stage = 0  # back to the maker, with the reasons in the note
            if failures >= MAX_ATTEMPTS:
                state = "blocked"
        self.db.execute(
            "UPDATE orders SET state=?, stage=?, failures=?, crashes=?, worker=NULL, lease_until=NULL,"
            " cost_usd=cost_usd+?, note=?, updated_at=? WHERE id=?",
            (state, stage, failures, crashes, cost_usd, note, self.now(), order_id),
        )
        self._event(order_id, worker, result, note)
        return state

    def unblock(self, order_id, note=""):
        row = self._get(order_id)
        if row["state"] != "blocked":
            raise RuntimeError("order %s is not blocked" % order_id)
        self.db.execute(
            "UPDATE orders SET state='queued', failures=0, crashes=0, note=?, updated_at=? WHERE id=?",
            (note, self.now(), order_id),
        )
        self._event(order_id, None, "unblocked", note)

    def cancel(self, order_id):
        row = self._get(order_id)
        if row["state"] == "done":
            raise RuntimeError("order %s is already done" % order_id)
        self.db.execute(
            "UPDATE orders SET state='cancelled', worker=NULL, lease_until=NULL, updated_at=? WHERE id=?",
            (self.now(), order_id),
        )
        self._event(order_id, None, "cancelled")

    def add_planner_note(self, order_id, text):
        """Keep something a verifier found that is not this order's fault, for the next plan."""
        self.db.execute("INSERT INTO planner_notes (order_id, at, text) VALUES (?,?,?)",
                        (order_id, self.now(), text))

    def planner_notes(self):
        """Notes no plan has acted on yet, oldest first, each with its order's title."""
        return [dict(r) for r in self.db.execute(
            "SELECT n.id, n.order_id, n.text, o.title FROM planner_notes n "
            "LEFT JOIN orders o ON o.id = n.order_id WHERE n.delivered = 0 ORDER BY n.id")]

    def mark_planner_notes(self, ids):
        for note_id in ids:
            self.db.execute("UPDATE planner_notes SET delivered = 1 WHERE id = ?", (note_id,))

    def list(self):
        self._expire_leases()
        return [dict(r) for r in self.db.execute("SELECT * FROM orders ORDER BY id")]


def main(argv=None):
    p = argparse.ArgumentParser(description="Factory order queue")
    p.add_argument("--db", default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("--type", required=True, choices=sorted(PIPELINES))
    s.add_argument("--title", required=True)
    s.add_argument("--body", default="")
    s = sub.add_parser("claim")
    s.add_argument("--worker", required=True)
    s.add_argument("--role", required=True)
    s = sub.add_parser("heartbeat")
    s.add_argument("--order", type=int, required=True)
    s.add_argument("--worker", required=True)
    s = sub.add_parser("report")
    s.add_argument("--order", type=int, required=True)
    s.add_argument("--worker", required=True)
    s.add_argument("--result", required=True, choices=["pass", "fail", "crash", "retry", "cannot"])
    s.add_argument("--note", default="")
    s.add_argument("--cost", type=float, default=0.0)
    s = sub.add_parser("unblock")
    s.add_argument("--order", type=int, required=True)
    s.add_argument("--note", default="")
    s = sub.add_parser("cancel")
    s.add_argument("--order", type=int, required=True)
    sub.add_parser("list")
    a = p.parse_args(argv)

    c = Coordinator(a.db)
    if a.cmd == "submit":
        print(json.dumps({"order": c.submit(a.type, a.title, a.body)}))
    elif a.cmd == "claim":
        print(json.dumps(c.claim(a.worker, a.role)))
    elif a.cmd == "heartbeat":
        ok = c.heartbeat(a.order, a.worker)
        print(json.dumps({"lease": ok}))
        return 0 if ok else 2
    elif a.cmd == "report":
        print(json.dumps({"state": c.report(a.order, a.worker, a.result, a.note, a.cost)}))
    elif a.cmd == "unblock":
        c.unblock(a.order, a.note)
    elif a.cmd == "cancel":
        c.cancel(a.order)
    elif a.cmd == "list":
        for o in c.list():
            stage = PIPELINES[o["type"]][o["stage"]]
            print("%4d  %-9s %-12s %-10s fails=%d  $%.2f  %s" % (
                o["id"], o["state"], o["type"], stage, o["failures"], o["cost_usd"], o["title"]))
            if o["state"] == "blocked":
                print("      why: %s" % (" ".join(o["note"].split())[:200] or "no reason recorded"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
