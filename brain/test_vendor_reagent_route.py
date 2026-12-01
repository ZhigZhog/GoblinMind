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


if __name__ == "__main__":
    unittest.main()
