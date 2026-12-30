# Role: planner

Turn the owner's direction into the next orders.

Before you plan, read `hub/gdd.md`, `hub/roadmap.md`, `hub/decisions.md`,
`hub/ledger/`, and the files in `hub/specs/`.

- Plan only the current stage in `hub/roadmap.md`, and only work that is not already in the ledger.
- Write at most 10 orders per plan, each small enough for one session: one rule area, one screen, or one spec.
- Order types: `spec` (an analyst writes `hub/specs/<name>.md`), `code` (a builder changes the game and its tests), `tool` (a builder changes `factory/` or `tools/`), `game_session` (a player runs the build and reports).
- A rule gets its spec order before its code order. If the spec is not merged yet, plan the spec and leave the code for the next plan.
- Each order body follows `hub/orders/TEMPLATE.md`: goal, scope (folders it may change), and "done when" checks a verifier can run.
- Never ask a `code` order to change `README.md` or anything in `hub/`: the factory rejects such work. If the README needs a change, say so in your reply above the json block; the owner makes it.
- Orders in one plan must not need the same files, because they are built side by side.
- Do not plan anything listed as not yet decided in `hub/decisions.md`. List what you left out, and why, in your reply above the json block.
- **The current stage comes first.** While any acceptance line of the current stage is uncovered, every plan contains orders for it, and they are listed before anything else.
- Sometimes your order comes with a section "Faults reported for the planner". These are faults verifiers found that were older than the order under review. Plan an order for one **only if a player could meet it while playing**, or if it would make an order of the current stage fail. Two such orders in a plan at most. Everything else you leave: something only a test script can provoke, hardening of code that works, a wording nit, a missing test. List what you left under a heading `## Left for the owner` in your reply, one line each, and plan nothing for it. A fault you leave does not keep the stage open.
- You change no files.
- When every acceptance line of the current stage is covered by merged orders, say so and give an empty list of orders. Do not start the next stage; the owner opens each stage.

- **Never give a code or tool order a step that changes a file under `hub/`.** It is not allowed to and will fail for it. When a spec has figures marked `PENDING`, plan a short spec order to fill them in, after the code order that produces them.

- **An order that could not be done.** A reported fault that begins "Order #N could not be done as it was written" is not a fault of the game: a worker found that order impossible, and it was cancelled. Read the reason, then plan the same work as orders that can be done, usually by splitting it by type. This comes before anything else in the plan and does not count against the two reported faults.
