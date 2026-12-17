#!/usr/bin/env python
"""Bid-row lifecycle: silent removals resolve, terminal rows reap."""

import unittest

from lupa import lua51, luajit21

from test_auction_counts_collapsed import RUNTIMES, load_inventory


class BidPruneTest(unittest.TestCase):
    def test_winning_bid_silently_gone_resolves_lost(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                rows = lua.execute("""
                    GM.AH.open = true
                    GM.Inventory.bids[101] = {
                        itemID = 2770, qty = 1, ourBid = 500,
                        status = "winning", at = time(),
                    }
                    C_AuctionHouse = {
                        GetAuctionInfoByID = function() return nil end,
                    }
                    GM.Inventory.RefreshBids()
                    GM.Inventory.RefreshBids()
                    _NOW.t = _NOW.t + 16
                    GM.Inventory.RefreshBids()
                    local n = 0
                    for _ in pairs(GM.Inventory.bids) do n = n + 1 end
                    return n, GM.Inventory.bids[101]
                        and GM.Inventory.bids[101].status or "?"
                """)
                self.assertEqual((rows[0], rows[1]), (1, "lost"))

    def test_hydrated_terminal_bids_aged_out_prune(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    GoblinMindSettings.owned = {
                        [GM.CharKey()] = { at = time(), rows = {}, bids = {
                            [201] = { itemID = 2770, qty = 1, ourBid = 10,
                                status = "won", wonAt = time() - 90000,
                                at = time() - 90000 },
                            [202] = { itemID = 2770, qty = 1, ourBid = 20,
                                status = "lost", at = time() - 3600 },
                        } },
                    }
                    fire_event("PLAYER_LOGIN")
                """)
                bids = lua.globals().GM.Inventory.bids
                self.assertIsNone(bids[201], "aged 'won' row should prune")
                self.assertIsNotNone(bids[202], "fresh 'lost' row should stay")
                self.assertEqual(bids[202].status, "lost")

    def test_hydrated_winning_bid_past_deadline_goes_gone(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    GoblinMindSettings.owned = {
                        [GM.CharKey()] = { at = time(), rows = {}, bids = {
                            [301] = { itemID = 2770, qty = 1, ourBid = 10,
                                status = "winning", tl = 3600,
                                at = time() - 7200 },
                        } },
                    }
                    fire_event("PLAYER_LOGIN")
                """)
                self.assertEqual(
                    lua.globals().GM.Inventory.bids[301].status, "gone")

    def test_hydrated_winning_bid_with_persisted_goneat_resolves(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    GoblinMindSettings.owned = {
                        [GM.CharKey()] = { at = time(), rows = {}, bids = {
                            [401] = { itemID = 2770, qty = 1, ourBid = 10,
                                status = "winning", at = time() - 400000,
                                goneAt = time() - 400000 },
                        } },
                    }
                    fire_event("PLAYER_LOGIN")
                """)
                self.assertEqual(
                    lua.globals().GM.Inventory.bids[401].status, "lost")

    def test_live_winning_bid_untouched(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    GM.AH.open = true
                    GM.Inventory.bids[501] = {
                        itemID = 2770, qty = 1, ourBid = 500,
                        status = "winning", at = time(),
                    }
                    C_AuctionHouse = {
                        GetAuctionInfoByID = function(aid)
                            return { auctionID = aid, bidAmount = 500,
                                timeLeftSeconds = 3600,
                                bidder = "player-guid" }
                        end,
                    }
                    UnitGUID = function() return "player-guid" end
                    GM.Inventory.RefreshBids()
                """)
                self.assertEqual(
                    lua.globals().GM.Inventory.bids[501].status, "winning")


if __name__ == "__main__":
    unittest.main()
