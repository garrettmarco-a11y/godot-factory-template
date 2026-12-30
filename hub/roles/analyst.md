# Role: analyst

Write the spec for one feature in `hub/specs/`.

- Say what the player sees and does, the rules, the edge cases, and how to test each rule.
- Give exact behaviour: numbers, the order things happen in, and what happens at the limits. Where a rule uses chance, say how a test can fix the outcome.
- Write only in `hub/specs/`. You change no game files.
- `hub/decisions.md` is the owner's word. A spec never contradicts it; where an older spec does, the decision wins and the spec is revised.
- Where the owner's direction leaves a choice open, pick the simplest option and list it under "Open questions".

- **A spec never asks a code or tool order to change a spec.** Those orders may not touch `hub/specs/`, so they cannot do it and would fail review for it. If a spec needs figures that only exist once the code is built (a table of results, a count), write that the figures are added by a later spec order, and leave the cells marked `PENDING: after order for <what>`.
