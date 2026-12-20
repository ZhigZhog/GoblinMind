#!/usr/bin/env python
"""Exercise the real crafting queue's material allocation and level itinerary."""

import argparse
import subprocess
import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
REF = None
SETUP = r'''
local market = { [99] = 200, [98] = 200, [97] = 200, [11] = 100, [10] = 10 }
GM.ItemEntry = function(id) return market[id] and { mkt = market[id] } end
GM.TSMMarket = function() end
GM.BagCount = function(id) return (stock[id] or {}).bags or 0 end
GM.BankCount = function() return 0 end
GM.ItemName = function(id) return "item " .. id end
GM.Money = tostring
stock = {}
GM.Inventory = { Count = function(id)
	local c = stock[id] or {}
	local total = (c.bags or 0) + (c.bank or 0)
	return { bags = c.bags or 0, bank = c.bank or 0, allTotal = total }
end }
GM.PlanQueue = { SetScanPlan = function(p) plan = p end }
GoblinMindSettings = GoblinMindSettings or {}
GM.Model = { Pref = function(k) return GoblinMindSettings[k] end,
	SetPref = function(k, v) GoblinMindSettings[k] = v end }
'''
FIXTURE = r'''
local C = GM.Crafting
-- Intermediate (11) makes 2 per cast from 1 raw mat (10); every parent
-- needs 1 intermediate. Crafting 11 (5c/unit) beats buying it (100c).
local function recipes()
	return {
		[100] = { itemID = 11, name = "Intermediate", numMade = 2,
			mats = { { id = 10, qty = 1 } } },
		[101] = { itemID = 99, name = "A", mats = { { id = 11, qty = 1 } } },
		[102] = { itemID = 98, name = "B", mats = { { id = 11, qty = 1 } } },
		[103] = { itemID = 97, name = "C", mats = { { id = 11, qty = 1 } } },
	}
end

local function result()
	-- fd864f5 wave-chunked emit repeats legs per wave — sum across
	-- the repeats rather than reading the last one's qty
	local casts, buys, fetch, desc = 0, 0, 0, nil
	for _, s in ipairs(plan.steps) do
		if s.recipeID == 100 then casts = casts + s.qty end
		if s.kind == "buy" and s.itemID == 10 then buys = buys + s.qty end
		if s.kind == "fetch" and s.itemID == 11 then
			fetch, desc = fetch + s.qty, s.desc
		end
	end
	return casts, buys, fetch, desc
end

return function(parents, bankedIntermediate)
	stock = { [11] = { bank = bankedIntermediate or 0 } }
	local queue, order = {}, {}
	for i = 1, parents do queue[100 + i], order[i] = 1, 100 + i end
	GoblinMindCrafting = { recipes = recipes(), queue = queue,
		queueOrder = order }
	assert(C.QueueEmit())
	local casts, buys, fetch, desc = result()
	return casts, buys, C.QueueMissing()[10] or 0, fetch, desc
end
'''


LOOKUP_FIXTURE = r'''
local C = GM.Crafting
local recipes = {
	[500] = { itemID = 99, mats = { { id = 11, qty = 1 } } },
	[103] = { itemID = 11, mats = { { id = 10, qty = 1 } } },
	[147] = { itemID = 11, mats = { { id = 10, qty = 2 } } },
	[213] = { itemID = 11, mats = { { id = 10, qty = 3 } } },
}
GoblinMindCrafting = { recipes = recipes, queue = { [500] = 1 }, queueOrder = { 500 } }

return function()
	local expected = {}
	for rid, r in pairs(recipes) do
		if r.itemID == 11 then expected[#expected + 1] = rid end
	end
	local function chosen()
		assert(C.QueueEmit())
		for _, step in ipairs(plan.steps) do
			if step.verb == "CRAFT" and step.itemID == 11 then return step.recipeID end
		end
	end
	recipes[expected[1]].unlearned = true
	local first = chosen()
	recipes[expected[2]].unlearned = true
	return first, expected[2], chosen(), expected[3]
end
'''


def source(path):
    if REF:
        return subprocess.check_output(
            ["git", "show", f"{REF}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def plan_for(runtime, fixture=FIXTURE):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(source("brain/sim/wow_stub.lua"))
    lua.execute(SETUP)
    for name in ("Model/Pricing", "Model/Tradeskill", "Model/TradePlan", "Model/Crafting"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua"),
                    "GoblinMind", lua.globals().GM)
    return lua.execute(fixture)


class SubcraftSurplusTest(unittest.TestCase):
    def check(self, parents, banked, casts, buys, fetch=0):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__, parents=parents,
                              banked=banked):
                got = plan_for(runtime)(parents, banked)
                print(f"{runtime.__name__}: parents={parents} "
                      f"banked={banked} -> casts={got[0]} raw_buys={got[1]} "
                      f"missing={got[2]} fetch={got[3]}")
                self.assertEqual(got[:4], (casts, buys, buys, fetch))
                if fetch:
                    self.assertNotIn("already in bags", got[4])

    def test_one_parent_one_cast(self):
        self.check(parents=1, banked=0, casts=1, buys=1)

    def test_second_parent_uses_first_casts_surplus(self):
        self.check(parents=2, banked=0, casts=1, buys=1)

    def test_third_parent_needs_a_new_cast(self):
        self.check(parents=3, banked=0, casts=2, buys=2)

    def test_surplus_is_not_reported_as_bagged_stock(self):
        self.check(parents=3, banked=1, casts=1, buys=1, fetch=1)

    def test_first_learned_recipe_in_book_order_is_resolved_on_each_build(self):
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                first, expected_first, second, expected_second = plan_for(runtime, LOOKUP_FIXTURE)()
                self.assertEqual((first, second), (expected_first, expected_second))

    def test_repeated_level_recipe_keeps_each_batch_quantity(self):
        fixture = r"""
        GoblinMindCrafting = { queue = {}, recipes = {
            [101] = { itemID = 99 }, [102] = { itemID = 98 },
        } }
        local p = { steps = {
            { recipeID = 101, qty = 2 }, { recipeID = 102, qty = 4 },
            { recipeID = 101, qty = 3 },
        } }
        GM.Trade.QueuePlan(p)
        GM.Trade.QueuePlan(p)
        assert(GM.Crafting.QueueEmit())
        local casts = {}
        for _, s in ipairs(plan.steps) do
            if s.verb == "CRAFT" then casts[#casts + 1] = s.recipeID .. ":" .. s.qty end
        end
        return GoblinMindCrafting.queue[101], table.concat(casts, ",")
        """
        for runtime in (lua51, luajit21):
            self.assertEqual(plan_for(runtime, fixture), (5, "101:2,102:4,101:3"))

    def test_level_itinerary_keeps_training_note_between_crafts(self):
        fixture = r"""
        GoblinMindCrafting = { queue = {}, recipes = {
            [101] = { itemID = 99 }, [102] = { itemID = 98, unlearned = true },
            [103] = { itemID = 97 },
        } }
        GM.Trade.QueuePlan({ steps = {
            { recipeID = 101, qty = 2 }, { recipeID = 102, qty = 4, unlearned = true },
            { recipeID = 103, qty = 3 },
        } })
        assert(GM.Crafting.QueueEmit())
        local notes = {}
        for _, s in ipairs(plan.steps) do
            if s.kind == "note" then notes[#notes + 1] = s.verb .. ":" .. s.recipeID end
        end
        return table.concat(notes, ","), GoblinMindCrafting.queue[102]
        """
        for runtime in (lua51, luajit21):
            self.assertEqual(plan_for(runtime, fixture), ("CRAFT:101,TRAIN:102,CRAFT:103", None))

    def test_level_itinerary_emits_existing_queue_after_level_batches(self):
        fixture = r"""
        GoblinMindCrafting = { queue = { [103] = 7 }, queueOrder = { 103 }, recipes = {
            [101] = { itemID = 99 }, [102] = { itemID = 98 }, [103] = { itemID = 97 },
        } }
        GM.Trade.QueuePlan({ steps = {
            { recipeID = 102, qty = 2 }, { recipeID = 101, qty = 4 },
        } })
        assert(GM.Crafting.QueueEmit())
        local crafts = {}
        for _, s in ipairs(plan.steps) do
            if s.verb == "CRAFT" then crafts[#crafts + 1] = s.recipeID .. ":" .. s.qty end
        end
        return table.concat(crafts, ",")
        """
        for runtime in (lua51, luajit21):
            self.assertEqual(plan_for(runtime, fixture), "102:2,101:4,103:7")

    def test_level_itinerary_spends_shared_stock_only_once(self):
        fixture = r"""
        return function(bags, bank, queuedTail, bankOpen)
            stock = { [10] = { bags = bags, bank = bank } }
            BankFrame = bankOpen and { IsShown = function() return true end } or nil
            GoblinMindCrafting = {
                queue = queuedTail and { [102] = 1 } or {},
                queueOrder = queuedTail and { 102 } or {},
                recipes = {
                    [101] = { itemID = 99, mats = { { id = 10, qty = 2 } } },
                    [102] = { itemID = 98, mats = { { id = 10, qty = 2 } } },
                },
            }
            local batches = { { recipeID = 101, qty = 1 } }
            if not queuedTail then batches[2] = { recipeID = 102, qty = 1 } end
            GM.Trade.QueuePlan({ steps = batches })
            assert(GM.Crafting.QueueEmit())
            local steps, buys = {}, 0
            for _, s in ipairs(plan.steps) do
                if s.itemID == 10 then
                    steps[#steps + 1] = s.kind .. ":" .. s.qty .. "@" .. s.bagBase
                    if s.kind == "buy" then buys = buys + s.qty end
                else
                    steps[#steps + 1] = s.verb and s.verb .. ":" .. s.recipeID
                        or s.kind .. ":" .. s.itemID
                end
            end
            return buys, table.concat(steps, " ")
        end
        """
        first = "CRAFT:101 post:99"
        second = "CRAFT:102 post:98"
        for runtime in (lua51, luajit21):
            build = plan_for(runtime, fixture)
            cases = (
                ("bags", 2, 0, False, False, 2,
                 f"{first} buy:2@0 mailcollect:2@0 {second}"),
                ("bank", 1, 2, False, False, 1,
                 f"fetch:1@1 {first} buy:1@0 fetch:1@0 mailcollect:1@1 {second}"),
                ("bank open", 1, 2, False, True, 1,
                 f"fetch:1@1 {first} fetch:1@0 buy:1@1 mailcollect:1@1 {second}"),
                ("queued tail", 2, 0, True, False, 2,
                 f"{first} buy:2@0 mailcollect:2@0 {second}"),
            )
            for label, bags, bank, tail, bank_open, buys, steps in cases:
                with self.subTest(runtime=runtime.__name__, case=label):
                    got = build(bags, bank, tail, bank_open)
                    print(f"{runtime.__name__} {label}: buys={got[0]} "
                          f"(expected {buys}); {got[1]}")
                    self.assertEqual(got, (buys, steps))

    def test_level_itinerary_does_not_reuse_posted_output(self):
        fixture = r"""
        return function(postOutput)
            if not postOutput then
                local price = GM.ItemEntry
                GM.ItemEntry = function(id) if id ~= 11 then return price(id) end end
            end
            GoblinMindCrafting = { queue = {}, recipes = {
                [101] = { itemID = 11, mats = { { id = 10, qty = 20 } } },
                [102] = { itemID = 98, mats = { { id = 11, qty = 1 } } },
            } }
            GM.Trade.QueuePlan({ steps = {
                { recipeID = 101, qty = 1 }, { recipeID = 102, qty = 1 },
            } })
            assert(GM.Crafting.QueueEmit())
            local steps = {}
            for _, s in ipairs(plan.steps) do
                if s.itemID == 11 then steps[#steps + 1] = s.verb or s.kind end
            end
            return table.concat(steps, " ")
        end
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                self.assertEqual(plan_for(runtime, fixture)(True), "CRAFT post buy mailcollect")
                self.assertEqual(plan_for(runtime, fixture)(False), "CRAFT")

    def test_open_mailbox_does_not_route_collection_before_purchase(self):
        fixture = r"""
        return function(itinerary)
            MailFrame = { IsShown = function() return true end }
            stock = { [10] = { bags = 2 } }
            GoblinMindCrafting = { queue = {}, recipes = {
                [101] = { itemID = 99, mats = { { id = 10, qty = 2 } } },
                [102] = { itemID = 98, mats = { { id = 10, qty = 2 } } },
            } }
            if itinerary then
                GM.Trade.QueuePlan({ steps = {
                    { recipeID = 101, qty = 1 }, { recipeID = 102, qty = 1 },
                } })
                assert(GM.Crafting.QueueEmit())
            else
                GM.Crafting.Queue(102, 2)
            end
            local order = {}
            for _, s in ipairs(plan.steps) do
                order[#order + 1] = s.verb and s.verb .. ":" .. s.recipeID
                    or s.kind .. ":" .. s.qty
            end
            return table.concat(order, " ")
        end
        """
        for runtime in (lua51, luajit21):
            build = plan_for(runtime, fixture)
            for itinerary, label, expected in (
                (False, "single recipe",
                 "CRAFT:102 post:1 buy:2 mailcollect:2 CRAFT:102 post:1"),
                (True, "itinerary", "CRAFT:101 post:1 buy:2 mailcollect:2 CRAFT:102 post:1"),
            ):
                with self.subTest(runtime=runtime.__name__, plan=label):
                    actual = build(itinerary)
                    print(f"{runtime.__name__} open mailbox ({label}): {actual}")
                    self.assertEqual(actual, expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args, unittest_args = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[__file__, *unittest_args])
