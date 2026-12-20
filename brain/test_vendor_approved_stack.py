#!/usr/bin/env python
"""Exercise vendor sell plans on Lua 5.1 and LuaJIT (optionally at --ref)."""

import argparse
import subprocess
import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = r'''
local id, other = 101, 102
local serial = 0
local function item(itemID, qty)
	serial = serial + 1
	return { itemID = itemID, stackCount = qty, guid = serial,
		hyperlink = "|Hitem:" .. itemID .. "|h[Test]|h" }
end
local slots, sales = { item(id, 20), item(id, 2) }, {}
local cursor, delayed
local splitCalls = 0
MerchantFrame = { IsShown = function() return true end }
ITEM_DB[id] = { name = "Test junk", quality = 0, sell = 17 }
ItemLocation = { CreateFromBagAndSlot = function(_, bag, slot) return slot end }
C_Item = { GetItemInfo = GetItemInfo, GetItemGUID = function(slot) return slots[slot].guid end }
C_Container = {
	GetContainerNumSlots = function(bag) return bag == 0 and 3 or 0 end,
	GetContainerItemInfo = function(bag, slot) return slots[slot] end,
	SplitContainerItem = function(bag, slot, qty)
		splitCalls = splitCalls + 1
		local src = slots[slot]
		assert(bag == 0 and not cursor and not src.isLocked and qty < src.stackCount)
		src.stackCount = src.stackCount - qty
		cursor = item(src.itemID, qty)
	end,
	PickupContainerItem = function(bag, slot)
		assert(bag == 0 and cursor and not slots[slot])
		slots[slot], cursor = cursor, nil
		slots[slot].isLocked = delayed
	end,
	UseContainerItem = function(bag, slot)
		assert(bag == 0 and not cursor and slots[slot] and not slots[slot].isLocked)
		sales[#sales + 1] = slot .. ":" .. slots[slot].stackCount
		slots[slot] = nil
	end,
}
GetCursorInfo = function()
	if cursor then return "item", cursor.itemID, cursor.hyperlink end
end
ClearCursor = function() cursor = nil end
SlashCmdList = {}
GM.View.Register = function() end
print = function() end

return function(scenario)
	local PQ = GM.PlanQueue
	PQ.Show, PQ.Refresh, PQ.ScanStart = function() end, function() end, function() end
	PQ.SetScanPlan = function(plan)
		PQ.plan, PQ.stepIndex, PQ.protectedOk = plan, 1, {}
	end
	GM.Print = function() end
	GM.Groups.db = { groups = {
		Junk = { items = { [id] = true }, ops = { vendoring = { autoSell = true } } },
	} }
	GM.AH = {}
	if scenario == "direct vendor" then
		GM.Ops.Vendor({ id = id, bookKey = id, bags = 22 }, { qty = 2 })
		return table.concat(sales, ","), slots[1] and slots[1].stackCount or 0,
			splitCalls, PQ.stepIndex
	end
	if scenario == "skip" or scenario == "stale slot" or scenario == "replaced stack" then
		if scenario == "skip" then C_Item.GetItemGUID = nil end
		GM.Vendoring.Scan()
		assert(PQ.plan and #PQ.plan.steps == 2)
		PQ.SkipStep()
		assert(PQ.stepIndex == 2 and PQ.plan.steps[2].qty == 2)
		if scenario == "stale slot" then slots[2] = item(other, 2) end
		if scenario == "replaced stack" then slots[2] = item(id, 2) end
	else
		slots[2] = scenario == "full bags" and item(other, 2) or nil
		if scenario == "full bags" then slots[3] = item(other, 1) end
		if scenario == "multiple stacks" then slots[1], slots[2] = item(id, 1), item(id, 20) end
		delayed = scenario == "locked split"
		GM.Groups.GetOps = function() return { postCap = 2 } end
		GM.Groups.EvalOp = function() return nil end
		GM.Price = function() return 10 end
		GM.AH = {
			open = true, BookLive = function() return true end,
			BookCheapest = function() end, IsCommodity = function() return true end,
			DepositCost = function() return 0 end,
		}
		GM.Inventory = GM.Inventory or
			{ PostedQty = function() return 0 end }
		GM.Auctioning.PostScan({ [id] = true })
		local step = PQ.plan and PQ.plan.steps[1]
		assert(step and step.kind == "vendsell")
	end
	PQ.ExecuteNext()
	if scenario == "multiple stacks" then PQ.ExecuteNext() end
	if delayed and #sales == 0 and slots[2] then
		slots[2].isLocked = false
		PQ.ExecuteNext()
	end
	return table.concat(sales, ","), slots[1] and slots[1].stackCount or 0,
		splitCalls, PQ.stepIndex
end
'''


def run(runtime, scenario, ref):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    exercise = lua.execute(FIXTURE)
    for name in ("Core/Theme", "Core/Core", "Model/Pricing", "Model/Groups", "Model/Auctioning", "Model/Banking",
                 "Model/Vendoring", "Plan/PlanQueue", "Model/Ops"):
        path = f"addons/GoblinMind/{name}.lua"
        source = (subprocess.check_output(["git", "show", f"{ref}:{path}"],
                                          cwd=ROOT, encoding="utf-8")
                  if ref else (ROOT / path).read_text(encoding="utf-8"))
        lua.execute(source, "GoblinMind", lua.globals().GM)
    return exercise(scenario)


class VendorApprovedStackTest(unittest.TestCase):
    ref = None

    def test_sell_next(self):
        cases = {
            # Sold slot:qty, quantity left in slot 1, split calls, plan index.
            "skip": ("2:2", 20, 0, 3),
            "post cap": ("2:2", 18, 1, 2),
            "stale slot": ("", 20, 0, 2),
            "replaced stack": ("", 20, 0, 2),
            "locked split": ("2:2", 18, 1, 2),
            "full bags": ("", 20, 0, 1),
            "multiple stacks": ("1:1,1:1", 0, 1, 3),
            "direct vendor": ("3:2", 18, 1, 1),
        }
        for runtime in (lua51, luajit21):
            for scenario, expected in cases.items():
                with self.subTest(runtime=runtime.__name__, scenario=scenario):
                    actual = run(runtime, scenario, self.ref)
                    print(f"{runtime.__name__} {scenario}: {actual}", flush=True)
                    self.assertEqual(actual, expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref")
    args, unittest_args = parser.parse_known_args()
    VendorApprovedStackTest.ref = args.ref
    unittest.main(argv=[__file__, "-v", *unittest_args])
