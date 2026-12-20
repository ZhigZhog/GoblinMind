#!/usr/bin/env python
"""Exercise the real wealth sampler on Lua 5.1 and LuaJIT."""

from pathlib import Path
import sys

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = """
function GetRealmName() return _REALM end
GM.Inventory = {
    OwnedLoaded = function() return true end,
    MailLoaded = function() return true end,
}

local function sample(name, realm, offset, gold)
    _NAME, _REALM, _NOW.t, GM.db._money = name, realm, 1700001000 + offset, gold
    GM.Budget.Sample()
end

local function history()
    local samples = {}
    for _, p in ipairs(GM.db.wealthHist) do
        samples[#samples + 1] = ("%s:%dc@%d"):format(tostring(p.c), p.g, p.t)
    end
    return table.concat(samples, ", ")
end

sample("Main", "Realm", 0, 500000)
sample("Alt", "Realm", 30, 1234)
check("switching characters within 60s", history(),
    "Main-Realm:500000c@1700001000, Alt-Realm:1234c@1700001030")

GM.db.wealthHist = nil
sample("Main", "Realm", 0, 500000)
sample("Main", "Realm", 60, 500001)
check("same character updates the existing 60s bucket", history(),
    "Main-Realm:500001c@1700001000")
sample("Main", "Realm", 61, 500001)
check("same character still deduplicates unchanged wealth", history(),
    "Main-Realm:500001c@1700001000")
sample("Alt", "Realm", 90, 500001)
check("switching characters with identical wealth", history(),
    "Main-Realm:500001c@1700001000, Alt-Realm:500001c@1700001090")

GM.db.wealthHist = nil
sample("Main", "", 0, 500000)
sample("Main", "Realm", 30, 500001)
check("resolving the realm updates the existing 60s bucket", history(),
    "Main-Realm:500001c@1700001000")
sample("Main", "", 45, 500002)
check("losing the realm does not discard the qualified tag", history(),
    "Main-Realm:500002c@1700001000")
sample("Main", "OtherRealm", 60, 1234)
check("same name on a known different realm keeps both samples", history(),
    "Main-Realm:500002c@1700001000, Main-OtherRealm:1234c@1700001060")

GM.db.wealthHist = nil
sample("Main", "", 0, 500000)
sample("Main", "Realm", 90, 500000)
-- realmCache recovers "OtherRealm" for the dark-window sample — a
-- bare "Main" tag would misfile it once the realm resolves, and the
-- later "Realm" read is a DIFFERENT char under the same name (kept
-- separate by the same-name-different-realm rule above)
check("same name across a realm change keeps both samples", history(),
    "Main-OtherRealm:500000c@1700001000, Main-Realm:500000c@1700001090")

GM.db.wealthHist = {{ t = 1700001000, g = 500000 }}
sample("Main", "Realm", 30, 500001)
check("untagged legacy sample still merges and gets tagged", history(),
    "Main-Realm:500001c@1700001000")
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
    lua.execute("SlashCmdList = {}")
    for filename in ("Core/Core.lua", "Model/Budgets.lua"):
        lua.execute(
            (ROOT / "addons" / "GoblinMind" / filename).read_text(encoding="utf-8"),
            "GoblinMind",
            lua.globals().GM,
            name=f"@{filename}",
        )
    lua.globals().check = check
    lua.execute(SCENARIOS)
    return not failures


if __name__ == "__main__":
    results = (run("Lua 5.1", lua51.LuaRuntime), run("LuaJIT 2.1", luajit21.LuaRuntime))
    sys.exit(0 if all(results) else 1)
