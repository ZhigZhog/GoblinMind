#!/usr/bin/env python3
"""Deliver a real targeted auction result after retargeting the Market page."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
SETUP = r'''
SlashCmdList = {}
GM.AHUI = {}
GM.PlanQueue.Refresh = function() end
ITEM_DB[123] = { name = "Test item", stack = 1 }
local requested, lot
C_AuctionHouse = {
	SendSearchQuery = function(key) requested = key end,
	GetNumItemSearchResults = function(key) return key == requested and lot and 1 or 0 end,
	GetItemSearchResultInfo = function() return lot end,
}

function advance(seconds)
	_NOW.t = _NOW.t + seconds
	run_due()
end

function deliver(key, price)
	assert(requested == key, "the requested variant did not dispatch")
	lot = { auctionID = price, buyoutAmount = price }
	fire_event("ITEM_SEARCH_RESULTS_UPDATED", key)
	assert(GM.AH.scanConsumed, "the result did not reach the scan callback")
	lot = nil
end
'''
SCENARIO = r'''
local suffix, level = ...
local first = { itemID = 123, itemSuffix = 7, itemLevel = 20 }
local second = { itemID = 123, itemSuffix = suffix, itemLevel = level }
local ah, market = GM.AH, GM.MarketUI
local currentBookKey = ah.BookKey(123, second)
ah.open = true
ah.FreshenBook(currentBookKey, { { unit = 800 } })
market.SetItem(123, nil, first)
advance(1)
market.SetItem(123, nil, second)
deliver(first, 700)
local staleAsk = market.M.asks and market.M.asks[1] and market.M.asks[1].unit
local bookAfterOld = ah.book[currentBookKey].mb

advance(2)
local startedCurrent = ah.scanItemKey == second
if startedCurrent then
	advance(3) -- first query's retry is now due, but the second one's is not
	local staleRetryWait = market.M.askWait ~= nil
	deliver(second, 850)
	return staleAsk, bookAfterOld, staleRetryWait, market.M.asks[1].unit,
		ah.book[currentBookKey].mb
end
return staleAsk, bookAfterOld, nil, nil, nil
'''


def run(runtime, suffix, level):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    for module in ("Core/Core", "Model/AH", "AH/MarketUI"):
        lua.execute((ADDON / f"{module}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(SCENARIO, suffix, level)


class MarketDelayedVariantTest(unittest.TestCase):
    def test_delayed_result_stays_off_current_variant(self):
        for name, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
            for suffix, level in ((8, 20), (7, 21)):
                with self.subTest(runtime=name, target=f"v123:{suffix}:{level}"):
                    stale, before, retried, current, after = run(runtime, suffix, level)
                    print(f"{name} v123:7:20 -> v123:{suffix}:{level}: "
                          f"old ask={stale}, book after old={before}, old retry={retried}, "
                          f"current ask={current}, book after current={after}", flush=True)
                    self.assertEqual((stale, before, retried, current, after),
                                     (None, 800, False, 850, 850))


if __name__ == "__main__":
    unittest.main()
