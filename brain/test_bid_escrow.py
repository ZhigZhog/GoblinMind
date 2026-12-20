#!/usr/bin/env python
"""Exercise the bid acknowledgement and money feed with real addon handlers."""

import unittest

from lupa import lua51, luajit21

from test_bid_only import ADDON, ROOT, SETUP


FIXTURE = r'''
GM.Ledger.Init()
GM.AH.open = true

local function tick(seconds)
	_NOW.t = _NOW.t + seconds
	run_due()
end

local function notify(auctionID)
	fire_event("AUCTION_HOUSE_SHOW_FORMATTED_NOTIFICATION",
		Enum.AuctionHouseNotification.BidPlaced, "Bid placed", auctionID)
end

local function bid(qty, amount)
	return GM.Ops.Bid(123, { auctionID = 101, qty = qty, total = amount })
end

local function funds(amount)
	GoblinMindSettings._money = amount
	fire_event("PLAYER_MONEY")
end

local function balance()
	local tx = GM.Ledger.db.transactions
	return GM.Ledger.Accounts().cash, GetMoney(), #tx, tx[1] and -tx[1].je.cash
end

return {
	rejected = function()
		fire_event("PLAYER_MONEY")
		assert(bid(1, 41) and placed[1] == 101 and placed[2] == 41)
		fire_event("AUCTION_HOUSE_SHOW_ERROR", 1)
		fire_event("UI_ERROR_MESSAGE", 1, "Bid rejected")
		fire_event("BIDS_UPDATED")
		notify(nil)
		notify(999)
		tick(60)
		notify(101)
		return balance()
	end,
	unrelated_money = function()
		fire_event("PLAYER_MONEY")
		assert(bid(1, 41))
		funds(9959)
		tick(60)
		-- frozen run_due only fires tasks due at the tick's instant —
		-- each +0.25 hold re-arm and the +0.1 verify lands just past
		-- it, so the chain needs one tick per deferred step
		tick(1) -- hold re-arm: pendingBid cleared, flush proceeds
		tick(1) -- the +0.1s verify: -41 journals cash→escrow
		return balance()
	end,
	accepted = function(moneyFirst, cold)
		if not cold then fire_event("PLAYER_MONEY") end
		assert(bid(3, 47) and placed[1] == 101 and placed[2] == 47)
		local _, _, before = balance()
		if moneyFirst then
			funds(9953)
			tick(1)
		end
		notify(101)
		notify(101)
		if not moneyFirst then funds(9953) end
		tick(1)
		local cash, real, count, escrow = balance()
		return before, count, escrow, cash, real
	end,
	sniper = function()
		local hit = { itemID = 123, state = "ready", wantBid = true,
			live = { id = 101, qty = 3, minBid = 10001 } }
		GM.Shopping.BidHit(hit)
		return placed ~= nil, hit.done == true, hit.state
	end,
}
'''


def cases(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    lua.execute('''
        GM.CharKey = function() return "Tester-Realm" end
        Enum = { AuctionHouseNotification = { BidPlaced = 0 } }
    ''')
    for name in ("Model/Ledger", "Model/AH", "Model/Shopping", "Model/Ops"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)


class BidEscrowTest(unittest.TestCase):
    def test_bid_escrow(self):
        checks = (
            ("rejected", (), (10000, 10000, 0, None)),
            ("unrelated_money", (), (9959, 9959, 0, None)),
            ("accepted", (False,), (0, 1, 47, 9953, 9953)),
            ("accepted", (True,), (0, 1, 47, 9953, 9953)),
            ("accepted", (True, True), (0, 1, 47, 9953, 9953)),
            ("sniper", (), (False, False, "ready")),
        )
        for label, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for name, args, expected in checks:
                with self.subTest(runtime=label, path=name, args=args):
                    got = cases(runtime)[name](*args)
                    print(f"{label} {name}{args}: {got}", flush=True)
                    self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
