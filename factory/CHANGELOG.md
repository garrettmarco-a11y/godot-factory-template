# Changes to the factory

Newest first. Each version is one number in `factory/VERSION`. A game takes a
version with `python factory/update.py --branch` (see `factory/README.md`).

## 2 (2026-12-30)

Everything learned while building The Dark Forest, and the update itself.

- **Updates.** `factory/MANIFEST` lists the factory's files, `factory/update.py` takes them from the template, and the launcher says when the template is ahead.
- **Rules for one game** go in `hub/roles/local/<role>.md`, which a worker reads after the shared role file. An update leaves them alone.
- **Usage limits.** A worker reads the reset time from Claude's message and waits until then. No order is blocked or charged an attempt.
- **Sign-in.** When Claude is signed out the whole run stops with one line saying to run `claude auth login`. No order is blocked.
- **An order that cannot be done.** A reply ending in a `CANNOT:` line cancels the order without spending an attempt and tells the planner why.
- **Each type of order is told which folders it may change,** and the planner is told the same for the orders it writes.
- **Temporary files.** Each worker has a scratch folder that is emptied before and after every session (`FACTORY_SCRATCH` moves it).
- **Certificates.** The sign-in to GitHub falls back to certifi's certificate list when the PC's own store has an expired one. The check is never skipped.
- **Planner:** the current stage comes first; at most two older faults in a plan, and only ones a player could meet; a cancelled order is planned again in a form that can be done; never a `hub/` step in a code or tool order.
- **Analyst:** a spec never asks a code or tool order to change a spec; figures that exist only after the build are marked `PENDING` for a later spec order.
- **Verifier:** an order fails only for what it did or was asked to do; older faults go under `## For the planner`; no failing an order for a file its type may not touch; `VERDICT: cannot` for an impossible order.
- **Godot's `.import` files** beside an asset no longer break the file rules.
- Already in the template before this version: a repair is judged by what its own branch changed, the worker test runs under Git's strict bare-repository setting, and the planner never asks a code order to change `README.md`.
- The running instructions moved from the main `README.md` to `factory/README.md`.

## 1 (2026-12-25)

The template as it was first made from the factorytester repository.
