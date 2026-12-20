#!/usr/bin/env python3
"""Audit the changes from the PR's merge base to its head."""

import argparse
import re
import subprocess
import sys


LOCAL_FILES = {
    b"api_book.json", b"api_state.json", b"book_daily.json",
    b"filed_bugs.json", b"sale_events.json",
}
BRAIN_FILES = {b"brain/feeds.json", b"brain/brain.log"}
LOCAL_DIRS = {b"savedvariables", b"wtf", b"second brain", b"wowvault"}
SECRET_RX = re.compile(
    rb"""sk-[A-Za-z0-9_-]{20,}|BEGIN [A-Z ]*PRIVATE KEY|client_secret["' ]*[:=]"""
)
VAULT_RX = re.compile(
    rb"""(?:^|[\s"'(=,<\[\x60])(?:[a-z]:[\\/]+|[\\/]{2,}|/)"""
    rb"""(?:[^\\/\r\n"'\x60<>:]+[\\/]+)*second brain"""
    rb"""(?=[\\/]|[ \t\r]*["'\x60<>)\]]|[ \t\r]*$|[.,;:!?](?:\s|$))""",
    re.IGNORECASE,
)


def forbidden_path(path):
    parts = path.lower().replace(b"\\", b"/").split(b"/")
    name = parts[-1]
    return (
        b"/".join(parts[-2:]) in BRAIN_FILES
        or any(part in LOCAL_DIRS for part in parts)
        or name in LOCAL_FILES
        or name.endswith((b"_history.json", b".bak"))
        or name == b".env"
        or name.startswith(b".env.")
    )


def affected_paths(status):
    fields = iter(status.split(b"\0")[:-1])
    for kind in fields:
        path = next(fields)
        if kind != b"D":
            yield path
        if kind.startswith((b"R", b"C")):
            yield next(fields)


def added_lines(patch):
    in_hunk = False
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):
            in_hunk = False
        elif line.startswith(b"@@ "):
            in_hunk = True
        elif in_hunk and line.startswith(b"+"):
            yield line[1:]


def git_diff(revisions, *args):
    return subprocess.check_output([
        "git", "diff", "--no-ext-diff", "--no-textconv", "--no-color",
        *args, revisions, "--",
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()
    revisions = f"{args.base}...{args.head}"
    try:
        status = git_diff(revisions, "--name-status", "-z", "--find-renames",
                          "--find-copies", "--find-copies-harder")
        patch = git_diff(revisions, "--unified=0", "--find-renames")
    except (subprocess.CalledProcessError, OSError) as exc:
        print(f"ship-boundary audit failed: could not compute Git diff: {exc}",
              file=sys.stderr)
        return 1

    bad = False
    for path in affected_paths(status):
        if forbidden_path(path):
            print(f"forbidden path in diff: {path.decode('utf-8', 'backslashreplace')!a}")
            bad = True

    found_secret = found_vault = False
    for line in added_lines(patch):
        found_secret |= bool(SECRET_RX.search(line))
        found_vault |= bool(VAULT_RX.search(line))
    if found_secret:
        print("secret-shaped content added")
    if found_vault:
        print("Second Brain absolute path added")
    if bad or found_secret or found_vault:
        return 1
    print("boundary clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
