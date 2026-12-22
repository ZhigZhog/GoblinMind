#!/usr/bin/env python3
"""Release ZIP integration test: python -X utf8 brain/test_package_release.py."""
import importlib
import json
import math
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from unittest.mock import patch

from demand_model import FEATURES as DEMAND_FEATURES
from goblin_brain import ML_MODEL_V
from value_model import DAY, FEATURES as VALUE_FEATURES, calibration_time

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

    def write_companion_example(self):
        example = Path("examples/GoblinMind_Example")
        shutil.copytree(ROOT / example, self.root / example)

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

    def test_nightly_preserves_utf8_git_log(self):
        git = ["git", "-C", str(self.root), "--git-dir=.git"]
        subject = "nightly — release ❌"
        subprocess.run([*git, "init", "--quiet"], check=True)
        subprocess.run(
            [*git, "-c", "user.name=Release Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "i18n.commitEncoding=UTF-8",
             "commit", "--quiet", "--allow-empty", "-F", "-"],
            input=subject.encode("utf-8"), check=True,
        )
        nightly = runpy.run_path(str(ROOT / "scripts" / "nightly-release.py"))
        install_log = nightly["_install_log"]
        log_path = self.root / "nightly.log"
        install_log.__globals__["LOG_PATH"] = log_path
        stdout, stderr = BytesIO(), BytesIO()
        with (
            TextIOWrapper(stdout, encoding="cp1252", errors="strict") as console_out,
            TextIOWrapper(stderr, encoding="cp1252", errors="strict") as console_err,
            redirect_stdout(console_out),
            redirect_stderr(console_err),
            install_log(),
        ):
            log = nightly["out"]([*git, "log", "-1", "--encoding=UTF-8", "--format=%s"])
            print(subject, file=sys.stderr, flush=True)
            displayed = subject.encode("cp1252", errors="replace")
            self.assertIn(displayed, stdout.getvalue())
            self.assertIn(displayed, stderr.getvalue())
        self.assertEqual(log, subject)
        self.assertEqual(log_path.read_text(encoding="utf-8").splitlines()[-2:],
                         [subject, subject])

    def test_nightly_keeps_stub_for_an_incompatible_installed_model(self):
        installed = self.root / "installed"
        installed.mkdir()
        model = installed / "ml_models.json"
        target = self.brain / model.name
        stub = target.read_bytes()
        stage = runpy.run_path(str(ROOT / "scripts" / "nightly-release.py"))["stage_model"]
        stage.__globals__["INSTALLED_BRAIN"] = str(installed)
        model.write_text(json.dumps({
            "model_v": ML_MODEL_V - 1, "weights": {}, "metrics": {},
        }), encoding="utf-8")
        warning = StringIO()
        with (
            patch.dict(os.environ, {"PYTHONIOENCODING": "ascii"}),
            redirect_stderr(warning),
        ):
            stage(self.root)
        self.assertEqual(target.read_bytes(), stub)
        self.assertIn("keeping nightly model stub", warning.getvalue())
        self.assertIn(f"is not {ML_MODEL_V}", warning.getvalue())
        self.assertIn(" — refused, heuristics only", warning.getvalue())

        model.write_text(json.dumps({
            "model_v": ML_MODEL_V, "weights": {}, "metrics": {},
        }), encoding="utf-8")
        stage(self.root)
        self.assertEqual(target.read_bytes(), model.read_bytes())

    def test_package_rejects_incompatible_default_model(self):
        path = self.write_market(self.market_fixture())
        model = self.brain / "ml_models.json"
        model.write_text(json.dumps({
            "model_v": ML_MODEL_V - 1, "weights": {}, "metrics": {},
        }), encoding="utf-8")
        explicit = self.package("--market-snapshot", str(path), "--models", str(model))
        self.assertNotEqual(explicit.returncode, 0, explicit.stdout)
        implicit = self.package("--market-snapshot", str(path))
        self.assertNotEqual(implicit.returncode, 0, implicit.stdout)
        for result in (explicit, implicit):
            self.assertIn("Could not generate Data.lua: could not load the selected ML artifact",
                          result.stderr)
        self.assertFalse(self.archive.exists())

    def test_package_reports_missing_provenance_before_writing_zip(self):
        for name in ML_REPORTS:
            (self.brain / name).unlink()
        path = self.write_market(self.market_fixture())
        result = self.package("--market-snapshot", str(path))
        self.assertNotEqual(result.returncode, 0, result.stdout)
        partial = None
        if self.archive.exists():
            with zipfile.ZipFile(self.archive) as archive:
                partial = len(archive.namelist())
        self.assertIsNone(partial, f"partial ZIP has {partial} entries")
        self.assertIn("Missing required release reports:", result.stderr)
        for name in ML_REPORTS:
            self.assertIn(Path(name).name, result.stderr)

    def test_failed_zip_write_preserves_existing_archive(self):
        path = self.write_market(self.market_fixture())
        result = self.package("--market-snapshot", str(path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        original = self.archive.read_bytes()
        (self.brain / "goblin_server.example.json").unlink()
        result = self.package("--market-snapshot", str(path))
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertTrue(self.archive.read_bytes() == original,
                        "failed build overwrote the previous complete ZIP")
        self.assertEqual(list(self.archive.parent.iterdir()), [self.archive])

    def test_zip_contains_fresh_schema_valid_data(self):
        self.write_companion_example()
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
            self.assertFalse(any("GoblinMind_Example" in name.split("/") for name in archive.namelist()))
        self.assertEqual(self.data.read_bytes(), STALE)
        self.assertEqual(api_state.read_text(), state)
        self.assertFalse((self.brain / "book_history.json").exists())

        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        lua.execute(payload)
        db = lua.globals().GoblinMindDB
        self.assertEqual((db.version, db.source, db.feed), (3, "bookfeed", "forever"))
        self.assertIsNone(db.latestVersion)
        self.assertGreaterEqual(db.generated, started)
        self.assertEqual(db.dataAge, started)
        self.assertEqual(db.realmAge, started - 60)
        self.assertIsNone(db.realms["Unrelated-Horde"])
        items = db.realms[BOOK_SCOPE]["items"]
        # the mbx fold records the ex-own ask into history — p resolves
        # to mbx (360), not mb (350): own posts can't poison the model
        self.assertEqual((items[2008].mbx, items[2008].reset["a"]), (360, 360))
        # p rides the value-model overlay — the prediction's age feature
        # jitters with wall-clock seconds between fixture write and emit,
        # so the int-quantized estimate straddles a boundary. The mbx
        # guard above is the exact part; p gets a ±1 band.
        self.assertAlmostEqual(items[2008].p, 360, delta=1)
        self.assertAlmostEqual(items[2009].p, 400, delta=1)
        self.assertAlmostEqual(items[2010].p, 500, delta=1)
        self.assertAlmostEqual(db["items"][2010].p, 500, delta=1)
        for key in ("filedBugs", "backend", "api", "brain", "writs", "relayResults"):
            self.assertIsNone(db[key], key)
        vendors = json.loads((self.brain / "vendor_inf.json").read_bytes())
        self.assertTrue(vendors)
        self.assertEqual(dict(db.vendorInf.items()), dict.fromkeys(vendors, 1))
        print(f"{runtime}: ZIP contained fresh Data.lua (source={db.source}, "
              f"generated={db.generated}, vendorInf={len(vendors)} entries)")

    def test_lean_zip_drops_the_training_harness(self):
        self.write_companion_example()
        started = int(time.time())
        self.write_appdata(started - 60)
        self.write_book(started)
        result = self.package(str(self.appdata), "--lean")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.archive) as archive:
            names = archive.namelist()
            self.assertFalse(any("GoblinMind_Example" in name.split("/") for name in names))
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

    def market_fixture(self, **changes):
        now = int(time.time()) - 10
        scopes = [f"CAMWOWUS1Realm5PvE-{f}" for f in ("Alliance", "Horde", "Neutral")]
        market = {
            "version": 3, "source": "bookfeed", "feed": "self",
            "generated": now, "dataAge": now, "realmAge": now,
            "backend": {"invite": {"key": "synthetic-secret"}},
            "writs": {"in": {"synthetic-private": 1}},
            "realms": {
                s: {"dataAge": now - i, "generated": now,
                    "plan": {"b": 900, "p": []}, "drops": {"synthetic-private": 1},
                    "items": {2008: {"mb": 100, "p": 110, "mkt": 110, "sup": 4,
                                     "hist": 105, "rmkt": 115, "vel": 1,
                                     "p10": 90, "p90": 130,
                                     "veln": 99, "demand": {"u": 99},
                                     "secret": "synthetic-private"},
                              2009: {"p": 220, "p10": 190, "p50": 220, "p90": 260,
                                     "vel": 17, "veln": 9, "demand": {"u": 17}}}}
                for i, s in enumerate(scopes)
            },
            "items": {9999: {"p": 1}},
        }
        market.update(changes)
        return market

    def write_market(self, market):
        brain = runpy.run_path(str(ROOT / "brain" / "goblin_brain.py"))
        path = self.root / "snapshot.lua"
        path.write_bytes(brain["_encode_db"](market))
        return path

    def test_market_snapshot_packages_only_public_rows_and_uses_selected_model(self):
        market = self.market_fixture()
        alliance = market["realms"][BOOK_SCOPE]
        alliance["items"][2008]["tsmVel"] = 12
        alliance["items"][2009]["velSource"] = "ledger"
        alliance["items"][2010] = {**alliance["items"][2008], "tsmVel": 15}
        # Enough fields to force chunking in the snapshot itself.
        alliance["items"].update({i: {"p": i} for i in range(10000, 11000)})
        path = self.write_market(market)
        self.assertIn(b"_gm_table({", path.read_bytes())
        now = alliance["dataAge"]
        t = str(2008)
        history = self.root / "history-input.json"
        history.write_text(json.dumps({
            BOOK_SCOPE: {t: [[now - 60, 100, 4, 1]],
                         "2010": [[now - 60, 100, 4, 1]],
                         "98989898": [[now - 60, 100, 4, 1]]},
        }), encoding="utf-8")
        sales = self.root / "sales-input.json"
        sales.write_text(json.dumps({BOOK_SCOPE: {
            t: [[now - 45, 7, 150, 2, 3]],
        }}), encoding="utf-8")
        (self.brain / "api_book.json").write_text(json.dumps({
            "books": {"Unrelated-Horde": {"t": now, "items": {t: {"mb": 100}}}},
        }), encoding="utf-8")
        model = self.root / "selected.json"
        model.write_text(json.dumps({
            "model_v": ML_MODEL_V, "trained_t": now, "metrics": {},
            "weights": {"demand": {
                "scope": BOOK_SCOPE, "k": 3, "hidden": 1,
                "elasticity": -1.0, "shrink": 4.0,
                "norm": {k: {"transform": "none", "mean": 0., "std": 1.}
                         for k in DEMAND_FEATURES},
                "first": [[0.] * (len(DEMAND_FEATURES) + 1)],
                "last": [[math.log1p(30), 0], [math.log1p(150), 0]],
            }},
        }), encoding="utf-8")
        inputs = {p: p.read_bytes() for p in self.brain.glob("*.json")}
        args = ("--market-snapshot", str(path), "--models", str(model),
                "--book-history", str(history), "--sale-events", str(sales))
        result = self.package(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIsNone(archive.testzip())
            payload = archive.read(DATA)
            self.assertIn("GoblinMind/brain/ml/train.py", archive.namelist())
            self.assertFalse({"history-input.json", "sales-input.json",
                              "book_history.json", "sale_events.json"} &
                             {Path(name).name for name in archive.namelist()})
            self.assertEqual(archive.read("GoblinMind/brain/ml_models.json"),
                             model.read_bytes())
        for forbidden in (b"synthetic-secret", b"synthetic-private", b"backend=",
                          b"writs=", b"drops=", b"plan=", b"Unrelated-Horde", b"98989898"):
            self.assertNotIn(forbidden, payload)
        self.assertEqual({p: p.read_bytes() for p in self.brain.glob("*.json")}, inputs)
        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        lua.execute(payload)
        db = lua.globals().GoblinMindDB
        self.assertEqual(sorted(db.realms.keys()), sorted(market["realms"]))
        self.assertIsNone(db["items"][9999])
        row = db.realms[BOOK_SCOPE]["items"][2008]
        self.assertEqual((row.hist, row.rmkt, row.p10, row.p90), (105, 115, 90, 130))
        self.assertAlmostEqual(row.demand.u, 8.2)
        self.assertAlmostEqual(row.vel, 8.2)
        self.assertEqual(row.veln, 5)
        self.assertEqual(row.velSource, "demand")
        self.assertIsNone(row.reset.vel)
        thin = db.realms[BOOK_SCOPE]["items"][2010]
        self.assertEqual((thin.vel, thin.veln, thin.velSource), (15, None, "tsm"))
        self.assertEqual(thin.demand.u, 10)
        self.assertIsNone(db.realms[BOOK_SCOPE]["items"][2009].p10)
        self.assertIsNone(db.realms[BOOK_SCOPE]["items"][2009].p50)
        self.assertIsNone(db.realms[BOOK_SCOPE]["items"][2009].vel)
        self.assertIsNone(db.realms[BOOK_SCOPE]["items"][2009].veln)
        self.assertIsNone(db.realms[BOOK_SCOPE]["items"][2009].demand)
        for scope, realm in market["realms"].items():
            self.assertEqual(db.realms[scope]["dataAge"], realm["dataAge"])
        print(f"{runtime}: full --models ZIP CRC, training harness, scoped market "
              "snapshot and selected-model inference verified")

    def test_market_snapshot_anchors_value_features_to_history(self):
        market = self.market_fixture()
        alliance = market["realms"][BOOK_SCOPE]
        at = alliance["dataAge"] - 7200
        alliance["items"] = {i: {"mb": 100, "p": 100, "sup": 4}
                             for i in (2008, 2009, 2010)}
        history = self.root / "history-input.json"
        recent = [at, 100, 4, 1]
        boundary = [at - DAY + 1, 80, 4, 1]
        previous = [at - DAY, 100, 4, 1]
        history.write_text(json.dumps({BOOK_SCOPE: {
            "2008": [previous, boundary, recent],
            "2009": [[at - 2 * DAY, 100, 4, 1], previous, boundary, recent],
            "2010": [recent],
        }}), encoding="utf-8")

        features = VALUE_FEATURES[:-2]
        stats = [[0, 1, -20, 20] for _ in features]
        stats[features.index("snapshots_3d")][2:] = [math.log1p(2)] * 2
        stats[features.index("mb_ratio_1d")][2:] = [math.log(90) - math.log(100)] * 2
        model = self.root / "selected.json"
        now = market["generated"]
        model.write_text(json.dumps({
            "model_v": ML_MODEL_V, "trained_t": now, "metrics": {},
            "weights": {"value": {
                "scope": BOOK_SCOPE, "features": list(features), "hidden": 1,
                "stats": stats, "taus": [0.1, 0.5, 0.9],
                "first": [[0] * (len(features) + 1)],
                "last": [[0, 0]] * 4,
                "calibration": {"start": now - 2 * DAY,
                                "as_of": calibration_time(now),
                                "offsets": [0, 0]},
            }},
        }), encoding="utf-8")
        result = self.package("--market-snapshot", str(self.write_market(market)),
                              "--models", str(model), "--book-history", str(history))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        with zipfile.ZipFile(self.archive) as archive:
            lua.execute(archive.read(DATA))
        rows = lua.globals().GoblinMindDB.realms[BOOK_SCOPE]["items"]
        self.assertEqual(rows[2008].p50, 100)
        self.assertIsNone(rows[2009].p50)
        self.assertIsNone(rows[2010].p50)

    def test_market_snapshot_keeps_only_the_separate_public_rate(self):
        market = self.market_fixture()
        for realm in market["realms"].values():
            realm["items"][2008].update(tsmVel=12, velSource="ledger")
            realm["items"][2009]["velSource"] = "tsm"
        result = self.package("--market-snapshot", str(self.write_market(market)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lua = importlib.import_module(f"lupa.{runtime}").LuaRuntime()
        with zipfile.ZipFile(self.archive) as archive:
            lua.execute(archive.read(DATA))
        for _, realm in lua.globals().GoblinMindDB.realms.items():
            public = realm["items"][2008]
            self.assertEqual((public.vel, public.velSource), (12, "tsm"))
            self.assertIsNone(public.veln)
            self.assertIsNone(public.demand)
            self.assertIsNone(realm["items"][2009].vel)

    def test_package_refuses_history_or_sales_in_addon_tree(self):
        path = self.write_market(self.market_fixture())
        for name in ("book_history.json", "sale_events.json"):
            with self.subTest(name=name):
                misplaced = self.data.parent / name
                misplaced.write_text("{}", encoding="utf-8")
                result = self.package("--market-snapshot", str(path))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing to package private build input:", result.stderr)
                self.assertIn(name, result.stderr)
                self.assertFalse(self.archive.exists())
                misplaced.unlink()

    def test_market_snapshot_rejects_unapproved_scopes_timestamps_and_rows(self):
        for invalid, message in (
                ("scope", "approved Forever PvE"),
                ("timestamp", "invalid market snapshot dataAge"),
                ("row", "invalid market snapshot mb value")):
            with self.subTest(invalid=invalid):
                market = self.market_fixture()
                realm = market["realms"][BOOK_SCOPE]
                if invalid == "scope":
                    market["realms"]["Unrelated-Horde"] = realm
                elif invalid == "timestamp":
                    realm["dataAge"] = market["generated"] + 1
                else:
                    realm["items"][2008]["mb"] = "not a number"
                result = self.package("--market-snapshot", str(self.write_market(market)))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.archive.exists())

    def test_market_snapshot_rejects_malformed_lua(self):
        cases = {
            "missing final brace": lambda valid: valid.rstrip()[:-1],
            "trailing garbage": lambda valid: valid + b"unexpected garbage\n",
            "missing field separator": lambda valid: valid.replace(b",source=", b" source=", 1),
            "leading NBSP": lambda valid: b"\xc2\xa0" + valid,
            "trailing NBSP": lambda valid: valid + b"\xc2\xa0",
            "Unicode schema digit": lambda valid: valid.replace(
                b"version=3", b"version=\xd9\xa3", 1),
        }
        runtime = os.environ.get("GOBLIN_SIM_LUA", "lua51")
        lupa = importlib.import_module(f"lupa.{runtime}")
        for name, corrupt in cases.items():
            with self.subTest(name=name):
                path = self.write_market(self.market_fixture())
                valid = path.read_bytes()
                invalid = corrupt(valid)
                self.assertNotEqual(valid, invalid)
                syntax_runtime = (importlib.import_module("lupa.lua51")
                                  if name == "Unicode schema digit" else lupa)
                with self.assertRaises(syntax_runtime.LuaSyntaxError):
                    syntax_runtime.LuaRuntime().execute(invalid)
                path.write_bytes(invalid)
                result = self.package("--market-snapshot", str(path))
                self.addCleanup(self.archive.unlink, missing_ok=True)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("invalid market snapshot Lua", result.stderr)
                self.assertFalse(self.archive.exists())

    def assert_private_addon_file_refused(self, name):
        path = self.write_market(self.market_fixture())
        misplaced = self.root / "addons" / "GoblinMind" / "nested" / name
        misplaced.parent.mkdir(parents=True, exist_ok=True)
        misplaced.write_text("synthetic private input", encoding="utf-8")
        result = self.package("--market-snapshot", str(path))
        shipped = []
        if self.archive.exists():
            with zipfile.ZipFile(self.archive) as archive:
                shipped = [entry for entry in archive.namelist()
                           if entry.endswith(name)]
        self.assertNotEqual(result.returncode, 0, f"shipped={shipped}\n{result.stdout}")
        self.assertIn("Refusing to package private build input:", result.stderr)
        self.assertIn(misplaced.name, result.stderr)
        self.assertFalse(self.archive.exists())

    def test_package_refuses_feeds_config(self):
        self.assert_private_addon_file_refused("feeds.json")

    def test_package_refuses_brain_log(self):
        self.assert_private_addon_file_refused("brain.log")

    def test_package_refuses_filed_bugs(self):
        self.assert_private_addon_file_refused("filed_bugs.json")

    def test_package_refuses_saved_variables(self):
        self.assert_private_addon_file_refused("SavedVariables/GoblinMind.lua")

    def test_package_refuses_wtf_path(self):
        self.assert_private_addon_file_refused("wTf/Account/GoblinMind.lua")

    def test_package_refuses_book_daily(self):
        self.assert_private_addon_file_refused("book_daily.json")

    def test_package_refuses_api_state(self):
        self.assert_private_addon_file_refused("api_state.json")

    def test_package_refuses_api_book(self):
        self.assert_private_addon_file_refused("api_book.json")

    def test_package_refuses_backend_db(self):
        self.assert_private_addon_file_refused("goblin_backend.db")

    def test_package_refuses_backend_config(self):
        self.assert_private_addon_file_refused("goblin_server.json")

    def test_package_refuses_backend_log(self):
        self.assert_private_addon_file_refused("goblin_server.log")

    def test_package_refuses_backend_wal(self):
        self.assert_private_addon_file_refused("goblin_backend.db-wal")

    def test_package_refuses_backend_shm(self):
        self.assert_private_addon_file_refused("goblin_backend.db-shm")

    def test_package_refuses_backend_journal(self):
        self.assert_private_addon_file_refused("goblin_backend.db-journal")


if __name__ == "__main__":
    unittest.main()
