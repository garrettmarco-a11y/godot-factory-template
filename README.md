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

Everything below runs on the PC that hosts the factory. It needs Python 3 with
the `cryptography` package, git, the `gh` CLI, Claude Code (`claude`), and
Godot 4.8. Set `FACTORY_GODOT` to the Godot console executable if `godot` is
not on the PATH. Settings are in `factory/config.json`.

The factory signs in to GitHub as a GitHub App that has these repository
permissions: Contents, Pull requests and Issues (read and write), Checks and
Metadata (read). Set two environment variables, then check them:

```
FACTORY_APP_ID=<the App ID from the app's General settings page>
FACTORY_APP_KEY=<path to the app's private key .pem, outside the repository>
python factory/app_token.py
```

The worker gives the app's token to git and `gh` only. The Claude session is
started without it, so a session cannot push or merge.

### One window

```
python factory/run.py --rounds 3 --budget 15 --hours 2
```

This starts every worker slot listed in `factory/config.json` (a planner, an
analyst, a builder, a verifier and an integrator), shows their output together,
and runs autoplan: each time the queue runs empty it asks the planner for the
next round. Each slot works in its own clone, in a folder beside this one named
after it (`<game>-slots`), so two games on one PC never share clones; missing
clones are made for you.

It stops by itself after the given number of planning rounds, dollars or hours,
when an order is blocked, or when the planner finds nothing left in the current
stage. On stopping, or when you press Ctrl+C, the workers finish the orders they
hold, claim nothing new, and exit, and a summary is printed. The integrator,
which runs no AI and costs nothing, first merges any work that has already
passed review, for up to ten minutes. Press Ctrl+C a second time to stop at
once; orders in progress return to the queue.

The dollar figure is Claude Code's own estimate at list prices. On a
subscription sign-in nothing is billed per run; the work draws on the plan's
usage limits, which two factories running at once share.

- `--rounds 0` plans nothing and just works the queue until Ctrl+C.
- `--hidden-checks <folder>` gives verifiers extra checks, kept outside the
  repository as `code.md`, `spec.md` and so on, that makers never see.
- Each worker's full output is kept in `factory/state/logs/`.
- A worker that dies is restarted, three times at most.
- If orders wait for a role that no worker is covering, a WARNING line says so.

Do not run a second copy for the same game, or separate worker windows with the
same slot names, at the same time.

### The queue by hand

```
python factory/coordinator.py submit --type code --title "Add a pause menu" --body "..."
python factory/coordinator.py list
python factory/coordinator.py unblock --order 12 --note "try again"
python factory/coordinator.py cancel --order 12
```

A maker's work goes to an `order/<id>` branch and a pull request into
`factory/main`. The verifier's verdict is posted there as a review. The
integrator merges once the checks are green. Three failed attempts block an
order, and so do five crashes in a row; `list` shows why. Running out of Claude
usage is neither: the worker waits ten minutes and tries again.

A single worker can still be run on its own, for example to debug one role:
`python factory/worker.py --worker builder-1 --role builder --clone ../<game>-slots/builder-1 --once`

## Not built yet

A GitHub Issues mirror of the queue, spending limits across orders beyond the
launcher's budget, and a windowed player session (the player role can only run
headless for now).
