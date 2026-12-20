#!/usr/bin/env python
"""Verify BID and REBID clicks never send the lot buyout to PlaceBid."""

import unittest

from lupa import lua51, luajit21

from test_bid_only import ADDON, ROOT, SETUP


FIXTURE = r'''
local id = 123
GM.AH.open = true

local function result()
	if placed then
		fire_event("AUCTION_HOUSE_SHOW_FORMATTED_NOTIFICATION",
			Enum.AuctionHouseNotification.BidPlaced, "Bid placed", placed[1])
	end
	return placed and placed[2], ledgerKind
end

local function snipe(bid, minimum, buyout, qty, buyAfter)
	local hit = { itemID = id, name = "Test item", unit = buyout > 0 and buyout or minimum, qty = qty }
	lots = { {
		auctionID = 101, bidAmount = bid, minBid = minimum,
		buyoutAmount = buyout, quantity = qty,
	} }
	GM.Shopping.BidHit(hit)
	deliver()
	assert(not placed, "the first click placed a bid")
	if buyout == 0 then
		assert(not hit.live and hit.state ~= "ready", "bid-only lot armed a Sniper bid")
	else
		assert(hit.state == "ready" and hit.wantBid, "bid was not armed")
	end
	GM.Shopping.BidHit(hit)
	local amount, journal = result()
	if buyAfter then
		placed = nil
		GM.Shopping.BuyHit(hit)
	end
	return amount, journal, buyAfter and placed and placed[2] or nil
end

local function widget()
	return setmetatable({
		SetScript = function(self, event, handler) self[event] = handler end,
		SetAction = function(self, handler) self:SetScript("OnClick", handler) end,
	}, { __index = function() return function() end end })
end

local function rebid(surface, current, buyout)
	local row = {
		icon = widget(), name = widget(), our = widget(), cur = widget(),
		bo = widget(), time = widget(), stat = widget(), act = widget(),
	}
	setmetatable(row, getmetatable(widget()))
	local ui = {
		page = "mine", pageTabs = { set = function() end },
		mRows = {}, bRows = { row }, scroll = 0, bidScroll = 0,
	}
	setmetatable(ui, getmetatable(widget()))
	for _, key in ipairs({
		"shopRow", "mineCol", "foot", "fEmpty", "bEmpty", "bUp", "bDn",
		"fUp", "fDn", "summary",
	}) do ui[key] = widget() end
	ui.mpLeaf = false
	ui.rsLeaf = false
	ui.grpBtn = false
	ui.scanMsg = false
	local paint = surface == "MINE" and GM.AHUI.Refresh or GM.MyAuctions.RefreshPosted
	for i = 1, math.huge do
		local name = debug.getupvalue(paint, i)
		assert(name, "bid UI state not found")
		if name == "ui" then
			debug.setupvalue(paint, i, ui)
			break
		end
	end
	local bids = { { aid = 101, id = id, qty = 1, curBid = current,
		buyout = buyout, status = "outbid" } }
	GM.Inventory.BidRows = function() return bids end
	paint({ open = true, rows = {}, bids = bids, totalVal = 0, uc = 0 })
	row.act:OnClick()
	return result()
end

return { snipe = snipe, rebid = rebid }
'''


def cases(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    for name in ("Model/AH", "Model/Auctioning", "Model/Shopping", "Model/Ops", "AH/AHUI", "AH/MyAuctions"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)


class BidNotBuyoutTest(unittest.TestCase):
    def test_bid_clicks(self):
        checks = (
            ("Sniper +1c at buyout", "snipe", (299, 100, 300, 1, True),
             (None, None, 300)),
            ("Sniper minimum at buyout", "snipe", (0, 300, 300, 1, False),
             (None, None, None)),
            ("Sniper +1c over lot buyout", "snipe", (300, 100, 150, 2, False),
             (None, None, None)),
            ("Sniper +1c below lot buyout", "snipe", (298, 100, 150, 2, False),
             (299, "bid", None)),
            ("Sniper cannot arm a bid-only lot", "snipe", (0, 300, 0, 1, False),
             (None, None, None)),
            ("MINE REBID at buyout", "rebid", ("MINE", 299, 300), (None, None)),
            ("MINE REBID below buyout", "rebid", ("MINE", 298, 300), (299, "bid")),
            ("POSTED REBID at buyout", "rebid", ("POSTED", 299, 300), (None, None)),
            ("POSTED REBID with no buyout", "rebid", ("POSTED", 299, 0), (300, "bid")),
        )
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for desc, entry, args, expected in checks:
                with self.subTest(runtime=label, click=desc):
                    got = cases(runtime)[entry](*args)
                    print(f"{label} {desc}: {got}", flush=True)
                    self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
