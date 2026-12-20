#!/usr/bin/env python
"""Exercise owned-auction reconciliation against the current character's journal."""

import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
RUNTIMES = (lua51, luajit21)
FIXTURE = r'''
local mailDelay = ...
local rows = {
	{ auctionID = 9001, itemID = 123, quantity = 1, status = 1,
		buyoutAmount = 500, timeLeftSeconds = mailDelay },
	{ auctionID = 9002, itemID = 456, quantity = 2, status = 0, buyoutAmount = 1000 },
}
C_AuctionHouse = {
	GetNumOwnedAuctions = function() return #rows end,
	GetOwnedAuctionInfo = function(i) return rows[i] end,
	HasFullOwnedAuctionResults = function() return true end,
}
GM.AH = { open = true, DepositCost = function() return 100 end }
function GetInboxNumItems() return 0 end
function GetInboxItem() error("empty inbox") end
function GetInboxInvoiceInfo() error("empty inbox") end

local ledger = GM.Ledger
ledger.Record("post", { itemID = 456, qty = 2, unit = 1000, dep = 777 })
ledger.Record("sell", { itemID = 123, qty = 1, unit = 500, auctionID = 9001 })
if mailDelay == nil then ledger.Gold(500, "money") end
assert(ledger.Accounts().rcbl == (mailDelay == nil and 0 or 500))
assert(ledger.Accounts().dep == 777)
fire_event("MAIL_INBOX_UPDATE")
fire_event("OWNED_AUCTIONS_UPDATED")
-- the rcbl snap rides the 15s sustained-candidate gate — the first
-- read only arms it, the After(16) re-verify lands the Adjust
_NOW.t = _NOW.t + 20
run_due()
local live = assert(GM.Inventory.OwnedByKey(9002))
local balances = ledger.Accounts()
return balances.rcbl, live.dep, balances.dep
'''


def load(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute("SlashCmdList = {}")
    for name in ("Core/Core", "Model/Ledger", "Model/Inventory"):
        lua.execute((ADDON / f"{name}.lua").read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua


class TxForDefaultCharTest(unittest.TestCase):
    def test_default_is_current_bucket(self):
        for runtime in RUNTIMES:
            lua = load(runtime)
            with self.subTest(runtime=lua.lua_implementation):
                lua.execute('fire_event("ADDON_LOADED", "GoblinMind")')
                same_bucket, current_count, missing_count = lua.execute('''
                    local ledger = GM.Ledger
                    ledger.Record("post", { itemID = 456, qty = 2, unit = 1000, dep = 777 })
                    local current = ledger.TxFor(ledger._ck)
                    return ledger.TxFor() == current, #current, #ledger.TxFor("missing")
                ''')
                self.assertEqual(current_count, 1)
                self.assertEqual(missing_count, 0)
                self.assertTrue(same_bucket, "TxFor() did not return TxFor(_ck)")

    def test_uninitialized_ledger_is_empty(self):
        for runtime in RUNTIMES:
            lua = load(runtime)
            with self.subTest(runtime=lua.lua_implementation):
                self.assertEqual(lua.eval("#GM.Ledger.TxFor()"), 0)

    def test_refresh_owned_uses_journal(self):
        for runtime in RUNTIMES:
            lua = load(runtime)
            with self.subTest(runtime=lua.lua_implementation):
                lua.execute('fire_event("ADDON_LOADED", "GoblinMind")')
                self.assertEqual(lua.execute(FIXTURE), (0, 777, 777),
                                 "(receivable, live listing deposit, ledger deposit)")

    def test_refresh_owned_keeps_receivable_while_mail_is_in_transit(self):
        for runtime in RUNTIMES:
            for mail_delay, expected in ((3600, 500), (0, 0)):
                lua = load(runtime)
                with self.subTest(runtime=lua.lua_implementation, mail_delay=mail_delay):
                    lua.execute('fire_event("ADDON_LOADED", "GoblinMind")')
                    receivable, _, _ = lua.execute(FIXTURE, mail_delay)
                    self.assertEqual(receivable, expected)


if __name__ == "__main__":
    unittest.main()
