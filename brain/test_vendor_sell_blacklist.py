#!/usr/bin/env python
"""Exercise the sell blacklist through automatic plans and manual Ops.Vendor."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
MERCHANT = r'''
local id, qty = 101, 3
local link = "|Hitem:101|h[Test junk]|h"
local sold, calls = false, 0
ITEM_DB[id] = {name = "Test junk", link = link, quality = 0, sell = 17}
MerchantFrame = {IsShown = function() return true end}
C_Container = {
	GetContainerNumSlots = function(bag) return bag == 0 and 1 or 0 end,
	GetContainerItemInfo = function()
		if not sold then return {itemID = id, stackCount = qty, hyperlink = link} end
	end,
	UseContainerItem = function(bag, slot)
		assert(bag == 0 and slot == 1 and not sold)
		sold, calls = true, calls + 1
		fire_event("BUYBACK_UPDATE")
	end,
}
GetNumBuybackItems = function() return sold and 1 or 0 end
GetBuybackItemLink = function() return sold and link or nil end
return function() return calls end
'''

SCENARIO = r'''
local calls = ...
local PQ, V = GM.PlanQueue, GM.Vendoring
local journaled, message = 0, ""
GM.Ledger = {Record = function(kind, row)
	assert(kind == "vendor" and row.itemID == 101)
	journaled = journaled + 1
end}
GM.Print = function(msg) message = msg end
GM.Groups.db = {groups = {
	Junk = {items = {[101] = true}, ops = {vendoring = {autoSell = true}}},
}}
GM.AH = {
	open = true,
	BookLive = function() return true end,
	BookCheapest = function() return nil end,
	IsCommodity = function() return true end,
	DepositCost = function() return 0 end,
}
GM.Price = function() return 10 end
GM.Groups.EvalOp = function() return nil end
PQ.Refresh = function() end
PQ.Show = function() end
PQ.ScanStatus = function() end
PQ.SetScanPlan = function(plan)
	PQ.plan, PQ.stepIndex, PQ.protectedOk = plan, 1, {}
end
fire_event("MERCHANT_SHOW")

return function(scenario)
	local step, manualResult
	if scenario == "manual" then
		V.BlacklistToggle(101)
		message = ""
		manualResult = GM.Ops.Vendor({id = 101, bookKey = "101", bags = 3}, {qty = 3})
	else
		if scenario == "auction floor" then
			GM.Auctioning.PostScan()
		else
			V.Scan()
		end
		step = PQ.ActiveStep()
		assert(step.kind == "vendsell" and step.itemID == 101 and step.qty == 3)
		if scenario ~= "eligible" then V.BlacklistToggle(101) end
		message = ""
		PQ.ExecuteNext()
	end
	return calls(), journaled, step and step.sold, PQ.submitFlash ~= nil,
		message:find("blacklisted", 1, true) ~= nil, manualResult
end
'''


class VendorSellBlacklistTest(unittest.TestCase):
    def test_blacklist_at_execution(self):
        # Sale calls, ledger records, step.sold, submit flash, reason, manual result.
        cases = {
            "queued junk": (0, 0, None, False, True, None),
            "auction floor": (0, 0, None, False, True, None),
            "eligible": (1, 1, 3, True, False, None),
            "manual": (1, 1, None, False, False, True),
        }
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for scenario, expected in cases.items():
                with self.subTest(runtime=label, scenario=scenario):
                    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
                    lua.execute("SlashCmdList = {}; GM.View.Register = function() end; "
                                "print = function() end")
                    calls = lua.execute(MERCHANT)
                    for name in ("Theme", "Core", "Pricing", "Groups", "Banking", "Vendoring",
                                 "Auctioning", "Ops", "PlanQueue"):
                        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                                    "GoblinMind", lua.globals().GM)
                    actual = lua.execute(SCENARIO, calls)(scenario)
                    print(f"{label} {scenario}: {actual}", flush=True)
                    self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
