#!/usr/bin/env python
"""Drive real Crafting.MatPrice/Economics through real GM.Price with lupa."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
MODULES = ("Model/Pricing", "Model/Crafting")
SETUP = r'''
local market = { [1] = 500, [5] = 500, [10] = 9000 }
local farm = { [3] = 70, [4] = 90, [5] = 60 }
GM.ItemEntry = function(id) return market[id] and { p = market[id] } end
GM.TSMMarket = function() end
GM.Drops = { FarmCost = function(id) return farm[id] end }
GM.Inventory = { Count = function() return { total = 0 } end }
GoblinMindDB = { vendorBuy = { [1] = 400, [2] = 40, [4] = 120 } }
GoblinMindCrafting = { recipes = { [100] = { itemID = 10, numMade = 1,
	mats = { { id = 2, qty = 10 }, { id = 3, qty = 10 } } } } }
'''
FIXTURE = r'''
return {
	mat = function(id) return GM.Crafting.MatPrice(id) end,
	recipe = function()
		local e = GM.Crafting.Economics(100, 1)
		return e.priced, e.fullCost, e.profit
	end,
}
'''


def cases(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    for name in MODULES:
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)


class CraftMatPriceTest(unittest.TestCase):
    def test_routes_without_ah_quote(self):
        mats = (
            ("AH + vendor: cheaper vendor wins", 1, 400),
            ("vendor only", 2, 40),
            ("farm only", 3, 70),
            ("vendor + farm: cheaper farm wins", 4, 90),
            ("AH + farm, no vendor: farm wins", 5, 60),
        )
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            fx = cases(runtime)
            for name, item, want in mats:
                got = fx.mat(item)
                print(f"{label:7} {name:34} -> {got}")
                with self.subTest(runtime=label, case=name):
                    self.assertEqual(got, want)
            got = fx.recipe()
            print(f"{label:7} {'recipe (10x vendor, 10x farm mat)':34} -> {got}")
            with self.subTest(runtime=label, case="recipe"):
                self.assertEqual(got, (True, 1100, 7900))


if __name__ == "__main__":
    unittest.main(verbosity=2)
