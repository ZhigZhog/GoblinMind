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
       [--models <trained ml_models.json>] [--lean]
       The source defaults to the "forever" feed in brain/feeds.json.
       Both AppData.lua and the WoW install's SavedVariables book are required.
       --models ships a trained artifact in place of the tracked empty stub
       (the stub stays the default so public releases carry no local weights).
       --lean ships without the dev-only training harness (brain/ml/*.py —
       ml-train/ml-sweep exit with a clean "dev tree only" note there); the
       addon and watcher are byte-identical to the full build.
"""
import argparse
import os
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


def emit_release_data(source, destination):
    sys.path.insert(0, ROOT)
    from brain import goblin_brain

    goblin_brain.setup_logging()
    try:
        appdata, _, feed, root, realm = goblin_brain.resolve_feed(source, [])
        if source == "forever" and feed is None:
            sys.exit('Data.lua generation needs a "forever" feed in brain/feeds.json '
                     'or an explicit AppData.lua path.')
        # a missing feed file degrades to book-only inside cmd_book —
        # same contract as a settling or itemless AppData
        if not os.path.isfile(appdata):
            goblin_brain.LOG.warning(
                "AppData.lua not found — book-only emit: %s", appdata)
        goblin_brain.cmd_book(appdata, [destination], root, feed, realm,
                              for_release=True)
        if not os.path.isfile(destination):
            sys.exit("Could not generate Data.lua: book emit did not write an output")
    except (OSError, ValueError) as exc:
        sys.exit(f"Could not generate Data.lua: {exc}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version")
    parser.add_argument("appdata", nargs="?", default="forever",
                        help="feed name or AppData.lua path (default: forever feed)")
    parser.add_argument("--models", metavar="PATH",
                        help="trained ml_models.json to ship instead of the "
                             "tracked empty stub")
    parser.add_argument("--lean", action="store_true",
                        help="ship without the brain/ml/*.py training harness")
    args = parser.parse_args()
    if args.models and not os.path.isfile(args.models):
        sys.exit(f"--models not found: {args.models}")
    out = os.path.join(ROOT, "dist", f"GoblinMind-{args.version}.zip")
    addons = os.path.join(ROOT, "addons")
    with tempfile.TemporaryDirectory() as staging:
        generated = os.path.join(staging, "Data.lua")
        emit_release_data(args.appdata, generated)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for addon in ADDONS:
                for dp, _, fns in os.walk(os.path.join(addons, addon)):
                    for fn in sorted(fns):
                        p = os.path.join(dp, fn)
                        relative = os.path.relpath(p, addons)
                        if relative != DATA_PATH:
                            z.write(p, relative)
            z.write(generated, DATA_PATH)
            skip = ML_FILES if args.lean else ()
            for fn in BRAIN_FILES:
                if fn in skip:
                    continue
                src = (args.models
                       if fn == "ml_models.json" and args.models
                       else _brain_src(fn))
                z.write(src, f"GoblinMind/brain/{fn}")
            count = len(z.namelist())
    print(f"{out} — {count} entries")


if __name__ == "__main__":
    main()
