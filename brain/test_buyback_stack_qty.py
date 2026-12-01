#!/usr/bin/env python
"""Check a five-item merchant sale in the ledger and painted Buyback row."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
SETUP = r'''
local function noop() end
local createFrame = CreateFrame
local methods = {
	SetPoint = noop, SetSize = noop, SetWidth = noop, SetJustifyH = noop,
	SetWordWrap = noop, SetTextColor = noop, EnableMouseWheel = noop,
	RegisterForClicks = noop, ClearAllPoints = noop, SetTexture = noop,
	SetColorTexture = noop,
	Show = function(self) self.shown = true end,
	Hide = function(self) self.shown = false end,
	IsShown = function(self) return self.shown end,
	SetShown = function(self, shown) self.shown = shown end,
	SetText = function(self, text) self.value = text end,
	GetText = function(self) return self.value or "" end,
	CreateTexture = function() return CreateFrame() end,
}
function CreateFrame(...)
	return setmetatable(createFrame(...), { __index = methods })
end

local pickPage
GM.Widgets = {
	Window = CreateFrame, EditBox = CreateFrame,
	Btn = function()
		local b = CreateFrame("Button")
		b.text = CreateFrame()
		return b
	end,
	PageTabs = function(_, _, onPick)
		pickPage = onPick
		return { set = noop }
	end,
	Zebra = function(row) row.bg = row.bg or CreateFrame() end,
	Tip = noop, HoverTint = noop, EnsureSwitchBtn = noop,
}
GM.FramePark = { Park = noop }
GM.MakeFontString = CreateFrame
GM.Panel = noop
GM.CharKey = function() return "Tester-Realm" end
GM.LinkID = function(link) return link and tonumber(link:match("item:(%d+)")) end
GM.ItemDisplayName = function() return "Stacked item" end
GM.VendorSellPrice = function() return 20 end
local vendor
GM.View.Register = function(key, def)
	assert(key == "vendor")
	vendor = def
end

MerchantFrame = CreateFrame("Frame")
local sold = false
function GetNumBuybackItems() return sold and 1 or 0 end
function GetBuybackItemLink() return "|Hitem:101|h[Stacked item]|h" end
function GetBuybackItemInfo() return "Stacked item", nil, 125, 5 end

return function()
	GM.Ledger.Init()
	MerchantFrame:Show()
	fire_event("MERCHANT_SHOW")
	sold = true
	fire_event("MERCHANT_UPDATE")
	fire_event("BUYBACK_UPDATE")
	pickPage("back")
	local data = vendor.Data().rows[1]
	local tx = GM.Ledger.db.transactions
	local sale = assert(tx[1])
	for _, row in ipairs(_FRAMES) do
		if row.tip == "back" and row:IsShown() then
			return #tx, sale.ty, sale.i, sale.q, sale.u, sale.je.ext,
				data.qty, data.price, row.c1.value,
				(row.c2.value:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", ""))
		end
	end
	error("Buyback row was not painted")
end
'''


class BuybackStackTest(unittest.TestCase):
    def test_stacked_sale(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            with self.subTest(runtime=label):
                lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                lua.execute(STUB)
                gm = lua.globals().GM
                lua.execute((ADDON / "Theme.lua").read_text(encoding="utf-8"),
                            "GoblinMind", gm)
                run = lua.execute(SETUP)
                for name in ("Ledger", "Vendoring", "VendoringUI"):
                    lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                                "GoblinMind", gm)
                actual = run()
                print(f"{label}: journal={actual[:6]}, buyback={actual[6:]}", flush=True)
                self.assertEqual(actual, (1, "vendor", 101, 5, 25, 125, 5, 125, "×5", "1s 25c"))


if __name__ == "__main__":
    unittest.main()
