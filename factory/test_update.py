import os
import subprocess
import tempfile
import unittest

import update


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def write(root, relative, text):
    path = os.path.join(root, relative)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def repo(root, files):
    os.makedirs(root)
    git(root, "init", "-q", "-b", "factory/main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    for relative, text in files.items():
        write(root, relative, text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.template = os.path.join(self.tmp.name, "template")
        self.game = os.path.join(self.tmp.name, "game")
        repo(self.template, {
            "factory/VERSION": "3\n",
            "factory/MANIFEST": "# the factory\nfactory/VERSION\nfactory/MANIFEST\nfactory/worker.py\nhub/roles/builder.md\n",
            "factory/worker.py": "new worker\n",
            "hub/roles/builder.md": "new rules\n",
            "factory/config.json": '{"repo": "", "godot": "godot", "new_setting": 1}\n',
            "scripts/game.gd": "the template's placeholder\n",
        })
        repo(self.game, {
            "factory/VERSION": "2\n",
            "factory/MANIFEST": "factory/VERSION\nfactory/MANIFEST\nfactory/worker.py\nfactory/old.py\nhub/roles/builder.md\n",
            "factory/worker.py": "old worker\n",
            "factory/old.py": "dropped by the template\n",
            "hub/roles/builder.md": "old rules\n",
            "hub/roles/local/builder.md": "this game's own rule\n",
            "factory/config.json": '{"repo": "me/game", "godot": "godot"}\n',
            "scripts/game.gd": "the game\n",
        })

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, relative):
        with open(os.path.join(self.game, relative), encoding="utf-8") as f:
            return f.read()

    def test_versions(self):
        rev = update.fetch(self.game, self.template)
        self.assertEqual(update.versions(self.game, rev), (2, 3))

    def test_a_factory_without_a_version_file_is_version_1(self):
        os.remove(os.path.join(self.game, "factory/VERSION"))
        self.assertEqual(update.versions(self.game, update.fetch(self.game, self.template)), (1, 3))

    def test_apply_replaces_the_factory_and_leaves_the_game(self):
        rev = update.fetch(self.game, self.template)
        written, removed, missing = update.apply(self.game, rev)
        self.assertEqual(sorted(written), ["factory/MANIFEST", "factory/VERSION", "factory/worker.py", "hub/roles/builder.md"])
        self.assertEqual(removed, ["factory/old.py"])
        self.assertEqual(missing, ["new_setting"])
        self.assertEqual(self.read("factory/worker.py"), "new worker\n")
        self.assertEqual(self.read("factory/VERSION"), "3\n")
        self.assertFalse(os.path.exists(os.path.join(self.game, "factory/old.py")))
        self.assertEqual(self.read("scripts/game.gd"), "the game\n")
        self.assertEqual(self.read("hub/roles/local/builder.md"), "this game's own rule\n")
        self.assertIn("me/game", self.read("factory/config.json"))

    def test_a_second_apply_changes_nothing(self):
        rev = update.fetch(self.game, self.template)
        update.apply(self.game, rev)
        self.assertEqual(update.apply(self.game, rev)[:2], ([], []))

    def test_branch_commits_only_the_factory(self):
        write(self.game, "project.godot", "rewritten by the editor\n")
        code = update.main(["--branch", "--template", self.template, "--root", self.game])
        self.assertEqual(code, 0)
        head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=self.game, capture_output=True, text=True).stdout.strip()
        self.assertEqual(head, "setup/factory-v3")
        changed = subprocess.run(["git", "show", "--name-only", "--format="], cwd=self.game, capture_output=True, text=True).stdout.split()
        self.assertEqual(sorted(changed), ["factory/MANIFEST", "factory/VERSION", "factory/old.py", "factory/worker.py", "hub/roles/builder.md"])

    def test_an_older_template_changes_nothing(self):
        write(self.game, "factory/VERSION", "9\n")
        code = update.main(["--template", self.template, "--root", self.game])
        self.assertEqual(code, 1)
        self.assertEqual(self.read("factory/worker.py"), "old worker\n")

    def test_the_manifest_may_not_leave_the_repository_or_name_the_config(self):
        with self.assertRaises(ValueError):
            update.manifest_paths("../outside.py\n")
        write(self.template, "factory/MANIFEST", "factory/VERSION\nfactory/config.json\n")
        git(self.template, "commit", "-q", "-am", "bad")
        with self.assertRaises(ValueError):
            update.apply(self.game, update.fetch(self.game, self.template))

    def test_behind_line(self):
        os.environ["FACTORY_TEMPLATE"] = self.template
        try:
            self.assertIn("version 2; the template is at version 3", update.behind_line(self.game))
            write(self.game, "factory/VERSION", "3\n")
            self.assertEqual(update.behind_line(self.game), "")
            os.environ["FACTORY_TEMPLATE"] = os.path.join(self.tmp.name, "nowhere")
            self.assertEqual(update.behind_line(self.game), "")
        finally:
            del os.environ["FACTORY_TEMPLATE"]


if __name__ == "__main__":
    unittest.main()
