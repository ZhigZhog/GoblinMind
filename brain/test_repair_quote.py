#!/usr/bin/env python3
"""Drive the merchant takeover with repair quotes on Lua 5.1 and LuaJIT."""

import unittest

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import ADDON, ROOT, STUB, WIDGETS


MERCHANT = r"""
local cost, needs = ...
MerchantFrame = CreateFrame()
function CanMerchantRepair() return true end
function GetRepairAllCost() return cost, needs end
GM.Money = tostring
GM.Panel = function() end
GM.MakeFontString = function(parent) return parent:CreateFontString() end
GM.Widgets.PageTabs = function() return { set = function() end } end
GM.ui = nil

local repair
local btn = GM.Widgets.Btn
function GM.Widgets.Btn(parent, width, text, click)
    local button = btn(parent, width, text, click)
    if text == "REPAIR" then repair = button end
    return button
end

return function()
    fire_event("MERCHANT_SHOW")
    return GM.View.IsShown("vendor"), repair:IsShown(), repair.text:GetText()
end
"""


def merchant_repair(runtime, cost, needs):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.execute(WIDGETS)
    show = lua.execute(MERCHANT, cost, needs)
    for name in ("Core/ViewMgr", "Vendor/VendoringUI"):
        source = (ROOT / ADDON / f"{name}.lua").read_text(encoding="utf-8")
        lua.execute(source, "GoblinMind", lua.globals().GM)
    return show()


class RepairQuoteTest(unittest.TestCase):
    def test_repair_visibility_on_merchant_show(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            for cost, needs, expected in ((1250, True, True), (1250, False, False), (0, False, False)):
                with self.subTest(runtime=label, cost=cost, needs=needs):
                    vendor, shown, text = merchant_repair(runtime, cost, needs)
                    print(f"{label} quote=({cost}, {needs}): vendor={vendor}, Repair={shown}, label={text!r}",
                          flush=True)
                    self.assertTrue(vendor)
                    self.assertEqual(shown, expected, "Repair visibility must match the quote")
                    if expected:
                        self.assertEqual(text, f"REP {cost}")


if __name__ == "__main__":
    unittest.main()
