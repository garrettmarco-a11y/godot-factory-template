# The factory

How to run the factory, and how to keep it up to date. The files of the factory are
the same in every game made from the `godot-factory-template` repository; the list
is in `factory/MANIFEST`. Change them in the template, not in a game.

## Running it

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

**Limits and sign-in.** When Claude's usage limit is reached, the workers wait until the time the message
names and then carry on; no order is blocked for it. When Claude is signed out, the run stops and says so:
run `claude auth login` and start it again.

**An order that cannot be done.** A worker who finds an order impossible as written ends its reply with a
`CANNOT:` line. The order is cancelled without spending an attempt, and the planner is given the reason.

**Temporary files.** Worker sessions copy the project to try things out, and Windows
never clears its own temp folder. Each worker therefore gets a scratch folder, emptied
before and after every session: `_scratch/<worker>` beside the worker clones. To put it
on another drive, set `FACTORY_SCRATCH` to a folder there (for example
`D:\factory-scratch`); to move the clones as well, start the launcher with
`--slots D:\factory\<game>-slots`.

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

## Rules for one game

Rules that hold for one game only go in `hub/roles/local/<role>.md` (for example
`hub/roles/local/builder.md`). A worker reads its file there after the shared role
file. Settings for one game go in `factory/config.json`. Neither is touched by an
update.

## Keeping the factory up to date

The template carries a version number in `factory/VERSION` and a line per change in
`factory/CHANGELOG.md`. The launcher says at its start when the template is ahead.

1. **A fix made in a game goes to the template the same day,** with a new version
   number and a changelog line. It is not finished before that.
2. **A game takes an update between runs,** never while the launcher is going:
   ```
   git switch factory/main
   git pull
   python factory/update.py --branch
   ```
   This fetches the template, replaces the files named in its `factory/MANIFEST`,
   removes files the template no longer has, and commits the result on a branch
   `setup/factory-v<N>`. It lists any setting the template's `factory/config.json`
   has and the game's does not; add those by hand if they are wanted.
3. **Push the branch and open a pull request into `factory/main`.** The checks must
   pass. Merge it like any other setup pull request, then pull.

`python factory/update.py --check` only reports the two version numbers.
