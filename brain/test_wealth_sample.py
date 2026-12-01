#!/usr/bin/env python
"""Exercise the real wealth sampler on Lua 5.1 and LuaJIT."""

from pathlib import Path
import sys

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = """
GM.CharKey = function() return _NAME end
GM.Inventory = {
    OwnedLoaded = function() return true end,
    MailLoaded = function() return true end,
}

local function sample(name, offset, gold)
    _NAME, _NOW.t, GM.db._money = name, 1700001000 + offset, gold
    GM.Budget.Sample()
end

local function history()
    local samples = {}
    for _, p in ipairs(GM.db.wealthHist) do
        samples[#samples + 1] = ("%s:%dc@%d"):format(p.c, p.g, p.t)
    end
    return table.concat(samples, ", ")
end

sample("Main-Realm", 0, 500000)
sample("Alt-Realm", 30, 1234)
check("switching characters within 60s", history(),
    "Main-Realm:500000c@1700001000, Alt-Realm:1234c@1700001030")

GM.db.wealthHist = nil
sample("Main-Realm", 0, 500000)
sample("Main-Realm", 60, 500001)
check("same character updates the existing 60s bucket", history(),
    "Main-Realm:500001c@1700001000")
sample("Main-Realm", 61, 500001)
check("same character still deduplicates unchanged wealth", history(),
    "Main-Realm:500001c@1700001000")
sample("Alt-Realm", 90, 500001)
check("switching characters with identical wealth", history(),
    "Main-Realm:500001c@1700001000, Alt-Realm:500001c@1700001090")
"""


def run(name, runtime):
    failures = []

    def check(label, actual, expected):
        if actual != expected:
            failures.append(label)
            print(f"  FAIL {label}: got {actual!r}, expected {expected!r}")
        else:
            print(f"  PASS {label}")

    print(name)
    lua = runtime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(
        (ROOT / "addons/GoblinMind/Budgets.lua").read_text(encoding="utf-8"),
        "GoblinMind",
        lua.globals().GM,
        name="@Budgets.lua",
    )
    lua.globals().check = check
    lua.execute(SCENARIOS)
    return not failures


if __name__ == "__main__":
    results = (run("Lua 5.1", lua51.LuaRuntime), run("LuaJIT 2.1", luajit21.LuaRuntime))
    sys.exit(0 if all(results) else 1)
