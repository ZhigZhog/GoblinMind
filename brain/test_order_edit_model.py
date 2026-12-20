#!/usr/bin/env python
"""Order edits, addon side: the real Orders.lua under Lua 5.1 and
LuaJIT — reserve sizing with frozen claim prices, the staged edit
op, and its mesh 'E' record.

    python -X utf8 brain/test_order_edit_model.py -v
"""

import json
import sys
import unittest

import test_orders_item_picker as picker

SETUP = """
time = time or os.time
GetMoney = function() return PURSE end
PURSE = 100000
local any = setmetatable({}, {})
getmetatable(any).__index = function() return any end
getmetatable(any).__call = function() return nil end
GM = setmetatable({db = {}}, {__index = function() return any end})
GM.Mesh = nil
SENT = {}
"""

DRIVE = """
local OR = GM.Orders
OR.IsRemote = function() return false end
OR.MeshSend = function(rec) SENT[#SENT + 1] = rec end
OR.LiveEvent = function(board, ev) LAST_EV = ev end
-- 10 @100, 2 filled, a 4-unit claim (1 filled) frozen at 80
ORDER = {id = "i1:o1", board = "writs", itemID = 7440, state = "open",
    qtyTotal = 10,
    qtyFilled = 2, pricePerUnit = 100, remaining = 5,
    commits = {{id = "c1", state = "active", units = 4, unitsFilled = 1,
        unitPrice = 80}, {id = "c2", state = "released", units = 9,
        unitsFilled = 0, unitPrice = 1}}}
OR.Reserves()["r1"] = {gold = 0, board = "writs", orderID = ORDER.id}
function reserve(q, p) return OR.OrderReserve(ORDER, q, p) end
function sync()
    OR.Boards = function() return {"writs"} end
    OR.Orders = function() return {ORDER} end
    OR.ReserveSync()
    return OR.Reserves()["r1"] and OR.Reserves()["r1"].gold
end
function relay_edit(q, p)
    OR.IsRemote = function() return true end
    OR.RelayCreds = function() return {u = "me-uuid", k = "rtok", i = 7} end
    OR.RelayWhisper = function(board, rec) WHISPER = rec end
    OR.Edit(ORDER, q, p)
    return WHISPER
end
function relay_stage(rec)
    local f = {}
    for x in (rec .. ";"):gmatch("([^;]*);") do f[#f + 1] = x end
    GM.db.relayOut = {}
    OR.RelayStage("Peer", f)
    return GM.db.relayOut[1]
end
-- host streams its board snapshot; a tunneled peer ingests it
function stream_reserve()
    GoblinMindDB = {boards = {writs = {orders = {ORDER}}}}
    local sent = {}
    GM.Mesh = {Send = function(kind, rows) sent[kind] = rows end}
    OR.relay.served = {}
    OR.StreamBoard("writs", 5)
    OR.relay.src["writs"] = {gen = 5, peer = "Host"}
    for _, row in ipairs(sent.w) do
        for rec in row:gmatch("[^,]+") do
            local f = {}
            for x in (rec .. ";"):gmatch("([^;]*);") do f[#f + 1] = x end
            OR.RelayIngest("w", f, "Host")
        end
    end
    local o = OR.RBoard("writs").orders[1]
    o.qtyTotal, o.qtyFilled, o.pricePerUnit =
        ORDER.qtyTotal, ORDER.qtyFilled, 150
    return o.commits[1].unitPrice, OR.OrderReserve(o)
end
-- a pre-unitPrice peer's commit row: stats sit where the price goes
function legacy_row()
    OR.relay.src["writs"] = {gen = 6, peer = "Old"}
    OR.RelayIngest("w", {"writs", "6", "i9:o9", "c9", "2", "0", "Cr",
        "u9", "0", "active", "0", "3"}, "Old")
    local c = OR.RBoard("writs").orders[1].commits[1]
    return c.unitPrice, c.crafterStats and c.crafterStats.commits_filled
end
function edit(q, p)
    local rid = OR.Edit(ORDER, q, p)
    return rid ~= nil, OR.Reserves()["r1"].gold, SENT[#SENT], LAST_EV.v
end
"""


def load(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(SETUP)
    env = lua.globals()
    for fn in ("Core/Codec.lua", "Core/EvSync.lua"):
        src = (picker.ROOT / f"addons/GoblinMind/{fn}").read_text(encoding="utf-8")
        lua.execute(src, "GoblinMind", env.GM, name=f"@{fn}")
    src = (picker.ROOT / "addons/GoblinMind/Model/Orders.lua").read_text(encoding="utf-8")
    lua.execute(src, "GoblinMind", env.GM)
    lua.execute(DRIVE)
    return env


class OrderEditModel(unittest.TestCase):
    def test_reserve_prices_pool_at_order_and_claims_frozen(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                env = load(runtime)
                # pool 10-2-3 = 5 @100 + 3 held @80
                self.assertEqual(env.reserve(), 5 * 100 + 3 * 80)
                self.assertEqual(env.reserve(12, 150), 7 * 150 + 3 * 80)
                self.assertEqual(env.reserve(4, None), 0 * 100 + 3 * 80)
                self.assertEqual(env.sync(), 740)
                print(f"  {name}: reserve 740 -> edit 12@150 = "
                      f"{env.reserve(12, 150)}", file=sys.stderr)

    def test_edit_stages_resizes_reserve_and_meshes(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                env = load(runtime)
                env.sync()
                ok, gold, rec, verb = env.edit(12, 150)
                self.assertTrue(ok)
                self.assertEqual((gold, verb), (1290, "edit"))
                self.assertRegex(rec, r"^E;writs;i1:o1;12;150;\d+$")
                ok, gold, rec, _ = env.edit(None, 90)
                self.assertRegex(rec, r"^E;writs;i1:o1;;90;\d+$")
                print(f"  {name}: {rec}", file=sys.stderr)

    def test_streamed_claims_keep_their_frozen_price(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                env = load(runtime)
                price, reserve = env.stream_reserve()
                print(f"  {name}: streamed unitPrice {price}, reserve "
                      f"after re-price to 150 = {reserve}", file=sys.stderr)
                # pool 5 @150 + 3 held at their frozen 80
                self.assertEqual((price, reserve), (80, 5 * 150 + 3 * 80))

    def test_older_peer_rows_keep_stats_and_no_price(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                env = load(runtime)
                self.assertEqual(env.legacy_row(), (None, 3))

    def test_remote_edit_relays_to_the_host(self):
        for name, runtime in picker.RUNTIMES:
            with self.subTest(runtime=name):
                env = load(runtime)
                rec = env.relay_edit(None, 90)
                self.assertRegex(
                    rec, r"^writs;me-uuid;rtok;ord-[^;]+;edit;i1:o1;-;90;1$")
                # host side: decode the envelope into the staged body
                f = env.relay_stage(rec)
                body = json.loads(bytes.fromhex(f.split("|", 1)[1]))
                print(f"  {name}: {rec} -> {body}", file=sys.stderr)
                self.assertEqual(
                    {k: body.get(k) for k in
                     ("v", "oid", "qtyTotal", "pricePerUnit", "backed")},
                    {"v": "edit", "oid": "i1:o1", "qtyTotal": None,
                     "pricePerUnit": "90", "backed": "1"})


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
