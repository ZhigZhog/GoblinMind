#!/usr/bin/env python3
"""Exercise envelope renames and the real /goblin audit without WoW."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SETUP = """
_NAME = "Player"
GoblinMindSettings._money = 10000
GM.Inventory = { OwnedLoaded = function() return false end }
local auditLine
GM.Print = function(line)
    if line:find("envelope transfers", 1, true) then
        auditLine = line:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "")
    end
end
"""
LOGIN = """
fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

local B, L = GM.Budget, GM.Ledger
local function audit(label)
    auditLine = nil
    SlashCmdList.GOBLINMIND("audit")
    check(label, auditLine or "missing audit result", "[ok]")
end
local function balance(name)
    return L.Accounts()["acct:" .. name] or 0
end
"""

RENAME_SCENARIO = """
local a = B.Add("Materials", "craft", 2000)
local b = B.Add("Auctions", "ah", 2000)
assert(B.Transfer(3, 2, 500) == 500)
assert(a.xfer == 500 and b.xfer == -500)
assert(balance("Materials") == 500 and balance("Auctions") == -500)
audit("before rename")

a.spent, a.income, a.group = 45, 10, "Ore"
local remaining = B.Remaining(a)
local count = #L.TxFor()
assert(B.Rename(2, "  ") == nil and B.Rename(2, "Auctions") == nil)
assert(B.Rename(2, " Materials ") == a and #L.TxFor() == count)
assert(B.Rename(2, " Reagents ") == a and a.name == "Reagents")
assert(a.spent == 45 and a.income == 10 and a.group == "Ore")
assert(a.xfer == 500 and B.Remaining(a) == remaining)
check("positive transfer balance follows rename", balance("Reagents"), 500)
check("positive old name is cleared", balance("Materials"), 0)
audit("after positive rename")

assert(B.Rename(3, "Flips") == b and b.xfer == -500)
check("negative transfer balance follows rename", balance("Flips"), -500)
check("negative old name is cleared", balance("Auctions"), 0)
audit("after negative rename")

assert((B.Add("Materials", "craft", 100).xfer or 0) == 0)
assert((B.Add("Auctions", "ah", 100).xfer or 0) == 0)
audit("after reusing the old names")

local pool = B.List()[1]
assert(pool.pool and B.Transfer(1, 4, 100) == 100)
assert(balance("Player") == -100 and not pool.xfer)
assert(B.Rename(1, "Purse") == pool)
check("pool memo follows rename without an xfer counter", balance("Purse"), -100)
check("old pool name is cleared", balance("Player"), 0)
B.Add("Player", "ah", 0)
audit("after reusing the pool name")

assert(B.Add("Reagents", "craft", 0))
assert(B.Rename(7, "Unused") and not B.List()[7].xfer)
check("unfunded duplicate leaves the funded envelope's memo", balance("Reagents"), 500)
check("unfunded duplicate brings no memo to the new name", balance("Unused"), 0)
audit("after separating duplicate names")

local sharedPoolName = B.Add("Purse", "ah", 0)
assert(B.Transfer(4, 8, 100) and sharedPoolName.xfer == 100)
local sharedMemo = balance("Purse")
assert(B.Rename(1, "Bank") == pool)
check("pool rename leaves an ambiguous memo unchanged", balance("Purse"), sharedMemo)
check("pool rename does not infer a balance from an ambiguous memo", balance("Bank"), 0)
"""

SHARED_POOL_SAVE = """
GoblinMindSettings.budgets = {
    { name = "Player", kind = "ah", pool = true },
    { name = "Player", kind = "ah", xfer = 200 },
    { name = "Player", kind = "ah", xfer = 300 },
    { name = "Funding", kind = "ah", xfer = -500 },
}
GoblinMindLedger = { byChar = { ["Player-Realm"] = { transactions = {
    { t = time(), ty = "transfer", q = 200, je = { ["acct:Funding"] = -200, ["acct:Player"] = 200 } },
    { t = time(), ty = "transfer", q = 300, je = { ["acct:Funding"] = -300, ["acct:Player"] = 300 } },
} } } }
"""

SHARED_POOL_SCENARIO = """
assert(balance("Player") == 0 and balance("reconcile") == 500)
assert(B.Rename(1, "Bank") and B.List()[1].name == "Bank")
check("pool rename after login does not invent debt", balance("Bank"), 0)
check("pool rename after login does not invent credit", balance("Player"), 0)
B.ReconcileXfer()
check("pool journal stays clear after the next reconciliation", balance("Bank"), 0)
"""


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def run(label, runtime, ref):
    failures = []

    def check(name, actual, expected):
        ok = actual.startswith(expected) if isinstance(expected, str) else actual == expected
        if not ok:
            failures.append(name)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual}"
              + ("" if ok else f" (expected {expected})"))

    for saved_state, scenario in (("", RENAME_SCENARIO), (SHARED_POOL_SAVE, SHARED_POOL_SCENARIO)):
        lua = runtime()
        lua.execute(source("brain/sim/wow_stub.lua", ref))
        lua.execute("SlashCmdList = {}; date = os.date; function GetRealmName() return 'Realm' end")
        for module in ("Theme.lua", "Core.lua", "Ledger.lua", "Budgets.lua", "Audit.lua"):
            lua.execute(source(f"addons/GoblinMind/{module}", ref),
                        "GoblinMind", lua.globals().GM, name=f"@{module}")
        lua.globals().check = check
        lua.execute(SETUP + saved_state + LOGIN + scenario)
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
