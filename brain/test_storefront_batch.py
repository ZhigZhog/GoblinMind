#!/usr/bin/env python
"""S4 batch operations and retired-surface sims under Lua 5.1 and LuaJIT.

Drives the REAL OrdersUI/WritsUI/MailUI against the real Orders/Writs models:
- ALL BUY / ALL PREPAID post nothing until the inline CONFIRM, then post
  exactly the quoted plan (per-item auto price, shared qty/ttl)
- the 50-item reference group takes the large-batch pacing path
- ALL CRAFT / ALL SELL stage locally until PUBLISH; CLEAR ALL unlists
- SHOPS goods listings offer WHISPER/MAIL and never create a writ
- retired MY SHOP / recipe-attribution symbols stay gone

    python -X utf8 brain/test_storefront_batch.py -v
"""

import re
import sys
import unittest

from test_storefront_intent import ROOT, RUNTIMES, decode_queue_entry, make_env
from test_window_polish import window_runtime


HELPERS = """
function group(items)
    local g = GM.Groups.db.groups["Mining"]
    for k in pairs(g) do g[k] = nil end
    for _, id in ipairs(items) do g[id] = true end
end
function open_batch(name)
    for _, r in ipairs(get_ui().rows) do
        if r:IsShown() and r.sec:IsShown() and r.sec:GetText() == name then
            r.gact:OnClick()
        end
    end
    return get_ui().det[1]
end
function button(d, label)
    for _, b in ipairs(d.b) do
        if b:IsShown() and b.text:GetText() == label then return b end
    end
end
function labels(d)
    local out = {}
    for _, b in ipairs(d.b) do
        if b:IsShown() then out[#out + 1] = b.text:GetText() end
    end
    return table.concat(out, ",")
end
function queued() return #(GM.db.orderQueue or {}) end
function msg() return get_ui().postMsg:GetText() end
function live_order(id)
    GoblinMindDB.boards.main.orders = { { id = "srv:" .. id, itemID = id,
        qtyTotal = 5, qtyFilled = 0, remaining = 5, pricePerUnit = 100,
        posterUUID = ME, poster = "Zhig", state = "open", commits = {},
        expires = time() + 3600 } }
end
"""


def batch_env(runtime):
    lua, env = make_env(runtime)
    lua.execute(HELPERS)
    return lua, env


class BatchTests(unittest.TestCase):
    def each(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                yield batch_env(runtime)[0]

    def test_all_buy_posts_only_after_confirm(self):
        for lua in self.each():
            out = lua.execute("""
                GM.Writs.SetTerms("i:201", "price", 99)  -- old listing price
                local d = open_batch("Mining")
                local h, row = d.height, labels(d)
                d.qty:SetText("5"); d.ttl:SetText("12")
                button(d, "ALL BUY"):OnClick()
                local quote, armed, before = d.hint:GetText(), labels(d), queued()
                button(d, "CANCEL"):OnClick()
                local cancelled, after_cancel = labels(d), queued()
                button(d, "ALL BUY"):OnClick()
                d.qty:SetText("10")
                local requote = d.hint:GetText()
                button(d, "CONFIRM 3"):OnClick()
                return h, row, quote, armed, before, cancelled, after_cancel,
                    requote, queued(), msg(), d.meta:GetText(),
                    find_item_row("Copper Ore").intent.text:GetText()
            """)
            (h, row, quote, armed, before, cancelled, after_cancel, requote,
             posted, msg, meta, pill) = out
            self.assertEqual(h, 64)
            self.assertEqual(row, "ALL BUY,ALL PREPAID,ALL CRAFT,ALL SELL,CLEAR ALL")
            self.assertEqual((armed, before), ("CONFIRM 3,CANCEL", 0))
            self.assertEqual((cancelled, after_cancel), (row, 0))
            unit = {i: lua.eval(f'GM.Writs.Suggest("i:{i}", 10).price') // 10
                    for i in (201, 202, 203)}
            self.assertIn("Post 3 BUY orders (~", quote)
            self.assertNotEqual(quote, requote)
            self.assertEqual(posted, 3)
            ops = [decode_queue_entry(lua.eval(f"GM.db.orderQueue[{i}]"))[1]
                   for i in (1, 2, 3)]
            self.assertEqual({o["itemID"] for o in ops}, {201, 202, 203})
            for o in ops:
                self.assertEqual((o["v"], o["qtyTotal"], o["claimTTL"], o["mats"]),
                                 ("post", 10, 12 * 3600, "crafter"))
                self.assertAlmostEqual(o["pricePerUnit"], unit[o["itemID"]], delta=1)
            self.assertIn(f"~{sum(o['pricePerUnit'] * 10 for o in ops)}c", requote)
            self.assertIn("posted 3 BUY orders", msg)
            self.assertIn("0 ready · 3 already live skipped", meta)
            self.assertEqual(pill, "BUY ●")

    def test_large_prepaid_batch_paces_and_warns_on_purse(self):
        for lua in self.each():
            out = lua.execute("""
                local ids = {}
                for id = 1001, 1050 do ids[#ids + 1] = id end
                group(ids)
                GM.OrdersUI.Refresh()
                local d = open_batch("Mining")
                button(d, "ALL PREPAID"):OnClick()
                local calm = d.hint:GetText()
                GetMoney = function() return 100 end
                GM.OrdersUI.Refresh()
                local broke, before = d.hint:GetText(), queued()
                local paints, data = 0, GM.Orders.ReserveSync
                GM.Orders.ReserveSync = function() paints = paints + 1; data() end
                GM.View.Refresh = function() GM.OrdersUI.Refresh() end
                button(d, "CONFIRM 50 ORDERS"):OnClick()
                return calm, broke, before, queued(), paints, msg(),
                    GM.db.orderQueue[50]
            """)
            calm, broke, before, after, paints, msg, last = out
            self.assertIn("Large batch: 50 PREPAID orders", calm)
            self.assertIn("mesh throttle", calm)
            self.assertIn("exceeds purse", broke)
            self.assertEqual((before, after), (0, 50))
            self.assertEqual(paints, 1)
            self.assertIn("UNDERFUNDED", msg)
            self.assertEqual(decode_queue_entry(last)[1]["mats"], "prepaid")

    def test_batch_buy_skips_live_listed_and_unpriced(self):
        for lua in self.each():
            out = lua.execute("""
                group({ 201, 202, 203, 204 })
                live_order(201)
                GM.Writs.SetIntent("i:202", "sell", { price = 7 })
                local price, entry = GM.Price, GM.ItemEntry
                GM.Price = function(k, id) if id ~= 203 then return price(k, id) end end
                GM.ItemEntry = function(id) return id ~= 203 and entry(id) or {} end
                GM.OrdersUI.Refresh()
                local d = open_batch("Mining")
                local meta = d.meta:GetText()
                button(d, "ALL BUY"):OnClick()
                button(d, "CONFIRM 1"):OnClick()
                local _, op = GM.db.orderQueue[1], queued()
                button(d, "ALL BUY"):OnClick()
                return meta, GM.db.orderQueue[1], op, msg(), labels(d)
            """)
            meta, entry, n, msg, row = out
            self.assertIn("1 ready · 1 unpriced skipped · 1 already live skipped"
                          " · 1 listed skipped", meta)
            self.assertEqual((n, decode_queue_entry(entry)[1]["itemID"]), (1, 204))
            self.assertIn("nothing to post", msg)
            self.assertTrue(row.startswith("ALL BUY"))

    def test_switching_board_drops_the_armed_confirm(self):
        for lua in self.each():
            out = list(lua.execute("""
                return {(function()
                    local function board_btn(name)
                        for _, b in ipairs(get_ui().boardBtns or {}) do
                            if b:IsShown() and b.text:GetText() == name then
                                return b
                            end
                        end
                    end
                    local function sec_row(name)
                        for _, r in ipairs(get_ui().rows) do
                            if r:IsShown() and r.sec:IsShown()
                                    and r.sec:GetText() == name then
                                return r
                            end
                        end
                    end
                    GoblinMindDB.backend.boards = { "main", "alt" }
                    GoblinMindDB.boards.alt = { t = time() - 5, orders = {} }
                    GM.OrdersUI.Refresh()
                    local d = open_batch("Mining")
                    button(d, "ALL BUY"):OnClick()
                    -- Switch main -> alt -> main via board buttons: arm must stay cleared
                    board_btn("alt"):OnClick()
                    local on_alt = labels(d)
                    local arm_on_alt = get_ui().arm == nil
                    board_btn("main"):OnClick()
                    local back_main = labels(d)
                    local arm_back = get_ui().arm == nil
                    -- Fold and unfold the group: arm must stay cleared
                    button(d, "ALL BUY"):OnClick()
                    sec_row("Mining").fold:OnClick()
                    local arm_folded = get_ui().arm == nil
                    sec_row("Mining").fold:OnClick()
                    local after_unfold = labels(d)
                    -- Collapse all and expand: arm must stay cleared
                    button(d, "ALL BUY"):OnClick()
                    get_ui().collapseBtn:OnClick()
                    local arm_collapsed = get_ui().arm == nil
                    get_ui().collapseBtn:OnClick()
                    local after_expand = labels(d)
                    return on_alt, arm_on_alt, back_main, arm_back,
                           arm_folded, after_unfold, arm_collapsed,
                           after_expand, queued()
                end)()}
            """).values())
            self.assertTrue(out[0].startswith("ALL BUY"))
            self.assertTrue(out[1])
            self.assertTrue(out[2].startswith("ALL BUY"))
            self.assertTrue(out[3])
            self.assertTrue(out[4])
            self.assertTrue(out[5].startswith("ALL BUY"))
            self.assertTrue(out[6])
            self.assertTrue(out[7].startswith("ALL BUY"))
            self.assertEqual(out[8], 0)

    def test_standing_batch_stages_until_publish_then_clears(self):
        for lua in self.each():
            out = lua.execute("""
                local W = GM.Writs
                live_order(201)
                W.SetTerms("i:203", "price", 4242)
                W.SetIntent("i:203", "craft")
                GM.OrdersUI.Refresh()
                local d = open_batch("Mining")
                d.qty:SetText("8")
                button(d, "ALL CRAFT"):OnClick()
                local crafted = msg()
                button(d, "ALL SELL"):OnClick()
                local t2, t3 = W.Terms("i:202"), W.Terms("i:203")
                local sold, badge = msg(), get_ui().dirty:GetText()
                local before = #GM.db.writQueue
                get_ui().publishBtn:OnClick()
                local entry, after = GM.db.writQueue[1], #GM.db.writQueue
                local p2, q2, p3 = t2.price, t2.qty, t3.price
                button(d, "CLEAR ALL"):OnClick()
                return crafted, sold, badge, before, after, entry, p2, q2, p3,
                    queued(), W.Intent("i:201"), W.Intent("i:202"), msg(),
                    W.ShopDirty(), W.Suggest("i:202", 1).price
            """)
            (crafted, sold, badge, before, after, entry, p2, q2, p3, orders,
             i1, i2, cleared, dirty, suggest) = out
            self.assertIn("1 item staged as CRAFT", crafted)
            self.assertIn("2 items staged as SELL — click PUBLISH", sold)
            self.assertEqual(badge, "● 2 unpublished")
            self.assertEqual((before, after, orders), (0, 1, 0))
            self.assertEqual((p2, q2, p3), (suggest, 8, 4242))
            op = decode_queue_entry(entry)[1]
            self.assertEqual(op["v"], "roster")
            self.assertEqual(op["offers"].count('"goods"'), 2)
            self.assertIsNone(i1)
            self.assertIsNone(i2)
            self.assertIn("2 unlisted", cleared)
            self.assertIn("1 live kept", cleared)
            self.assertTrue(dirty)

    def test_batch_sell_uses_the_quantity_just_typed(self):
        for lua in self.each():
            qty = lua.execute("""
                local d = open_batch("Mining")
                d.qty:SetText("8")
                button(d, "ALL SELL"):OnClick()
                return GM.Writs.Terms("i:202").qty
            """)
            self.assertEqual(qty, 8)

    def test_standing_batch_lists_unpriced_items_as_negotiable(self):
        for lua in self.each():
            intent, price = lua.execute("""
                GM.ItemEntry = function() return {} end
                GM.Writs.Suggest = function() end
                GM.Writs.SetTerms("i:202", "price", 0)
                button(open_batch("Mining"), "ALL SELL"):OnClick()
                return GM.Writs.Intent("i:202"), GM.Writs.Terms("i:202").price
            """)
            self.assertEqual((intent, price), ("sell", None))


GOODS = r"""
local calls = { tell = {}, writ = 0, print = {} }
ChatFrame_SendTell = function(c) calls.tell[#calls.tell + 1] = c end
GM.Print = function(m) calls.print[#calls.print + 1] = m end
GM.Writs.Request = function() calls.writ = calls.writ + 1 end
GM.Writs.MailRequest = GM.Writs.Request
GM.Writs.Suggest = function() end
GM.Writs.Rosters = function()
    return {{ uuid = "o", chars = { "Seller Mage" }, offers = {
        { ref = "i:1", name = "Goods", kind = "goods", qty = 20, price = 5 },
        { ref = "i:2", name = "Work", kind = "craft", price = 9 },
        { ref = "s:3", name = "Zap", kind = "service", price = 9 } } }}
end
local letters = {}
GM.MailUI = { PrepareLetter = function(to, s) letters[#letters + 1] = to .. "|" .. s end }
local wu = GM.WritsUI
wu.Build(UIParent)
wu.SetTab("shops")
wu.Paint("shops")
local ui = ui_state(wu.Paint)
local rows = {}
for _, r in ipairs(ui.sRows) do
    if r:IsShown() then rows[r._ent.offer.name] = r end
end
local g = rows.Goods
g.act:Click(); g.act2:Click()
local popAfterGoods = ui.reqPop:IsShown()
rows.Work.act:Click()
return g.name:GetText(), g.act.text:GetText(), g.act2:IsShown(), calls.tell[1],
    letters[1], popAfterGoods, calls.writ,
    rows.Work.act.text:GetText(), rows.Zap.act.text:GetText(),
    rows.Work.act2:IsShown(), rows.Work.name:GetText(), ui.reqPop:IsShown()
"""

MAIL_STUBS = r"""
local m = getmetatable(CreateFrame("Frame")).__index
for _, n in ipairs({ "SetMultiLine", "SetMaxLetters", "SetNumeric",
        "SetScrollChild", "SetVerticalScroll" }) do
    m[n] = m[n] or function() end
end
m.SetChecked = function(s, v) s._checked = v end
m.GetChecked = function(s) return s._checked end
MailFrame = { IsShown = function() return true end }
GetSendMailItem = function(i) if i == 1 then return attached end end
GM.MailUI = nil
press = {}
local Btn = GM.Widgets.Btn
GM.Widgets.Btn = function(p, w, label, fn, ...)
    press[label] = fn
    return Btn(p, w, label, fn, ...)
end
GM.MailCount = function() return 0 end
GM.FullName = function(n) return n end
GM.Options = GM.Options or { Register = function() end }
GM.Module = GM.Module or { Register = function() end }
GM.Ops = GM.Ops or {}
GM.Ops.Can = function() return true end
GM.Ops.MailCount = function() return 0 end
GM.Banking = GM.Banking or {}
GM.Banking.ClearMailDraft = function() end
GM.Banking.BagSlots = function() return {} end
"""


class GoodsRowTests(unittest.TestCase):
    def test_goods_rows_contact_the_seller_without_a_writ(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = window_runtime(runtime)
                r = list(lua.execute(
                    "return {(function() " + GOODS + " end)()}").values())
                self.assertIn("·goods x20", r[0])
                self.assertNotIn("mats:", r[0])
                self.assertEqual(r[1:7], ["WHISPER", True, "Seller Mage",
                                          "Seller Mage|Goods", False, 0])
                self.assertEqual(r[7:10], ["REQUEST", "REQUEST", False])
                self.assertIn("·mats:buyer", r[10])
                self.assertTrue(r[11])

    def test_mail_never_replaces_a_letter_in_progress(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua = window_runtime(runtime)
                lua.execute(MAIL_STUBS)
                lua.execute(
                    (ROOT / "addons/GoblinMind/Bank/MailUI.lua")
                    .read_text(encoding="utf-8"),
                    "GoblinMind", lua.globals().GM)
                r = list(lua.execute("""return {(function()
                    local open = GM.MailUI.PrepareLetter
                    open("Seller Mage", "Goods")
                    local m = ui_state(open)
                    local to, subject = m.to:GetText(), m.subject:GetText()
                    m.body:SetText("half a letter")
                    m.page = "inbox"
                    open("Other", "Ore")
                    assert(m.page == "send", "refusal hides the letter")
                    local kept, body = m.to:GetText(), m.body:GetText()
                    m.body:SetText(""); attached = "Ore"
                    open("Other", "Ore")
                    local held = m.to:GetText()
                    attached = nil
                    open("Other", "Ore")
                    local free = m.to:GetText()
                    m.body:SetText("sent letter")
                    GM.Ops.SendMail = function() return true end
                    GM.MailUI.Send()
                    open("Third", "Herb")
                    local unconfirmed = m.body:GetText()
                    press.CLEAR()
                    open("Third", "Herb")
                    return to, subject, kept, body, held, free, unconfirmed,
                        m.to:GetText()
                end)()}""").values())
                self.assertEqual(r, ["Seller Mage", "Goods", "Seller Mage",
                                     "half a letter", "Seller Mage", "Other",
                                     "sent letter", "Third"])


class RetirementTests(unittest.TestCase):
    def test_retired_symbols_are_gone(self):
        dead = re.compile(r"MY SHOP|ProfOwners|TrustedStamp|FIND ITEM|VIEW_NEXT")
        hits = [f"{p.relative_to(ROOT)}: {m.group()}"
                for p in (ROOT / "addons" / "GoblinMind").rglob("*.lua")
                for m in dead.finditer(p.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])

    def test_offers_need_no_recipe_and_credit_the_initiating_toon(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                kind, craft_toon, svc_toon = lua.execute("""
                    GoblinMindCrafting.services[9001].toon = "Scanner"
                    GM.Writs.SetIntent("i:202", "craft")
                    GM.Writs.SetIntent("s:9001", "craft")
                    GM.db.shopTerms["s:9001"].toon = nil
                    local by = {}
                    for _, o in ipairs(GM.Writs.RosterOffers()) do by[o.ref] = o end
                    return by["i:202"].kind, by["i:202"].toon, by["s:9001"].toon
                """)
                self.assertEqual((kind, craft_toon, svc_toon),
                                 ("craft", "Zhig", "Zhig"))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + sys.argv[1:])
