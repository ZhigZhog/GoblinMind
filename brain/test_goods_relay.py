#!/usr/bin/env python3
"""Verify goods offers survive tracker cleaning, relay y-stream, and buyer UI.

Exercises:
- brain/goblin_server.py _clean_offers preserves kind='goods' and positive qty
  (clamped to WRIT_MAX_QTY; drops <=0, bool, non-finite, non-numeric)
- addons/GoblinMind/Model/Orders.lua RelayStream / RelayIngest ('y') preserves
  kind and qty, handles empty string fields without shifting slots, and stays
  backwards-compatible with legacy 7-field tuples
- End-to-end: seller SetIntent('sell') -> Publish -> _clean_offers -> relay 'y'
  -> remote buyer WritsUI.Paint('shops') renders '·goods x20' with WHISPER/MAIL
  instead of REQUEST, while craft rows keep REQUEST.

    python -X utf8 brain/test_goods_relay.py -v
    python -X utf8 brain/test_goods_relay.py --ref origin/main -v
"""

import argparse
import json
import subprocess
import sys
import types
import unittest
from pathlib import Path

from lupa import lua51, luajit21

from test_window_polish import window_runtime

ROOT = Path(__file__).resolve().parent.parent
RUNTIMES = (("lua51", lua51), ("luajit21", luajit21))
REF = None


def read_src(rel_path):
    if REF:
        return subprocess.check_output(
            ["git", "show", f"{REF}:{rel_path}"],
            cwd=ROOT, encoding="utf-8",
        )
    return (ROOT / rel_path).read_text(encoding="utf-8")


def load_server():
    mod = types.ModuleType("goblin_server_ref")
    mod.__file__ = str(ROOT / "brain/goblin_server.py")
    exec(compile(read_src("brain/goblin_server.py"), mod.__file__, "exec"),
         mod.__dict__)
    return mod


def load_orders(runtime):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute('_NAME = "Relay"')
    for fn in ("Core/Codec.lua", "Core/EvSync.lua"):
        lua.execute(read_src(f"addons/GoblinMind/{fn}"),
                    "GoblinMind", lua.globals().GM, name=f"@{fn}")
    lua.execute(read_src("addons/GoblinMind/Model/Orders.lua"),
                "GoblinMind", lua.globals().GM, name="@Orders.lua")
    return lua


class TrackerGoodsTests(unittest.TestCase):
    def test_clean_offers_keeps_goods_kind_and_qty(self):
        srv = load_server()
        cleaned = srv._clean_offers(json.dumps([
            {"ref": "i:201", "name": "Copper Ore", "kind": "goods",
             "itemID": 201, "price": 500, "qty": 20, "toon": "Seller"},
            {"ref": "i:202", "name": "Tin Ore", "kind": "goods",
             "itemID": 202, "qty": 50000},
            {"ref": "i:203", "name": "Bronze Bar", "kind": "craft",
             "itemID": 203, "price": 1200, "mats": "buyer"},
            {"ref": "s:10", "name": "Lockpick", "kind": "service",
             "price": 300},
            {"ref": "i:204", "name": "Bad Kind", "kind": "unknown",
             "qty": 0},
            {"ref": "i:205", "name": "Bad Qty", "kind": "goods",
             "qty": -5},
            {"ref": "i:206", "name": "Bool Qty", "kind": "goods",
             "qty": True},
            {"ref": "i:207", "name": "Str Qty", "kind": "goods",
             "qty": "20"},
            {"ref": "i:208", "name": "Float Qty", "kind": "goods",
             "qty": 12.9},
        ]))
        by_ref = {o["ref"]: o for o in cleaned}
        self.assertEqual(by_ref["i:201"]["kind"], "goods")
        self.assertEqual(by_ref["i:201"].get("qty"), 20)
        self.assertEqual(by_ref["i:202"]["kind"], "goods")
        self.assertEqual(by_ref["i:202"].get("qty"), srv.WRIT_MAX_QTY)
        self.assertEqual(by_ref["i:203"]["kind"], "craft")
        self.assertNotIn("qty", by_ref["i:203"])
        self.assertEqual(by_ref["s:10"]["kind"], "service")
        self.assertNotIn("qty", by_ref["s:10"])
        self.assertEqual(by_ref["i:204"]["kind"], "craft")
        self.assertNotIn("qty", by_ref["i:204"])
        self.assertEqual(by_ref["i:205"]["kind"], "goods")
        self.assertNotIn("qty", by_ref["i:205"])
        self.assertEqual(by_ref["i:206"]["kind"], "goods")
        self.assertNotIn("qty", by_ref["i:206"])
        self.assertEqual(by_ref["i:207"]["kind"], "goods")
        self.assertNotIn("qty", by_ref["i:207"])
        self.assertEqual(by_ref["i:208"]["kind"], "goods")
        self.assertEqual(by_ref["i:208"].get("qty"), 12)

    def test_clean_offers_drops_non_finite_qty(self):
        srv = load_server()
        cleaned = srv._clean_offers([
            {"ref": "i:209", "name": "NaN Ore", "kind": "goods",
             "qty": float("nan")},
            {"ref": "i:210", "name": "Inf Ore", "kind": "goods",
             "qty": float("inf")},
        ])
        by_ref = {o["ref"]: o for o in cleaned}
        self.assertEqual(by_ref["i:209"]["kind"], "goods")
        self.assertNotIn("qty", by_ref["i:209"])
        self.assertEqual(by_ref["i:210"]["kind"], "goods")
        self.assertNotIn("qty", by_ref["i:210"])


class RelayRosterWireTests(unittest.TestCase):
    def test_y_record_preserves_kind_qty_and_handles_empty_toon(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_orders(runtime)
                res = lua.execute(r"""
                    local OR = GM.Orders
                    local sent = {}
                    GM.Mesh = {
                        Send = function(kind, rows)
                            sent[kind] = rows
                        end,
                    }
                    GoblinMindDB = {
                        boards = { gob = { orders = {} } },
                        rosters = {
                            gob = {
                                rosters = {{
                                    uuid = "uu-seller",
                                    chars = { "Seller" },
                                    offers = {
                                        { ref = "i:201", itemID = 201, price = 500,
                                          numMade = 1, name = "Copper Ore",
                                          toon = "", kind = "goods", qty = 20 },
                                        { ref = "i:202", itemID = 202, price = 900,
                                          mats = "buyer", numMade = 1,
                                          name = "Bronze Bar", toon = "Smith",
                                          kind = "craft" },
                                        { ref = "s:10", itemID = 0, price = 300,
                                          numMade = 1, name = "Lockpick",
                                          toon = "Rogue", kind = "service" },
                                    },
                                    stats = { writs_done = 3, writs_declined = 0,
                                              writs_expired = 1 },
                                }},
                            },
                        },
                    }
                    OR.StreamBoard("gob", 7)
                    assert(sent.y and #sent.y == 1)
                    -- Ingest on a remote buyer (different board table)
                    GoblinMindDB.boards = {}
                    OR.relay.askGen.gob = 7
                    OR.StreamStart("gob;7;tag", "RelayPeer")
                    local fields = {}
                    for part in (sent.y[1] .. ";"):gmatch("(.-);") do
                        fields[#fields + 1] = part
                    end
                    OR.RelayIngest("y", fields, "RelayPeer")
                    local rb = OR.RBoard("gob")
                    local o = rb.rosters[1].offers
                    return o[1].kind, o[1].qty, o[1].toon, o[1].name,
                           o[2].kind, o[2].qty, o[2].mats,
                           o[3].kind, o[3].qty
                """)
                self.assertEqual(tuple(res), (
                    "goods", 20, None, "Copper Ore",
                    "craft", None, "buyer",
                    "service", None,
                ))

    def test_legacy_7_field_y_record_still_parses(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = load_orders(runtime)
                res = lua.execute(r"""
                    local OR = GM.Orders
                    GoblinMindDB = { boards = {} }
                    OR.relay.askGen.gob = 4
                    OR.StreamStart("gob;4;tag", "OldRelay")
                    OR.RelayIngest("y", {
                        "gob", "4", "uu-old", "OldChar",
                        "r:99~123~450~buyer~1~Old Shield~OldChar",
                        "1~0~0",
                    }, "OldRelay")
                    local o = OR.RBoard("gob").rosters[1].offers[1]
                    return o.ref, o.itemID, o.price, o.mats, o.numMade,
                           o.name, o.toon, o.kind, o.qty
                """)
                self.assertEqual(tuple(res), (
                    "r:99", 123, 450, "buyer", 1,
                    "Old Shield", "OldChar", None, None,
                ))


class EndToEndGoodsToBuyerTests(unittest.TestCase):
    def test_published_sell_reaches_remote_buyer_as_goods_row(self):
        srv = load_server()
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                # 1) Seller publishes a Sell listing + a Craft listing
                seller = load_orders(runtime)
                seller.execute(read_src("addons/GoblinMind/Model/Writs.lua"),
                               "GoblinMind", seller.globals().GM,
                               name="@Writs.lua")
                payload_json = seller.execute(r"""
                    _NAME = "Seller"
                    GM.db = {}
                    GM.ItemNameOr = function(id)
                        return id == 201 and "Copper Ore" or "Bronze Bar"
                    end
                    GM.Writs.SetIntent("i:201", "sell", { price = 500, qty = 20 })
                    GM.Writs.SetIntent("i:202", "craft", { price = 900, mats = "buyer" })
                    GM.Writs.Publish("gob")
                    local raw = GM.db.writQueue[1]
                    local hex = raw:match("^[^|]+|(.+)$")
                    return (hex:gsub("..", function(h)
                        return string.char(tonumber(h, 16))
                    end))
                """)
                op = json.loads(payload_json)
                # 2) Tracker cleans the published offers
                cleaned = srv._clean_offers(op["offers"])
                # 3) Relay streams cleaned roster via 'y' to a remote buyer
                relay = load_orders(runtime)
                relay.globals().OFFERS = relay.table_from([
                    relay.table_from({k: v for k, v in o.items() if v is not None})
                    for o in cleaned
                ])
                y_row = relay.execute(r"""
                    local OR = GM.Orders
                    local sent = {}
                    GM.Mesh = { Send = function(k, rows) sent[k] = rows end }
                    GoblinMindDB = {
                        boards = { gob = { orders = {} } },
                        rosters = { gob = { rosters = {{
                            uuid = "uu-seller",
                            chars = { "Seller" },
                            offers = OFFERS,
                            stats = { writs_done = 0, writs_declined = 0,
                                      writs_expired = 0 },
                        }} } },
                    }
                    OR.StreamBoard("gob", 9)
                    return sent.y[1]
                """)
                # 4) Remote buyer ingests 'y' and paints SHOPS in WritsUI
                buyer = window_runtime(runtime, ref=REF)
                for fn in ("Core/Codec.lua", "Core/EvSync.lua",
                           "Model/Orders.lua", "Model/Writs.lua",
                           "Commerce/WritsUI.lua"):
                    buyer.execute(read_src(f"addons/GoblinMind/{fn}"),
                                  "GoblinMind", buyer.globals().GM,
                                  name=f"@{fn}")
                buyer.globals().Y_ROW = y_row
                out = list(buyer.execute(r"""
                    return {(function()
                        local OR = GM.Orders
                        local calls = { tell = {}, writ = 0 }
                        ChatFrame_SendTell = function(c)
                            calls.tell[#calls + 1] = c
                        end
                        GM.Writs.Request = function() calls.writ = calls.writ + 1 end
                        GM.Writs.MailRequest = GM.Writs.Request
                        GM.Writs.Suggest = function() end
                        local letters = {}
                        GM.MailUI = {
                            PrepareLetter = function(to, s)
                                letters[#letters + 1] = to .. "|" .. s
                            end,
                        }
                        GoblinMindDB = GoblinMindDB or {}
                        GoblinMindDB.boards = {}
                        OR.relay.askGen.gob = 9
                        OR.StreamStart("gob;9;tag", "RelayPeer")
                        local fields = {}
                        for part in (Y_ROW .. ";"):gmatch("(.-);") do
                            fields[#fields + 1] = part
                        end
                        OR.RelayIngest("y", fields, "RelayPeer")
                        local wu = GM.WritsUI
                        wu.Build(UIParent)
                        wu.SetTab("shops")
                        wu.Paint("shops", { board = "gob" })
                        local ui = ui_state(wu.Paint)
                        local rows = {}
                        for _, r in ipairs(ui.sRows) do
                            if r:IsShown() then rows[r._ent.offer.name] = r end
                        end
                        local g = rows["Copper Ore"]
                        local c = rows["Bronze Bar"]
                        g.act:Click(); g.act2:Click()
                        return g.name:GetText(), g.act.text:GetText(),
                               g.act2:IsShown(), calls.tell[1], letters[1],
                               calls.writ, c.name:GetText(),
                               c.act.text:GetText(), c.act2:IsShown()
                    end)()}
                """).values())
                self.assertIn("·goods x20", out[0])
                self.assertNotIn("mats:", out[0])
                self.assertEqual(out[1:6], [
                    "WHISPER", True, "Seller", "Seller|Copper Ore", 0,
                ])
                self.assertIn("·mats:buyer", out[6])
                self.assertEqual(out[7:9], ["REQUEST", False])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load sources from this Git ref")
    args, rest = parser.parse_known_args()
    REF = args.ref
    sys.argv = [sys.argv[0], *rest]
    unittest.main()
