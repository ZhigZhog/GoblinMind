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
	local step = plan.steps[1]
	assert(step.itemID == reagent and step.qty == 3 and step.bagBase == 1
		and step.btag == "craft", "incorrect reagent purchase")
	local kinds = {}
	for i, s in ipairs(plan.steps) do kinds[i] = s.kind end
	return table.concat(kinds, ","), step.unit, step.desc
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
		crafted = qty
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
	local first, second, last = unpack(pq.plan.steps)
	assert(first.kind == (vendorFirst and "vendbuy" or "fetch"))
	assert(second.kind == (vendorFirst and "fetch" or "vendbuy"))
	assert(first.itemID == reagent and first.qty == 2)
	assert(second.itemID == reagent and second.qty == 2)
	assert(last.recipeID == recipe and last.qty == 2)
	if not vendorFirst then bags = 2 end -- bank pull has landed in bags
	pq.ExecuteNext()
	assert(pq.stepIndex == 2, "first step didn't finish")
	local held = false
	if vendorFirst then
		merchantOpen = false
		pq.ExecuteNext() -- bank still closed: vendor units must not satisfy FETCH
		held = pq.stepIndex == 2
		if held then
			bags = bags + 2 -- bank pull has now landed
			pq.ExecuteNext()
		end
	else
		if scenario == "covered manually" then bags = bags + 2 end
		merchantOpen = true
		pq.ExecuteNext()
	end
	assert(pq.stepIndex == 3, "acquisition steps didn't finish")
	pq.ExecuteNext()
	return first.bagBase, second.bagBase, calls, bought, bags, crafted, held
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
            for name in ("Theme", "Pricing", "Crafting"):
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
                        expected = "vendbuy,note" if kind == "vendbuy" else "buy,mailcollect,note"
                        self.assertEqual((steps, cost), (expected, unit))
                        if kind == "vendbuy":
                            money = lua.globals().GM.Money
                            self.assertEqual(desc, f"vendor {money(vendor)}/ea · AH {money(ah or None)}")

    def test_split_reagent_acquisition(self):
        cases = (
            ("fetch first", (1, 2, 4, 2, False)),
            ("vendor first", (1, 2, 4, 2, True)),
            ("covered manually", (0, 0, 4, 2, False)),
        )
        for runtime in (lua51, luajit21):
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
            lua.execute("SlashCmdList = {}; GM.View.Register = function() end; print = function() end")
            for name in ("Theme", "Core", "Pricing", "Banking", "Vendoring", "PlanQueue", "Crafting"):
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
