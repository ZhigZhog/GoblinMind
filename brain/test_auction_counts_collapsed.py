#!/usr/bin/env python
"""Check inventory counts after live auction collapse and legacy snapshot load."""

from pathlib import Path
import unittest

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))
ITEM_ID = 2770


def load_inventory(runtime):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute("""
        SlashCmdList = {}
        _NAME = "Seller"
        function GetRealmName() return "Realm" end
        GM.AH = {}
    """)
    for name in ("Core.lua", "Inventory.lua"):
        lua.execute((ADDON / name).read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
    return lua


class AuctionCountsTest(unittest.TestCase):
    def check_counts(self, inventory, expected):
        posted = inventory.PostedQty(ITEM_ID)
        self.assertEqual(posted, expected)
        count = inventory.Count(ITEM_ID)
        self.assertEqual(
            (count.auction, count.total, count.allTotal),
            (expected, expected, expected),
            f"PostedQty={posted}; Count fields are (auction, total, allTotal)",
        )

    def test_five_identical_live_listings(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    local itemID = ...
                    GM.AH.open = true
                    C_AuctionHouse = {
                        GetNumOwnedAuctions = function() return 5 end,
                        HasFullOwnedAuctionResults = function() return true end,
                        GetOwnedAuctionInfo = function(i)
                            return { auctionID = i, itemKey = { itemID = itemID },
                                quantity = 20, buyoutAmount = 500, status = 0 }
                        end,
                    }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                """, ITEM_ID)
                inventory = lua.globals().GM.Inventory
                self.assertEqual(inventory.auctions[f"{ITEM_ID}:20:500"].n, 5)
                self.check_counts(inventory, 100)

    def test_saved_single_listing_without_multiplicity(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    local itemID = ...
                    GoblinMindSettings.owned = {
                        [GM.CharKey()] = { at = time(), rows = {
                            [itemID .. ":20:500"] = {
                                itemID = itemID, qty = 20, buyout = 500,
                            },
                        } },
                    }
                    fire_event("PLAYER_LOGIN")
                """, ITEM_ID)
                inventory = lua.globals().GM.Inventory
                self.assertIsNone(inventory.auctions[f"{ITEM_ID}:20:500"].n)
                self.check_counts(inventory, 20)


if __name__ == "__main__":
    unittest.main()
