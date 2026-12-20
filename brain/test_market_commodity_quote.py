#!/usr/bin/env python3
"""Exercise the Ask Book controls with real Ops, AH event handlers, and timers."""

import sys
import unittest

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
from pathlib import Path

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"

SETUP = r'''
SlashCmdList = {}
sqrt = math.sqrt
ITEM_DB[123] = { name = "Dreamfoil", stack = 20 }
ITEM_DB[456] = { name = "Black Lotus", stack = 20 }
GM.AHUI = {}
GM.PlanQueue.Refresh = function() end
GM.PlanQueue.SetItem = function(id, link, key)
	GM.PlanQueue.itemID, GM.PlanQueue.item, GM.PlanQueue.itemKey = id, link, key
end
GM.Time.Now = time
GM.Model = { Pref = function() end }
GM.L = function(s) return s end

local noop = function() end
local frame = CreateFrame
function CreateFrame(kind, name, parent)
	local f = frame(kind, name, parent)
	f.visible = true
	f.Show = function(self) self:SetShown(true) end
	f.Hide = function(self) self:SetShown(false) end
	f.SetShown = function(self, visible)
		local old = self.visible
		self.visible = visible
		if old and not visible and self._scripts.OnHide then self._scripts.OnHide(self) end
	end
	f.IsShown = function(self) return self.visible end
	f.IsVisible = f.IsShown
	f.CreateTexture = function() return CreateFrame("Texture") end
	f.CreateFontString = function() return CreateFrame("FontString") end
	f.GetWidth = function() return 350 end
	f.GetHeight = function() return 90 end
	f.SetText = function(self, s) self.text = s end
	f.SetEnabled = function(self, enabled) self.enabled = enabled end
	return setmetatable(f, { __index = function(_, key)
		if key:match("^[A-Z]") then return noop end
	end })
end
GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
	Button = function(parent)
		local b = CreateFrame("Button", nil, parent)
		b.text = b:CreateFontString()
		b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
		b.SetControlEnabled = b.SetEnabled
		return b
	end,
	-- TextRow stub mirroring the real contract: icon → row.icon,
	-- cols → row[key], act/lead → named row.* button children
	TextRow = function(parent, opts)
		opts = opts or {}
		local row = CreateFrame("Button", nil, parent)
		row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
		if opts.icon then row.icon = row:CreateTexture() end
		local store = row
		if opts.cells then store = {} row[opts.cells] = store end
		for _, col in ipairs(opts.cols or {}) do
			store[col.key] = row:CreateFontString()
		end
		for _, key in ipairs({ "lead", "act" }) do
			local spec = opts[key]
			if spec then
				row[spec.key or key] = GM.Widgets.Button(row)
			end
		end
		return row
	end,
	Zebra = noop,
	ItemSlot = function() return CreateFrame("Frame") end,
	ChartLabel = function(parent, art, _, _, text)
		local label = parent:CreateFontString()
		label:SetText(text)
		table.insert(art, label)
		return label
	end,
}

local function node()
	local n = CreateFrame("Frame")
	n.frame = CreateFrame("Frame")
	n.fontString = n.frame:CreateFontString()
	n.SetVisible = n.SetShown
	return n
end
local function container()
	local n = node()
	n.body, n.content = node(), node()
	return n
end
GM.ui = {
	AttachRoot = container, Row = container, Column = container, Panel = container,
	Canvas = container, Scroll = container, Leaf = node, Text = node, Progress = node,
	HoverTint = noop,
	Button = function(_, _, opts)
		local n = node()
		n.click = opts.onClick
		return n
	end,
	List = function(_, _, opts)
		local n = node()
		n.rows = {}
		function n:SetItems(asks)
			for i, a in ipairs(asks) do
				local row = self.rows[i]
				if not row then
					row = { frame = CreateFrame("Frame") }
					self.rows[i] = row
					opts.makeRow(row)
				end
				opts.bindRow(row, a, i)
			end
		end
		return n
	end,
}
'''

SCENARIO = r'''
local action = ...
local market, ah = GM.MarketUI, GM.AH
local calls, buys, outstanding = {}, {}, 0
local expires
GM.Ledger = {
	Expect = function() outstanding = outstanding + 1 end,
	Unexpect = function() outstanding = outstanding - 1 end,
	Record = function(_, buy) table.insert(buys, buy) end,
}
C_AuctionHouse = {
	StartCommoditiesPurchase = function(id, qty, unit)
		table.insert(calls, { "start", id, qty, unit })
	end,
	GetQuoteDurationRemaining = function() return expires - _NOW.t end,
	ConfirmCommoditiesPurchase = function(id, qty)
		table.insert(calls, { "confirm", id, qty })
	end,
	CancelCommoditiesPurchase = function() table.insert(calls, { "cancel" }) end,
}
GM.ItemEntry = function() end
ah.open = true
ah.ScanItem = function() end
local page = market.Build(CreateFrame("Frame"), {})
market.SetItem(123)
page:Show()
local ask = { qty = 5, unit = 1500 }
market.M.asks = { ask, { qty = 7, unit = 1600 } }
market.Refresh()
local button = page.askRows[1].act
assert(button.enabled)
button._scripts.OnClick()
local quote = ah.pendingConfirm
assert(quote.marketAsk == ask and quote.itemID == 123 and quote.qty == 5)
assert(calls[1][1] == "start" and calls[1][2] == 123
	and calls[1][3] == 5 and calls[1][4] == 1500)
assert(page.quoteBar.visible and page.quoteCancel.visible and not page.quoteConfirm.visible)
assert(page.quoteText.text == "Requesting quote… ×5")
assert(not button.enabled and not page.askRows[2].act.enabled)
assert(not ah.Execute({ kind = "confirm", quote = quote }))
assert(not GM.Ops.Buy(123, { commodity = true, qty = 7, unit = 1600 }))
assert(outstanding == 1 and #calls == 1)

if action == "unavailable" then
	fire_event("COMMODITY_PRICE_UNAVAILABLE")
	assert(page.quoteText.text == "Quote unavailable — try again")
elseif action == "request timeout" then
	_NOW.t = _NOW.t + 4
	run_due()
	assert(page.quoteText.text == "Quote unavailable — try again")
	assert(calls[2][1] == "cancel")
else
	expires = _NOW.t + 10
	fire_event("COMMODITY_PRICE_UPDATED", 1700, 8500)
	assert(page.quoteConfirm.visible and page.quoteCancel.visible)
	assert(page.quoteText.text == "×5 for " .. GM.Money(8500))
	assert(not ah.Execute({ kind = "confirm" }))
	assert(#calls == 1, "quote events must not buy")
	if action == "confirm" then
		page.quoteConfirm.click()
		assert(#calls == 2 and calls[2][1] == "confirm"
			and calls[2][2] == 123 and calls[2][3] == 5)
		assert(page.quoteText.text == "Confirming purchase…")
		assert(not page.quoteConfirm.visible and not page.quoteCancel.visible)
		page.quoteConfirm.click()
		assert(#calls == 2)
		fire_event("COMMODITY_PURCHASE_SUCCEEDED")
		assert(page.quoteText.text == "Purchase complete")
		assert(#buys == 1 and buys[1].itemID == 123 and buys[1].qty == 5
			and buys[1].unit == 1700)
	elseif action == "cancel" then
		page.quoteCancel.click()
		assert(calls[2][1] == "cancel" and page.quoteText.text == "Quote canceled")
		fire_event("COMMODITY_PRICE_UPDATED", 1700, 8500)
	elseif action == "expiry" or action == "expired click" then
		_NOW.t = expires
		if action == "expiry" then run_due() else page.quoteConfirm.click() end
		assert(calls[2][1] == "cancel")
		assert(page.quoteText.text == "Quote expired — try again")
	elseif action == "retarget" then
		market.SetItem(456)
		assert(market.M.itemID == 456)
		assert(calls[2][1] == "cancel" and not page.quoteBar.visible)
	elseif action == "hide" then
		page:Hide()
		assert(calls[2][1] == "cancel")
		page:Show()
		market.Refresh()
		assert(not page.quoteBar.visible)
	elseif action == "close" then
		fire_event("AUCTION_HOUSE_CLOSED")
		page:Hide()
		page:Show()
		market.Refresh()
		assert(#calls == 1 and not page.quoteBar.visible)
	end
end
assert(ah.pendingConfirm == nil)
assert(not page.quoteConfirm.visible and not page.quoteCancel.visible)
if action ~= "confirm" then assert(#buys == 0 and outstanding == 0) end
'''


EMBEDDED_PLAN = r'''
local market, ah, planner = GM.MarketUI, GM.AH, GM.PlanQueue
local plannerPaints = 0
GM.View.Register("planner", {
	IsShown = function() return false end,
	Refresh = function()
		plannerPaints = plannerPaints + 1
		planner.Refresh()
	end,
})
local started, confirmed = 0, 0
C_AuctionHouse = {
	StartCommoditiesPurchase = function() started = started + 1 end,
	ConfirmCommoditiesPurchase = function() confirmed = confirmed + 1 end,
}
ah.open = true
ah.ScanItem = function() end
GM.ItemEntry = function() end
local page = market.Build(CreateFrame("Frame"), {})
market.SetItem(123)
page:Show()
market.M.asks = {}
local step = { kind = "buy", commodity = true, itemID = 123, qty = 5, unit = 1500 }
planner.plan, planner.stepIndex = { mode = "shopscan", steps = { step } }, 1
planner.ExecuteNext = function()
	if ah.pendingConfirm then ah.Execute({ kind = "confirm" })
	else ah.Execute(step) end
	planner.Refresh()
end
market.Refresh()
assert(page.exec.enabled)
page.exec.click()
assert(started == 1 and confirmed == 0 and not page.exec.enabled)
fire_event("COMMODITY_PRICE_UPDATED", 1500, 7500)
assert(plannerPaints == 0, "the standalone planner must stay hidden")
assert(page.exec.enabled, "a ready quote must enable the embedded Confirm")
assert(confirmed == 0)
page.exec.click()
assert(confirmed == 1 and not page.exec.enabled)
'''


BUDGET_WARN = r'''
local market, ah, planner = GM.MarketUI, GM.AH, GM.PlanQueue
ah.open = true
ah.ScanItem = function() end
GM.ItemEntry = function() end
local page = market.Build(CreateFrame("Frame"), {})
market.SetItem(123)
page:Show()
market.M.asks = {}
planner.plan, planner.stepIndex = { steps = {
	{ kind = "buy", itemID = 123, qty = 5, unit = 1500, auctionID = 7 } } }, 1
market.Refresh()
CHECK("armed buy within budget reads Execute", page.exec.text, "Execute")
planner.budgetWarn = 2500
market.Refresh()
CHECK("over-budget step names the deficit and asks to confirm",
	page.exec.text, "Over budget −" .. GM.Money(2500) .. " · Confirm")
planner.budgetWarn = nil
market.Refresh()
CHECK("cleared warning reads Execute again", page.exec.text, "Execute")
'''


class MarketCommodityQuoteTest(unittest.TestCase):
    def market_runtime(self, runtime=lua51):
        lua = runtime.LuaRuntime()
        lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
        lua.execute(SETUP)
        for module in ("Core/Theme", "Core/Core", "Core/ViewMgr", "Model/AH", "Model/Ops", "AH/MarketUI"):
            lua.execute((ADDON / f"{module}.lua").read_text(encoding="utf-8"),
                        "GoblinMind", lua.globals().GM)
        return lua

    def test_quote_lifecycle(self):
        for action in ("confirm", "cancel", "expiry", "expired click", "unavailable",
                       "request timeout", "retarget", "hide", "close"):
            with self.subTest(action=action):
                self.market_runtime().execute(SCENARIO, action)

    def test_embedded_plan_quote_refreshes_with_standalone_planner_hidden(self):
        self.market_runtime().execute(EMBEDDED_PLAN)

    def test_plan_pane_shows_over_budget_confirm(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = self.market_runtime(runtime)

                def check(name, actual, expected):
                    print(f"{'PASS' if actual == expected else 'FAIL'} "
                          f"{runtime.__name__} {name}: {actual}")
                    self.assertEqual(actual, expected, name)

                lua.globals().CHECK = check
                lua.execute(BUDGET_WARN)


if __name__ == "__main__":
    unittest.main()
