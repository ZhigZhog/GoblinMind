"""Git-fixture regression tests for the PR's ship-boundary audit."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
AUDIT = [sys.executable, str(ROOT / "scripts" / "check-ship-boundary.py")]
GIT_ENV = {name: value for name, value in os.environ.items()
           if not name.startswith("GIT_")}
VAULT = "Second Brain"


class ShipBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "-q")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Boundary Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
            cwd=self.repo, env=GIT_ENV, text=True, encoding="utf-8",
        )

    def write(self, name, contents="fixture\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")

    def commit(self):
        self.git("add", "--force", "--all")
        self.git("commit", "-qm", "Fixture", "--allow-empty")

    def audit(self, base="HEAD^", head="HEAD"):
        return subprocess.run([*AUDIT, base, head], cwd=self.repo, env=GIT_ENV,
                              capture_output=True, text=True, encoding="utf-8")

    def assert_audit(self, status, message, **refs):
        result = self.audit(**refs)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, status, output)
        self.assertIn(message, output)
        if status:
            self.assertNotIn("boundary clean", output)

    def test_forbidden_paths(self):
        for name in (
            "scratch/save.bak", "scratch/X.BAK", "prices_HISTORY.JSON",
            "brain/prices_history.json", "brain/book_history.json",
            "brain/book_daily.json", "brain/sale_events.json", "brain/filed_bugs.json",
            "brain/api_state.json", "brain/api_book.json", "brain/feeds.json",
            "brain/brain.log", "wtf/x.lua", "WTF/Config.wtf",
            "WTF/SavedVariables/player.lua", "SavedVariables/player.lua",
            "savedvariables/x.lua", "nested/account/SavedVariables/player.lua",
            "docs/WoWVault/notes.md", "docs/Second Brain/notes.md",
            ".env.local", "café/.env",
        ):
            with self.subTest(name=name):
                self.write(name, name + "\n")
                self.commit()
                self.assert_audit(1, "forbidden path in diff")

    def test_lookalikes(self):
        for name in (
            "docs/api_state_machine.md", "docs/book_history_notes.md",
            "a/Second Brain notes.md", "brain/feeds.example.json", "brain/history_tools.py",
            "brain/prices_history.json.example", "scratch/save.bak.example",
            "addons/GoblinMind/Main.lua", "docs/SavedVariablesGuide/example.lua",
            "docs/WTFGuide/example.lua", "docs/WoWVaultGuide.md", "docs/api_book_guide.md",
        ):
            with self.subTest(name=name):
                self.write(name, name + "\n")
                self.commit()
                self.assert_audit(0, "boundary clean")

    def test_deletion(self):
        self.write("local.bak")
        self.commit()
        (self.repo / "local.bak").unlink()
        self.commit()
        self.assert_audit(0, "boundary clean")

    def test_rename_from_and_to_forbidden_path(self):
        self.write("local.bak")
        self.commit()
        self.git("mv", "local.bak", "clean.lua")
        self.commit()
        self.assert_audit(1, "forbidden path in diff")
        self.git("mv", "clean.lua", "other.bak")
        self.commit()
        self.assert_audit(1, "forbidden path in diff")

    def test_copy_from_and_to_forbidden_path(self):
        self.write("local.bak", "first fixture\n")
        self.commit()
        shutil.copyfile(self.repo / "local.bak", self.repo / "clean.lua")
        self.commit()
        self.assert_audit(1, "forbidden path in diff")
        self.write("other.lua", "second fixture\n")
        self.commit()
        shutil.copyfile(self.repo / "other.lua", self.repo / "other.bak")
        self.commit()
        self.assert_audit(1, "forbidden path in diff")

    def test_git_diff_failure(self):
        self.assert_audit(1, "could not compute Git diff", base="missing-base")

    def test_absolute_vault_paths_added(self):
        for path in (
            f"D:\\{VAULT}\\Projects\\report.md",
            f"d:\\\\Shared Folder\\\\{VAULT.lower()}\\\\report.md",
            f"/home/test/My Files/{VAULT}/report.md",
            f"\\\\server\\share\\{VAULT}\\report.md",
            f"/{VAULT}",
        ):
            with self.subTest(path=path):
                self.write("notes.md", f"path = '{path}'\n")
                self.commit()
                self.assert_audit(1, "Second Brain absolute path added")

    def test_vault_references_and_unchanged_absolute_path(self):
        self.write("existing.md", f"/home/test/{VAULT}/report.md\n")
        self.commit()
        self.write("existing.md", f"/home/test/{VAULT}/report.md\n"
                   f"See the {VAULT} notes, or docs/{VAULT}/report.md.\n")
        self.commit()
        self.assert_audit(0, "boundary clean")

    def test_absolute_vault_path_in_markdown_link(self):
        self.write("notes.md", f"[notes](<D:\\{VAULT}\\x.md>)\n")
        self.commit()
        self.assert_audit(1, "Second Brain absolute path added")

    def test_absolute_vault_paths_in_square_brackets(self):
        for line in (f"See [D:/{VAULT}/report.md]", f"[D:\\{VAULT}]",
                     f"[/mnt/{VAULT}/x.md]"):
            with self.subTest(line=line):
                self.write("notes.md", line + "\n")
                self.commit()
                self.assert_audit(1, "Second Brain absolute path added")

    def test_relative_and_interpolated_vault_paths(self):
        lines = (
            f"~/{VAULT}/x",
            f'f"{{root}}/{VAULT}/x"',
            f"${{HOME}}/{VAULT}",
            f"$HOME/{VAULT}/x",
            f"$/{VAULT}/x",
            f"$(home)/{VAULT}/x",
            f'os.path.join(root, "{VAULT}", "x")',
            f"[~/{VAULT}/x]",
            f"[{{root}}/{VAULT}/x]",
        )
        self.write("notes.md", "\n".join(lines) + "\n")
        self.commit()
        self.assert_audit(0, "boundary clean")

    def test_absolute_vault_paths_before_punctuation(self):
        for punctuation in ".,;:!?":
            for ending in ("", " See the notes"):
                with self.subTest(punctuation=punctuation, ending=ending):
                    self.write("notes.md", f"Notes live in D:\\{VAULT}{punctuation}{ending}\n")
                    self.commit()
                    self.assert_audit(1, "Second Brain absolute path added")
        self.write("notes.md", f"See /home/test/{VAULT}.md for details.\n")
        self.commit()
        self.assert_audit(0, "boundary clean")

    def test_secret_scan(self):
        for value in ("sk-" + "x" * 20, "BEGIN " + "RSA PRIVATE KEY",
                      "client_" + 'secret": "example"'):
            with self.subTest(signature=value.split()[0]):
                self.write("notes.md", value + "\n")
                self.commit()
                self.assert_audit(1, "secret-shaped content added")
                self.write("notes.md", "safe\n")
                self.commit()
                self.assert_audit(0, "boundary clean")


if __name__ == "__main__":
    unittest.main()
