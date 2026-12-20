#!/usr/bin/env python
"""Drive budget creation, reload reconciliation and the envelope audit."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21
from sim.goblinui import load_goblinui

from test_money_input import WIDGET_STUB


ROOT = Path(__file__).resolve().parents[1]

CREATE_ENVELOPES = """
local b = GM.Budget
local crafting = b.Add("Crafting", "craft", 0)
check("new envelope accepted", crafting and crafting.name, "Crafting")
check("pool transfer recorded", b.Transfer(1, 2, 100), 100)
local lower = b.Add("crafting", "ah", 0)
check("different case is distinct", lower and lower.name, "crafting")
check("separate memo transfer recorded", b.Transfer(1, 3, 25), 25)
check("rename to an existing name rejected", b.Rename(3, "Crafting") == nil, true)
check("duplicate Add rejected", b.Add("Crafting", "save", 10) == nil, true)
check("duplicate Add left account count unchanged", #b.List(), 3)
"""

CHECK_RELOAD = """
local ledger = GM.Ledger
local replay = ledger.Accounts()
local tx = ledger.db.transactions
local reconcile = tx[#tx] and tx[#tx].je["acct:reconcile"]
check("reload " .. reload .. " transactions", #tx, 2)
check("reload " .. reload .. " latest reconcile leg", reconcile, nil)
check("reload " .. reload .. " Crafting memo", replay["acct:Crafting"], 100)
check("reload " .. reload .. " crafting memo", replay["acct:crafting"], 25)
SlashCmdList.GOBLINMIND("audit")
for _, line in ipairs(GM.log) do
    if line:find("envelope transfers", 1, true) then
        check("reload " .. reload .. " envelope audit", line,
            "[ok] envelope transfers — 2 envelopes consistent")
        return
    end
end
check("reload " .. reload .. " envelope audit", "missing", "present")
"""

CHECK_WIDGET = """
local b = GM.Budget
check("pool name cannot be reused", b.Add("Goblin", "craft", 0) == nil, true)
local n = #b.List()
local row = GM.Widgets.AcctAdd(CreateFrame("Frame"))
local name, _, amount, add = unpack(row.children)
name:SetText("Crafting")
amount.SetCopper(100)
add:Fire("OnClick")
check("duplicate click left account count unchanged", #b.List(), n)
check("duplicate click shows name error", row.hint:GetText(),
    GM.CC("err") .. "account name already in use|r")
check("rejected name stays editable", name:GetText(), "Crafting")
check("rejected amount is preserved", amount.GetCopper(), 100)
"""


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def run(label, runtime, ref):
    print(label)
    failures = 0
    checks = 0

    def check(name, actual, expected):
        nonlocal failures, checks
        checks += 1
        if actual != expected:
            failures += 1
            print(f"  FAIL {name}: got {actual!r}, expected {expected!r}")

    lua = runtime()
    stub = source("brain/sim/wow_stub.lua", ref)
    modules = {
        name: source(f"addons/GoblinMind/{name}.lua", ref)
        for name in ("Core/Theme", "Core/Codec", "Core/Core", "Model/Ledger", "Model/Budgets", "System/Audit", "Core/Widgets")
    }

    def load(name):
        lua.execute(modules[name], "GoblinMind", lua.globals().GM, name=f"@{name}.lua")

    def login():
        # Reset frames and addon namespace, keeping both SavedVariables tables.
        lua.execute(stub)
        lua.execute("""
            SlashCmdList = {}
            _NAME = "Goblin"
            GetRealmName = function() return "TestRealm" end
            GoblinMindSettings._money = 1000
            GM.Inventory = { OwnedLoaded = function() return false end }
            date = os.date
            print = function() end
        """)
        for name in ("Core/Theme", "Core/Codec", "Core/Core", "Model/Ledger", "Model/Budgets", "System/Audit"):
            load(name)
        lua.execute('fire_event("ADDON_LOADED", "GoblinMind"); fire_event("PLAYER_LOGIN")')

    lua.globals().check = check
    login()
    lua.execute(CREATE_ENVELOPES)
    for reload in (1, 2):
        login()
        lua.globals().reload = reload
        lua.execute(CHECK_RELOAD)
    lua.execute(WIDGET_STUB)
    load_goblinui(lua, ref)
    load("Core/Widgets")
    lua.execute(CHECK_WIDGET)
    print(f"  {checks - failures}/{checks} checks passed")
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
