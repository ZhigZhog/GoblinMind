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
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
	Tooltip = function() end,
	BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
	RowButton = function(parent)
		local row = CreateFrame("Button", nil, parent)
		row.bg = row:CreateTexture()
		row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
		return row
	end,
	-- TextRow stub mirroring the real contract: icon → row.icon,
	-- cols → row[key], act/lead → named row.* button children
	TextRow = function(parent, opts)
		opts = opts or {}
		local row = CreateFrame("Button", nil, parent)
		row.bg = row:CreateTexture()
		row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
		if opts.icon then row.icon = row:CreateTexture() end
		local store = row
		if opts.cells then store = {} row[opts.cells] = store end
		for _, col in ipairs(opts.cols or {}) do
			store[col.key] = row:CreateTexture()
		end
		for _, key in ipairs({ "lead", "act" }) do
			local spec = opts[key]
			if spec then
				row[spec.key or key] = GM.Widgets.Button(row)
			end
		end
		return row
	end,
	Button = function(parent)
		local b = CreateFrame("Button", nil, parent)
		b.text = CreateFrame()
		b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
		return b
	end,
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
ITEM_DB[101] = { quality = 0, sell = 25 }
GM.Banking = {
	BagSlots = function()
		return sold and {} or { { bag = 0, slot = 1, itemID = 101, count = 5 } }
	end,
}
GM.Ctx = function() return { name = "Stacked item" } end
function UseContainerItem(bag, slot)
	assert(bag == 0 and slot == 1)
	sold = true
end
function GetNumBuybackItems() return sold and 1 or 0 end
function GetBuybackItemLink() return "|Hitem:101|h[Stacked item]|h" end
function GetBuybackItemInfo() return "Stacked item", nil, 125, 5 end

return function(useSellButton)
	GM.Ledger.Init()
	MerchantFrame:Show()
	fire_event("MERCHANT_SHOW")
	if useSellButton then
		pickPage("sell")
		local button
		for _, row in ipairs(_FRAMES) do
			if row.tipID == 101 and row:IsShown() then button = row.act break end
		end
		assert(button, "SELL button was not painted")
		button._scripts.OnClick(button, "LeftButton")
	else
		sold = true
	end
	fire_event("MERCHANT_UPDATE")
	fire_event("BUYBACK_UPDATE")
	pickPage("back")
	local data = vendor.Data().rows[1]
	local tx = GM.Ledger.db.transactions
	for _, row in ipairs(_FRAMES) do
		if row.tip == "back" and row:IsShown() then
			return tx, data.qty, data.price, row.c1.value,
				(row.c2.value:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", ""))
		end
	end
	error("Buyback row was not painted")
end
'''


class BuybackStackTest(unittest.TestCase):
    def check_stacked_sale(self, source, use_sell_button):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            with self.subTest(runtime=label):
                lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                lua.execute(STUB)
                gm = lua.globals().GM
                lua.execute((ADDON / "Core/Theme.lua").read_text(encoding="utf-8"),
                            "GoblinMind", gm)
                run = lua.execute(SETUP)
                for name in ("Model/Ledger", "Model/Vendoring", "Vendor/VendoringUI"):
                    lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                                "GoblinMind", gm)
                tx, *buyback = run(use_sell_button)
                journal = [(row.ty, row.i, row.q, row.u, row.je.ext) for row in tx.values()]
                print(f"{label} {source}: journal={journal}, buyback={tuple(buyback)}", flush=True)
                self.assertEqual((journal, buyback),
                                 ([("vendor", 101, 5, 25, 125)], [5, 125, "×5", "1s 25c"]))

    def test_stacked_native_sale(self):
        self.check_stacked_sale("native sale", False)

    def test_stacked_sell_button_sale(self):
        self.check_stacked_sale("SELL button", True)


if __name__ == "__main__":
    unittest.main()
