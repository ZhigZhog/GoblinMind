#!/usr/bin/env python
"""Standalone buyout ladder: lot selection, bag/gold caps, skip, rescan,
the executor handoff, /goblin ladder and the Ask Book shift-click — the
real Reset/Ladder/PlanQueue/AH/MarketUI Lua under the WoW stub.

    python brain/test_buyout_ladder.py [--ref <git-ref>]
"""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21

import test_market_commodity_quote as market
import test_reset_planner as reset

ROOT = Path(__file__).resolve().parents[1]

SCENARIO = r'''
local LD, PQ = GM.Ladder, GM.PlanQueue
PQ.Refresh = function() end
PQ.Enqueue = function(plan)
	for i, s in ipairs(plan.steps) do
		local ok, err = PQ.ValidateStep(s)
		if not ok then return nil, "step " .. i .. ": " .. err end
	end
	PQ.plan, PQ.stepIndex = plan, 1
	return true
end
local id, gear = 123, 456
local function fresh(gold)
	GoblinMindSettings._money = gold or 100000
	GoblinMindHistory.resets = {}
	PQ.plan, PQ.stepIndex = nil, 1
	FREE = 99
end
local function ladder()
	return { { unit = 320, qty = 10 }, { unit = 300, qty = 10 },
		{ unit = 310, qty = 4, own = true }, { unit = 1200, qty = 5 } }
end
local function legs(plan, from)
	local t = {}
	for i = from or 1, #plan.steps do
		local s = plan.steps[i]
		t[#t + 1] = s.kind .. (s.auctionID and (" #" .. s.auctionID) or "")
			.. ":" .. s.qty .. (s.total and ("=" .. s.total) or "")
			.. (s.bagBase and ("@" .. s.bagBase) or "")
	end
	return table.concat(t, ",")
end
local function emit(asks, opts)
	local plan, err = LD.Emit(asks.id or id, asks, opts)
	return plan and legs(plan) or err
end

fresh()
check("commodity: every honest unit up to the ceiling, own lot skipped",
	emit(ladder(), { maxUnit = 320 }), "buy:20=6200,mailcollect:20@0")
check("plan carries spend, units and ceiling for the planner summary",
	PQ.plan.mode .. " " .. PQ.plan.spend .. " " .. PQ.plan.qty .. " " .. PQ.plan.maxUnit,
	"ladder 6200 20 320")
check("expected unit is the batch's average, not the ceiling",
	PQ.plan.steps[1].unit, 310)
check("a ceiling between levels stops at the cheaper level",
	emit(ladder(), { maxUnit = 319 }), "buy:10=3000,mailcollect:10@0")
check("quantity cap takes the next level in part",
	emit(ladder(), { maxUnit = 2000, maxQty = 15 }), "buy:15=4600,mailcollect:15@0")
fresh(5000)
check("gold caps the ladder at what it can pay for",
	emit(ladder(), { maxUnit = 2000 }), "buy:16=4920,mailcollect:16@0")
fresh()
FREE = 1
check("free bag slots cap the ladder: collected stock stays in the bags",
	emit(ladder(), { maxUnit = 320 }), "buy:10=3000,mailcollect:10@0")

fresh()
local lots = { id = gear,
	{ id = 1, unit = 500, qty = 1 }, { id = 2, unit = 600, qty = 1 },
	{ unit = 650, qty = 1 }, { id = 3, unit = 700, qty = 1, total = 700 },
	{ id = 4, unit = 800, qty = 1 } }
check("gear buys whole lots by auction id, book lots skipped",
	emit(lots, { maxUnit = 700 }),
	"buy #1:1=500,buy #2:1=600,buy #3:1=700,mailcollect:3@0")
PQ.SkipStep()
check("skipping one lot takes it out of the collect and the spend",
	legs(PQ.plan, PQ.stepIndex) .. " " .. PQ.plan.spend .. " " .. PQ.plan.qty,
	"buy #2:1=600,buy #3:1=700,mailcollect:2@0 1300 2")
FREE = 2
check("gear takes only the lots its free bag slots hold",
	emit(lots, { maxUnit = 700 }), "buy #1:1=500,buy #2:1=600,mailcollect:2@0")
check("book-only gear ladder asks for a scan",
	emit({ id = gear, { unit = 500, qty = 1 } }, { maxUnit = 700 }),
	"scan the item — book lots can't be bought out")
check("nothing at or under the ceiling",
	emit(ladder(), { maxUnit = 299 }),
	"nothing you can afford is listed at or under that price")
check("no ceiling, no ladder", emit(ladder(), {}), "set a unit-price ceiling for the ladder")
FREE = 0
check("full bags refuse the ladder", emit(ladder(), { maxUnit = 320 }),
	"bags full — the ladder collects into your bags; free a slot")

-- the emitted steps run through the real executors
fresh()
local calls = {}
C_AuctionHouse = C_AuctionHouse or {}
C_AuctionHouse.StartCommoditiesPurchase = function(i, q, u) calls[#calls + 1] = "start " .. i .. " " .. q .. " " .. u end
C_AuctionHouse.ConfirmCommoditiesPurchase = function(i, q) calls[#calls + 1] = "confirm " .. i .. " " .. q end
C_AuctionHouse.PlaceBid = function(a, t) calls[#calls + 1] = "buyout #" .. a .. " " .. t end
C_AuctionHouse.CancelCommoditiesPurchase = function() calls[#calls + 1] = "cancel" end
GM.AH.open = true
LD.Emit(id, ladder(), { maxUnit = 320 })
GM.AH.Execute(PQ.plan.steps[1])
fire_event("COMMODITY_PRICE_UPDATED", 310, 6200)
GM.AH.Execute({ kind = "confirm" })
LD.Emit(gear, lots, { maxUnit = 600 })
GM.AH.Execute(PQ.plan.steps[1])
check("commodity batch stages one quote and confirms; gear lot buys out by id",
	table.concat(calls, " | "), "start 123 20 310 | confirm 123 20 | buyout #1 500")
GM.AH.pendingConfirm = nil
calls = {}
LD.Emit(id, ladder(), { maxUnit = 320 })
GM.AH.Execute(PQ.plan.steps[1])
fire_event("COMMODITY_PRICE_UPDATED", 330, 6600)
check("a quote averaging over the ceiling is canceled, not confirmable",
	table.concat(calls, " | ") .. " " .. tostring(GM.AH.pendingConfirm)
		.. " " .. tostring(GM.AH.Execute({ kind = "confirm" })),
	"start 123 20 310 | cancel nil false")
GM.AH.Execute(PQ.plan.steps[1])
fire_event("COMMODITY_PRICE_UPDATED", 315, 6300)
check("a quote that drifts but stays under the ceiling stays confirmable",
	GM.AH.pendingConfirm and GM.AH.pendingConfirm.quote, 6300)
GM.AH.pendingConfirm = nil

-- a replacement ladder drops the old plan's staged quote
fresh()
LD.Emit(id, ladder(), { maxUnit = 320 })
GM.AH.pendingConfirm = { itemID = id, qty = 20, unit = 310, quote = 6200 }
LD.Emit(id, ladder(), { maxUnit = 300 })
check("re-emitting a ladder drops the replaced plan's staged quote",
	tostring(GM.AH.pendingConfirm) .. " " .. legs(PQ.plan), "nil buy:10=3000,mailcollect:10@0")
local sent = { itemID = id, qty = 10, unit = 300, quote = 3000, sent = true }
GM.AH.pendingConfirm = sent
check("a purchase awaiting the server blocks a new ladder for the item",
	emit(ladder(), { maxUnit = 320 }) .. " " .. tostring(GM.AH.pendingConfirm == sent),
	"wait for the current purchase to finish true")
GM.AH.pendingConfirm = nil

-- RESCAN re-emits from a fresh scan; bought units leave the cap
fresh()
LD.Emit(id, ladder(), { maxUnit = 2000, maxQty = 40 })
PQ.stepIndex = 2
GM.AH.ScanItem = function(i, _, done) done({ { unit = 330, qty = 30 } }) end
local done
LD.Rescan(PQ.plan, function(ok, err) done = ok and "ok" or err end)
check("rescan re-emits what is still listed, minus units already bought",
	done .. " " .. legs(PQ.plan), "ok buy:15=4950,mailcollect:15@0")
'''

COMMAND_SCENARIO = r'''
local PQ = GM.PlanQueue
GM.Budget = { ParseMoney = function(s) return s == "3s20c" and 320 or tonumber(s) end }
GoblinMindSettings._money = 100000
FREE = 99
local scanned
GM.AH.ScanItem = function(i, _, done)
	scanned = i
	done({ { unit = 300, qty = 10 }, { unit = 320, qty = 10 }, { unit = 400, qty = 3 } })
end
GM.AH.open = true
PQ.itemID = 123
COMMANDS["ladder"]("3s20c 12")
check("/goblin ladder scans the planner item and emits the capped ladder",
	scanned .. " " .. PQ.plan.mode .. " " .. PQ.plan.steps[1].qty .. " " .. PQ.plan.steps[1].total,
	"123 ladder 12 3640")
local prints = #_PRINTS
COMMANDS["ladder"]("")
check("/goblin ladder with no price prints usage", _PRINTS[prints + 1],
	"usage: /goblin ladder <max unit price, e.g. 12g50s> [qty]")
'''

MARKET_SCENARIO = r'''
local market, ah, PQ = GM.MarketUI, GM.AH, GM.PlanQueue
local queued
PQ.Enqueue = function(plan) queued = plan PQ.plan, PQ.stepIndex = plan, 1 return true end
GM.Ledger = { Expect = function() end, Unexpect = function() end }
C_AuctionHouse = { StartCommoditiesPurchase = function() error("shift-click must not buy") end }
GM.ItemEntry = function() end
GetMoney = function() return 100000 end
GM.CarriedContainerList = function() return { 0 } end
C_Container = { GetContainerNumSlots = function() return 99 end,
	GetContainerItemInfo = function() return nil end }
ah.open = true
ah.ScanItem = function() end
IsShiftKeyDown = function() return SHIFT end
local page = market.Build(CreateFrame("Frame"), {})
market.SetItem(123)
page:Show()
market.M.asks = { { qty = 5, unit = 1500 }, { qty = 7, unit = 1600 }, { qty = 9, unit = 1700 } }
market.Refresh()
SHIFT = true
page.askRows[2].act._scripts.OnClick()
SHIFT = false
CHECK("shift-click BUY emits a ladder through that row's price",
	queued and (queued.mode .. " " .. queued.steps[1].qty .. " " .. queued.steps[1].total), "ladder 12 18700")
CHECK("shift-click stages no quote", ah.pendingConfirm, nil)
market.Refresh()
CHECK("the ladder runs in the Market plan pane with its controls",
	tostring(page.exec.visible) .. " " .. tostring(page.skip.visible) .. " "
		.. tostring(page.rescan.visible), "true true true")
'''


def git_source(ref, path):
    if not ref:
        return (ROOT / path).read_text(encoding="utf-8")
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT).decode("utf-8")


def run(label, runtime, ref):
    results = []

    def check(name, actual, expected):
        ok = actual == expected
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual}"
              + ("" if ok else f" (expected {expected})"))

    def load(lua, module):
        lua.execute(git_source(ref, f"addons/GoblinMind/{module}"),
                    "GoblinMind", lua.globals().GM, name=f"@{module}")

    def guarded(fn):
        try:
            fn()
        except Exception as e:  # missing module on the base ref
            check("scenario runs", str(e).splitlines()[0], "no error")

    def model():
        lua = runtime()
        lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
        lua.execute(reset.SETUP)
        for module in ("Model/AH.lua", "Model/Auctioning.lua", "Model/TradePlan.lua", "Plan/PlanQueue.lua",
                       "Model/Intel.lua", "Model/Reset.lua", "Model/Ladder.lua"):
            load(lua, module)
        lua.globals().check = check
        lua.execute(SCENARIO)
        lua.execute("GM.Widgets = { Btn = function(...) return {} end }")
        for module in ("Core/ViewMgr.lua", "AH/AHUI.lua"):
            load(lua, module)
        lua.execute(COMMAND_SCENARIO)

    def page():
        lua = runtime()
        lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
        lua.execute(market.SETUP)
        for module in ("Core/Theme", "Core/Core", "Core/ViewMgr", "Model/AH", "Model/Ops", "Model/Reset", "Model/Ladder", "AH/MarketUI"):
            load(lua, f"{module}.lua")
        lua.globals().CHECK = check
        lua.execute(MARKET_SCENARIO)

    guarded(model)
    guarded(page)
    print(f"{label}: {sum(results)}/{len(results)} checks passed")
    return bool(results) and all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon Lua at this git ref")
    args = parser.parse_args()
    results = (run("Lua 5.1", lua51.LuaRuntime, args.ref),
               run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref))
    raise SystemExit(0 if all(results) else 1)
