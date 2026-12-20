#!/usr/bin/env python3
"""Exercise the combined gold legend inputs through the real budget events."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = """
function GetRealmName() return _REALM end
GM.Inventory = { OwnedLoaded = function() return false end }
local b = GM.Budget
local function money(realm, gold)
    _REALM, GM.db._money, _NOW.t = realm, gold, _NOW.t + 1
    fire_event("PLAYER_MONEY")
end
local function legend()
    local rows, total = 0, 0
    for _, key in ipairs(b.CharsOrdered()) do
        local ch = b.CharInfo(key)
        if ch and (ch.g or 0) > 0 then
            rows, total = rows + 1, total + ch.g
        end
    end
    return ("%d row%s, %dc"):format(rows, rows == 1 and "" or "s", total)
end
local function login(realm, chars, loginRealm)
    _NAME, _REALM = "Main", realm
    GM.db._money, GM.db.chars = 100, chars
    fire_event("ADDON_LOADED", "GoblinMind")
    _REALM = loginRealm or realm
    fire_event("PLAYER_LOGIN")
end
"""

CASES = {
    "realm flicker after login": """
        login("Realm", {})
        check("before flicker", legend(), "1 row, 100c")
        money("", 200)
        check("while realm is blank", legend(), "1 row, 200c")
        money("Realm", 200)
        check("after realm returns", legend(), "1 row, 200c")
        check("no saved bare alias", GM.db.chars.Main == nil, true)
    """,
    "late resolution via PLAYER_MONEY": """
        login("", {})
        b.SetCharColor("Main", "c0ffee")
        check("balance works before any realm is known", legend(), "1 row, 100c")
        money("Realm", 200)
        check("live bare snapshot promoted without a login", legend(), "1 row, 200c")
        money("", 300)
        check("later outage keeps the promoted balance", legend(), "1 row, 300c")
        check("custom color follows the promoted key", GM.db.chars["Main-Realm"].col, "c0ffee")
    """,
    "realm only resolved during PLAYER_LOGIN": """
        login("", {}, "Realm")
        money("", 200)
        check("login migration survives first money event with blank realm", legend(), "1 row, 200c")
        check("login migration retains the qualified key", GM.db.chars["Main-Realm"].g, 200)
    """,
    "legacy duplicates and same-name characters": """
        login("Realm", {
            Main = { g = 50, t = 6, col = "c0ffee" },
            ["Main-Realm"] = { g = 60, t = 5 },
            ["Main-OtherRealm"] = { g = 700, t = 6 },
            Alt = { g = 25, t = 30 },
            ["Alt-Realm"] = { g = 500, t = 20, col = "cab123" },
            ["Alt-OtherRealm"] = { g = 80, t = 31 },
        })
        check("self and alt colors survive migration",
            (b.CharInfo("Main-Realm").col or "-") .. "/" .. (b.CharInfo("Alt-Realm").col or "-"),
            "c0ffee/cab123")
        check("alt uses freshest snapshot", b.CharInfo("Alt-Realm").g, 25)
        check("only distinct characters count after login", legend(), "4 rows, 905c")
        money("", 200)
        check("realm outage does not overwrite same-name character on other realm",
            b.CharInfo("Main-OtherRealm").g, 700)
        check("only distinct characters count during outage", legend(), "4 rows, 1005c")
    """,
}


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def run(label, runtime, ref):
    failures = []

    def check(name, actual, expected):
        ok = actual == expected
        if not ok:
            failures.append(name)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual!r}"
              + ("" if ok else f" (expected {expected!r})"))

    for case in CASES.values():
        lua = runtime()
        lua.execute(source("brain/sim/wow_stub.lua", ref))
        lua.execute("SlashCmdList = {}")
        for module in ("Core/Core.lua", "Model/Ledger.lua", "Model/Budgets.lua"):
            lua.execute(source(f"addons/GoblinMind/{module}", ref),
                        "GoblinMind", lua.globals().GM, name=f"@{module}")
        lua.globals().check = check
        lua.execute(SCENARIOS + case)
    return not failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args = parser.parse_args()
    results = (
        run("Lua 5.1", lua51.LuaRuntime, args.ref),
        run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref),
    )
    raise SystemExit(0 if all(results) else 1)
