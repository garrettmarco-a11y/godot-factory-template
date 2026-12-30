#!/usr/bin/env python3
"""Autoplan: submit the next plan order when the queue runs empty, within limits.

It runs no AI and does no work itself. It watches the queue, and each time every
order is finished it asks the planner for the next round. It stops on its own,
so the factory never runs long without the owner looking in:

  - after --rounds plan orders (default 3)
  - when the orders since it started have cost --budget dollars (default 20)
  - after --hours hours (default 3)
  - when an order is blocked
  - when the planner says nothing is left to plan in the current stage

When it stops, the workers finish what they hold and then sit idle.

  python factory/autoplan.py
  python factory/autoplan.py --rounds 2 --budget 10 --hours 1.5
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from coordinator import Coordinator, DEFAULT_DB  # noqa: E402

TITLE = "Plan the next orders (autoplan round %d)"
BODY = ("Plan the next orders for the current stage in hub/roadmap.md, building on what is in "
        "hub/ledger/. If every acceptance line of the stage is met, give an empty list.")


class Autoplan:
    def __init__(self, coordinator, rounds=3, budget=20.0, hours=3.0, now=time.time, log=print):
        self.c, self.rounds, self.budget, self.hours, self.now, self.log = coordinator, rounds, budget, hours, now, log
        self.started = now()
        orders = coordinator.list()
        self.first_new_id = max([o["id"] for o in orders], default=0) + 1
        self.cost_before = sum(o["cost_usd"] for o in orders)
        self.submitted = []
        self._warned = {}

    def warn_about_missing_workers(self):
        """Say so when orders wait for a role that no running worker covers."""
        waiting = self.c.waiting_roles()
        active = self.c.active_roles()
        for role, count in sorted(waiting.items()):
            if role in active or self.now() - self._warned.get(role, -1e9) < 600:
                continue
            self._warned[role] = self.now()
            article = "an" if role[0] in "aeiou" else "a"
            self.log("WARNING: %d order%s waiting for %s %s, and no %s worker is running." % (
                count, " is" if count == 1 else "s are", article, role, role))

    def spent(self):
        return sum(o["cost_usd"] for o in self.c.list()) - self.cost_before

    def step(self):
        """Look at the queue once. Returns a reason to stop, or None to keep going."""
        orders = self.c.list()
        halt = self.c.halt_reason()
        if halt:
            return halt
        blocked = [o for o in orders if o["state"] == "blocked"]
        if blocked:
            reason = " ".join(blocked[0]["note"].split())[:200] or "no reason recorded"
            return ("order %d is blocked: %s\n  Why: %s\n  To release it: python factory/coordinator.py unblock --order %d"
                    "\n  To drop it: python factory/coordinator.py cancel --order %d" % (
                        blocked[0]["id"], blocked[0]["title"], reason, blocked[0]["id"], blocked[0]["id"]))
        if self.spent() >= self.budget:
            return "the budget of $%.2f is used up ($%.2f spent)" % (self.budget, self.spent())
        if self.now() - self.started >= self.hours * 3600:
            return "the time limit of %g hours is up" % self.hours
        if any(o["state"] in ("queued", "running") for o in orders):
            self.warn_about_missing_workers()
            return None  # work in progress; nothing to do yet
        if self.submitted:
            last = next(o for o in orders if o["id"] == self.submitted[-1])
            if last["note"].startswith("no orders"):
                return "the planner found nothing left to plan in the current stage"
        if len(self.submitted) >= self.rounds:
            return "all %d planning rounds are finished" % self.rounds
        round_number = len(self.submitted) + 1
        order_id = self.c.submit("plan", TITLE % round_number, BODY)
        self.submitted.append(order_id)
        self.log("Round %d of %d: submitted plan order %d. Spent so far: $%.2f." % (
            round_number, self.rounds, order_id, self.spent()))
        return None

    def summary(self, reason):
        new = [o for o in self.c.list() if o["id"] >= self.first_new_id]
        done = sum(1 for o in new if o["state"] == "done")
        lines = ["", "Autoplan stopped: %s" % (reason if "\n" in reason else reason + "."),
                 "Since it started: %d orders, %d done, $%.2f spent, %d planning rounds." % (
                     len(new), done, self.spent(), len(self.submitted))]
        unfinished = [o for o in new if o["state"] not in ("done", "cancelled")]
        for o in unfinished:
            lines.append("  still %s: order %d, %s" % (o["state"], o["id"], o["title"]))
        lines.append("Check the merged work, then run it again to continue.")
        return "\n".join(lines)

    def run(self, poll_seconds=30, sleep=time.sleep):
        self.log("Autoplan: up to %d rounds, $%.2f, %g hours. Press Ctrl+C to stop sooner." % (
            self.rounds, self.budget, self.hours))
        while True:
            reason = self.step()
            if reason:
                self.log(self.summary(reason))
                return reason
            sleep(poll_seconds)


def main(argv=None):
    p = argparse.ArgumentParser(description="Submit plan orders when the queue runs empty, within limits")
    p.add_argument("--rounds", type=int, default=3, help="plan orders to submit before stopping (default 3)")
    p.add_argument("--budget", type=float, default=20.0, help="dollars the new orders may cost (default 20)")
    p.add_argument("--hours", type=float, default=3.0, help="hours to run before stopping (default 3)")
    p.add_argument("--db", default=DEFAULT_DB)
    a = p.parse_args(argv)
    auto = Autoplan(Coordinator(a.db), a.rounds, a.budget, a.hours)
    try:
        auto.run()
    except KeyboardInterrupt:
        print(auto.summary("you pressed Ctrl+C"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
