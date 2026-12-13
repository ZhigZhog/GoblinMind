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
BOOK_SCOPE = "CAMWOWUS1Realm5PvE-Alliance"
TSM_SCOPE = "Normal-Alliance"
STALE = b"GoblinMindDB = {generated=1}\n"
ML_REPORTS = {
    "ml/proof.md": b"# Test model proof\n",
    "ml/report.md": b"# Test model report\n",
}
RUN_PACKAGER = """
import importlib.util
import sys
from pathlib import Path

sys.argv = sys.argv[1:]
spec = importlib.util.spec_from_file_location("package_release", sys.argv[0])
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)
packager.VAULT_REPORTS = Path(packager.ROOT) / "vault"
packager.main()
"""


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
        pkg = runpy.run_path(str(PACKAGER))
        for name in pkg["BRAIN_FILES"]:
            dest = self.brain / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if name in ML_REPORTS:
                dest.write_bytes(ML_REPORTS[name])
            else:
                shutil.copyfile(ROOT / "brain" / name, dest)
        self.data = self.root / "addons" / DATA
        self.data.parent.mkdir(parents=True)
        self.data.write_bytes(STALE)
        (self.data.parent / "GoblinMind_Data.toc").write_text("Data.lua\n")
        self.archive = self.root / "dist" / "GoblinMind-test.zip"
        self.wow = self.root / "wow"
        self.sv = (self.wow / "WTF" / "Account" / "1" / "SavedVariables"
                   / "GoblinMind.lua")
        self.appdata = (self.wow / "Interface" / "AddOns"
                        / "TradeSkillMaster_AppHelper" / "AppData.lua")
        self.sv.parent.mkdir(parents=True)
        self.appdata.parent.mkdir(parents=True)

    def package(self, *args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-c", RUN_PACKAGER,
             str(self.script), "test", *args],
            capture_output=True, text=True, encoding="utf-8",
        )

    def write_appdata(self, timestamp):
        self.appdata.write_text(
            f'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY","{TSM_SCOPE}",'
            f'[[return {{downloadTime={timestamp},'
            'fields={"itemString","marketValue","historical"},'
            'data={{2008,9C,V8},{2009,CG,J8}}}]])\n',
            encoding="utf-8",
        )
        self.settle_appdata()

    def settle_appdata(self):
        settled_at = time.time() - 60
        os.utime(self.appdata, (settled_at, settled_at))

    def write_book(self, timestamp):
        self.sv.write_text(
            'GoblinMindSettings = {books={'
            f'["{BOOK_SCOPE}"]={{t={timestamp},items={{'
            '[2008]={mb=350,mbx=360,sup=7,n=2},[2010]={mb=500}}}}}}\n',
            encoding="utf-8",
        )

    def test_zip_contains_fresh_schema_valid_data(self):
        started = int(time.time())
        self.write_appdata(started - 60)
        self.write_book(started)
        (self.brain / "feeds.json").write_text(json.dumps({
            "forever": {"appdata": str(self.appdata), "root": str(self.wow),
                        "realm": TSM_SCOPE,
                        "out": [str(self.data)]},
        }))
        (self.brain / "filed_bugs.json").write_text(
            '{"local-report":"https://example.com/local-report"}')
        api_state = self.brain / "api_state.json"
        state = '{"backend":{"up":{"ok":false,"err":"local backend error"}}}'
        api_state.write_text(state)
        (self.brain / "api_book.json").write_text(json.dumps({"books": {
            BOOK_SCOPE: {"t": started + 60, "items": {"2008": {"mb": 800}}},
            "Unrelated-Horde": {"t": started, "items": {
                str(i): {"mb": 900} for i in range(2020, 2024)
            }},
        }}))

        result = self.package()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist().count(DATA), 1)
            payload = archive.read(DATA)
            self.assertNotEqual(payload, STALE)
            self.assertIn("GoblinMind_Data/GoblinMind_Data.toc", archive.namelist())
            self.assertIn("GoblinMind/brain/goblin_brain.py", archive.namelist())
            self.assertIn("GoblinMind/brain/value_model.py", archive.namelist())
            self.assertIn("GoblinMind/brain/ml_models.json", archive.namelist())
            self.assertIn("GoblinMind/brain/ml/proof.py", archive.namelist())
            self.assertIn("GoblinMind/brain/ml/train.py", archive.namelist())
            self.assertIn("GoblinMind/brain/ml/proof.md", archive.namelist())
            for name, contents in ML_REPORTS.items():
                self.assertEqual(archive.read(f"GoblinMind/brain/{name}"), contents)
            self.assertNotIn("GoblinMind/brain/feeds.json", archive.namelist())
        self.assertEqual(self.data.read_bytes(), STALE)
        self.assertEqual(api_state.read_text(), state)
        self.assertFalse((self.brain / "book_history.json").exists())

        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        lua.execute(payload)
        db = lua.globals().GoblinMindDB
        self.assertEqual((db.version, db.source, db.feed), (3, "bookfeed", "forever"))
        self.assertGreaterEqual(db.generated, started)
        self.assertEqual(db.dataAge, started)
        self.assertEqual(db.realmAge, started - 60)
        self.assertIsNone(db.realms["Unrelated-Horde"])
        items = db.realms[BOOK_SCOPE]["items"]
        # the mbx fold records the ex-own ask into history — p resolves
        # to mbx (360), not mb (350): own posts can't poison the model
        self.assertEqual((items[2008].mbx, items[2008].p, items[2008].reset["a"]),
                         (360, 360, 360))
        self.assertEqual(items[2009].p, 400)
        self.assertEqual(items[2010].p, 500)
        self.assertEqual(db["items"][2010].p, 500)
        for key in ("filedBugs", "backend", "api", "brain", "writs", "relayResults"):
            self.assertIsNone(db[key], key)
        vendors = json.loads((self.brain / "vendor_inf.json").read_bytes())
        self.assertTrue(vendors)
        self.assertEqual(dict(db.vendorInf.items()), dict.fromkeys(vendors, 1))
        print(f"{runtime}: ZIP contained fresh Data.lua (source={db.source}, "
              f"generated={db.generated}, vendorInf={len(vendors)} entries)")

    def test_lean_zip_drops_the_training_harness(self):
        started = int(time.time())
        self.write_appdata(started - 60)
        self.write_book(started)
        result = self.package(str(self.appdata), "--lean")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.archive) as archive:
            names = archive.namelist()
            self.assertNotIn("GoblinMind/brain/ml/train.py", names)
            self.assertNotIn("GoblinMind/brain/ml/proof.py", names)
            self.assertNotIn("GoblinMind/brain/ml/npnet.py", names)
            # inference + the shipped artifact's provenance docs stay
            self.assertIn("GoblinMind/brain/ml_models.json", names)
            self.assertIn("GoblinMind/brain/value_model.py", names)
            self.assertIn("GoblinMind/brain/demand_model.py", names)
            self.assertIn("GoblinMind/brain/ml/proof.md", names)
            self.assertIn("GoblinMind/brain/ml/report.md", names)

    def test_missing_or_empty_appdata_emits_book_only(self):
        # feed demoted to coverage-filler (2026-12-09): a missing or
        # itemless AppData warns and ships a book-only emit — it must
        # not fail the package nor ship the stale data payload
        self.write_book(int(time.time()))
        for exists, warning in ((False, "book-only emit"),
                                (True, "book-only emit")):
            with self.subTest(exists=exists):
                if exists:
                    self.appdata.touch()
                    self.settle_appdata()
                result = self.package(str(self.appdata))
                self.assertEqual(result.returncode, 0,
                                 result.stdout + result.stderr)
                self.assertIn(warning, result.stdout + result.stderr)
                with zipfile.ZipFile(self.archive) as archive:
                    self.assertIsNone(archive.testzip())
                    payload = archive.read(DATA)
                self.assertNotEqual(payload, STALE)
                self.assertIn(BOOK_SCOPE.encode(), payload)
                self.assertEqual(self.data.read_bytes(), STALE)
                self.archive.unlink()

    def test_missing_or_empty_savedvariables_does_not_ship_stale_data(self):
        self.write_appdata(int(time.time()))
        for exists in (False, True):
            with self.subTest(exists=exists):
                if exists:
                    self.sv.touch()
                result = self.package(str(self.appdata))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("no auction items in the GoblinMind SavedVariables",
                              result.stderr)
                self.assertFalse(self.archive.exists())
                self.assertEqual(self.data.read_bytes(), STALE)

    def test_recent_appdata_with_unfinished_chunk_degrades_to_book_only(self):
        # a still-settling feed is rejected as INPUT — its rows never
        # merge — but the release itself ships book-only rather than
        # failing (feed demoted to coverage-filler, 2026-12-09)
        started = int(time.time())
        self.write_book(started)
        self.write_appdata(started - 60)
        with self.appdata.open("a", encoding="utf-8") as appdata:
            appdata.write('select(2, ...).LoadData("AUCTIONDB_COMMODITY",')

        result = self.package(str(self.appdata))
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        out = result.stdout + result.stderr
        self.assertIn("book-only emit", out)
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIsNone(archive.testzip())
            payload = archive.read(DATA)
        self.assertNotEqual(payload, STALE)
        self.assertIn(BOOK_SCOPE.encode(), payload)

    def test_large_book_loads_and_round_trips(self):
        count = 17000
        now = int(time.time())
        rows = ",".join(
            f'[{i + 20000}]={{mb={i + 40000},mbx={i + 60000},sup={i + 80000}}}'
            for i in range(count)
        )
        self.sv.write_text(
            f'GoblinMindSettings = {{books={{["{BOOK_SCOPE}"]='
            f'{{t={now},items={{{rows}}}}}}}}}\n', encoding="utf-8",
        )
        result = self.package(str(self.appdata))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.archive) as archive:
            payload = archive.read(DATA)

        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        lua.execute(payload)
        db = lua.globals().GoblinMindDB
        self.assertEqual(sum(1 for _ in db["items"]), count)
        self.assertEqual(db.realms[BOOK_SCOPE]["items"][36999].mb, 56999)

        brain = runpy.run_path(str(ROOT / "brain" / "goblin_brain.py"))
        self.data.write_bytes(payload)
        parsed = brain["load_sv_tables"](self.data, ["GoblinMindDB"])["GoblinMindDB"]
        self.assertEqual(len(parsed["items"]), count)
        self.assertEqual(parsed["items"], parsed["realms"][BOOK_SCOPE]["items"])
        self.assertTrue(brain["_existing_db_has_items"](self.data))
        print(f"{runtime}: release Data.lua loaded and parsed all {count} items")

    def test_boards_splice_with_chunked_tables(self):
        brain = runpy.run_path(str(ROOT / "brain" / "goblin_brain.py"))
        boards = {"Test": {"orders": [
            {"id": f"order-{i}", "cost": i, "name": "braces {} and \"quotes\""}
            for i in range(1200)
        ]}}
        items = {i: {"mb": i, "sup": i + 1} for i in range(2000, 2800)}
        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        for original_items in ({1: {"mb": 1}}, items):
            with self.subTest(items=len(original_items)):
                db = {"items": original_items, "boards": {}, "generated": 1}
                payload = brain["_encode_db"](db).decode("utf-8")
                patched = brain["_db_splice"](payload, {"boards": boards, "generated": 2})
                self.assertIsNotNone(patched)
                lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
                lua.execute(patched)
                actual = lua.globals().GoblinMindDB
                self.assertEqual(actual.generated, 2)
                self.assertEqual(sum(1 for _ in actual["items"]), len(original_items))
                orders = actual.boards.Test.orders
                self.assertEqual(len(orders), 1200)
                self.assertEqual(orders[1200].id, "order-1199")
                self.data.write_text(patched, encoding="utf-8")
                parsed = brain["load_sv_tables"](self.data, ["GoblinMindDB"])["GoblinMindDB"]
                self.assertEqual(parsed["items"], original_items)
                self.assertEqual(parsed["boards"]["Test"]["orders"][1200],
                                 boards["Test"]["orders"][-1])


if __name__ == "__main__":
    unittest.main()
