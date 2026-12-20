#!/usr/bin/env python3
"""Exercise the saved character class through the real Budget events."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SCENARIO = """
_NAME = "Main"
function GetRealmName() return "Realm" end
function UnitClass() return "Krieger", "WARRIOR", 1 end
GM.Inventory = { OwnedLoaded = function() return false end }
LOCALIZED_CLASS_NAMES_MALE = {}
LOCALIZED_CLASS_NAMES_FEMALE = {}
fire_event("ADDON_LOADED", "GoblinMind")

local ch = GoblinMindSettings.chars["Main-Realm"]
check("API token saved without a localized-name match", ch.cls, "WARRIOR")

LOCALIZED_CLASS_NAMES_MALE.WARRIOR = "Krieger"
function UnitClass() return "Krieger" end
ch.cls = nil
fire_event("PLAYER_MONEY")
check("name-only API still resolves via localized names", ch.cls, "WARRIOR")

UnitClass = nil
fire_event("PLAYER_MONEY")
check("missing API preserves saved class", ch.cls, "WARRIOR")
"""


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def run(label, runtime, ref):
    results = []

    def check(name, actual, expected):
        ok = actual == expected
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual!r}"
              + ("" if ok else f" (expected {expected!r})"))

    lua = runtime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    lua.execute("SlashCmdList = {}")
    for module in ("Core/Core.lua", "Model/Ledger.lua", "Model/Budgets.lua"):
        lua.execute(source(f"addons/GoblinMind/{module}", ref),
                    "GoblinMind", lua.globals().GM, name=f"@{module}")
    lua.globals().check = check
    lua.execute(SCENARIO)
    return all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args = parser.parse_args()
    results = (
        run("Lua 5.1", lua51.LuaRuntime, args.ref),
        run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref),
    )
    raise SystemExit(0 if all(results) else 1)
