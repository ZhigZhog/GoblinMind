#!/usr/bin/env python
"""Exercise the Simple tooltip hint under Lua 5.1 and LuaJIT."""

import argparse
from pathlib import Path
import re
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
TOOLTIP = "addons/GoblinMind/System/Tooltip.lua"
HINT = ("Shift: lifetime totals", None)

STUB = r"""
local prefs = { embeddedTooltip = true }
local prices = { dbminbuyout = 11900, dbmarket = 12500 }
GM = {
    db = {},
    Options = { Register = function() end },
    Model = { Pref = function(key) if key == "tooltip" then return prefs end end },
    Groups = {},
    AH = {},
    Ledger = { Avg = function() end },
    Inventory = { Count = function() return { total = 0 } end },
    Pricing = { Eval = function(key) return prices[key] end },
    VendorSellPrice = function() return 400 end,
    ItemEntry = function() return { sup = 8 } end,
    DataAge = function() return 180 end,
    RealmAge = function() return 180 end,
    FmtAge = function(seconds) return seconds / 60 .. "m" end,
    TSMMarket = function() end,
    Ctx = function(id)
        if id == 1 then
            return { lstats = {
                buyQ = 2, buyT = 22000, buyMin = 11000, buyMax = 11000,
                sellQ = 4, sellT = 50000, sellMin = 12500, sellMax = 12500,
            } }
        elseif id == 2 then
            return { lstats = { buyQ = 2, buyT = 22000, buyMin = 11000, buyMax = 11000 } }
        end
    end,
}

local shift, postcall, rows
Enum = { TooltipDataType = { Item = 0 } }
TooltipDataProcessor = {
    AddTooltipPostCall = function(kind, callback)
        assert(kind == Enum.TooltipDataType.Item)
        postcall = callback
    end,
}
GameTooltip = {
    AddLine = function(_, left) tinsert(rows, {left}) end,
    AddDoubleLine = function(_, left, right) tinsert(rows, {left, right}) end,
    Show = function() end,
}
function IsShiftKeyDown() return shift end

function Render(preset, id, held)
    shift, rows = held, {}
    GM.Tooltip.ApplyPreset(preset)
    assert(GM.Tooltip.CurrentPreset() == preset)
    postcall(GameTooltip, { id = id })
    return rows
end
"""


def render(runtime, source, preset="simple", item=1, shift=False):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(STUB)
    gm = lua.globals().GM
    lua.execute((ADDON / "Core/Theme.lua").read_text(encoding="utf-8"), "GoblinMind", gm)
    if "TT.RegisterSection" in source:
        lua.execute((ADDON / "Core/ViewMgr.lua").read_text(encoding="utf-8"), "GoblinMind", gm)
        for mod in ("Ledger/module.lua", "AH/module.lua", "Craft/module.lua",
                    "Ops/module.lua", "Vendor/module.lua", "Gather/module.lua"):
            lua.execute((ADDON / mod).read_text(encoding="utf-8"), "GoblinMind", gm)
        lua.execute(source, "GoblinMind", gm)
        lua.execute((ADDON / "System/module.lua").read_text(encoding="utf-8"), "GoblinMind", gm)
    else:
        lua.execute(source, "GoblinMind", gm)
    return [(row[1], row[2]) for row in lua.globals().Render(preset, item, shift).values()]


def plain(text):
    return re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load Tooltip.lua from this Git ref instead of the working tree")
    args = parser.parse_args()
    source = (
        subprocess.check_output(["git", "show", f"{args.ref}:{TOOLTIP}"], cwd=ROOT).decode("utf-8")
        if args.ref else (ROOT / TOOLTIP).read_text(encoding="utf-8")
    )
    ok = True
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
        try:
            simple = render(runtime, source)
            shifted = render(runtime, source, shift=True)
            no_history = render(runtime, source, item=2)
            trader = render(runtime, source, preset="trader")
            assert plain(dict(simple)["You sold ×4"]) == "avg 1g 25s 0c"
            assert plain(dict(shifted)["You sold ×4"]) == "5g 0s 0c total"
            assert "Lowest buyout" in dict(no_history) and "Your history" not in dict(no_history)
            assert HINT not in no_history
            assert {"You bought ×2", "You sold ×4"} <= dict(trader).keys() and HINT not in trader
            assert simple.count(HINT) == 1, "Simple sale row rendered, but expected exactly one Shift hint"
            assert shifted.count(HINT) == 1, "expected exactly one Shift hint when held"
        except AssertionError as error:
            print(f"FAIL {name}: {error}")
            ok = False
        else:
            print(f"PASS {name}: Simple sale shows one Shift hint and switches avg to total; no hint without history or in Trader")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
