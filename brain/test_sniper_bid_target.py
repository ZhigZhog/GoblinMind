#!/usr/bin/env python
"""Drive the real Sniper BID cell from a replicate snapshot to PlaceBid."""

import unittest

from test_bid_only import ADDON, ROOT, SETUP, lua51, luajit21


FIXTURE = r'''
local id, link = 123, ITEM_DB[123].link
GM.Inventory.auctions = {}
GM.LinkID = function() return id end
GM.ItemQuality = function() return 1 end
GM.QualityColor = function() return 1, 1, 1 end
GM.PlanQueue.Progress = function() end
GM.PlanQueue.ScanStatus = function() end
GM.Groups.EvalOp = function() return 200 end
GM.AH.open = true

local function widget()
	return setmetatable({
		SetScript = function(self, event, fn) self[event] = fn end,
	}, { __index = function() return function() end end })
end
local ui = {
	snap = widget(), auto = { text = widget() }, gold = { text = widget() },
	bid = { text = widget() }, soon = { text = widget() },
	filters = GM.Sniper.filters, status = widget(), empty = widget(),
	rows = {},
}
for i = 1, 13 do
	local row = widget()
	for _, k in ipairs({ "name", "qty", "bid", "unit", "tl", "cap",
			"pct", "state", "x", "bidBtn" }) do
		row[k] = widget()
	end
	ui.rows[i] = row
end
for i = 1, math.huge do
	local name = debug.getupvalue(GM.SniperUI.Refresh, i)
	assert(name, "Sniper UI state not found")
	if name == "ui" then
		debug.setupvalue(GM.SniperUI.Refresh, i, ui)
		break
	end
end

local first = { auctionID = 101, quantity = 2, buyoutAmount = 50, minBid = 20 }
local selected = { auctionID = 202, quantity = 3, buyoutAmount = 80,
	bidAmount = 31, minBid = 30 }
local function replicate(bidOnly)
	C_AuctionHouse.GetNumReplicateItems = function() return 1 end
	C_AuctionHouse.GetReplicateItemLink = function() return link end
	C_AuctionHouse.GetReplicateItemTimeLeft = function() return 0 end
	C_AuctionHouse.GetReplicateItemInfo = function()
		return "Test item", 0, selected.quantity, 0, 0, 0, 0, 0, selected.minBid, 0,
			bidOnly and 0 or selected.buyoutAmount, bidOnly and 0 or 30,
			0, 0, "Seller", 0, 0, id
	end
	GM.AH.CollectBook()
	run_due()
end

return function(scenario)
	local bidOnly = scenario == "bid-only"
	if scenario == "linkless" then
		GM.Sniper.filters.soon = false
		GM.Sniper.Collect({ { id = id, bk = id, qty = 3, unit = 80,
			buyout = 80, key = "b:123:80" } })
	else
		replicate(bidOnly)
	end
	local hit = GM.Sniper.hits[1]
	if not hit then return nil, nil, nil, "no snapshot hit" end
	assert(hit.qty == 3 and hit.unit == (bidOnly and 10 or 80),
		"selected snapshot lot changed during collection")
	if bidOnly then
		assert(hit.bidOnly and hit.minBid == 30, "snapshot lost the minimum bid")
		assert(not GM.AH.book[id] and not next(GM.AH.bookLots),
			"bid-only price leaked into the buyout book")
	end
	GM.SniperUI.Refresh()
	local row = ui.rows[1]
	assert(rawget(row.bidBtn, "OnClick"), "Sniper BID cell was not painted")

	-- A new cheaper listing appeared after the snapshot. Also distinguish
	-- the selected stack from a different quantity at the same unit price.
	lots = { first, { auctionID = 303, quantity = 1, buyoutAmount = 80, minBid = 19 } }
	if bidOnly then
		lots = {
			{ auctionID = 101, quantity = 1, minBid = 15 },
			{ auctionID = 303, quantity = 3, buyoutAmount = 30, minBid = 20 },
			{ auctionID = 202, quantity = 3, minBid = 30 },
		}
	elseif scenario == "gone" then
		lots = { { auctionID = 707, quantity = 3, buyoutAmount = 80, owners = { "player" } } }
	elseif scenario ~= "missing" then
		tinsert(lots, selected)
	end
	if scenario == "ambiguous" then
		tinsert(lots, { auctionID = 404, quantity = 3, buyoutAmount = 80, minBid = 21 })
	end

	if scenario == "buy-ready" or scenario == "buy-in-flight" then
		row:OnClick("LeftButton")
		if scenario == "buy-ready" then deliver() end
	end
	row.bidBtn:OnClick()
	if placed then return nil, placed[1], placed[2], "premature bid" end
	deliver()
	assert(not placed, "scan callback placed a bid")
	for _, line in ipairs(_PRINTS) do
		assert(not line:find(" failed: ", 1, true), line)
	end
	local armed = hit.live and hit.live.id
	local status = hit.done and "gone" or hit.state or "retry"
	if status == "retry" then assert(not hit.wantBid, "bid intent was not cleared") end
	if armed then row.bidBtn:OnClick() end
	return armed, placed and placed[1], placed and placed[2], status
end
'''


def run_case(runtime, scenario):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    lua.execute("GM.MoneyShort = tostring")
    for name in ("AH", "Auctioning", "Shopping", "Sniper", "SniperUI"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)(scenario)


class SniperBidTargetTest(unittest.TestCase):
    def test_bid_cell(self):
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
            for scenario, expected in (
                ("selected", (202, 202, 32, "ready")),
                ("bid-only", (202, 202, 30, "ready")),
                ("linkless", (202, 202, 32, "ready")),
                ("missing", (None, None, None, "retry")),
                ("ambiguous", (None, None, None, "retry")),
                ("gone", (None, None, None, "gone")),
                ("buy-in-flight", (202, 202, 32, "ready")),
                ("buy-ready", (202, 202, 32, "ready")),
            ):
                with self.subTest(runtime=label, scenario=scenario):
                    armed, sent, amount, status = got = run_case(runtime, scenario)
                    print(f"{label} {scenario}: armed={armed}, sent={sent}, "
                          f"amount={amount}, state={status}", flush=True)
                    self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
