#!/usr/bin/env python3
"""S1 storefront terms foundation: i:<itemID> refs, W.Resolve, and
one-shot legacy shopTerms migration under Lua 5.1 and LuaJIT.

    python -X utf8 brain/test_storefront_terms.py -v
    python -X utf8 brain/test_storefront_terms.py --ref origin/main -v
"""

import argparse
import pathlib
import subprocess
import sys
import unittest

import lupa.lua51 as lua51
import lupa.luajit21 as luajit21

ROOT = pathlib.Path(__file__).resolve().parent.parent
RUNTIMES = [("lua51", lua51), ("luajit", luajit21)]
REF = None

SETUP = """
time = time or os.time
UnitName = function() return "Gallywix" end
local frames = {}
CreateFrame = function()
    local f = {
        RegisterEvent = function() end,
        SetScript = function() end,
    }
    frames[#frames + 1] = f
    return f
end
local any = setmetatable({}, {})
getmetatable(any).__index = function() return any end
getmetatable(any).__call = function() return nil end

ITEMS = {
    [12345] = {
        name = "Arcanite Bar",
        icon = 134459,
        link = "|cffffffff|Hitem:12345::::::::60:::::::|h[Arcanite Bar]|h|r",
    },
    [54321] = {
        name = "Linen Cloth",
        icon = 132889,
        link = "|cffffffff|Hitem:54321::::::::60:::::::|h[Linen Cloth]|h|r",
    },
    [7777] = {
        name = "Thorium Grenade",
        icon = 133716,
        link = "|cff1eff00|Hitem:7777::::::::60:::::::|h[Thorium Grenade]|h|r",
    },
}

GM = setmetatable({
    db = {},
    OwnName = function() return "Gallywix" end,
    FullName = function(n) return n end,
    FirstName = function(n) return n end,
    ItemNameOr = function(id)
        return (ITEMS[id] and ITEMS[id].name) or ("item " .. tostring(id))
    end,
    ItemIcon = function(id)
        return ITEMS[id] and ITEMS[id].icon or nil
    end,
    ItemLink = function(id)
        return ITEMS[id] and ITEMS[id].link or nil
    end,
}, {__index = function() return any end})

GoblinMindCrafting = {
    recipes = {
        [101] = {
            itemID = 12345,
            name = "Transmute: Arcanite",
            prof = "Alchemy",
            numMade = 1,
            toon = "Alchymist",
            mats = {{id = 12363, qty = 1}, {id = 12359, qty = 1}},
        },
        [102] = {
            itemID = 7777,
            name = "Thorium Grenade",
            prof = "Engineering",
            numMade = 2,
            toon = "Boomer",
            mats = {{id = 12359, qty = 1}},
        },
    },
    services = {
        [501] = {
            name = "Enchant Weapon - Fiery",
            prof = "Enchanting",
            toon = "Enchie",
        },
    },
}
GoblinMindDB = {}
GoblinMindLedger = {byChar = {}}
"""


def _read_source(relpath):
    if REF:
        out = subprocess.check_output(
            ["git", "show", f"{REF}:{relpath}"],
            cwd=str(ROOT),
        )
        return out.decode("utf-8")
    return (ROOT / relpath).read_text(encoding="utf-8")


def load(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(SETUP)
    env = lua.globals()
    for fn in ("addons/GoblinMind/Core/Codec.lua",
               "addons/GoblinMind/Model/Writs.lua"):
        src = _read_source(fn)
        lua.execute(src, "GoblinMind", env.GM, name=f"@{fn}")
    return lua, env


class StorefrontTermsTests(unittest.TestCase):
    def test_resolve_item_ref_returns_name_icon_link_and_mats(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = load(runtime)
                res = lua.execute("""
                    local W = GM.Writs
                    local a = W.Resolve("i:12345")
                    local b = W.Resolve("i:54321")
                    local r = W.Resolve("r:101")
                    local s = W.Resolve("s:501")
                    -- Forever GetItemInfo can throw on unresolvable IDs
                    local orig_link = GM.ItemLink
                    GM.ItemLink = function() error("bad item id") end
                    local c = W.Resolve("i:99999")
                    GM.ItemLink = orig_link
                    return {
                        a_id = a and a.itemID,
                        a_name = a and a.name,
                        a_icon = a and a.icon,
                        a_link = a and a.link,
                        a_mats = a and a.mats and #a.mats or 0,
                        b_id = b and b.itemID,
                        b_name = b and b.name,
                        b_icon = b and b.icon,
                        b_link = b and b.link,
                        b_mats = b and b.mats and #b.mats or 0,
                        c_id = c and c.itemID,
                        c_name = c and c.name,
                        c_link = c and c.link,
                        r_item = r and r.itemID,
                        s_name = s and s.name,
                        zero = W.Resolve("i:0") == nil,
                        bad = W.Resolve("junk") == nil,
                        empty = W.Resolve("") == nil,
                        nilref = W.Resolve(nil) == nil,
                    }
                """)
                self.assertEqual(res["a_id"], 12345)
                self.assertEqual(res["a_name"], "Arcanite Bar")
                self.assertEqual(res["a_icon"], 134459)
                self.assertEqual(
                    res["a_link"],
                    "|cffffffff|Hitem:12345::::::::60:::::::|h[Arcanite Bar]|h|r",
                )
                self.assertEqual(res["a_mats"], 2)
                self.assertEqual(res["b_id"], 54321)
                self.assertEqual(res["b_name"], "Linen Cloth")
                self.assertEqual(res["b_icon"], 132889)
                self.assertEqual(res["b_mats"], 0)
                self.assertEqual(res["c_id"], 99999)
                self.assertEqual(res["c_name"], "item 99999")
                self.assertIsNone(res["c_link"])
                self.assertEqual(res["r_item"], 12345)
                self.assertEqual(res["s_name"], "Enchant Weapon - Fiery")
                self.assertTrue(res["zero"])
                self.assertTrue(res["bad"])
                self.assertTrue(res["empty"])
                self.assertTrue(res["nilref"])

    def test_migration_converts_legacy_drops_junk_and_stamps_idempotently(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = load(runtime)
                res = lua.execute("""
                    local W = GM.Writs
                    GM.db.shopOffers = {
                        {ref = "k:1", name = "Lockpick", prof = "Rogue"},
                        {ref = "k:2", name = "Portal", prof = "Mage"},
                    }
                    GM.db.shopTerms = {
                        -- resolvable r: -> i:<itemID> craft intent
                        ["r:101"] = {
                            on = true, price = 50000, mats = "buyer",
                            note = "daily cd",
                        },
                        ["r:102"] = {
                            on = true, price = 8000, mats = "crafter",
                            note = "bulk ok", toon = "CustomToon",
                        },
                        -- unresolvable r: -> drops
                        ["r:999"] = {on = true, price = 1000},
                        -- resolvable s: -> stays for SERVICES with craft intent
                        ["s:501"] = {
                            on = true, price = 15000, mats = "buyer",
                            note = "bring dust",
                        },
                        -- unresolvable s: -> drops
                        ["s:999"] = {on = true, price = 2000},
                        -- hand-entered shopOffers ref -> stays with craft intent
                        ["k:1"] = {on = true, price = 500},
                        -- junk / invalid refs -> drop silently
                        ["junk"] = {on = true, price = 1},
                        ["foo:42"] = {on = true, price = 2},
                        ["i:0"] = {on = true, price = 3},
                        ["corrupt"] = "not-a-table",
                    }
                    W.MigrateShopTerms()

                    local st = GM.db.shopTerms
                    local keys = {}
                    for k in pairs(st) do keys[#keys + 1] = k end
                    table.sort(keys)

                    -- Verify stamp prevents re-run on newly injected legacy/junk,
                    -- while leftover custom shopOffers t.on still converts
                    st["r:101"] = {on = true, price = 99999}
                    st["late_junk"] = {on = true, price = 777}
                    st["k:2"] = {on = true, price = 250}
                    W.MigrateShopTerms()

                    return {
                        keys = table.concat(keys, ","),
                        stamped = GM.db.shopTermsV2 == true,
                        dirty = GM.db.shopDirty == true,
                        i12345_intent = st["i:12345"] and st["i:12345"].intent,
                        i12345_price = st["i:12345"] and st["i:12345"].price,
                        i12345_mats = st["i:12345"] and st["i:12345"].mats,
                        i12345_note = st["i:12345"] and st["i:12345"].note,
                        i12345_toon = st["i:12345"] and st["i:12345"].toon,
                        i12345_on = st["i:12345"] and st["i:12345"].on,
                        i7777_intent = st["i:7777"] and st["i:7777"].intent,
                        i7777_toon = st["i:7777"] and st["i:7777"].toon,
                        s501_intent = st["s:501"] and st["s:501"].intent,
                        s501_price = st["s:501"] and st["s:501"].price,
                        s501_on = st["s:501"] and st["s:501"].on,
                        k1_intent = st["k:1"] and st["k:1"].intent,
                        k1_on = st["k:1"] and st["k:1"].on,
                        k2_intent = st["k:2"] and st["k:2"].intent,
                        k2_on = st["k:2"] and st["k:2"].on,
                        r101_kept_after_stamp = st["r:101"] ~= nil
                            and st["r:101"].on == true
                            and st["r:101"].intent == nil,
                        junk_kept_after_stamp = st["late_junk"] ~= nil
                            and st["late_junk"].on == true
                            and st["late_junk"].intent == nil,
                    }
                """)
                self.assertEqual(res["keys"], "i:12345,i:7777,k:1,s:501")
                self.assertTrue(res["stamped"])
                self.assertTrue(res["dirty"])
                self.assertEqual(res["i12345_intent"], "craft")
                self.assertEqual(res["i12345_price"], 50000)
                self.assertEqual(res["i12345_mats"], "buyer")
                self.assertEqual(res["i12345_note"], "daily cd")
                self.assertEqual(res["i12345_toon"], "Alchymist")
                self.assertIsNone(res["i12345_on"])
                self.assertEqual(res["i7777_intent"], "craft")
                self.assertEqual(res["i7777_toon"], "CustomToon")
                self.assertEqual(res["s501_intent"], "craft")
                self.assertEqual(res["s501_price"], 15000)
                self.assertIsNone(res["s501_on"])
                self.assertEqual(res["k1_intent"], "craft")
                self.assertIsNone(res["k1_on"])
                self.assertEqual(res["k2_intent"], "craft")
                self.assertIsNone(res["k2_on"])
                self.assertTrue(res["r101_kept_after_stamp"])
                self.assertTrue(res["junk_kept_after_stamp"])

    def test_intents_term_fields_and_roster_offers(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = load(runtime)
                res = lua.execute("""
                    local W = GM.Writs
                    -- standing intents: craft, sell, off (nil)
                    W.SetIntent("i:12345", "craft",
                        {price = 45000, mats = "buyer", note = "tip ok"})
                    W.SetIntent("i:54321", "sell",
                        {price = 1200, qty = 20, note = "full stack"})
                    -- buy/prepaid are live orders, not stored standing intents
                    local buy_ret = W.SetIntent("i:7777", "buy")
                    local pre_ret = W.SetIntent("i:7777", "prepaid")
                    -- draft terms for buy/prepaid stage cleanly via SetTerms
                    W.SetTerms("i:7777", "qty", 10)
                    W.SetTerms("i:7777", "price", 9000)
                    W.SetTerms("i:7777", "ttl", 86400)

                    local offers = W.RosterOffers()
                    local by_ref = {}
                    for _, o in ipairs(offers) do by_ref[o.ref] = o end

                    W.SetIntent("i:54321", nil)
                    return {
                        dirty = W.ShopDirty(),
                        c_intent = W.Intent("i:12345"),
                        s_intent_after_off = W.Intent("i:54321"),
                        buy_rejected = buy_ret == nil,
                        pre_rejected = pre_ret == nil,
                        draft_qty = W.Terms("i:7777").qty,
                        draft_price = W.Terms("i:7777").price,
                        draft_ttl = W.Terms("i:7777").ttl,
                        craft_kind = by_ref["i:12345"] and by_ref["i:12345"].kind,
                        craft_price = by_ref["i:12345"] and by_ref["i:12345"].price,
                        craft_mats = by_ref["i:12345"] and by_ref["i:12345"].mats,
                        craft_note = by_ref["i:12345"] and by_ref["i:12345"].note,
                        sell_kind = by_ref["i:54321"] and by_ref["i:54321"].kind,
                        sell_price = by_ref["i:54321"] and by_ref["i:54321"].price,
                        sell_qty = by_ref["i:54321"] and by_ref["i:54321"].qty,
                        sell_note = by_ref["i:54321"] and by_ref["i:54321"].note,
                        offer_count = #offers,
                    }
                """)
                self.assertTrue(res["dirty"])
                self.assertEqual(res["c_intent"], "craft")
                self.assertIsNone(res["s_intent_after_off"])
                self.assertTrue(res["buy_rejected"])
                self.assertTrue(res["pre_rejected"])
                self.assertEqual(res["draft_qty"], 10)
                self.assertEqual(res["draft_price"], 9000)
                self.assertEqual(res["draft_ttl"], 86400)
                self.assertEqual(res["craft_kind"], "craft")
                self.assertEqual(res["craft_price"], 45000)
                self.assertEqual(res["craft_mats"], "buyer")
                self.assertEqual(res["craft_note"], "tip ok")
                self.assertEqual(res["sell_kind"], "goods")
                self.assertEqual(res["sell_price"], 1200)
                self.assertEqual(res["sell_qty"], 20)
                self.assertEqual(res["sell_note"], "full stack")
                self.assertEqual(res["offer_count"], 2)


def main():
    global REF
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default=None,
                    help="Git ref to load Lua sources from (e.g. origin/main)")
    args, rest = ap.parse_known_args()
    REF = args.ref
    unittest.main(argv=[sys.argv[0]] + rest)


if __name__ == "__main__":
    main()
