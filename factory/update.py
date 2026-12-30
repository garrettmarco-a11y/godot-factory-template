"""Take a newer version of the factory from the template repository.

The factory's own files are the same in every game. They are listed in
factory/MANIFEST and change only in the template. This script fetches the
template, replaces those files, and removes the ones the template dropped.
It never touches factory/config.json, hub/roles/local/ or anything of the game.

    python factory/update.py --check     report the two version numbers
    python factory/update.py             replace the files, commit nothing
    python factory/update.py --branch    the same, committed on setup/factory-v<N>

Run it between runs of the factory, never during one. Standard library only.
"""
import argparse
import json
import os
import subprocess
import sys

TEMPLATE = "https://github.com/garrettmarco-a11y/godot-factory-template.git"
REF = "factory/main"
MANIFEST = "factory/MANIFEST"
VERSION = "factory/VERSION"
CONFIG = "factory/config.json"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def git(root, *args, timeout=120):
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout


def manifest_paths(text):
    """The paths of a manifest: one a line, '#' starts a comment."""
    paths = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            if os.path.isabs(line) or ".." in line.replace("\\", "/").split("/"):
                raise ValueError("the manifest names a path outside the repository: %s" % line)
            paths.append(line.replace("\\", "/"))
    return paths


def read_local(root, relative):
    path = os.path.join(root, relative)
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return f.read()


def version_of(data):
    """A factory from before versions were numbered has no VERSION file: that is version 1."""
    try:
        return int((data or b"1").decode("utf-8").strip() or 1)
    except ValueError:
        return 1


def fetch(root, template=None, ref=None, timeout=120):
    """Fetch the template's branch. Returns the name to read its files by."""
    git(root, "fetch", "--depth", "1", "--no-tags", "--quiet",
        template or os.environ.get("FACTORY_TEMPLATE") or TEMPLATE, ref or REF, timeout=timeout)
    return "FETCH_HEAD"


def show(root, rev, relative):
    return git(root, "show", "%s:%s" % (rev, relative))


def versions(root, rev):
    try:
        theirs = show(root, rev, VERSION)
    except RuntimeError:
        theirs = None
    return version_of(read_local(root, VERSION)), version_of(theirs)


def apply(root, rev):
    """Make the factory's files equal to the template's at rev.

    Returns (written, removed, missing_settings): the paths that changed, the
    paths that were removed, and the settings the template's config has and
    this game's does not.
    """
    new = manifest_paths(show(root, rev, MANIFEST).decode("utf-8"))
    old = manifest_paths((read_local(root, MANIFEST) or b"").decode("utf-8"))
    if CONFIG in new:
        raise ValueError("the manifest must not name %s: it belongs to the game" % CONFIG)
    written, removed = [], []
    for relative in new:
        data = show(root, rev, relative)
        if read_local(root, relative) == data:
            continue
        path = os.path.join(root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        written.append(relative)
    for relative in old:
        if relative not in new and os.path.exists(os.path.join(root, relative)):
            os.remove(os.path.join(root, relative))
            removed.append(relative)
    theirs = json.loads(show(root, rev, CONFIG).decode("utf-8"))
    ours = json.loads((read_local(root, CONFIG) or b"{}").decode("utf-8"))
    missing = sorted(key for key in theirs if key not in ours)
    return written, removed, missing


def behind_line(root, timeout=15):
    """One line for the launcher when the template is ahead, else ''. Never raises."""
    try:
        ours, theirs = versions(root, fetch(root, timeout=timeout))
    except Exception:
        return ""
    if theirs > ours:
        return ("Factory version %d; the template is at version %d. To update, stop the factory and "
                "see \"Keeping the factory up to date\" in factory/README.md." % (ours, theirs))
    return ""


def main(argv=None):
    p = argparse.ArgumentParser(description="Take a newer version of the factory from the template")
    p.add_argument("--check", action="store_true", help="only report the two version numbers")
    p.add_argument("--branch", action="store_true", help="commit the update on a branch setup/factory-v<N>")
    p.add_argument("--template", default=None, help="the template repository (default: %s)" % TEMPLATE)
    p.add_argument("--ref", default=None, help="its branch (default: %s)" % REF)
    p.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    rev = fetch(a.root, a.template, a.ref)
    ours, theirs = versions(a.root, rev)
    print("This factory is at version %d. The template is at version %d." % (ours, theirs))
    if a.check:
        return 0
    if theirs == 1:
        print("That template has no numbered version yet, so there is nothing to take.")
        return 1
    if theirs < ours:
        print("The template is older. Nothing was changed. Take this game's fixes to the template first.")
        return 1
    if a.branch:
        git(a.root, "switch", "-c", "setup/factory-v%d" % theirs)
    written, removed, missing = apply(a.root, rev)
    for relative in written:
        print("  updated  " + relative)
    for relative in removed:
        print("  removed  " + relative)
    if not written and not removed:
        print("Every file of the factory already equals the template's.")
    for key in missing:
        print("  The template's %s has a setting this game's lacks: %s" % (CONFIG, key))
    if a.branch and (written or removed):
        git(a.root, "add", "-A", "--", *written, *removed)
        git(a.root, "commit", "-m", "Update the factory to version %d" % theirs)
        print("Committed on setup/factory-v%d. Push it and open a pull request into factory/main." % theirs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
