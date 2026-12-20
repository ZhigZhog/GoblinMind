#!/usr/bin/env python
"""Exercise real vendor buys through PlanQueue on Lua 5.1 and LuaJIT."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
FIXTURE = r'''
local PQ = GM.PlanQueue
local id, qty = 101, 4
local bags, money, capacity, calls = 0, 0, 0, 0
local step = {kind = "vendbuy", itemID = id, qty = qty, unit = 50, bagBase = 0}
PQ.plan = {steps = {step, {kind = "note"}}, mode = "craft"}
PQ.Refresh = function() end
GM.AH = {}
GM.Print = function(s) _PRINTS[#_PRINTS + 1] = s end
MerchantFrame = {IsShown = function() return true end}
GetMerchantNumItems = function() return 1 end
GetMerchantItemLink = function() return "|Hitem:101|h[Reagent]|h" end
GetMerchantItemMaxStack = function() return 2 end
GetMoney = function() return money end
GetItemCount = function(item) return item == id and bags or 0 end
GetContainerNumSlots = function(bag) return bag == 0 and 1 or 0 end
GetContainerItemInfo = function(bag, slot)
	if bags > 0 then return nil, bags, nil, nil, nil, nil, GetMerchantItemLink() end
end
ERR_NOT_ENOUGH_MONEY = "Not enough money"
ERR_INV_FULL = "Inventory is full"
BuyMerchantItem = function(slot, n)
	assert(slot == 1 and n <= 2)
	calls = calls + 1
	if money < 50 * n or capacity < n then
		fire_event("UI_ERROR_MESSAGE", 0,
			money < 50 * n and ERR_NOT_ENOUGH_MONEY or ERR_INV_FULL)
		return
	end
	money, capacity = money - 50 * n, capacity - n
	GM.Time.After(0.1, function()
		bags = bags + n
		fire_event("BAG_UPDATE", 0)
		fire_event("BAG_UPDATE_DELAYED")
	end)
end
local function advance(seconds)
	_NOW.t = _NOW.t + seconds
	run_due()
end
return function(scenario)
	money = scenario == "no gold" and 0 or scenario == "partial" and 100 or 200
	capacity = scenario == "bags full" and 0 or qty
	PQ.ExecuteNext()
	local submitted = PQ.stepIndex
	if scenario == "duplicate click" then
		PQ.ExecuteNext()
	elseif scenario == "replaced plan" then
		local newStep = {kind = "vendbuy", itemID = id, qty = qty}
		PQ.plan = {steps = {newStep, {kind = "note"}}, mode = "craft"}
		PQ.stepIndex = 1
		PQ.submitFlash = nil
	end
	advance(0.2)
	local afterDelivery = PQ.stepIndex
	advance(5)
	if scenario == "partial" then
		money = 200
		PQ.ExecuteNext()
		advance(0.2)
	end
	if #_PRINTS > 0 then
		assert(_PRINTS[1]:find("vendor purchase incomplete", 1, true))
	end
	return submitted, afterDelivery, PQ.stepIndex, bags, calls, #_PRINTS, PQ.submitFlash ~= nil
end
'''


class VendorBuyTest(unittest.TestCase):
    def test_merchant_result_controls_plan_progress(self):
        cases = {
            # Step index at submit, after delivery, and at finish;
            # units received, merchant calls, error count, flashed.
            "no gold": (1, 1, 1, 0, 2, 1, False),
            "bags full": (1, 1, 1, 0, 2, 1, False),
            "success": (1, 2, 2, 4, 2, 0, True),
            "partial": (1, 1, 2, 4, 3, 1, True),
            "duplicate click": (1, 2, 2, 4, 2, 0, True),
            "replaced plan": (1, 1, 1, 4, 2, 0, False),
        }
        for runtime in (lua51, luajit21):
            for scenario, expected in cases.items():
                with self.subTest(runtime=runtime.__name__, scenario=scenario):
                    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
                    lua.execute("SlashCmdList = {}; GM.View.Register = function() end; "
                                "print = function() end")
                    for name in ("Core/Core", "Model/Vendoring", "Plan/PlanQueue"):
                        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                                    "GoblinMind", lua.globals().GM)
                    run = lua.execute(FIXTURE)
                    actual = run(scenario)
                    print(f"{lua.lua_implementation} {scenario}: {actual}", flush=True)
                    self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
