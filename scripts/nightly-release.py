#!/usr/bin/env python3
"""Cut a nightly GitHub pre-release from origin/main.

Cannot run on hosted CI: package-release.py emits Data.lua from the
local WoW install's SavedVariables book and the brain's runtime
history — both machine-local by the ship-boundary rule. This is a
scheduled-task job (see --register).

Flow:
  1. git worktree of origin/main in a temp dir — the nightly ships
     main, never whatever happens to be checked out
  2. seed the worktree's brain/ with runtime state so the
     for_release emit prices like the live watcher (feeds.json from
     the dev tree — its 'forever' feed resolves the WoW paths;
     history/api/sales/filed-bugs/ml weights from the INSTALLED
     brain, which the canonical watcher keeps freshest)
  3. package-release.py nightly in the worktree -> one stable
     GoblinMind-nightly.zip asset (--clobber replaces it nightly)
  4. move the floating `nightly` tag to origin/main, create or
     update the prerelease with a commits-since-last-nightly body

Usage:
  python scripts/nightly-release.py            # build + release
  python scripts/nightly-release.py --register # install the 04:00 task
  python scripts/nightly-release.py --dry-run  # build only, no upload
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = "nightly"
ASSET = "GoblinMind-nightly.zip"
LOG_PATH = os.path.join(ROOT, "nightly.log")
# runtime files the release emit reads — feeds.json comes from the
# dev tree (the forever feed's WoW paths); the rest from the
# installed watcher brain, which is the freshest canonical state
RUNTIME_FILES = ("book_history.json", "book_daily.json",
                 "api_book.json", "api_state.json", "sale_events.json",
                 "filed_bugs.json")
INSTALLED_BRAIN = (r"E:\Battle.net\World of Warcraft\_forever_\Interface"
                   r"\AddOns\GoblinMind\brain")


class _Tee:
    """File-like duplicator — console gets live output AND the log
    gets a complete record (replaces the bat's `>> log 2>&1`, which
    hid everything behind a blank window)."""

    def __init__(self, stream, fh):
        self._stream = stream
        self._fh = fh

    def write(self, s):
        self._stream.write(s)
        self._fh.write(s)
        return len(s)

    def flush(self):
        self._stream.flush()
        self._fh.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _install_log():
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    fh = open(LOG_PATH, 'a', encoding='utf-8')
    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)
    return fh


def run(args, *, env=None):
    print("+", " ".join(args), flush=True)
    r = subprocess.run(args, capture_output=True, encoding="utf-8",
                       errors="replace", env=env)
    # echo captured output to the tee — the log should show the same
    # detail the console does, including WHY a step died
    if r.stdout:
        print(r.stdout, end='', flush=True)
    if r.stderr:
        print(r.stderr, end='', file=sys.stderr, flush=True)
    r.check_returncode()
    return r


def out(args):
    return run(args).stdout.strip()


def stage_model(worktree):
    src = os.path.join(INSTALLED_BRAIN, "ml_models.json")
    if not os.path.isfile(src):
        return
    brain = os.path.join(worktree, "brain")
    with tempfile.TemporaryDirectory(dir=brain) as staging:
        candidate = shutil.copy2(src, staging)
        check = subprocess.run(
            [sys.executable, "-c",
             "import sys; from brain.goblin_brain import load_ml_models; "
             "sys.exit(load_ml_models(sys.argv[1]) is None)", candidate],
            cwd=worktree, capture_output=True, encoding="utf-8",
            env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if check.returncode:
            print(f"Warning: keeping nightly model stub; {check.stderr.strip()}",
                  file=sys.stderr)
            return
        os.replace(candidate, os.path.join(brain, "ml_models.json"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ref", default="origin/main",
                    help="ref to package (default origin/main)")
    ap.add_argument("--dry-run", action="store_true",
                    help="build the zip, skip tag/push/release")
    ap.add_argument("--register", action="store_true",
                    help="install the daily 04:00 scheduled task")
    args = ap.parse_args()

    if args.register:
        run(["schtasks", "/create", "/tn", "GoblinMind Nightly Build",
             "/tr", f'"{sys.executable}" "{os.path.abspath(__file__)}"',
             "/sc", "daily", "/st", "04:00", "/f"])
        print("scheduled: GoblinMind Nightly Build, daily 04:00")
        return

    today = date.today().isoformat()
    run(["git", "-C", ROOT, "fetch", "origin", "main"])
    head = out(["git", "-C", ROOT, "rev-parse", args.ref])
    try:
        prev = out(["git", "-C", ROOT, "rev-parse", TAG])
    except subprocess.CalledProcessError:
        prev = None

    wt = None
    try:
        tmp = tempfile.mkdtemp(prefix="gm-nightly-")
        wt = os.path.join(tmp, "wt")
        run(["git", "-C", ROOT, "worktree", "add", "--detach", wt, head])

        # seed runtime state — feeds.json resolves the forever feed's
        # WoW paths; the rest give the emit the watcher's own data
        dev_feeds = os.path.join(ROOT, "brain", "feeds.json")
        wt_brain = os.path.join(wt, "brain")
        if os.path.isfile(dev_feeds):
            shutil.copy2(dev_feeds, wt_brain)
        for fn in RUNTIME_FILES:
            src = os.path.join(INSTALLED_BRAIN, fn)
            if os.path.isfile(src):
                shutil.copy2(src, wt_brain)
        stage_model(wt)

        # 'nightly' as the version keeps one stable asset name —
        # --clobber then replaces it instead of accumulating dated zips
        run([sys.executable,
             os.path.join(wt, "scripts", "package-release.py"), TAG],
            env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        zdir = os.path.join(wt, "dist")
        # package-release stamps -<Codename>V<model_v> onto the name
        # when a real model ships (GoblinMind-nightly-GallywixV5.zip)
        zips = glob.glob(os.path.join(zdir, f"GoblinMind-{TAG}*.zip"))
        if not zips:
            sys.exit("package-release produced no zip")
        zpath = zips[0]
        if os.path.basename(zpath) != ASSET:
            # the GitHub asset keeps the stable name so consumers
            # pull one fixed URL regardless of the shipped codename
            stable = os.path.join(zdir, ASSET)
            os.replace(zpath, stable)
            zpath = stable

        if args.dry_run:
            keep = os.path.join(ROOT, "dist")
            os.makedirs(keep, exist_ok=True)
            shutil.copy2(zpath, keep)
            print("dry run — zip kept in dist/, nothing uploaded")
            return

        notes = "Nightly build of `main`."
        if prev:
            log = out(["git", "-C", ROOT, "log", "--oneline", "--encoding=UTF-8",
                       f"{prev}..{head}"]).splitlines()[:50]
            notes += "\n\nCommits since previous nightly:\n" + \
                "\n".join(log)
        run(["git", "-C", ROOT, "tag", "-f", TAG, head])
        run(["git", "-C", ROOT, "push", "-f", "origin", TAG])
        try:
            run(["gh", "release", "view", TAG])
            run(["gh", "release", "edit", TAG,
                 "--title", f"Nightly build {today}", "--notes", notes])
            run(["gh", "release", "upload", TAG, zpath, "--clobber"])
        except subprocess.CalledProcessError:
            run(["gh", "release", "create", TAG, zpath,
                 "--prerelease",
                 "--title", f"Nightly build {today}", "--notes", notes])
    finally:
        if wt:
            subprocess.run(["git", "-C", ROOT, "worktree", "remove",
                            "--force", wt], capture_output=True)
            subprocess.run(["git", "-C", ROOT, "worktree", "prune"],
                           capture_output=True)
    print(f"released {TAG} @ {head[:8]} — {ASSET}")


if __name__ == "__main__":
    _log_fh = _install_log()
    print("=" * 60)
    print(f"{datetime.now():%a %m/%d/%Y %H:%M:%S} — nightly-release start")
    _code = 0
    try:
        main()
    except SystemExit as e:
        _code = e.code if isinstance(e.code, int) else (
            0 if e.code is None else 1)
        raise
    except Exception:
        _code = 1
        raise
    finally:
        print(f"{datetime.now():%a %m/%d/%Y %H:%M:%S} — exit {_code}")
        # don't close _log_fh — interpreter teardown flushes the tee'd
        # stdout again and hits a closed file (exit 120)
    sys.exit(_code)
