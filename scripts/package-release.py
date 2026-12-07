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
       The source defaults to the "forever" feed in brain/feeds.json.
"""
import argparse
import os
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDONS = ("GoblinMind", "GoblinMind_Data", "GoblinUI")
DATA_PATH = os.path.join("GoblinMind_Data", "Data.lua")
BRAIN_FILES = ("goblin_brain.py", "vendor_buy.json",
               "vendor_inf.json",
               "recipe_sources.json", "recipe_bands.json",
               "fish_pools.json",
               "drop_sources.json",
               "goblin_server.py", "install.py",
               "feeds.example.json", "goblin_server.example.json")


def emit_release_data(source, destination):
    sys.path.insert(0, ROOT)
    from brain import goblin_brain

    goblin_brain.setup_logging()
    try:
        appdata, _, feed, _, realm = goblin_brain.resolve_feed(source, [])
        if source == "forever" and feed is None:
            sys.exit('Data.lua generation needs a "forever" feed in brain/feeds.json '
                     'or an explicit AppData.lua path.')
        count = goblin_brain.cmd_emit(appdata, destination, realm,
                                      include_filed_bugs=False)
    except (OSError, ValueError) as exc:
        sys.exit(f"Could not generate Data.lua: {exc}")
    if not count:
        sys.exit(f"Could not generate Data.lua: no auction items in {appdata}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version")
    parser.add_argument("appdata", nargs="?", default="forever",
                        help="feed name or AppData.lua path (default: forever feed)")
    args = parser.parse_args()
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
            for fn in BRAIN_FILES:
                z.write(os.path.join(ROOT, "brain", fn), f"GoblinMind/brain/{fn}")
            count = len(z.namelist())
    print(f"{out} — {count} entries")


if __name__ == "__main__":
    main()
