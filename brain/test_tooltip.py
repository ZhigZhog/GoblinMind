#!/usr/bin/env python
"""Exercise item-tooltip post-calls and optionally compare to a git revision."""

import argparse
from pathlib import Path
import subprocess
from time import perf_counter

from lupa.lua51 import LuaRuntime


ROOT = Path(__file__).resolve().parents[1]
TOOLTIP = "addons/GoblinMind/System/Tooltip.lua"
TOOLTIP_MODULES = (
    "addons/GoblinMind/Core/ViewMgr.lua",
    "addons/GoblinMind/Ledger/module.lua",
    "addons/GoblinMind/AH/module.lua",
    "addons/GoblinMind/Craft/module.lua",
    "addons/GoblinMind/Ops/module.lua",
    "addons/GoblinMind/Vendor/module.lua",
    "addons/GoblinMind/Gather/module.lua",
    "addons/GoblinMind/System/module.lua",
)
CALLS = 10_000
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")

FIXTURE = r"""
local postCall, capture, lines
local shift = false
GameTooltip = {
	AddLine = function(_, ...) if capture then lines[#lines + 1] = {...} end end,
	AddDoubleLine = function(_, ...) if capture then lines[#lines + 1] = {...} end end,
	Show = function() end,
}
Enum = { TooltipDataType = { Item = 0 } }
TooltipDataProcessor = { AddTooltipPostCall = function(kind, fn)
	assert(kind == Enum.TooltipDataType.Item)
	postCall = fn
end }
function IsShiftKeyDown() return shift end
function strsplit(delim, text)
	local i, j = text:find(delim, 1, true)
	if not i then return text end
	return text:sub(1, i - 1), strsplit(delim, text:sub(j + 1))
end

local tooltip = { embeddedTooltip = true }
GM.db = { tooltip = tooltip }
GM.Model = { Pref = function(key, default)
	if GM.db[key] == nil then GM.db[key] = default end
	return GM.db[key]
end }
local prices = {
	dbminbuyout = 1200, dbmarket = 1700, dbhistorical = 1500,
	dbregionmarketavg = 1650, dbregionhistorical = 1600,
	dbregionsalerate = 3, dbregionsalepercent = 0.33,
	dbregionsale = 1300, dbrecent = 1800, crafting = 1000, matprice = 1250,
	vendorbuy = 200, destroy = 800,
}
GM.Pricing = { Eval = function(key) return prices[key] or tonumber(key) end }
GM.Money = function(v) return format("%.0fc", v) end
GM.FmtAge = function(v) return v .. "s" end
GM.VelRate = function(v) return format("%.1f", v) end
GM.RealmAge = function() return 120 end
GM.DataAge = GM.RealmAge
GM.AH = {}
GM.TSMMarket = function() return 1750 end
local item = { sup = 12, p = 1700, mb = 1200, p10 = 1400, p90 = 2000, reset = 1 }
GM.ItemEntry = function() return item end
GM.VendorSellPrice = function() return 100 end
GM.Groups = {
	OP_TYPES = { "auctioning", "shopping", "sniper", "crafting",
		"mailing", "vendoring", "warehousing", "destroying" },
	GroupForItem = function() return "Materials/Ore" end,
	db = { groups = { Materials = { ops = { auctioning = true } } } },
	GetOps = function() return { postCap = 5, stackSize = 10 } end,
	EvalOp = function() return 1100 end,
}
local inv = { total = 8, bags = 2, bank = 3, auction = 1, mail = 2, guild = 0 }
GM.Inventory = { Count = function() return inv end }
local ctx = { lstats = {
	buyQ = 2, buyT = 2100, buyMin = 1000, buyMax = 1100, lastBuy = time() - 200,
	sellQ = 3, sellT = 4200, sellMin = 1300, sellMax = 1500, lastSell = time() - 100,
} }
GM.Ctx = function() return ctx end
local stats = { saleRate = 0.5, expireSinceSell = 3, cancelSinceSell = 1 }
GM.Ledger = { Avg = function() return 1050 end, Stats = function() return stats end }
GoblinMindPrices = { customSources = { margin = "2800" } }

local data = { id = 123, guid = "Item-123" }
function PreparePreset(name)
	local tt = GM.Tooltip
	tt.ApplyPreset(name == "custom" and "everything" or name)
	if name == "custom" then tt.SetOption("minBuyout", "AuctionDB", false) end
	assert(tt.CurrentPreset() == name)
end

function RunHovers(n)
	for i = 1, n do postCall(GameTooltip, data) end
end

function ParityCases()
	local tt = GM.Tooltip
	local snapshots = {}
	local function snapshot(label)
		capture, lines = true, {}
		RunHovers(1)
		capture = false
		local rows = {}
		for i, line in ipairs(lines) do rows[i] = table.concat(line, "|") end
		snapshots[#snapshots + 1] = { label, tt.CurrentPreset(), table.concat(rows, "\n") }
		local descriptors = {}
		for i, d in ipairs(tt.OptionEntries()) do descriptors[i] = d.key end
		snapshots[#snapshots][4] = table.concat(descriptors, "|")
		return function(left, right)
			for _, line in ipairs(lines) do
				if line[1] == left and (not right or line[2] == right) then return true end
			end
			return false
		end
	end

	PreparePreset("simple")
	assert(not snapshot("Simple")("    range"))
	PreparePreset("everything")
	local has = snapshot("Everything")
	assert(has("    range") and has("margin", "2800c"))
	shift = true
	assert(snapshot("Shift totals")("You sold ×3", "4200c total"))
	shift = false
	PreparePreset("custom")
	assert(not snapshot("Custom")("Lowest buyout"))
	tt.SetOption("minBuyout", "AuctionDB", true)
	assert(snapshot("Option set")("Lowest buyout", "1200c"))
	tooltip.moduleTooltips.AuctionDB.marketValue = "none"
	assert(not snapshot("Direct option edit")("Typical price"))
	prices.dbminbuyout = 2400
	assert(snapshot("Price changed")("Lowest buyout", "2400c"))

	local sources = GoblinMindPrices.customSources
	sources.margin = "3700"
	assert(snapshot("Formula edited")("margin", "3700c"))
	sources.extra = "4800"
	assert(not snapshot("Source added, disabled")("extra"))
	tt.SetOption("customPriceTooltips.extra", nil, true)
	assert(snapshot("Source enabled")("extra", "4800c"))
	sources.margin = nil
	assert(not snapshot("Source removed")("margin"))
	GoblinMindPrices.customSources = { margin = "5600" }
	has = snapshot("Source replaced at same count")
	assert(has("margin", "5600c") and not has("extra"))
	return snapshots
end
"""


def load(source):
    # Count full registry and deduplicated settings descriptor builds, not lookups.
    build = "BuildSections" if "local function BuildSections()" in source else "Sections"
    registry = f"local function {build}()\n"
    descriptors = "\tlocal seen, out = {}, {}\n"
    for anchor, counter in ((registry, "registryBuilds"), (descriptors, "optionBuilds")):
        assert source.count(anchor) == 1, f"Missing build anchor: {anchor!r}"
        source = source.replace(anchor, f"{anchor}\t{counter} = {counter} + 1\n", 1)
    lua = LuaRuntime()
    lua.execute(STUB)
    lua.execute(FIXTURE)
    lua.execute("registryBuilds, optionBuilds = 0, 0")
    if "TT.RegisterSection" in source:
        gm = lua.globals().GM
        lua.execute((ROOT / TOOLTIP_MODULES[0]).read_text(encoding="utf-8"), "GoblinMind", gm)
        for mod in TOOLTIP_MODULES[1:-1]:
            lua.execute((ROOT / mod).read_text(encoding="utf-8"), "GoblinMind", gm)
        lua.execute(source, "GoblinMind", gm)
        lua.execute((ROOT / TOOLTIP_MODULES[-1]).read_text(encoding="utf-8"), "GoblinMind", gm)
    else:
        lua.execute(source, "GoblinMind", lua.globals().GM)
    return lua


def measure(source, preset):
    lua = load(source)
    g = lua.globals()
    g.PreparePreset(preset)
    g.RunHovers(1)
    lua.execute('registryBuilds, optionBuilds = 0, 0; collectgarbage("collect"); collectgarbage("stop")')
    heap = lua.eval('function() return collectgarbage("count") end')
    start_kib = heap()
    start = perf_counter()
    g.RunHovers(CALLS)
    elapsed_ms = (perf_counter() - start) * 1000
    return elapsed_ms, g.registryBuilds, g.optionBuilds, heap() - start_kib


def snapshots(source):
    cases = load(source).globals().ParityCases()
    return [tuple(case[i] for i in range(1, 5)) for case in cases.values()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", help="git revision for before/after and exact line parity")
    args = parser.parse_args()
    after = (ROOT / TOOLTIP).read_text(encoding="utf-8")
    before = None
    if args.baseline:
        before = subprocess.check_output(
            ["git", "show", f"{args.baseline}:{TOOLTIP}"], cwd=ROOT
        ).decode("utf-8")

    after_cases = snapshots(after)
    if before is not None:
        before_cases = snapshots(before)
        assert len(before_cases) == len(after_cases)
        for old, new in zip(before_cases, after_cases):
            assert old == new, f"{old[0]} changed:\nBefore: {old[1:]}\nAfter: {new[1:]}"
        print(f"PASS: exact tooltip lines, preset and descriptor order in {len(after_cases)} cases")
    else:
        print(f"PASS: expected live tooltip lines in {len(after_cases)} cases")

    print(f"\n{CALLS:,} warmed item post-calls per row; Lua GC stopped during measurement")
    print("| Preset | Version | Time (ms) | Registry builds | Option builds | Allocated KiB |")
    print("| --- | --- | ---: | ---: | ---: | ---: |")
    for preset in ("simple", "everything", "custom"):
        for name, source in (("Before", before), ("After", after)):
            if source is None:
                continue
            ms, registry, options, kib = measure(source, preset)
            print(f"| {preset.title()} | {name} | {ms:,.2f} | {registry:,} | {options:,} | {kib:,.2f} |")
            if name == "After":
                assert registry == options == 0, f"{preset} rebuilt warmed tooltip metadata"


if __name__ == "__main__":
    main()
