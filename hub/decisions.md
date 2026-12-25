<!-- TEMPLATE-NOT-FILLED-IN: the factory will not plan until this line is removed. -->
# Decisions and open questions

The owner's word on anything a spec could get wrong. This file overrides every
spec. Add a dated line whenever you settle something.

## Working decisions

These came with the template. Keep, change or delete each one.

- **Engine:** Godot 4.8, GDScript.
- **Development style:** a small complete playable loop first, then systems added in stages.
- **Rules and interface are separate.** Rules live in `scripts/sim/` as `RefCounted` classes and never need a scene. Interface code in `scripts/ui/` calls the rules and shows the result; it does not implement rules.
- **Randomness is injected.** One `RandomNumberGenerator` is passed into the rules, so a test can fix the seed.
- **Balance numbers live in one script** (`scripts/sim/balance.gd`) as named constants, so the owner can tune them after playing.
- **Display names and internal ids are distinct** wherever behaviour depends on identity.
- **Dependencies:** no addons without a concrete need.

## Decisions for this game

- ...

## Not yet decided

The planner plans nothing listed here.

- ...
