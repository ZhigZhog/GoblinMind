#!/usr/bin/env python
"""S3 intent lifecycle & prepaid mats handshake sim tests under Lua 5.1 and LuaJIT.

Loads the REAL Core/Codec.lua, Core/EvSync.lua, Model/Orders.lua,
Model/Writs.lua, and Commerce/OrdersUI.lua to cover Issue #309 end-to-end:
- Intent cycle per item (off -> buy? -> prepaid? -> craft -> sell -> off)
  with safe draft drawer confirmation before posting real orders
- Intent-specific expanded detail drawers (off 34px quick-pick; buy/prepaid
  draft & live; craft price+mats+note; sell price+qty+note; services)
- buy/prepaid live orders: immediate real post, live state tracking (fills,
  edits, cancel), and automatic revert to off when the order closes
- prepaid path: mats="prepaid" + step-gated CommitRow progression
  (1/3 accept -> 2/3 MAIL MATS -> 3/3 awaiting receipt -> mrecv confirm ->
  confirmed awaiting COD) exercised end-to-end through the UI
- craft/sell standing publishes: local staging in shopTerms, drift badge
  toggles on stage/edit and clears on PUBLISH, craft allowed on non-craftable
  items, sell publishes a kind="goods" roster listing with NO writ created

    python -X utf8 brain/test_storefront_intent.py -v
"""

import json
import sys
import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))

STUB = r"""
local function noop() end
time = time or os.time
GetMoney = function() return 5000000 end
UnitName = function() return "Zhig" end
GetRealmName = function() return "TestRealm" end
GetNormalizedRealmName = function() return "TestRealm" end
GetNumGroupMembers = function() return 0 end
IsInGuild = function() return false end
IsModifiedClick = function() return false end
C_ChatInfo = {
    RegisterAddonMessagePrefix = noop,
    SendAddonMessage = noop,
}
C_Timer = { After = function(_, fn) if fn then fn() end end }

local widgets = {}
function widgets:SetText(text)
    self.value = text
    if self.OnTextChanged then self:OnTextChanged() end
end
function widgets:GetText() return self.value or "" end
function widgets:SetShown(shown) self.shown = shown and true or false end
function widgets:IsShown() return self.shown == true end
function widgets:Show() self:SetShown(true) end
function widgets:Hide() self:SetShown(false) end
function widgets:SetScript(event, fn) self[event] = fn end
function widgets:GetScript(event) return self[event] end
function widgets:SetSize(w, h) self.width, self.height = w, h end
function widgets:SetWidth(w) self.width = w end
function widgets:SetHeight(h) self.height = h end
function widgets:GetHeight() return self.height or 354 end
function widgets:ClearFocus() end
function widgets:SetCopper(v) self._copper = v end
function widgets:GetCopper() return self._copper end
for _, method in ipairs({
    "SetPoint", "ClearAllPoints", "SetWordWrap", "SetJustifyH",
    "SetClipsChildren", "EnableMouseWheel", "SetAllPoints",
    "SetColorTexture", "SetTextColor", "SetTexture", "SetDesaturated",
    "SetAlpha", "RegisterEvent", "UnregisterEvent", "UnregisterAllEvents",
}) do
    widgets[method] = noop
end

local function widget(kind)
    return setmetatable({ shown = true, _kind = kind }, { __index = widgets })
end
widgets.CreateTexture = function() return widget("Texture") end

function CreateFrame(kind) return widget(kind) end

ME, OTHER = "me-uuid", "other-uuid"

local NAMES = {
    [201] = "Copper Ore",
    [202] = "Tin Ore",
    [203] = "Rough Stone",
}
local CATALOG = { [201] = true, [202] = true, [203] = true }
local GROUPS = {
    ["Mining"] = { [201] = true, [202] = true, [203] = true },
}
local GROUP_BY_ITEM = { [201] = "Mining", [202] = "Mining", [203] = "Mining" }

GoblinMindCrafting = {
    recipes = {},   -- intentionally empty: 202 has no recipe (non-craftable)
    services = {
        [9001] = { name = "Enchant Weapon - Crusader", prof = "Enchanting" },
    },
}

GoblinMindLedger = { byChar = { ["Zhig-TestRealm"] = {} } }

GoblinMindDB = {
    backend = { install = ME, installID = 42, boards = { "main" } },
    boards = { main = { t = time() - 5, orders = {} } },
    orderResults = {},
    rosters = {},
    writs = { ["in"] = {}, out = {} },
    writResults = {},
}

SENT_MAILS = {}
SEND_ITEM_CSV = ""

GM = {
    FONT = "f", FONT_MED = "fm", FONT_BOLD = "fb",
    db = {
        shopTerms = {},
        shopOffers = {},
        shopDirty = false,
        orderQueue = {},
        writQueue = {},
        reserves = {},
    },
    Widgets = {
        FitCount = function(panel, top, rowH, fallback, bottom)
            local h = (type(panel) == "table" and panel.GetHeight and panel:GetHeight()) or 0
            if type(h) ~= "number" or h <= 0 then return fallback end
            return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
        end,
        BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
        Row = function() return widget("Frame") end,
        TextRow = function(_, opts)
            local row = widget("Button")
            row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            if opts.icon then row.icon = widget("Texture") end
            for _, col in ipairs(opts.cols or {}) do row[col.key] = widget("FS") end
            return row
        end,
        Button = function()
            local b = widget("Button")
            b.text = widget("FS")
            b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            return b
        end,
        Window = function() return widget("Window") end,
        GoldEdit = function()
            local g = widget("GoldEdit")
            g.effW = 130
            g.g, g.s, g.c = widget("Edit"), widget("Edit"), widget("Edit")
            return g
        end,
        PageTabs = function(_, defs)
            local btns = {}
            for _, d in ipairs(defs) do
                local b = widget("TabBtn")
                b.text, b.line = widget("FS"), widget("Texture")
                btns[d[1]] = b
            end
            return { btns = btns, set = noop }
        end,
        TitledPanel = function(_, title, _, _, _, h)
            local p = widget("Panel")
            p.title, p.count, p.height = widget("FS"), widget("FS"), h
            p.title:SetText(title)
            return p
        end,
        ActionBtn = function(_, text)
            local b = widget("Button")
            b.text = widget("FS")
            b.text:SetText(text)
            b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            return b
        end,
        HintEdit = function(_, _, hint, onChange)
            local e = widget("EditBox")
            e.hint = widget("FS")
            e.hint:SetText(hint)
            e:SetScript("OnTextChanged", function(self)
                self.hint:SetShown(self:GetText() == "")
                if onChange then onChange(self) end
            end)
            return e
        end,
        ItemSlot = function(_, opts)
            local s = widget("ItemSlot")
            s.icon, s.iconBtn = widget("Texture"), widget("Button")
            s.name, s.sub = widget("FS"), widget("FS")
            s._onItem = opts and opts.onItem
            return s
        end,
    },
    Groups = {
        db = { groups = GROUPS },
        GroupForItem = function(id) return GROUP_BY_ITEM[id] end,
        IterateItems = function(path)
            local members = GROUPS[path] or {}
            local k
            return function()
                k = next(members, k)
                return k
            end
        end,
        Leaf = function(path) return path:match("([^/]+)$") or path end,
    },
    Ops = {
        Click = noop,
        MailCount = function() return 0 end,
        SendMail = function(opts)
            SENT_MAILS[#SENT_MAILS + 1] = opts
            return true
        end,
    },
    Model = {
        Pref = function() return nil end,
        SetPref = noop,
        Receivable = function() return 0 end,
    },
    Options = { Register = noop },
    View = { Register = noop, Refresh = noop, Coalesced = function(_, fn) fn() end },
    Module = { Register = noop },
    PlanQueue = { SetItem = noop },
    MakeFontString = function() return widget("FS") end,
    OwnName = function() return "Zhig" end,
    FullName = function(n) return n end,
    FirstName = function(n) return tostring(n or ""):match("^(.-)%-") or n end,
    CC = function() return "" end,
    RGB = function() return 1, 1, 1 end,
    NameColor = function() return 1, 1, 1 end,
    ItemIcon = function() return 123 end,
    ItemName = function(id) return NAMES[id] end,
    ItemNameOr = function(id) return NAMES[id] or ("item " .. tostring(id)) end,
    MoneyShort = function(c) return tostring(c) .. "c" end,
    ItemEntry = function(id) return { mkt = 5000 + (tonumber(id) or 0), mb = 5000 + (tonumber(id) or 0) } end,
    Price = function(_, id) return 5000 + (tonumber(id) or 0) end,
    MailCount = function() return 0 end,
    Print = noop,
}

function get_ui()
    local refresh = GM.OrdersUI.Refresh
    for i = 1, math.huge do
        local name, value = debug.getupvalue(refresh, i)
        if not name then break end
        if name == "ui" then return value end
    end
end

function find_item_row(name)
    local u = get_ui()
    for _, r in ipairs(u.rows) do
        if r:IsShown() and r.item:IsShown() and r.item:GetText() == name then
            return r
        end
    end
end

function find_commit_row()
    local u = get_ui()
    for _, r in ipairs(u.rows) do
        if r:IsShown() and r.prefix:IsShown() and r.prefix:GetText() == "CLAIM" then
            return r
        end
    end
end
"""


def make_env(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    env = lua.globals()
    for rel in (
        "addons/GoblinMind/Core/Codec.lua",
        "addons/GoblinMind/Core/EvSync.lua",
        "addons/GoblinMind/Model/Orders.lua",
        "addons/GoblinMind/Model/Writs.lua",
        "addons/GoblinMind/Commerce/OrdersUI.lua",
    ):
        src = (ROOT / rel).read_text(encoding="utf-8")
        lua.execute(src, "GoblinMind", env.GM, name=f"@{rel}")
    # Provide send-mail CSV hook for real OR.MailMats and disable live inbox scan
    lua.execute("""
        GM.Writs.SendItemCSV = function() return SEND_ITEM_CSV end
        GM.Writs.ScanInbox = function() return {} end
        GM.Orders.Catalog = function()
            return { [201] = true, [202] = true, [203] = true }
        end
        GM.Orders.Generated = function() return 1 end
        GM.OrdersUI.Show()
        GM.OrdersUI.SetTab("orders")
        get_ui().listP:SetHeight(900)
        GM.OrdersUI.Refresh()
    """)
    return lua, env


def decode_queue_entry(entry):
    rid, hx = entry.split("|", 1)
    return rid, json.loads(bytes.fromhex(hx).decode("utf-8"))


class StorefrontIntentTests(unittest.TestCase):
    def test_intent_cycle_and_per_intent_drawer_fields(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    local d = u.det[1]
                    local function snap()
                        local btns = {}
                        for j = 1, 5 do
                            if d.b[j]:IsShown() then btns[#btns + 1] = d.b[j].text:GetText() end
                        end
                        return {
                            h = d.height,
                            pill = find_item_row("Copper Ore").intent.text:GetText(),
                            qty = d.qty:IsShown(),
                            price = d.price:IsShown(),
                            ttl = d.ttl:IsShown(),
                            mats = d.mats:IsShown(),
                            note = d.note:IsShown(),
                            sug = d.sug:IsShown(),
                            meta = d.meta:IsShown() and d.meta:GetText() or nil,
                            hint = d.hint:IsShown() and d.hint:GetText() or nil,
                            btns = table.concat(btns, ","),
                            oq = #(GM.db.orderQueue or {}),
                            wq = #(GM.db.writQueue or {}),
                            dirty = GM.Writs.ShopDirty(),
                        }
                    end

                    -- 0. Expand Copper Ore while OFF -> 34px quick-pick drawer
                    find_item_row("Copper Ore").fold:OnClick()
                    local s_off = snap()

                    -- 1. off -> buy? draft
                    find_item_row("Copper Ore").intent:OnClick()
                    local s_buy = snap()

                    -- 2. buy? -> prepaid? draft
                    find_item_row("Copper Ore").intent:OnClick()
                    local s_pre = snap()

                    -- 3. prepaid? -> craft (staged)
                    find_item_row("Copper Ore").intent:OnClick()
                    local s_craft = snap()

                    -- 4. craft -> sell (staged)
                    find_item_row("Copper Ore").intent:OnClick()
                    local s_sell = snap()

                    -- 5. sell -> off
                    find_item_row("Copper Ore").intent:OnClick()
                    local s_back = snap()

                    return s_off, s_buy, s_pre, s_craft, s_sell, s_back
                """)
                s_off, s_buy, s_pre, s_craft, s_sell, s_back = out

                # OFF: 34px, no inputs, quick-pick buttons + market reference
                self.assertEqual(s_off.h, 34)
                self.assertEqual(s_off.pill, "—")
                self.assertFalse(any([s_off.qty, s_off.price, s_off.ttl, s_off.mats, s_off.note, s_off.sug]))
                self.assertEqual(s_off.btns, "BUY,PREPAID,CRAFT,SELL")
                self.assertIn("mkt", s_off.meta)

                # BUY draft: 58px, qty+price+ttl+sug, no mats/note, 0 orders posted
                self.assertEqual(s_buy.h, 58)
                self.assertEqual(s_buy.pill, "BUY?")
                self.assertTrue(all([s_buy.qty, s_buy.price, s_buy.ttl, s_buy.sug]))
                self.assertFalse(s_buy.mats or s_buy.note)
                self.assertIn("total", s_buy.meta)
                self.assertEqual(s_buy.hint, "mats: crafter supplies")
                self.assertEqual(s_buy.btns, "POST BUY,CLEAR")
                self.assertEqual(s_buy.oq, 0)

                # PREPAID draft: 58px, 0 orders posted
                self.assertEqual(s_pre.h, 58)
                self.assertEqual(s_pre.pill, "PREPAID?")
                self.assertEqual(s_pre.hint, "mats: I ship prepaid")
                self.assertEqual(s_pre.btns, "POST PREPAID,CLEAR")
                self.assertEqual(s_pre.oq, 0)

                # CRAFT standing: price+mats+note+sug, no qty/ttl, dirty=true, 0 orders
                self.assertEqual(s_craft.h, 58)
                self.assertEqual(s_craft.pill, "CRAFT •")
                self.assertTrue(all([s_craft.price, s_craft.mats, s_craft.note, s_craft.sug]))
                self.assertFalse(s_craft.qty or s_craft.ttl)
                self.assertEqual(s_craft.hint, "Staged · click PUBLISH")
                self.assertEqual(s_craft.btns, "UNLIST")
                self.assertTrue(s_craft.dirty)
                self.assertEqual((s_craft.oq, s_craft.wq), (0, 0))

                # SELL standing: price+qty+note+sug, no ttl/mats, dirty=true, 0 orders/writs
                self.assertEqual(s_sell.h, 58)
                self.assertEqual(s_sell.pill, "SELL •")
                self.assertTrue(all([s_sell.price, s_sell.qty, s_sell.note, s_sell.sug]))
                self.assertFalse(s_sell.ttl or s_sell.mats)
                self.assertIn("Goods listing", s_sell.hint)
                self.assertIn("Staged", s_sell.hint)
                self.assertEqual(s_sell.btns, "UNLIST")
                self.assertEqual((s_sell.oq, s_sell.wq), (0, 0))

                # Back to OFF: 34px, no inputs
                self.assertEqual(s_back.h, 34)
                self.assertEqual(s_back.pill, "—")
                self.assertFalse(any([s_back.qty, s_back.price, s_back.ttl, s_back.mats, s_back.note, s_back.sug]))

    def test_buy_live_order_tracks_state_and_reverts_to_off_on_close(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    local d = u.det[1]
                    -- Expand Copper Ore and click quick-pick BUY
                    find_item_row("Copper Ore").fold:OnClick()
                    d.b[1]:OnClick() -- enters buy draft, 0 orders posted
                    local oqBefore = #(GM.db.orderQueue or {})
                    d.qty:SetText("4")
                    d.price:SetCopper(25000)
                    d.ttl:SetText("12")
                    d.qty:OnEnterPressed()
                    local totalTxt = d.meta:GetText()
                    local leakedTerm = GM.Writs.Terms("i:201").qty

                    -- Confirm POST BUY -> immediately posts real board order
                    d.b[1]:OnClick()
                    local oqAfter = #(GM.db.orderQueue or {})
                    local entry1 = GM.db.orderQueue[1]
                    local livePill = find_item_row("Copper Ore").intent.text:GetText()
                    local liveBtns = d.b[4].text:GetText() .. "," .. d.b[5].text:GetText()
                    local liveTtlShown = d.ttl:IsShown()
                    local liveHint = d.hint:GetText()

                    -- Simulate server pull with partial fill (2/4 filled)
                    local rid = entry1:match("^([^|]+)|")
                    GoblinMindDB.orderResults[rid] = { ok = true, id = "srv:o1" }
                    GoblinMindDB.boards.main = {
                        t = time() + 10,
                        orders = {
                            {
                                id = "srv:o1", board = "main", itemID = 201,
                                qtyTotal = 4, qtyFilled = 2, remaining = 2,
                                pricePerUnit = 25000, poster = "Zhig",
                                posterUUID = ME, backed = true, mats = "crafter",
                                expires = time() + 43200, commits = {},
                            },
                        },
                    }
                    GM.OrdersUI.Refresh()
                    local rowStatus = find_item_row("Copper Ore").status:GetText()
                    local detMeta = d.meta:GetText()

                    -- Edit qty on live order via UPDATE
                    d.qty:SetText("6")
                    d.b[4]:OnClick()
                    local editEntry = GM.db.orderQueue[#GM.db.orderQueue]

                    -- Simulate order closing (filled/cancelled -> absent from board)
                    local erid = editEntry:match("^([^|]+)|")
                    GoblinMindDB.orderResults[erid] = { ok = true }
                    GoblinMindDB.boards.main = { t = time() + 30, orders = {} }
                    GM.OrdersUI.Refresh()
                    local closedPill = find_item_row("Copper Ore").intent.text:GetText()
                    local closedH = d.height

                    return oqBefore, totalTxt, leakedTerm, oqAfter, entry1,
                           livePill, liveBtns, liveTtlShown, liveHint,
                           rowStatus, detMeta, editEntry, closedPill, closedH
                """)
                (oq_before, total_txt, leaked_term, oq_after, entry1,
                 live_pill, live_btns, live_ttl_shown, live_hint,
                 row_status, det_meta, edit_entry, closed_pill, closed_h) = out

                self.assertEqual(oq_before, 0)
                self.assertEqual(total_txt, "= 100000c total")
                self.assertIsNone(leaked_term)
                self.assertEqual(oq_after, 1)

                _, post_op = decode_queue_entry(entry1)
                self.assertEqual(post_op["v"], "post")
                self.assertEqual(post_op["itemID"], 201)
                self.assertEqual(post_op["qtyTotal"], 4)
                self.assertEqual(post_op["pricePerUnit"], 25000)
                self.assertEqual(post_op["claimTTL"], 12 * 3600)
                self.assertEqual(post_op["mats"], "crafter")

                self.assertEqual(live_pill, "BUY ●")
                self.assertEqual(live_btns, "UPDATE,CANCEL ORDER")
                self.assertFalse(live_ttl_shown)
                self.assertEqual(live_hint, "backed")
                self.assertIn("2/4 (+2)", row_status)
                self.assertIn("2/4 filled", det_meta)

                _, ed_op = decode_queue_entry(edit_entry)
                self.assertEqual(ed_op["v"], "edit")
                self.assertEqual(ed_op["qtyTotal"], 6)

                # Order closed -> reverts cleanly to off
                self.assertEqual(closed_pill, "—")
                self.assertEqual(closed_h, 34)

    def test_prepaid_order_and_mrecv_handshake_end_to_end(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    local d = u.det[1]
                    -- 1. Cycle Copper Ore to prepaid draft and POST PREPAID
                    find_item_row("Copper Ore").intent:OnClick() -- buy?
                    find_item_row("Copper Ore").intent:OnClick() -- prepaid?
                    d.qty:SetText("5")
                    d.price:SetCopper(30000)
                    d.b[1]:OnClick() -- POST PREPAID
                    local postEntry = GM.db.orderQueue[1]
                    local postRid = postEntry:match("^([^|]+)|")
                    local prePill = find_item_row("Copper Ore").intent.text:GetText()
                    local preHint = d.hint:GetText()

                    -- 2. Pull prepaid order with unaccepted claim from Bob (Step 1/3)
                    GoblinMindDB.orderResults[postRid] = { ok = true, id = "srv:pre1" }
                    GoblinMindDB.boards.main = {
                        t = time() + 10,
                        orders = {
                            {
                                id = "srv:pre1", board = "main", itemID = 201,
                                qtyTotal = 5, qtyFilled = 0, remaining = 0,
                                pricePerUnit = 30000, poster = "Zhig",
                                posterUUID = ME, backed = true, mats = "prepaid",
                                expires = time() + 86400,
                                commits = {
                                    {
                                        id = "c-pre-1", crafter = "Bob",
                                        crafterUUID = OTHER, state = "active",
                                        units = 5, unitsFilled = 0,
                                        unitPrice = 30000, accepted = false,
                                        matsGot = false, expires = time() + 7200,
                                    },
                                },
                            },
                        },
                    }
                    GM.OrdersUI.Refresh()

                    local function commitSnap()
                        local cr = find_commit_row()
                        return {
                            txt = cr.ctxt:GetText(),
                            acc = cr.cacc:IsShown(),
                            mats = cr.cmats:IsShown(),
                            deny = cr.cdeny:IsShown(),
                            force = cr.cforce:IsShown(),
                        }
                    end

                    local s1 = commitSnap()

                    -- 3. Click ACCEPT -> stages accept, unlocks Step 2/3 MAIL MATS immediately
                    find_commit_row().cacc:OnClick()
                    local s2_pending = commitSnap()
                    local accEntry = GM.db.orderQueue[#GM.db.orderQueue]
                    local accRid = accEntry:match("^([^|]+)|")

                    -- Pull confirmed accept (Step 2/3 clean)
                    GoblinMindDB.orderResults[accRid] = { ok = true }
                    GoblinMindDB.boards.main.t = time() + 20
                    GoblinMindDB.boards.main.orders[1].commits[1].accepted = true
                    GM.OrdersUI.Refresh()
                    local s2_clean = commitSnap()

                    -- 4. Attach mats at mailbox and click MAIL MATS -> Step 3/3
                    SEND_ITEM_CSV = "201:5"
                    find_commit_row().cmats:OnClick()
                    local mailBody = SENT_MAILS[1] and SENT_MAILS[1].body or ""
                    local fpEntry = GM.db.orderQueue[#GM.db.orderQueue]
                    local fpRid = fpEntry:match("^([^|]+)|")
                    local s3_pending = commitSnap()

                    -- Pull confirmed matsFp (Step 3/3 clean)
                    GoblinMindDB.orderResults[fpRid] = { ok = true }
                    GoblinMindDB.boards.main.t = time() + 30
                    GoblinMindDB.boards.main.orders[1].commits[1].matsFp = GM.db.ordMatsFp["c-pre-1"]
                    GM.OrdersUI.Refresh()
                    local s3_clean = commitSnap()

                    -- 5. Crafter loots mats mail and fires mrecv -> Stage 4 confirmed
                    GM.Orders.MatsRecv("main", "c-pre-1", "srv:pre1")
                    local mrecvEntry = GM.db.orderQueue[#GM.db.orderQueue]
                    local mrecvRid = mrecvEntry:match("^([^|]+)|")
                    GM.OrdersUI.Refresh()
                    local s4_overlay = commitSnap()

                    -- Pull confirmed mrecv (matsGot = true)
                    GoblinMindDB.orderResults[mrecvRid] = { ok = true }
                    GoblinMindDB.boards.main.t = time() + 40
                    GoblinMindDB.boards.main.orders[1].commits[1].matsGot = true
                    GM.OrdersUI.Refresh()
                    local s4_clean = commitSnap()

                    -- 6. Order fills and closes -> reverts to off
                    GoblinMindDB.boards.main = { t = time() + 50, orders = {} }
                    GM.OrdersUI.Refresh()
                    local endPill = find_item_row("Copper Ore").intent.text:GetText()

                    return postEntry, prePill, preHint, s1, s2_pending, s2_clean,
                           mailBody, fpEntry, s3_pending, s3_clean,
                           mrecvEntry, s4_overlay, s4_clean, endPill
                """)
                (post_entry, pre_pill, pre_hint, s1, s2_pend, s2_clean,
                 mail_body, fp_entry, s3_pend, s3_clean,
                 mrecv_entry, s4_overlay, s4_clean, end_pill) = out

                _, post_op = decode_queue_entry(post_entry)
                self.assertEqual(post_op["mats"], "prepaid")
                self.assertEqual(pre_pill, "PREPAID ●")
                self.assertIn("prepaid", pre_hint)

                # Step 1/3: unaccepted -> ACCEPT + DENY only
                self.assertIn("step 1/3", s1.txt)
                self.assertEqual((s1.acc, s1.mats, s1.deny, s1.force), (True, False, True, False))

                # Step 2/3 (pending accept): MAIL MATS already unlocked
                self.assertIn("step 2/3", s2_pend.txt)
                self.assertTrue(s2_pend.mats)

                # Step 2/3 (clean): MAIL MATS + DENY + FORCE, ACCEPT hidden
                self.assertIn("step 2/3", s2_clean.txt)
                self.assertEqual((s2_clean.acc, s2_clean.mats, s2_clean.deny, s2_clean.force),
                                 (False, True, True, True))

                # Mail carried GMO1M wire and staged accept with matsFp
                self.assertIn("GMO1M;srv:pre1;c-pre-1;", mail_body)
                _, fp_op = decode_queue_entry(fp_entry)
                self.assertEqual(fp_op["v"], "accept")
                self.assertTrue(fp_op.get("matsFp"))

                # Step 3/3: mats sent, awaiting receipt -> FORCE only (clean)
                self.assertIn("step 3/3", s3_pend.txt)
                self.assertIn("step 3/3", s3_clean.txt)
                self.assertEqual((s3_clean.acc, s3_clean.mats, s3_clean.deny, s3_clean.force),
                                 (False, False, False, True))

                # Stage 4: mrecv staged + confirmed -> mats confirmed ✓ · awaiting COD, FORCE only
                _, mr_op = decode_queue_entry(mrecv_entry)
                self.assertEqual(mr_op["v"], "mrecv")
                self.assertEqual(mr_op["cid"], "c-pre-1")
                self.assertIn("mats confirmed", s4_overlay.txt)
                self.assertIn("mats confirmed", s4_clean.txt)
                self.assertEqual((s4_clean.acc, s4_clean.mats, s4_clean.deny, s4_clean.force),
                                 (False, False, False, True))

                # Closed order reverts to off
                self.assertEqual(end_pill, "—")

    def test_craft_non_craftable_and_sell_goods_publish_no_writ(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    local d = u.det[1]
                    -- 1. Tin Ore (202) has NO recipe: stage CRAFT + edit price/mats/note
                    find_item_row("Tin Ore").fold:OnClick()
                    d.b[3]:OnClick() -- quick-pick CRAFT
                    d.price:SetCopper(15000)
                    d.price.g:OnEnterPressed()
                    d.mats:OnClick() -- buyer -> crafter
                    d.note:SetText("fast")
                    d.note:OnEnterPressed()

                    -- 2. Copper Ore (201): stage SELL + edit price/qty/note
                    find_item_row("Copper Ore").fold:OnClick()
                    d.b[4]:OnClick() -- quick-pick SELL
                    d.price:SetCopper(8000)
                    d.price.g:OnEnterPressed()
                    d.qty:SetText("20")
                    d.qty:OnEnterPressed()
                    d.note:SetText("full stack")
                    d.note:OnEnterPressed()

                    local dirtyBefore = u.dirty:GetText()
                    local oqBefore = #(GM.db.orderQueue or {})
                    local wqBefore = #(GM.db.writQueue or {})

                    -- 3. Click PUBLISH
                    u.publishBtn:OnClick()
                    local dirtyAfter = u.dirty:GetText()
                    local wqAfter = #(GM.db.writQueue or {})
                    local wqEntry = GM.db.writQueue[1]
                    local tinPill = find_item_row("Tin Ore").intent.text:GetText()
                    local copperPill = find_item_row("Copper Ore").intent.text:GetText()
                    local sellHintLive = d.hint:GetText()

                    -- 4. Editing qty on live sell re-raises drift badge immediately
                    d.qty:SetText("10")
                    d.qty:OnEnterPressed()
                    local dirtyReEdit = u.dirty:GetText()
                    local copperPillDrift = find_item_row("Copper Ore").intent.text:GetText()

                    return dirtyBefore, oqBefore, wqBefore, dirtyAfter,
                           wqAfter, wqEntry, tinPill, copperPill, sellHintLive,
                           dirtyReEdit, copperPillDrift
                """)
                (dirty_before, oq_before, wq_before, dirty_after,
                 wq_after, wq_entry, tin_pill, copper_pill, sell_hint_live,
                 dirty_reedit, copper_pill_drift) = out

                self.assertEqual(dirty_before, "● 2 unpublished")
                self.assertEqual((oq_before, wq_before), (0, 0))
                self.assertEqual(dirty_after, "● Roster live")
                self.assertEqual(wq_after, 1)
                self.assertEqual((tin_pill, copper_pill), ("CRAFT", "SELL"))
                self.assertIn("Live", sell_hint_live)

                # Verify roster payload: craft for non-craftable Tin Ore, goods for Copper Ore, NO writ (wpost)
                _, w_op = decode_queue_entry(wq_entry)
                self.assertEqual(w_op["v"], "roster")
                offers = json.loads(w_op["offers"])
                by_ref = {o["ref"]: o for o in offers}
                self.assertIn("i:202", by_ref)
                self.assertEqual(by_ref["i:202"]["kind"], "craft")
                self.assertEqual(by_ref["i:202"]["price"], 15000)
                self.assertEqual(by_ref["i:202"]["mats"], "crafter")
                self.assertEqual(by_ref["i:202"]["note"], "fast")

                self.assertIn("i:201", by_ref)
                self.assertEqual(by_ref["i:201"]["kind"], "goods")
                self.assertEqual(by_ref["i:201"]["price"], 8000)
                self.assertEqual(by_ref["i:201"]["qty"], 20)
                self.assertEqual(by_ref["i:201"]["note"], "full stack")

                # Re-editing sell qty flips drift badge back on
                self.assertEqual(dirty_reedit, "● 2 unpublished")
                self.assertEqual(copper_pill_drift, "SELL •")

    def test_service_intent_cycle_and_drawer(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    local d = u.det[1]
                    find_item_row("Enchant Weapon - Crusader").fold:OnClick()
                    local offH = d.height
                    local offBtn = d.b[1].text:GetText()
                    local offBtn2 = d.b[2]:IsShown()
                    -- Click quick-pick CRAFT
                    d.b[1]:OnClick()
                    local onH = d.height
                    local onQty, onTtl = d.qty:IsShown(), d.ttl:IsShown()
                    local onPrice, onMats, onNote = d.price:IsShown(), d.mats:IsShown(), d.note:IsShown()
                    local onHint = d.hint:GetText()
                    u.publishBtn:OnClick()
                    local liveHint = d.hint:GetText()
                    return offH, offBtn, offBtn2, onH, onQty, onTtl,
                           onPrice, onMats, onNote, onHint, liveHint
                """)
                self.assertEqual(out, (
                    34, "CRAFT", False,
                    58, False, False,
                    True, True, True,
                    "Service offer · Staged",
                    "Service offer · Live",
                ))

    def test_publish_flushes_uncommitted_standing_drawer_edits(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                wq_entry, saved_price, saved_qty, saved_note = lua.execute("""
                    local u = get_ui()
                    -- Stage Copper Ore as sell, then edit price/qty/note WITHOUT pressing Enter
                    local r = find_item_row("Copper Ore")
                    r.intent:OnClick() -- buy draft
                    r.intent:OnClick() -- prepaid draft
                    r.intent:OnClick() -- craft
                    r.intent:OnClick() -- sell
                    local d = u.det[1]
                    d.price:SetCopper(44000)
                    d.qty:SetText("12")
                    d.note:SetText("bulk stacks")
                    -- Click PUBLISH directly without triggering OnEnterPressed
                    u.publishBtn:OnClick()
                    local t = GM.Writs.Terms("i:201") or {}
                    return GM.db.writQueue[#GM.db.writQueue], t.price, t.qty, t.note
                """)
                self.assertEqual(saved_price, 44000)
                self.assertEqual(saved_qty, 12)
                self.assertEqual(saved_note, "bulk stacks")
                _, w_op = decode_queue_entry(wq_entry)
                offers = json.loads(w_op["offers"])
                by_ref = {o["ref"]: o for o in offers}
                self.assertEqual(by_ref["i:201"]["price"], 44000)
                self.assertEqual(by_ref["i:201"]["note"], "bulk stacks")

    def test_flush_ignores_batch_drawer_reuse_and_unedited_external_price(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                # 1) Unedited blank price in open Sell drawer must NOT clobber
                #    an externally set price (e.g. from bulk ALL SELL) on PUBLISH.
                # 2) Reusing the drawer slot for a BatchRow must NOT clear the
                #    previous listing's saved qty on PUBLISH.
                saved_price, batch_h, batch_btn, saved_qty = lua.execute("""
                    local u = get_ui()
                    GM.Writs.SetIntent("i:201", "sell", { qty = 7 })
                    GM.OrdersUI.Refresh()
                    find_item_row("Copper Ore").fold:OnClick()
                    -- Drawer is open with blank price (0); external bulk action fills price
                    GM.Writs.SetTerms("i:201", "price", 19000)
                    GM.OrdersUI.Refresh()
                    u.publishBtn:OnClick()
                    local p = (GM.Writs.Terms("i:201") or {}).price
                    -- Now collapse item drawer and expand group batch drawer reusing u.det[1]
                    find_item_row("Copper Ore").fold:OnClick()
                    u.batch["g:Mining"] = true
                    GM.OrdersUI.Refresh()
                    local d = u.det[1]
                    local h, btn = d.height, d.b[1].text:GetText()
                    d.qty:SetText("3")
                    u.publishBtn:OnClick()
                    local q = (GM.Writs.Terms("i:201") or {}).qty
                    return p, h, btn, q
                """)
                self.assertEqual(saved_price, 19000)
                self.assertEqual((batch_h, batch_btn), (64, "ALL BUY"))
                self.assertEqual(saved_qty, 7)

    def test_publish_pins_auto_tab_to_storefront(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                before, rosters, tab, shown = lua.execute("""
                    local u = get_ui()
                    GM.OrdersUI.SetTab("auto")
                    local before = u.shownTab
                    GM.Writs.SetIntent("i:201", "sell", { price = 100 })
                    GM.OrdersUI.Refresh()
                    u.publishBtn:OnClick()
                    -- our own roster now exists: "auto" would resolve to SHOPS
                    return before, #GM.Writs.Rosters("main"), u.tab, u.shownTab
                """)
                self.assertEqual((before, rosters), ("orders", 1))
                self.assertEqual((tab, shown), ("orders", "orders"))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], "-v"])
