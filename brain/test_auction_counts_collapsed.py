#!/usr/bin/env python
"""Check inventory counts after live auction collapse and legacy snapshot load."""

from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter
import unittest

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))
ITEM_ID = 2770


def load_inventory(runtime, inventory_source=None):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute("""
        SlashCmdList = {}
        _NAME = "Seller"
        function GetRealmName() return "Realm" end
        GM.AH = {}
    """)
    for name in ("Core/Core.lua", "Model/Inventory.lua"):
        source = inventory_source if name == "Model/Inventory.lua" else None
        if source is None:
            source = (ADDON / name).read_text(encoding="utf-8")
        lua.execute(source, "GoblinMind", lua.globals().GM)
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

    def test_held_value_tracks_committed_listings(self):
        for label, runtime in RUNTIMES:
            with self.subTest(runtime=label):
                lua = load_inventory(runtime)
                lua.execute("""
                    GM.Ledger = { db = { itemStats = {
                        [2770] = { paidQ = 10, paidT = 1000 },
                        [2771] = { paidQ = 2, paidT = 30 },
                    } } }
                    GM.BagCount = function(id) return id == 2770 and 6 or 1 end
                    function GetInboxNumItems() return 1 end
                    function GetInboxItem(_, slot)
                        if slot == 1 then return 2770, 3 end
                    end
                    fire_event("MAIL_INBOX_UPDATE")
                """)
                inventory = lua.globals().GM.Inventory

                def check(stage, qty, copper):
                    self.assertEqual(inventory.PostedQty(2771), 0, stage)
                    self.assertEqual((inventory.PostedQty(2770), inventory.HeldValue()),
                                     (qty, copper), stage)

                check("before first snapshot", 0, 915)
                lua.execute("""
                    GoblinMindSettings.owned = {
                        [GM.CharKey()] = { at = time(), rows = {
                            ["2770:1:500"] = { itemID = 2770, buyout = 500, n = 2 },
                        } },
                    }
                    fire_event("PLAYER_LOGIN")
                """)
                check("saved row with omitted quantity", 2, 815)
                lua.execute("""
                    GM.AH.open = true
                    full, rowCount = true, 4
                    C_AuctionHouse = {
                        GetNumOwnedAuctions = function() return rowCount end,
                        HasFullOwnedAuctionResults = function() return full end,
                        GetOwnedAuctionInfo = function(i)
                            return { auctionID = i, itemKey = { itemID = 2770 },
                                quantity = ({ 1, 1, 3, 9 })[i], buyoutAmount = 500,
                                status = i == 4 and 1 or 0 }
                        end,
                    }
                    fire_event("OWNED_AUCTIONS_UPDATED")
                """)
                check("live collapsed lots exclude sold rows", 5, 515)
                lua.execute('full, rowCount = false, 1; fire_event("OWNED_AUCTIONS_UPDATED")')
                check("partial refresh retains snapshot", 5, 515)
                lua.execute('full, rowCount = true, 0; fire_event("OWNED_AUCTIONS_UPDATED")')
                check("transient empty refresh retains snapshot", 5, 515)
                lua.execute('_NOW.t = _NOW.t + 15; fire_event("OWNED_AUCTIONS_UPDATED")')
                check("sustained empty refresh clears snapshot", 0, 915)


def held_value_batch(runtime, source, items, auctions):
    lua = load_inventory(runtime, source)
    return lua.execute("""
        local items, auctions = ...
        local itemStats = {}
        for id = 1, items do itemStats[id] = { paidQ = 30, paidT = 150 } end
        GM.Ledger = { db = { itemStats = itemStats } }
        GM.BagCount = function() return 30 end
        GM.AH.open = true
        C_AuctionHouse = {
            GetNumOwnedAuctions = function() return auctions end,
            GetOwnedAuctionInfo = function(i)
                return { auctionID = i, itemKey = { itemID = i },
                    quantity = 5, buyoutAmount = 500, status = 0 }
            end,
        }
        fire_event("OWNED_AUCTIONS_UPDATED")
        local heldValue = GM.Inventory.HeldValue
        return function(repeats)
            local total = 0
            for i = 1, repeats do total = total + heldValue() end
            return total
        end
    """, items, auctions)


def benchmark(base_ref):
    path = (ADDON / "Model/Inventory.lua").relative_to(ROOT).as_posix()
    base = subprocess.check_output(["git", "show", f"{base_ref}:{path}"],
                                   cwd=ROOT, encoding="utf-8")
    samples, repeats = 11, 30
    print(f"Median of {samples} x {repeats} calls per version after 50 warmups. "
          "Python perf_counter around Lua batches; owned snapshot setup excluded.")
    for label, runtime in RUNTIMES:
        print(f"\n{label}")
        print("| Items x auctions | Before ms/call | After ms/call | Speedup | Held copper (both) |")
        print("| --- | ---: | ---: | ---: | ---: |")
        for items, auctions in ((500, 0), (50, 50), (500, 500)):
            runs = [held_value_batch(runtime, source, items, auctions) for source in (base, None)]
            expected = 150 * items - 25 * auctions
            readings = [[], []]
            for run in runs:
                assert run(50) == 50 * expected
            for sample in range(samples):
                for i in (sample % 2, 1 - sample % 2):
                    start = perf_counter()
                    result = runs[i](repeats)
                    readings[i].append((perf_counter() - start) * 1000 / repeats)
                    assert result == repeats * expected
            before, after = map(median, readings)
            print(f"| {items} x {auctions} | {before:.4f} | {after:.4f} | "
                  f"{before / after:.2f}x | {expected:,} |")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--benchmark":
        benchmark(sys.argv[2])
    else:
        unittest.main()
