#!/usr/bin/env python3
"""Release ZIP integration test: python -X utf8 brain/test_package_release.py."""
import importlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGER = ROOT / "scripts" / "package-release.py"
DATA = "GoblinMind_Data/Data.lua"
SCOPE = "Normal-Alliance"
STALE = b"GoblinMindDB = {generated=1}\n"


class PackageReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = self.root / "scripts" / PACKAGER.name
        self.script.parent.mkdir()
        shutil.copyfile(PACKAGER, self.script)
        self.brain = self.root / "brain"
        self.brain.mkdir()
        for name in runpy.run_path(str(PACKAGER))["BRAIN_FILES"]:
            shutil.copyfile(ROOT / "brain" / name, self.brain / name)
        self.data = self.root / "addons" / DATA
        self.data.parent.mkdir(parents=True)
        self.data.write_bytes(STALE)
        (self.data.parent / "GoblinMind_Data.toc").write_text("Data.lua\n")
        self.archive = self.root / "dist" / "GoblinMind-test.zip"

    def package(self, *args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(self.script), "test", *args],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_zip_contains_fresh_schema_valid_data(self):
        started = int(time.time())
        appdata = self.root / "AppData.lua"
        appdata.write_text(
            f'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY","{SCOPE}",'
            f'[[return {{downloadTime={started},'
            'fields={"itemString","marketValue","historical"},'
            'data={{2008,9C,V8}}}]])\n',
            encoding="utf-8",
        )
        (self.brain / "feeds.json").write_text(json.dumps({
            "forever": {"appdata": str(appdata), "realm": SCOPE,
                        "out": [str(self.data)]},
        }))
        (self.brain / "filed_bugs.json").write_text(
            '{"local-report":"https://example.com/local-report"}')

        result = self.package()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist().count(DATA), 1)
            payload = archive.read(DATA)
            self.assertNotEqual(payload, STALE)
            self.assertIn("GoblinMind_Data/GoblinMind_Data.toc", archive.namelist())
            self.assertIn("GoblinMind/brain/goblin_brain.py", archive.namelist())
            self.assertNotIn("GoblinMind/brain/feeds.json", archive.namelist())
        self.assertEqual(self.data.read_bytes(), STALE)

        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        lua.execute(payload)
        db = lua.globals().GoblinMindDB
        self.assertEqual((db.version, db.source), (3, "tsm"))
        self.assertGreaterEqual(db.generated, started)
        self.assertEqual(db.dataAge, started)
        self.assertEqual(db["items"][2008].p, 300)
        self.assertEqual(db.realms[SCOPE]["items"][2008].reset["a"], 1000)
        self.assertIsNone(db.filedBugs[1])
        vendors = json.loads((self.brain / "vendor_inf.json").read_bytes())
        self.assertTrue(vendors)
        self.assertEqual(dict(db.vendorInf.items()), dict.fromkeys(vendors, 1))
        print(f"{runtime}: ZIP contained fresh version={db.version} Data.lua "
              f"(generated={db.generated}, vendorInf={len(vendors)} entries)")

    def test_missing_or_empty_appdata_does_not_ship_stale_data(self):
        appdata = self.root / "AppData.lua"
        for exists, error in ((False, "AppData.lua"), (True, "no auction items")):
            with self.subTest(exists=exists):
                if exists:
                    appdata.touch()
                result = self.package(str(appdata))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(error, result.stderr)
                self.assertFalse(self.archive.exists())
                self.assertEqual(self.data.read_bytes(), STALE)


if __name__ == "__main__":
    unittest.main()
