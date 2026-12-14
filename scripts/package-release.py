#!/usr/bin/env python
"""Package a GoblinMind release zip into dist/.

Canonical layout (must match scripts/sync-addons.bat):
    GoblinMind/            addons/GoblinMind/**           (the addon)
    GoblinMind/brain/      brain/goblin_brain.py          (watcher —
                           bare run = the launcher; NO .bat files —
                           CurseForge moderation bans them)
    GoblinMind_Data/       addons/GoblinMind_Data/**      (generated DB)
    GoblinUI/              addons/GoblinUI/**             (UI toolkit —
                           hard dependency since the design-system
                           rebuild; ships beside the two above)

Usage: python scripts/package-release.py <version> [<feed-or-AppData.lua>]
       [--models <trained ml_models.json>] [--market-snapshot <Data.lua>] [--lean]
       [--book-history <book_history.json>] [--sale-events <sale_events.json>]
       The source defaults to the "forever" feed in brain/feeds.json.
       --market-snapshot uses a live Forever market snapshot instead of the
       install's AppData.lua and SavedVariables.
       --models uses a trained artifact for inference and ships those bytes
       in place of the tracked empty stub.
       --lean ships without the dev-only training harness (brain/ml/*.py —
       ml-train/ml-sweep exit with a clean "dev tree only" note there); the
       addon and watcher are byte-identical to the full build.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDONS = ("GoblinMind", "GoblinMind_Data", "GoblinUI")
DATA_PATH = os.path.join("GoblinMind_Data", "Data.lua")
# dev-only training harness — dropped by --lean. The proof/report docs
# stay: they're the shipped artifact's provenance, not harness code
ML_FILES = ("ml/__init__.py", "ml/backtest.py", "ml/dataset.py",
            "ml/export.py", "ml/features.py", "ml/models.py",
            "ml/npnet.py", "ml/proof.py", "ml/provenance.py",
            "ml/sweep.py", "ml/train.py")
ML_DOCS = ("ml/proof.md", "ml/report.md")
PRIVATE_SQLITE_NAMES = {"goblin_backend.db"}
PRIVATE_INPUT_NAMES = {
    "feeds.json", "brain.log", "filed_bugs.json", "book_history.json",
    "book_daily.json", "sale_events.json", "api_state.json", "api_book.json",
    "goblin_server.json", "goblin_server.log",
} | {db + suffix for db in PRIVATE_SQLITE_NAMES
     for suffix in ("", "-journal", "-wal", "-shm")}
PRIVATE_PATH_PARTS = {"savedvariables", "wtf"}

BRAIN_FILES = ("goblin_brain.py", "vendor_buy.json",
               "vendor_inf.json",
               "recipe_sources.json", "recipe_bands.json",
               "fish_pools.json",
               "drop_sources.json",
               "ml_models.json", "nn_predict.py",
               "value_model.py", "demand_model.py",
               "solver.py",
               "goblin_server.py", "install.py",
               "feeds.example.json", "goblin_server.example.json",
               ) + ML_FILES + ML_DOCS

# generated reports live in the Second Brain when the vault is
# mounted (ml/provenance.py reports_dir()); the repo copies are the
# fallback for machines without it
VAULT_REPORTS = os.path.join("D:\\", "Second Brain", "Projects",
                             "GoblinMind", "ml")


def _brain_src(fn):
    if fn in ("ml/proof.md", "ml/report.md") \
            and os.path.isdir(VAULT_REPORTS):
        return os.path.join(VAULT_REPORTS, fn.split("/", 1)[1])
    return os.path.join(ROOT, "brain", fn)


def emit_release_data(source, destination, *, market_snapshot=None,
                      models_path=None, book_history_path=None, sale_events_path=None):
    sys.path.insert(0, ROOT)
    from brain import goblin_brain

    goblin_brain.setup_logging()
    try:
        if market_snapshot is not None:
            appdata, feed, root, realm = market_snapshot, "forever", ROOT, None
        else:
            appdata, _, feed, root, realm = goblin_brain.resolve_feed(source, [])
            if source == "forever" and feed is None:
                sys.exit('Data.lua generation needs a "forever" feed in brain/feeds.json '
                         'or an explicit AppData.lua path.')
            # A missing feed file degrades to book-only inside cmd_book.
            if not os.path.isfile(appdata):
                goblin_brain.LOG.warning(
                    "AppData.lua not found — book-only emit: %s", appdata)
        goblin_brain.cmd_book(appdata, [destination], root, feed, realm,
                              for_release=True, market_snapshot=market_snapshot,
                              models_path=models_path, book_history_path=book_history_path,
                              sale_events_path=sale_events_path)
        if not os.path.isfile(destination):
            sys.exit("Could not generate Data.lua: book emit did not write an output")
    except (OSError, ValueError) as exc:
        sys.exit(f"Could not generate Data.lua: {exc}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version")
    parser.add_argument("appdata", nargs="?",
                        help="feed name or AppData.lua path (default: forever feed)")
    parser.add_argument("--models", metavar="PATH",
                        help="trained ml_models.json to use and ship instead of the "
                             "tracked empty stub")
    parser.add_argument("--market-snapshot", metavar="PATH",
                        help="use market-only fields from a live Forever Data.lua")
    parser.add_argument("--book-history", metavar="PATH",
                        help="build-time release inference history (not shipped)")
    parser.add_argument("--sale-events", metavar="PATH",
                        help="build-time demand-model sale events (not shipped)")
    parser.add_argument("--lean", action="store_true",
                        help="ship without the brain/ml/*.py training harness")
    args = parser.parse_args()
    if args.models and not os.path.isfile(args.models):
        sys.exit(f"--models not found: {args.models}")
    if args.market_snapshot and args.appdata is not None:
        parser.error("--market-snapshot replaces the feed or AppData.lua argument")
    if args.market_snapshot and not os.path.isfile(args.market_snapshot):
        sys.exit(f"--market-snapshot not found: {args.market_snapshot}")
    if args.sale_events and not args.book_history:
        parser.error("--sale-events requires --book-history")
    if args.book_history and not (args.market_snapshot and args.models):
        parser.error("--book-history requires --market-snapshot and --models")
    build_inputs = [path for path in (args.market_snapshot, args.book_history,
                                      args.sale_events) if path is not None]
    reports = {name: _brain_src(name) for name in ML_DOCS}
    missing_reports = [path for path in reports.values() if not os.path.isfile(path)]
    if missing_reports:
        sys.exit("Missing required release reports: " + ", ".join(missing_reports))
    addons = os.path.join(ROOT, "addons")
    model_src = args.models or _brain_src("ml_models.json")
    # release naming: GoblinMind-<ver>-<Codename>V<model_v> when the
    # shipped artifact carries both (1.1 convention); plain -<ver> for
    # the stub or artifacts without a codename
    artifact_tag = ""
    if os.path.isfile(model_src):
        try:
            with open(model_src, encoding="utf-8") as f:
                art = json.load(f)
            tag = "".join(c for c in str(art.get("codename", ""))
                          if c.isalnum()).title()
            if tag and art.get("model_v"):
                artifact_tag = f"-{tag}V{art['model_v']}"
        except (OSError, ValueError):
            pass
    out = os.path.join(
        ROOT, "dist", f"GoblinMind-{args.version}{artifact_tag}.zip")
    with tempfile.TemporaryDirectory() as staging:
        generated = os.path.join(staging, "Data.lua")
        models_path = None
        if os.path.isfile(model_src):
            if any(os.path.samefile(model_src, p) for p in build_inputs
                   if os.path.isfile(p)):
                sys.exit("The ML artifact must not be a private build input")
            models_path = os.path.join(staging, "ml_models.json")
            shutil.copyfile(model_src, models_path)
        emit_release_data(args.appdata or "forever", generated,
                          market_snapshot=args.market_snapshot,
                          models_path=models_path, book_history_path=args.book_history,
                          sale_events_path=args.sale_events)
        entries = [(generated, DATA_PATH)]
        for addon in ADDONS:
            for dp, _, fns in os.walk(os.path.join(addons, addon)):
                for fn in sorted(fns):
                    p = os.path.join(dp, fn)
                    relative = os.path.relpath(p, addons)
                    if relative != DATA_PATH:
                        entries.append((p, relative))
        skip = ML_FILES if args.lean else ()
        for fn in BRAIN_FILES:
            if fn not in skip:
                src = (models_path if fn == "ml_models.json" and models_path
                       else reports[fn] if fn in reports else _brain_src(fn))
                entries.append((src, f"GoblinMind/brain/{fn}"))
        for src, name in entries:
            parts = name.replace("\\", "/").lower().split("/")
            if (parts[-1] in PRIVATE_INPUT_NAMES
                    or PRIVATE_PATH_PARTS.intersection(parts)
                    or any(os.path.samefile(src, p) for p in build_inputs
                           if os.path.isfile(src) and os.path.isfile(p))):
                sys.exit(f"Refusing to package private build input: {name}")
        out_dir = os.path.dirname(out)
        try:
            os.makedirs(out_dir, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=out_dir) as archive_stage:
                pending = os.path.join(archive_stage, "release.zip")
                with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED) as z:
                    for src, name in entries:
                        z.write(src, name)
                os.replace(pending, out)
        except OSError as exc:
            sys.exit(f"Could not write release ZIP: {exc}")
    print(f"{out} — {len(entries)} entries")


if __name__ == "__main__":
    main()
