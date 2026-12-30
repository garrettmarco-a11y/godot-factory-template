# Project hub

Read this first. Everything a session needs to start cold is in this folder.

- `roles/<role>.md`: the rules for your role. Read yours before anything else.
- `gdd.md`: the game design. `roadmap.md`: the stages and which one is current. `decisions.md`: what is settled and what is open. The owner writes these three.
- `specs/`: what the game should do. A spec is the authority for a code order.
- `ledger/`: one file per finished order, written by the factory.
- `orders/TEMPLATE.md`: the shape of an order.

Rules for every role:

1. Work only on the order you were given.
2. If something is unclear, take the safest default, finish, and file the question in your report. Do not stop to ask.
3. Never push to `main` or `factory/main`. Makers push only to their order's branch.
4. Before reporting, run the checks in the top-level README and include their output.

## When an order cannot be done

Sometimes no attempt can finish an order as it is written: it needs a file your type of order may not change, an input that is not in the repository, or two of its demands exclude each other. Do not work around it and do not hand in part of it. End your reply with a line starting `CANNOT:` that gives the reason and says what the order should have said. The factory cancels the order without spending an attempt and gives your reason to the planner, who plans work that can be done. A hard order is not one that cannot be done.
