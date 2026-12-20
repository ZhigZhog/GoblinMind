#!/usr/bin/env python
"""Exercise the tooltip posting-price row under Lua 5.1 and LuaJIT."""

import argparse
from pathlib import Path
import re
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = Path("addons/GoblinMind")
LABEL = "Post min/normal/max"
CASES = (
    ("missing min", ("dbhistorical", "dbmarket", "5g"), "— / 2g 45s 0c / 5g 0s 0c"),
    ("missing normal", ("1g", "dbhistorical", "5g"), "1g 0s 0c / — / 5g 0s 0c"),
    ("missing max", ("1g", "dbmarket", ""), "1g 0s 0c / 2g 45s 0c / —"),
    ("all missing", ("dbhistorical", "dbhistorical", ""), "— / — / —"),
    ("all present", ("1g", "dbmarket", "5g"), "1g 0s 0c / 2g 45s 0c / 5g 0s 0c"),
)

FIXTURE = r"""
local prefs = {
    embeddedTooltip = true,
    vendorSellTooltip = false,
    moduleTooltips = { Auctioning = { postQuantity = true, operationPrices = true } },
}
GM.db = {}
GM.Model = { Pref = function(key) if key == "tooltip" then return prefs end end }
GM.AH = {}
GM.Ledger = { Avg = function() end }
GM.Inventory = { Count = function() return { total = 0 } end }
GM.ItemEntry = function() return { mb = 22700, mkt = 24500, sup = 8 } end
GM.DataAge = function() return 180 end
GM.RealmAge = GM.DataAge
GM.FmtAge = function(seconds) return floor(seconds / 60) .. "m" end
GM.TSMMarket = function() end

local postcall, rows
Enum = { TooltipDataType = { Item = 0 } }
TooltipDataProcessor = { AddTooltipPostCall = function(kind, callback)
    assert(kind == Enum.TooltipDataType.Item)
    postcall = callback
end }
GameTooltip = {
    AddLine = function(_, left, ...) tinsert(rows, {left, nil, ...}) end,
    AddDoubleLine = function(_, ...) tinsert(rows, {...}) end,
    Show = function() end,
}
function IsShiftKeyDown() return false end

function Render(minimum, normal, maximum)
    GM.Groups.OpSetLocal("Base Group", "auctioning", "postCap", 5)
    GM.Groups.OpSetLocal("Base Group", "auctioning", "min", minimum)
    GM.Groups.OpSetLocal("Base Group", "auctioning", "normal", normal)
    GM.Groups.OpSetLocal("Base Group", "auctioning", "max", maximum)
    rows = {}
    postcall(GameTooltip, { id = 123456 })
    return rows
end
"""


def load(runtime, ref=None):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(FIXTURE)
    for name in (
        "Core/Theme.lua", "Core/ViewMgr.lua", "Model/Pricing.lua",
        "Model/Groups.lua", "AH/module.lua", "System/Tooltip.lua", "System/module.lua",
    ):
        path = ADDON / name
        if ref and name in ("Core/ViewMgr.lua", "AH/module.lua", "System/module.lua"):
            continue
        source = (
            subprocess.check_output(["git", "show", f"{ref}:{path.as_posix()}"], cwd=ROOT).decode("utf-8")
            if ref else (ROOT / path).read_text(encoding="utf-8")
        )
        lua.execute(source, "GoblinMind", lua.globals().GM)
    lua.globals().GM.Groups.Init()
    return lua


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load the addon files from this Git ref instead of the working tree")
    args = parser.parse_args()
    ok = True
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
        lua = load(runtime, args.ref)
        for case, formulas, expected in CASES:
            rows = lua.globals().Render(*formulas)
            actual = [re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", row[2]) for row in rows.values() if row[1] == LABEL]
            if actual != [expected]:
                print(f"FAIL {name} ({case}): expected {[expected]!r}, got {actual!r}")
                ok = False
            else:
                print(f"PASS {name} ({case}): {actual[0]}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
