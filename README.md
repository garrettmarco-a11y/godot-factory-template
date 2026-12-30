# Godot factory template

A starting point for a Godot 4.8 game that is built by a "development factory":
AI workers take orders from a queue, other AI workers try to prove each result
wrong, and plain code decides what gets merged. You write the design and open
each stage; the factory plans, builds, reviews and merges the orders.

The game here is a placeholder (a `Counter` script, one scene, three tests) so
that the checks have something to run. The first stage of your game removes it.

## Starting a new game

1. **Create the repository.** On this template's GitHub page choose
   "Use this template" > "Create a new repository", and tick
   "Include all branches" so the new repository gets `factory/main` as well as
   `main`.
2. **Connect the two branches.** GitHub gives each branch of the new repository
   its own first commit, and refuses pull requests between branches that share no
   history. On the factory PC, before importing the rules:
   ```
   git clone https://github.com/<you>/<game>.git
   cd <game>
   git checkout factory/main
   git merge --allow-unrelated-histories -m "Connect main and factory/main" origin/main
   git push
   ```
   No files change. Do it before step 3, because the rules block direct pushes.
3. **Import the branch rules.** In the new repository: Settings > Rules >
   Rulesets > New ruleset > Import a ruleset, once for each file in
   `.github/rulesets/`.
4. **Let the factory's GitHub App in.** Open the app's settings > Install App >
   the gear beside your account, and add the new repository under
   "Only select repositories". The app, its ID and its key file are the same for
   every game, so the `FACTORY_APP_ID` and `FACTORY_APP_KEY` environment
   variables on the factory PC do not change.
5. **Check the sign-in** from inside the clone:
   ```
   python factory/app_token.py
   ```
   The factory works on the repository the clone came from; there is nothing to
   edit in `factory/config.json` unless the app has a different name (`git_user`
   and `git_email`).
6. **Describe the game.** Write `hub/gdd.md`, `hub/roadmap.md` and
   `hub/decisions.md`, delete the `TEMPLATE-NOT-FILLED-IN` line at the top of
   each, set the game's name in `project.godot`, and get the change into
   `factory/main` by pull request. The launcher refuses to plan until this is
   done, so an empty template never costs anything.
7. **Run it** from `factory/main`, after a `git pull` to fetch the documents:
   `python factory/run.py --rounds 3 --budget 15 --hours 2`

## Branches

- `main`: the owner's branch. Only the owner merges here, by pull request.
- `factory/main`: where accepted orders land. Only the integrator merges here.
  The owner promotes it to `main` by pull request after playing the build.
- `order/<id>`: one branch and one pull request per order. Leave these to the
  factory: an order merged by hand confuses the queue.

## Checks

The same commands run on a worker and in GitHub Actions (`.github/workflows/checks.yml`):

```
godot --headless --import
godot --headless -s tests/run_tests.gd
python3 -m unittest discover -s factory -p "test_*.py"
```

Tests live in `tests/test_*.gd`. Each method named `test_*` returns `""` to
pass or a message to fail.

## Layout

- `scenes/`, `scripts/`: the game.
- `tests/`: Godot tests and the headless runner.
- `hub/`: what a new AI session reads to start cold: design, roadmap, decisions, role rules, specs, ledger.
- `factory/`: the order queue, the worker wrapper and the launcher. Its state in `factory/state/` is local and not committed.

## Running the factory

See `factory/README.md`: what the factory PC needs, how to start a run, and how a
game takes a newer version of the factory from this template.
