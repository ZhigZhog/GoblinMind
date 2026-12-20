#!/usr/bin/env python
"""Drive real targeted searches and buy/bid consumers with the WoW API shim."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
MODULES = ("Model/AH", "Model/Auctioning", "Model/Solver", "Model/Shopping", "Model/Ops", "AH/AHUI")
SETUP = r'''
local function noop() end
local id, name = 123, "Test item"
ITEM_DB[id] = { name = name, link = "|Hitem:123|h[Test item]|h", stack = 1 }
GoblinMindSettings._money = 10000
GM.Cmd = noop
GM.View.Register = noop
GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
RowButton = function()
	-- callable mock table: w.x is a mock, w.x(...) is one too
	local function mock()
		return setmetatable({}, {
			__index = function(t, k) local v = mock() rawset(t, k, v) return v end,
			__call = function() return mock() end,
		})
	end
	return mock()
end,
ScrollText = noop }
-- catch-all: any other W.* factory returns a recursive mock
setmetatable(GM.Widgets, { __index = function()
	return function() return GM.Widgets.RowButton() end end })
GM.MakeFontString = GM.Widgets.RowButton
GM.Money = tostring
GM.BagCount = function() return 0 end
GM.ItemLink = function() return ITEM_DB[id].link end
GM.ItemName = GetItemInfo
GM.ItemEntry = noop
GM.Ctx = function(itemID) return { id = itemID, bookKey = itemID, name = name } end
GM.Price = function() return 100 end
GM.Model = { Pref = noop }
GM.Inventory = {}
GM.db.scanGroups = { Test = true }
GM.Groups = {
	db = { groups = { Test = { items = { [id] = true } } } },
	GetOps = function() return {} end,
	EvalOp = function() return 90 end,
}
GM.PlanQueue.itemID = id
GM.PlanQueue.Show = noop
GM.PlanQueue.ScanStart = noop
GM.PlanQueue.SetScanPlan = function(plan) GM.PlanQueue.plan = plan end
GM.PlanQueue.ClearPlan = function() GM.PlanQueue.plan = nil end
GM.Ledger = { Record = function(kind) ledgerKind = kind end }

local key = { itemID = id }
local requested
Enum = { AuctionHouseNotification = { BidPlaced = 0 } }
C_AuctionHouse = {
	MakeItemKey = function() return key end,
	SendSearchQuery = function(k) requested = k end,
	GetNumItemSearchResults = function() return #lots end,
	GetItemSearchResultInfo = function(_, i) return lots[i] end,
	GetBrowseResults = function() return { { itemKey = key, minPrice = 46 } } end,
	PlaceBid = function(auctionID, amount) placed = { auctionID, amount } end,
}
function deliver()
	_NOW.t = _NOW.t + 2
	run_due()
	assert(requested == key, "no targeted query was sent")
	requested = nil
	fire_event("ITEM_SEARCH_RESULTS_UPDATED", key)
	assert(GM.AH.scanConsumed, "item results were not delivered")
end
'''
FIXTURE = r'''
local bid = { auctionID = 101, minBid = 46 }
local zero = { auctionID = 102, buyoutAmount = 0, minBid = 47 }
local buy = { auctionID = 103, buyoutAmount = 60 }
local id, name = 123, "Test item"
GM.AH.open = true

local function widget()
	return setmetatable({
		SetText = function(self, value) self.value = value end,
		SetScript = function(self, event, fn) self[event] = fn end,
		SetAction = function(self, fn) self.OnClick = fn end,
	}, { __index = function() return function() end end })
end
local function click(button)
	local handler = rawget(button, "OnClick")
	assert(handler, "click target has no bound action")
	handler(button)
end
local function rows(count)
	local result = {}
	for i = 1, count do
		local row = widget()
		row.icon, row.name, row.c1, row.c2, row.c3 =
			widget(), widget(), widget(), widget(), widget()
		row.act = widget()
		row.act.text = widget()
		result[i] = row
	end
	return result
end
local ui = {
	page = "shop", pageTabs = { set = function() end },
	shopRow = widget(), mineCol = widget(), lHead = widget(), lEmpty = widget(),
	rows = rows(14), askRows = rows(12), rHead = widget(), qty = widget(),
	qtyLbl = widget(), buyN = widget(), rEmpty = widget(), foot = widget(),
}
for i = 1, math.huge do
	local name = debug.getupvalue(GM.AHUI.Refresh, i)
	assert(name, "Browse UI state not found")
	if name == "ui" then
		debug.setupvalue(GM.AHUI.Refresh, i, ui)
		break
	end
end

local function scan(mixed, start)
	lots = mixed and { bid, zero, buy } or { bid }
	start()
	deliver()
	for _, line in ipairs(_PRINTS) do
		assert(not line:find(" failed: ", 1, true), line)
	end
end
local function planResult(plan)
	local step = plan and plan.steps[1]
	return step and step.kind or "none", plan and plan.spend or 0,
		step and step.auctionID, plan and #plan.steps or 0
end
local function acceptBid()
	if placed then
		fire_event("AUCTION_HOUSE_SHOW_FORMATTED_NOTIFICATION",
			Enum.AuctionHouseNotification.BidPlaced, "Bid placed", placed[1])
	end
end

return {
	solver = function(mixed)
		local plan
		scan(mixed, function()
			GM.AH.ScanItem(id, name, function(asks)
				plan = GM.Solver.Plan(asks, 100, 100, 10000, 1)
			end)
		end)
		local tagged = false
		for _, a in ipairs(GM.AH.asks) do
			if a.id == bid.auctionID then tagged = a.bidOnly end
		end
		return tagged, planResult(plan)
	end,
	group = function(mixed)
		scan(mixed, GM.Auctioning.ShoppingScan)
		return planResult(GM.PlanQueue.plan)
	end,
	hit = function(mixed)
		local hit = { itemID = id, name = name, unit = 60 }
		scan(mixed, function() GM.Shopping.BuyHit(hit) end)
		GM.Shopping.BuyHit(hit)
		return placed and placed[1], placed and placed[2]
	end,
	sniper_bid = function()
		local hit = { itemID = id, name = name, qty = 1, unit = 46 }
		scan(false, function() GM.Shopping.BidHit(hit) end)
		return hit.state, hit.done, placed and placed[1]
	end,
	browse = function(zeroBuyout)
		GM.AH.shop.searchedAt = time()
		scan(false, function()
			if zeroBuyout then lots = { zero } end
			GM.AHUI.Refresh()
			click(ui.rows[1])
		end)
		local button = ui.askRows[1].act
		click(button)
		acceptBid()
		return button.text.value, placed and placed[1], placed and placed[2], ledgerKind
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


class BidOnlyTest(unittest.TestCase):
    def test_targeted_search(self):
        checks = (
            ("solver", False, (True, "none", 0, None, 0)),
            ("solver", True, (True, "buy", 60, 103, 2)),
            ("group", False, ("none", 0, None, 0)),
            ("group", True, ("buy", 60, 103, 1)),
            ("hit", False, (None, None)),
            ("hit", True, (103, 60)),
            ("sniper_bid", None, (None, None, None)),
            ("browse", False, ("BID", 101, 46, "bid")),
            ("browse", True, ("BID", 102, 47, "bid")),
        )
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for name, arg, expected in checks:
                with self.subTest(runtime=label, path=name, arg=arg):
                    run = cases(runtime)[name]
                    got = run() if arg is None else run(arg)
                    detail = (f"bid-only={str(got[0]).lower()} plan={got[1]} total={got[2]}"
                              if name == "solver" else str(got))
                    print(f"{label} {name}({arg}): {detail}", flush=True)
                    self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
