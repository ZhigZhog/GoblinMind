#!/usr/bin/env python
"""Regression tests for GoblinMind 1.1 Lane 2 duplication fixes.

Run with --ref origin/main to reproduce all four findings failing on main,
and without --ref to verify all checks pass on the current branch across
both Lua 5.1 and LuaJIT 2.1.
"""

import argparse
import re
import subprocess
import sys
import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
REF = None
RUNTIMES = (("lua51", lua51), ("luajit21", luajit21))

FITCOUNT_FILES = (
    ("addons/GoblinMind/Core/Widgets.lua", 1),
    ("brain/test_bid_only.py", 1),
    ("brain/test_buyback_stack_qty.py", 1),
    ("brain/test_gather.py", 2),
    ("brain/test_gbank_tab_icons.py", 1),
    ("brain/test_market_commodity_quote.py", 1),
    ("brain/test_orders_item_picker.py", 1),
    ("brain/test_orders_name_walk.py", 1),
    ("brain/test_reset_planner.py", 1),
    ("brain/test_scoped_items.py", 1),
    ("brain/test_sniper_siblings.py", 1),
    ("brain/sim/bench_closed_view_repaint.py", 1),
    ("brain/sim/bench_groups_scroll.py", 1),
)

CRAFT_SETUP = r"""
local market = { [99] = 200, [98] = 200, [97] = 200, [11] = 100, [10] = 10, [12] = 50 }
local vendor = {}
GM.ItemEntry = function(id) return market[id] and { mkt = market[id] } end
GM.TSMMarket = function() end
GM.BagCount = function(id) return (stock[id] or {}).bags or 0 end
GM.BankCount = function() return 0 end
GM.ItemName = function(id) return "item " .. id end
GM.Money = tostring
stock = {}
purse = 1000000
GetMoney = function() return purse end
GM.Inventory = { Count = function(id)
    local c = stock[id] or {}
    local total = (c.bags or 0) + (c.bank or 0)
    return { bags = c.bags or 0, bank = c.bank or 0, allTotal = total }
end }
GM.PlanQueue = { SetScanPlan = function(p) plan = p end }
GoblinMindSettings = GoblinMindSettings or {}
GM.Model = {
    Pref = function(k) return GoblinMindSettings[k] end,
    SetPref = function(k, v) GoblinMindSettings[k] = v end,
    Receivable = function() return 0 end,
}
set_market = function(id, v) market[id] = v end
set_vendor = function(id, v) vendor[id] = v end
local origPrice
function hook_vendor_price()
    origPrice = GM.Price
    GM.Price = function(src, id)
        if src == "vendorbuy" then return vendor[id] end
        return origPrice(src, id)
    end
end
"""


def source(path):
    if REF:
        return subprocess.check_output(
            ["git", "show", f"{REF}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def craft_runtime(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(source("brain/sim/wow_stub.lua"))
    lua.execute(CRAFT_SETUP)
    for name in ("Model/Pricing", "Model/Tradeskill", "Model/TradePlan", "Model/Crafting"):
        lua.execute(
            source(f"addons/GoblinMind/{name}.lua"),
            "GoblinMind",
            lua.globals().GM,
        )
    lua.execute("hook_vendor_price()")
    return lua


def extract_fitcount_bodies(text):
    pattern = re.compile(
        r"(?:function\s+W\.FitCount|FitCount\s*=\s*function)"
        r"\s*\(([^)]*)\)(.*?)^[ \t]*end\b",
        re.MULTILINE | re.DOTALL,
    )
    return [
        f"return function({m.group(1)}){m.group(2)}\nend"
        for m in pattern.finditer(text)
    ]


class Lane2DuplicationTest(unittest.TestCase):
    def test_craft_forecast_matches_emitted_waves_for_priced_intermediate(self):
        probe = r"""
        return function(priced)
            set_market(11, priced and 100 or nil)
            stock = {}
            GoblinMindCrafting = {
                recipes = {
                    -- Craft cost 200c > buy cost 100c so recipe 102 won't auto-subcraft 11.
                    [101] = { itemID = 11, name = "Intermediate", numMade = 1,
                        mats = { { id = 10, qty = 20 } } },
                    [102] = { itemID = 98, name = "Consumer", numMade = 1,
                        mats = { { id = 11, qty = 1 } } },
                },
                queue = { [101] = 1, [102] = 1 },
                queueOrder = { 101, 102 },
            }
            local missing = GM.Crafting.QueueMissing()
            assert(GM.Crafting.QueueEmit())
            local bought, posted = 0, 0
            for _, s in ipairs(plan.steps) do
                if s.itemID == 11 and (s.kind == "buy" or s.kind == "vendbuy") then
                    bought = bought + s.qty
                elseif s.itemID == 11 and s.kind == "post" then
                    posted = posted + s.qty
                end
            end
            return missing[11] or 0, bought, posted
        end
        """
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                run = craft_runtime(runtime).execute(probe)
                p_miss, p_buy, p_post = run(True)
                u_miss, u_buy, u_post = run(False)
                print(
                    f"{name}: priced(missing={p_miss}, bought={p_buy}, posted={p_post}) "
                    f"unpriced(missing={u_miss}, bought={u_buy}, posted={u_post})"
                )
                self.assertEqual((p_miss, p_buy, p_post), (1, 1, 1))
                self.assertEqual((u_miss, u_buy, u_post), (0, 0, 0))

    def test_craft_forecast_matches_multiwave_surplus_seq_and_vendor(self):
        probe = r"""
        local function emitted_buys()
            assert(GM.Crafting.QueueEmit())
            local tot = {}
            for _, s in ipairs(plan.steps) do
                if (s.kind == "buy" or s.kind == "vendbuy") and s.itemID then
                    tot[s.itemID] = (tot[s.itemID] or 0) + s.qty
                end
            end
            return tot
        end

        -- Case A: six-wave direct reagent (2 bagged, 1 banked, 12 needed -> 9 bought)
        purse = 20
        stock = { [10] = { bags = 2, bank = 1 } }
        GoblinMindCrafting = {
            recipes = { [101] = { itemID = 99, mats = { { id = 10, qty = 2 } } } },
            queue = { [101] = 6 }, queueOrder = { 101 },
        }
        local mA, bA = GM.Crafting.QueueMissing(), emitted_buys()

        -- Case B: three-parent subcraft surplus (numMade=2 -> 2 raw bought across 2 legs)
        purse = 1000000
        stock = {}
        GoblinMindCrafting = {
            recipes = {
                [100] = { itemID = 11, numMade = 2, mats = { { id = 10, qty = 1 } } },
                [101] = { itemID = 99, mats = { { id = 11, qty = 1 } } },
                [102] = { itemID = 98, mats = { { id = 11, qty = 1 } } },
                [103] = { itemID = 97, mats = { { id = 11, qty = 1 } } },
            },
            queue = { [101] = 1, [102] = 1, [103] = 1 },
            queueOrder = { 101, 102, 103 },
        }
        local mB, bB = GM.Crafting.QueueMissing(), emitted_buys()

        -- Case C: sequenced level plan with vendor reagent + priced intermediate
        set_vendor(12, 5)
        stock = {}
        GoblinMindCrafting = {
            recipes = {
                [101] = { itemID = 11, mats = { { id = 12, qty = 3 } } },
                [102] = { itemID = 98, mats = { { id = 11, qty = 1 }, { id = 12, qty = 2 } } },
            },
            queue = {},
        }
        GM.Trade.QueuePlan({ steps = {
            { recipeID = 101, qty = 1 },
            { recipeID = 102, qty = 1 },
        } })
        local mC, bC = GM.Crafting.QueueMissing(), emitted_buys()

        return mA[10] or 0, bA[10] or 0,
               mB[10] or 0, bB[10] or 0,
               mC[11] or 0, bC[11] or 0,
               mC[12] or 0, bC[12] or 0
        """
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                got = craft_runtime(runtime).execute(probe)
                print(
                    f"{name}: sixwave={got[0]}/{got[1]} surplus={got[2]}/{got[3]} "
                    f"seq_interm={got[4]}/{got[5]} seq_vendor={got[6]}/{got[7]}"
                )
                self.assertEqual(got, (9, 9, 2, 2, 0, 0, 8, 8))

    def test_queue_missing_low_purse_split_batch_parity_and_single_catalog_scan(self):
        probe = r"""
        -- 1) Split-batch C.Economics parity:
        -- Raw mat 10 costs 10c; subcraft 100 makes 1x item 11 from 12x item 10 (fullCost=120c > buyU=100c).
        -- With 3x item 10 in bags, 1-craft wave has effCost = (12-3)*10 = 90c < 100c (subcrafts 11),
        -- whereas a 4-craft consolidated batch has effCost = floor((48-3)*10/4) = 112c >= 100c (buys 11).
        purse = 1
        stock = { [10] = { bags = 3 } }
        GoblinMindCrafting = {
            recipes = {
                [100] = { itemID = 11, numMade = 1, mats = { { id = 10, qty = 12 } } },
                [101] = { itemID = 99, numMade = 1, mats = { { id = 11, qty = 1 } } },
            },
            queue = { [101] = 4 },
            queueOrder = { 101 },
        }
        local mSplit = GM.Crafting.QueueMissing()
        assert(GM.Crafting.QueueEmit())
        local bSplit = {}
        for _, s in ipairs(plan.steps) do
            if (s.kind == "buy" or s.kind == "vendbuy") and s.itemID then
                bSplit[s.itemID] = (bSplit[s.itemID] or 0) + s.qty
            end
        end

        -- 2) Single catalog scan + single MarketCheapest + zero step builds across 60 waves:
        local dummyCount = 200
        local recipes = { [101] = { itemID = 99, mats = { { id = 10, qty = 2 } } } }
        for i = 1, dummyCount do
            recipes[1000 + i] = { itemID = 5000 + i, mats = { { id = 10, qty = 1 } } }
        end
        local recipeScans, cheapestCalls, nameCalls = 0, 0, 0
        local origNext = next
        next = function(t, k)
            if t == recipes then recipeScans = recipeScans + 1 end
            return origNext(t, k)
        end
        local origItemName = GM.ItemName
        GM.ItemName = function(id)
            nameCalls = nameCalls + 1
            return origItemName(id)
        end
        GM.Auctioning = {
            MarketCheapest = function(id)
                cheapestCalls = cheapestCalls + 1
                return 200
            end,
            PostUnit = function(_, c) return c end,
        }
        purse = 1
        stock = { [10] = { bags = 2 } }
        GoblinMindCrafting = {
            recipes = recipes,
            queue = { [101] = 60 },
            queueOrder = { 101 },
        }
        local mLow = GM.Crafting.QueueMissing()
        local cheapMiss = cheapestCalls
        next = origNext
        GM.ItemName = origItemName
        assert(GM.Crafting.QueueEmit())
        local bLow = 0
        for _, s in ipairs(plan.steps) do
            if s.itemID == 10 and (s.kind == "buy" or s.kind == "vendbuy") then
                bLow = bLow + s.qty
            end
        end
        return mSplit[10] or 0, bSplit[10] or 0,
               mSplit[11] or 0, bSplit[11] or 0,
               mLow[10] or 0, bLow, recipeScans, cheapMiss, cheapestCalls, nameCalls
        """
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                ms10, bs10, ms11, bs11, mlow, blow, scans, cheap_miss, cheap_tot, names = (
                    craft_runtime(runtime).execute(probe)
                )
                print(
                    f"{name}: split(raw={ms10}/{bs10}, interm={ms11}/{bs11}) "
                    f"low_purse(missing={mlow}/{blow}, recipe_scans={scans}, "
                    f"market_cheapest={cheap_miss}/{cheap_tot}, item_names={names})"
                )
                self.assertEqual((ms10, bs10, ms11, bs11), (45, 45, 0, 0))
                self.assertEqual((mlow, blow), (118, 118))
                self.assertLessEqual(
                    scans, 205, "shared recipeIndex should scan catalog at most once across 60 waves"
                )
                self.assertEqual(
                    (cheap_miss, cheap_tot),
                    (1, 2),
                    "MarketCheapest should run once per output item per QueueMissing/QueueEmit call",
                )
                self.assertEqual(
                    names, 0, "QueueMissing should accumulate shortfalls without building plan steps"
                )

    def test_fitcount_all_13_mirrors_match_canonical_guards(self):
        bodies = []
        for path, expected_count in FITCOUNT_FILES:
            found = extract_fitcount_bodies(source(path))
            self.assertEqual(
                len(found),
                expected_count,
                f"{path}: expected {expected_count} FitCount def(s), found {len(found)}",
            )
            for idx, body in enumerate(found):
                bodies.append((f"{path}#{idx + 1}", body))

        probe = r"""
        return function(fn)
            local function run(panel, top, rowH, fallback, bottom)
                local ok, res = pcall(fn, panel, top, rowH, fallback, bottom)
                return ok and res or "error"
            end
            local valid = { GetHeight = function() return 200 end }
            local zero = { GetHeight = function() return 0 end }
            local badH = { GetHeight = function() return "bad" end }
            return run(valid, 40, 20, 7, nil),
                   run(valid, 40, 20, 7, 30),
                   run(zero, 40, 20, 7, nil),
                   run(badH, 40, 20, 7, nil),
                   run(123, 40, 20, 7, nil),
                   run(nil, 40, 20, 7, nil)
        end
        """
        expected = (7, 6, 7, 7, 7, 7)
        for name, runtime in RUNTIMES:
            lua = runtime.LuaRuntime(unpack_returned_tuples=True)
            check = lua.execute(probe)
            for label, body in bodies:
                with self.subTest(runtime=name, mirror=label):
                    got = check(lua.execute(body))
                    self.assertEqual(got, expected, f"{label} diverged: {got}")
        print(f"FitCount parity: {len(bodies)} bodies matched {expected} on lua51 + luajit21")

    def test_consolidated_widget_families_shared_backend_and_standalone(self):
        sys.path.insert(0, str(ROOT / "brain"))
        from sim.goblinui import load_goblinui

        # 1) Standalone GoblinUI (no GoblinMind) exercises all 4 consolidated families
        standalone_probe = r"""
        local lib = LibStub("GoblinUI-1.0")
        local ctx = lib:CreateContext("Lane2Standalone", {})
        local origCreate = CreateFrame
        CreateFrame = function(...)
            local f = origCreate(...)
            local origFS = f.CreateFontString
            if origFS then
                f.CreateFontString = function(self, ...)
                    local fs = origFS(self, ...)
                    if not fs.GetStringHeight then
                        fs.GetStringHeight = function() return 14 end
                    end
                    return fs
                end
            end
            return f
        end
        local host = CreateFrame("Frame", nil, UIParent)
        local anchor = CreateFrame("Button", nil, host)

        -- Shared backend exports exist
        assert(type(ctx.widgets.SegmentStrip) == "function", "missing W.SegmentStrip")
        assert(type(ctx.widgets.CycleAdvance) == "function", "missing W.CycleAdvance")
        assert(type(ctx.widgets.CycleControl) == "function", "missing W.CycleControl")
        assert(type(ctx.widgets.TabStrip) == "function", "missing W.TabStrip")
        assert(type(ctx.widgets.HintShow) == "function", "missing W.HintShow")
        assert(type(ctx.widgets.HintHide) == "function", "missing W.HintHide")

        -- Popup menu pools rows across opens instead of leaking frames
        local picked = {}
        local p1 = ctx:PopupMenu(anchor, {
            { label = "One", value = 1 },
            { label = "Two", value = 2 },
        }, { onPick = function(e) picked[#picked + 1] = e.value end })
        local firstBtn = p1._items[1]
        local p2 = ctx:PopupMenu(anchor, {
            { label = "Alpha", value = 10 },
        }, { onPick = function(e) picked[#picked + 1] = e.value end })
        assert(p1 == p2, "popup frame should be reused")
        assert(p2._items[1] == firstBtn, "popup menu rows should be pooled")
        assert(p2._items[1]:IsShown() and not p2._items[2]:IsShown(), "unused pooled row should hide")
        p2._items[1]._scripts.OnClick(p2._items[1])
        assert(picked[1] == 10, "pooled popup row click should dispatch latest entry")

        -- PageTabs delegates to TabStrip
        local tabHit
        local tabs = ctx:PageTabs(host, {
            tabs = { "First", "Second" },
            onChange = function(i) tabHit = i end,
        })
        assert(tabs:GetPage() == 1)
        tabs._btns[2].button._scripts.OnClick(tabs._btns[2].button)
        assert(tabs:GetPage() == 2 and tabHit == 2)

        -- BoolSegment + CycleButton delegate to SegmentStrip / CycleControl
        local bVal
        local bs = ctx:BoolSegment(host, { value = false, onChange = function(v) bVal = v end })
        assert(bs:GetBool() == false)
        bs._segs[1]._scripts.OnClick(bs._segs[1])
        assert(bs:GetBool() == true and bVal == true)

        local cVal
        local cb = ctx:CycleButton(host, { options = { "A", "B" }, value = 1, onChange = function(v) cVal = v end })
        cb.button._scripts.OnClick(cb.button)
        assert(cb:GetValue() == 2 and cVal == 2 and cb:GetText() == "B")
        cb.button._scripts.OnClick(cb.button)
        assert(cb:GetValue() == 1 and cVal == 1 and cb:GetText() == "A")

        -- Rich hint uses shared owned-frame lifecycle
        local hf = ctx:HintShow(anchor, { title = "T", body = "B" })
        assert(hf:IsShown())
        ctx:HintHide()
        assert(not hf:IsShown())
        return true
        """

        # 2) GoblinMind Widgets.lua delegates all 4 families to the shared backend
        gm_probe = r"""
        local W = GM.Widgets
        local host = CreateFrame("Frame", nil, UIParent)
        local anchor = CreateFrame("Button", nil, host)

        -- PageTabs uses W.Button (SetControlSelected) instead of raw Button
        local pickedTab
        local strip = W.PageTabs(host, { { "a", "A" }, { "b", "B" } }, function(k) pickedTab = k end)
        assert(type(strip.btns.a.SetControlSelected) == "function", "PageTabs should use W.Button")
        strip.set("b")
        assert(strip.btns.b.active and strip.btns.b:IsControlSelected() and not strip.btns.a:IsControlSelected())
        strip.btns.a._scripts.OnClick(strip.btns.a)
        assert(pickedTab == "a")

        -- Owned hover hint shares backend W.HintShow/W.HintHide + escape-safe truncation
        local longLine = "|cff00ff00" .. string.rep("x", 100) .. "|r"
        local tip = W.HintShow(anchor, { longLine, "second" })
        assert(tip == GoblinMindHint and tip:IsShown())
        assert(#tip.lines[1]:GetText() == 96 and not tip.lines[1]:GetText():find("|cff", 1, true))
        W.HintHide()
        assert(not tip:IsShown())

        -- PopupMenu delegates to W.OverlayMenu with toggle + search + catcher
        local clicked
        local m = W.PopupMenu(anchor, {
            { label = "Alpha", cb = function() clicked = "Alpha" end },
            { label = "Beta", cb = function() clicked = "Beta" end },
        }, { host = host, raw = true, search = true })
        assert(m and m:IsShown() and m.catcher:IsShown())
        m._searchFn("bet")
        assert(m.btns[1]:IsShown() and not m.btns[2]:IsShown())
        -- Toggle closed on same anchor
        W.PopupMenu(anchor, { { label = "Alpha", cb = function() end } }, { host = host, raw = true })
        assert(not m:IsShown() and not m.catcher:IsShown())
        return true
        """

        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name, mode="standalone"):
                lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                lua.execute(source("brain/sim/wow_stub.lua"))
                lua.execute(source("brain/sim/ui_frames.lua"))
                load_goblinui(lua, REF)
                self.assertTrue(lua.execute(standalone_probe))

            with self.subTest(runtime=name, mode="goblinmind"):
                lua = runtime.LuaRuntime(unpack_returned_tuples=True)
                lua.execute(source("brain/sim/wow_stub.lua"))
                lua.execute(source("brain/sim/ui_frames.lua"))
                load_goblinui(lua, REF)
                lua.execute("GM = { FONT = 'f', FONT_MED = 'fm', FONT_BOLD = 'fb' }")
                lua.execute(source("addons/GoblinMind/Core/Theme.lua"), "GoblinMind", lua.globals().GM)
                lua.execute(source("addons/GoblinMind/Core/GoblinUIHost.lua"), "GoblinMind", lua.globals().GM)
                lua.execute(source("addons/GoblinMind/Core/Widgets.lua"), "GoblinMind", lua.globals().GM)
                self.assertTrue(lua.execute(gm_probe))
        print("Widget consolidation: standalone GoblinUI + GoblinMind passed on lua51 + luajit21")

    def test_ordersui_uses_gm_itemkey_and_picker_loads_codec(self):
        orders_src = source("addons/GoblinMind/Commerce/OrdersUI.lua")
        picker_src = source("brain/test_orders_item_picker.py")
        inline_coercions = re.findall(r"tonumber\(([^)]+)\)\s+or\s+\1\b", orders_src)
        self.assertEqual(
            inline_coercions,
            [],
            f"OrdersUI.lua still has inline key coercions: {inline_coercions}",
        )
        self.assertNotIn(
            "ItemKey = function(id) return tonumber(id) or id end",
            picker_src,
            "test_orders_item_picker.py should load Codec.lua instead of mirroring ItemKey",
        )
        self.assertIn("Core/Codec.lua", picker_src)
        print("OrdersUI ItemKey delegation: 0 inline coercions, picker loads Codec.lua")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--ref", help="Read sources from this Git ref")
    args, unittest_args = parser.parse_known_args()
    REF = args.ref
    unittest.main(argv=[__file__, *unittest_args])
