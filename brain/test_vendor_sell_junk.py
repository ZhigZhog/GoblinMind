#!/usr/bin/env python
"""Exercise the vendor Scan to Plan action on Lua 5.1 and LuaJIT."""

import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = r'''
local itemID = 101
local bagItem, plan, shown, message
MerchantFrame = { IsShown = function() return true end }
C_Item = { GetItemInfo = GetItemInfo }
C_Container = {
	GetContainerNumSlots = function(bag) return bag == 0 and 1 or 0 end,
	GetContainerItemInfo = function() return bagItem end,
}
GM.PlanQueue = {
	SetScanPlan = function(p) plan = p end,
	Show = function() shown = true end,
}
SlashCmdList = {}

return function(scenario)
	plan, shown, message = nil, false, nil
	GM.Print = function(msg)
		message = msg:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "")
	end
	ITEM_DB[itemID] = scenario ~= "uncached" and {
		name = "Test junk", quality = scenario == "non-grey" and 1 or 0,
		sell = scenario == "worthless" and 0 or 17,
	} or nil
	bagItem = scenario ~= "empty" and { itemID = itemID, stackCount = 3 } or nil
	GoblinMindSettings.vendorBlacklist = { [itemID] = scenario == "blacklisted" }
	GM.Groups.db = { groups = {
		Junk = { items = { [itemID] = true },
			ops = { vendoring = { autoSell = scenario ~= "autoSell off" } } },
	} }

	GM.Vendoring.Scan()
	if not plan then return shown, message end
	local step = plan.steps[1]
	return shown, plan.mode, plan.itemCount, #plan.steps,
		step.kind, step.itemID, step.qty, step.desc
end
'''


class VendorSellJunkTest(unittest.TestCase):
    def test_scan_to_plan(self):
        for runtime in (lua51, luajit21):
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
            scan = lua.execute(FIXTURE)
            for name in ("Core/Theme", "Core/Core", "Model/Pricing", "Model/Groups", "Model/Banking", "Model/Vendoring"):
                lua.execute(
                    (ROOT / "addons/GoblinMind" / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM,
                )
            for scenario in ("empty", "uncached", "worthless", "non-grey",
                             "blacklisted", "autoSell off", "eligible"):
                with self.subTest(runtime=runtime.__name__, scenario=scenario):
                    actual = scan(scenario)
                    print(f"{lua.lua_implementation} {scenario}: {actual}", flush=True)
                    if scenario == "eligible":
                        self.assertEqual(
                            actual,
                            (True, "vendoring", 1, 1, "vendsell", 101, 3,
                             "junk → vendor |cffeda55f51c|r"),
                        )
                    else:
                        self.assertEqual(actual, (False, "vendoring: nothing flagged"))


if __name__ == "__main__":
    unittest.main()
