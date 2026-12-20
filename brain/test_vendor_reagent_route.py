#!/usr/bin/env python
"""Exercise vendor vs AH routing in real craft plans on Lua 5.1 and LuaJIT."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = r'''
local reagent, product, recipe = 101, 102, 201
local prices = {}
GoblinMindDB.vendorBuy = {}
GoblinMindCrafting = {
	recipes = { [recipe] = {
		itemID = product, name = "Test craft", mats = { { id = reagent, qty = 2 } },
	} },
	queue = {},
}
GM.ItemEntry = function(id) return prices[id] end
GM.TSMMarket = function() return nil end
GM.BagCount = function(id) return id == reagent and 1 or 0 end
GM.Inventory = { Count = function(id) return { bags = GM.BagCount(id) } end }
local plan
GM.PlanQueue.SetScanPlan = function(p) plan = p end
return function(entry, ah, vendor)
	plan = nil
	prices[reagent] = ah and { mkt = ah } or nil
	GoblinMindDB.vendorBuy[reagent] = vendor
	if entry == "QueueEmit" then
		GM.Crafting.QueueSet(recipe, 2)
		assert(GM.Crafting.QueueEmit())
	else
		GM.Crafting.Queue(recipe, 2)
	end
	-- plans chunk purchases into purse-bound waves (fd864f5) — the
	-- queue's real need is the SUM of the spend legs, not steps[1]
	local buy, firstBuy = 0, nil
	local kinds = {}
	for i, s in ipairs(plan.steps) do
		kinds[i] = s.kind
		if s.kind == "buy" or s.kind == "vendbuy" then
			buy = buy + s.qty
			firstBuy = firstBuy or s
		end
	end
	assert(firstBuy and firstBuy.itemID == reagent and buy == 3
		and firstBuy.bagBase == 1 and firstBuy.btag == "craft",
		"incorrect reagent purchase")
	return table.concat(kinds, ","), firstBuy.unit, firstBuy.desc
end
'''


SPLIT_FIXTURE = r'''
local reagent, product, recipe = 101, 102, 201
local pq = GM.PlanQueue
local bags, merchantOpen, calls, bought, crafted
GoblinMindCrafting = {
	recipes = { [recipe] = {
		itemID = product, name = "Test craft", mats = { { id = reagent, qty = 2 } },
	} },
	queue = {},
}
GoblinMindDB.vendorBuy = { [reagent] = 50 }
GM.ItemEntry = function(id) return id == reagent and { mkt = 75 } or nil end
GM.TSMMarket = function() return nil end
GM.Inventory = { Count = function(id)
	return id == reagent and { bags = bags, bank = 2 } or {}
end }
GM.AH = {}
GM.BagCount = function(id) return id == reagent and bags or 0 end
pq.SetScanPlan = function(plan) pq.plan, pq.stepIndex = plan, 1 end
pq.Refresh = function() end
-- the cast-complete event listener lives behind Init — without it
-- UNIT_SPELLCAST_SUCCEEDED lands on no frame and steps never tick
GM.Crafting.Init()
MerchantFrame = { IsShown = function() return merchantOpen end }
GetMerchantNumItems = function() return 1 end
GetMerchantItemLink = function() return "item:" .. reagent end
BuyMerchantItem = function(index, qty)
	assert(index == 1)
	calls, bought, bags = calls + 1, bought + qty, bags + qty
end
C_TradeSkillUI = {
	GetAllRecipeIDs = function() return { recipe } end,
	CraftRecipe = function(id, qty)
		assert(id == recipe)
		-- wave crafts consume the mats they were chunked for — the
		-- vendbuy leg's bag-delta check only sees real leftovers
		bags = bags - 2 * qty
		crafted = (crafted or 0) + qty
	end,
}
return function(entry, scenario)
	local vendorFirst = scenario == "vendor first"
	bags, merchantOpen, calls, bought, crafted = 0, vendorFirst, 0, 0, 0
	GM.Crafting.batchQty = nil
	if entry == "QueueEmit" then
		GM.Crafting.QueueSet(recipe, 2)
		assert(GM.Crafting.QueueEmit())
	else
		GM.Crafting.Queue(recipe, 2)
	end
	-- fd864f5 wave-chunked emit: FETCH → craft wave → vendbuy → craft
	-- wave, so the acquisition legs are found by kind, not position
	local fetch, vb, crafts = nil, nil, 0
	for _, s in ipairs(pq.plan.steps) do
		if s.kind == "fetch" then fetch = s
		elseif s.kind == "vendbuy" then vb = s
		elseif s.kind == "note" and s.verb == "CRAFT" then crafts = crafts + 1 end
	end
	assert(fetch and fetch.itemID == reagent and fetch.qty == 2)
	assert(vb and vb.itemID == reagent and vb.qty == 2)
	assert(crafts == 2)
	GM.Crafting.LineOpenFor = function() return true end
	local held = false
	if vendorFirst then
		-- merchant open, bank closed — FETCH leads the plan and holds
		-- until the pull lands; the vendor leg can't leapfrog it
		pq.ExecuteNext()
		held = pq.stepIndex == 1
		if held then
			bags = bags + 2 -- bank pull has now landed
			pq.ExecuteNext()
		end
	else
		if scenario == "covered manually" then bags = bags + 2 end
		bags = bags + 2 -- bank pull lands in bags
		pq.ExecuteNext()
	end
	assert(pq.stepIndex == 2, "fetch didn't finish")
	pq.ExecuteNext() -- craft wave 1 — a click fires the cast…
	-- …and the engine's own completion event is what finishes the step
	fire_event("UNIT_SPELLCAST_SUCCEEDED", "player", "c1", recipe)
	-- the batch-settle poll only releases C.batchQty once the clock
	-- has moved past the cast — the next click is refused otherwise
	_NOW.t = _NOW.t + 1.5 run_due()
	assert(pq.stepIndex == 3, "first craft didn't finish")
	merchantOpen = true
	pq.ExecuteNext() -- vendbuy — or satisfied by the manual bags
	assert(pq.stepIndex == 4, "vendor leg didn't finish")
	pq.ExecuteNext() -- craft wave 2
	fire_event("UNIT_SPELLCAST_SUCCEEDED", "player", "c2", recipe)
	_NOW.t = _NOW.t + 1.5 run_due()
	return fetch.bagBase, vb.bagBase, calls, bought, bags, crafted, held
end
'''


class VendorReagentRouteTest(unittest.TestCase):
    def test_reagent_purchase_route(self):
        cases = (
            (None, 50, "vendbuy", 50),
            (0, 50, "vendbuy", 50),
            (75, 50, "vendbuy", 50),
            (50, 50, "buy", 50),
            (25, 50, "buy", 25),
            (None, None, "buy", 0),
            (None, 0, "buy", 0),
        )
        for runtime in (lua51, luajit21):
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
            for name in ("Core/Theme", "Model/Pricing", "Model/Crafting"):
                path = ROOT / "addons/GoblinMind" / f"{name}.lua"
                lua.execute(path.read_text(encoding="utf-8"), "GoblinMind", lua.globals().GM)
            plan = lua.execute(FIXTURE)
            for entry in ("Queue", "QueueEmit"):
                for ah, vendor, kind, unit in cases:
                    with self.subTest(runtime=lua.lua_implementation, entry=entry,
                                      ah=ah, vendor=vendor):
                        steps, cost, desc = plan(entry, ah, vendor)
                        if ah is None and vendor == 50:
                            print(f"{lua.lua_implementation} {entry} no AH quote: "
                                  f"steps={steps} unit={cost} vendor_price={vendor}", flush=True)
                        # wave-chunked emit: spend legs may repeat, but
                        # every one must route to the expected source —
                        # and mail collection only pairs the AH route
                        legs = [k for k in steps.split(",")
                                if k in ("buy", "vendbuy")]
                        self.assertTrue(legs and all(k == kind for k in legs),
                                        f"{steps}: expected all spend legs {kind}")
                        self.assertEqual("mailcollect" in steps.split(","),
                                         kind == "buy")
                        self.assertEqual(cost, unit)
                        if kind == "vendbuy":
                            money = lua.globals().GM.Money
                            self.assertEqual(desc, f"vendor {money(vendor)}/ea · AH {money(ah or None)}")

    def test_split_reagent_acquisition(self):
        cases = (
            # wave-era math: the craft stub consumes its mats, so bags
            # end at 0 — 4 fetched/bought in, 2 crafts x 2 reagent out
            ("fetch first", (1, 2, 0, 2, False)),
            ("vendor first", (1, 2, 0, 2, True)),
            ("covered manually", (0, 0, 0, 2, False)),
        )
        for runtime in (lua51, luajit21):
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
            lua.execute("SlashCmdList = {}; GM.View.Register = function() end; print = function() end")
            for name in ("Core/Theme", "Core/Core", "Model/Pricing", "Model/Banking", "Model/Vendoring", "Plan/PlanQueue", "Model/Crafting"):
                path = ROOT / "addons/GoblinMind" / f"{name}.lua"
                lua.execute(path.read_text(encoding="utf-8"), "GoblinMind", lua.globals().GM)
            run = lua.execute(SPLIT_FIXTURE)
            for entry in ("Queue", "QueueEmit"):
                for scenario, expected in cases:
                    with self.subTest(runtime=lua.lua_implementation, entry=entry, scenario=scenario):
                        first, second, *result = run(entry, scenario)
                        calls, bought, bags, crafted, held = result
                        print(f"{lua.lua_implementation} {entry} {scenario}: "
                              f"baselines={first},{second} merchant_calls={calls} "
                              f"bought={bought} bags={bags}/4 crafts_requested={crafted}/2 "
                              f"fetch_held_at_closed_bank={held}", flush=True)
                        self.assertEqual(tuple(result), expected)


if __name__ == "__main__":
    unittest.main()
