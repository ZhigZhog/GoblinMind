#!/usr/bin/env python
"""S2 storefront spine sim tests under Lua 5.1 and LuaJIT, without WoW.

Covers Issue #308 acceptance criteria:
- Group tree with nested groups (depth 0/1/2) as the collapsible spine
- Base Group never renders as a section
- Pinned pseudo-groups: OPEN (ungrouped wants/claims/CODs/standing intents +
  unmatched CODs) and SERVICES (scanned services + hand-entered shopOffers)
- Inline section folding + Collapse/Expand all
- Item rows cycle collapsed/expanded; expanded rows show detail drawer +
  ALL open wants (mine first, then others', claimable inline) + commits +
  my active claims + inbound CODs
- Safe intent cycling with draft drawer (off -> buy? -> prepaid? -> craft ->
  sell -> off) never auto-posts a live buy/prepaid order on click
- Decoupled Ad-Hoc Post Strip (POST BUY / POST PREPAID) vs Command Bar
  PUBLISH (standing craft/sell only) + drift badge
- Unified search filters groups/services/open items and appends dynamic
  CATALOGUE MATCHES (ungrouped, >= 2 chars or #itemID, capped at 50)
- Tab label is STOREFRONT while saved-state key remains "orders"

    python -X utf8 brain/test_storefront_spine.py -v
"""

import argparse
import subprocess
import sys
import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))
REF = None

STUB = r"""
local function noop() end
time = time or os.time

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
    "SetAlpha",
}) do
    widgets[method] = noop
end

local function widget(kind)
    return setmetatable({ shown = true, _kind = kind }, { __index = widgets })
end
widgets.CreateTexture = function() return widget("Texture") end

function CreateFrame(kind) return widget(kind) end
function IsModifiedClick() return false end

ME, OTHER = "me-uuid", "other-uuid"

local NAMES = {
    [101] = "Mana Potion",
    [102] = "Healing Potion",
    [103] = "Flask of Titans",
    [201] = "Copper Ore",
    [202] = "Tin Ore",
    [301] = "Ungrouped Want Item",
    [302] = "Ungrouped Claim Item",
    [303] = "Ungrouped Standing Item",
    [401] = "Base Only Item",
}
local CATALOG = {}
for id, _ in pairs(NAMES) do CATALOG[id] = true end
for id = 5000, 5069 do
    CATALOG[id] = true
    NAMES[id] = ("Widget Bulk %02d"):format(id - 5000)
end

local GROUPS = {
    ["Base Group"] = { [401] = true },
    ["Alchemy"] = { [101] = true },
    ["Alchemy/Potions"] = { [102] = true },
    ["Alchemy/Potions/Raid"] = { [103] = true },
    ["Mining"] = { [201] = true, [202] = true },
}
local GROUP_BY_ITEM = {}
for path, members in pairs(GROUPS) do
    if path ~= "Base Group" then
        for id in pairs(members) do GROUP_BY_ITEM[id] = path end
    end
end

GoblinMindCrafting = {
    services = {
        [9001] = { name = "Enchant Weapon - Crusader", prof = "Enchanting" },
    },
}

POSTS, CLAIMS, CANCELS, PUBLISHES = {}, {}, {}, {}
TAB_DEFS = nil

local ORDERS = {
    {
        id = "o-other-301", board = "main", itemID = 301,
        qtyTotal = 20, qtyFilled = 4, remaining = 16,
        pricePerUnit = 42000, poster = "Alice", posterUUID = OTHER,
        backed = true, expires = time() + 7200, commits = {},
    },
    {
        id = "o-mine-301", board = "main", itemID = 301,
        qtyTotal = 10, qtyFilled = 2, remaining = 8,
        pricePerUnit = 40000, poster = "Me", posterUUID = ME,
        backed = true, expires = time() + 7200, mats = "prepaid",
        commits = {
            {
                id = "c-on-mine", crafter = "Bob", crafterUUID = OTHER,
                state = "active", units = 5, unitsFilled = 0,
                unitPrice = 40000, expires = time() + 3600,
            },
        },
    },
    {
        id = "o-claim-302", board = "main", itemID = 302,
        qtyTotal = 6, qtyFilled = 1, remaining = 5,
        pricePerUnit = 15000, poster = "Carol", posterUUID = OTHER,
        backed = true, expires = time() + 7200,
        commits = {
            {
                id = "c-mine-302", crafter = "Me", crafterUUID = ME,
                state = "active", units = 4, unitsFilled = 1,
                unitPrice = 15000, expires = time() + 3600,
            },
        },
    },
}

local CODS = {
    { sender = "Bob", cod = 40000, subject = "Order fill", order = ORDERS[2] },
    { sender = "Stranger", cod = 9900, subject = "Mystery COD", order = nil },
}

local function termsFor(ref)
    GM.db.shopTerms = GM.db.shopTerms or {}
    return GM.db.shopTerms[ref] or {}
end

GM = {
    FONT = "f", FONT_MED = "fm", FONT_BOLD = "fb",
    db = {
        shopTerms = {
            ["i:303"] = { intent = "craft", price = 25000 },
            ["i:101"] = { intent = "sell", price = 12000, qty = 5 },
        },
        shopOffers = {
            { ref = "custom:portal", name = "Portal: Stormwind", prof = "Mage" },
        },
        shopDirty = false,
    },
    Widgets = {
        FitCount = function(panel, top, rowH, fallback, bottom)
            local h = (type(panel) == "table" and panel.GetHeight and panel:GetHeight()) or 0
            if type(h) ~= "number" or h <= 0 then return fallback end
            return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
        end,
        BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
        Row = function(parent) return widget("Frame") end,
        TextRow = function(parent, opts)
            local row = widget("Button")
            row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            if opts.icon then row.icon = widget("Texture") end
            for _, col in ipairs(opts.cols or {}) do row[col.key] = widget("FS") end
            return row
        end,
        Button = function(parent)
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
            TAB_DEFS = defs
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
        ActionBtn = function(_, text, w)
            local b = widget("Button")
            b.text = widget("FS")
            b.text:SetText(text)
            if w then
                b:SetWidth(w)
                b.text:SetWidth(w - 8)
            end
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
        Leaf = function(path)
            return path:match("([^/]+)$") or path
        end,
    },
    Writs = {
        ShopDirty = function() return GM.db.shopDirty and true or false end,
        Intent = function(ref)
            local t = termsFor(ref)
            return (t.intent == "craft" or t.intent == "sell") and t.intent or nil
        end,
        Terms = function(ref) return termsFor(ref) end,
        SetTerms = function(ref, k, v)
            GM.db.shopTerms[ref] = GM.db.shopTerms[ref] or {}
            GM.db.shopTerms[ref][k] = v
        end,
        SetIntent = function(ref, intent, opts)
            GM.db.shopTerms[ref] = GM.db.shopTerms[ref] or {}
            GM.db.shopTerms[ref].intent = intent
            if opts then
                for k, v in pairs(opts) do GM.db.shopTerms[ref][k] = v end
            end
            GM.db.shopDirty = true
        end,
        Suggest = function(ref, qty)
            return { price = 10000 * (qty or 1), mats = 6000, market = 10000 }
        end,
        Publish = function(board)
            PUBLISHES[#PUBLISHES + 1] = board
            GM.db.shopDirty = false
            return "pub-" .. #PUBLISHES
        end,
    },
    Orders = {
        Catalog = function() return CATALOG end,
        Generated = function() return 1 end,
        ClearAcked = noop,
        ReserveSync = noop,
        Boards = function() return { "main" } end,
        IsRemote = function() return false end,
        MyUUID = function() return ME end,
        Orders = function() return ORDERS end,
        InboxCODs = function() return CODS end,
        ReserveTotal = function() return 40000 end,
        Underfunded = function() return false end,
        PurseCovers = function() return true end,
        Post = function(board, id, qty, ppu, ttl, _, mats)
            POSTS[#POSTS + 1] = { board = board, id = id, qty = qty,
                ppu = ppu, ttl = ttl, mats = mats }
            return "req-" .. #POSTS
        end,
        Claim = function(board, oid, units)
            CLAIMS[#CLAIMS + 1] = { board = board, oid = oid, units = units }
        end,
        Cancel = function(board, oid)
            CANCELS[#CANCELS + 1] = { board = board, oid = oid }
        end,
        ReserveRelease = noop,
        SearchItem = noop,
        SearchRows = function() return {} end,
    },
    View = { Register = noop, Coalesced = function(_, fn) fn() end },
    Module = { Register = noop },
    MakeFontString = function() return widget("FS") end,
    CC = function() return "" end,
    RGB = function() return 1, 1, 1 end,
    NameColor = function() return 1, 1, 1 end,
    ItemIcon = function() return 123 end,
    ItemName = function(id) return NAMES[id] end,
    ItemNameOr = function(id) return NAMES[id] or ("item " .. tostring(id)) end,
    MoneyShort = function(c) return tostring(c) .. "c" end,
    ItemEntry = function(id) return { mkt = 5000 + (tonumber(id) or 0) } end,
    PlanQueue = { SetItem = noop },
    Ops = { Click = noop },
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
"""


def _read_source(rel):
    if REF:
        return subprocess.check_output(
            ["git", "show", f"{REF}:{rel}"], cwd=str(ROOT)
        ).decode("utf-8")
    return (ROOT / rel).read_text(encoding="utf-8")


def make_env(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    env = lua.globals()
    for rel in ("addons/GoblinMind/Core/Codec.lua",
                "addons/GoblinMind/Commerce/OrdersUI.lua"):
        src = _read_source(rel)
        lua.execute(src, "GoblinMind", env.GM, name=f"@{rel}")
    env.GM.OrdersUI.Show()
    lua.execute("get_ui().listP:SetHeight(900); GM.OrdersUI.Refresh()")
    return lua, env


class StorefrontSpineTests(unittest.TestCase):
    def test_tab_label_storefront_keeps_orders_key(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                key, label, shown = lua.execute("""
                    local u = get_ui()
                    return TAB_DEFS[3][1], TAB_DEFS[3][2], u.shownTab
                """)
                self.assertEqual((key, label, shown), ("orders", "STOREFRONT", "orders"))

    def test_hierarchy_order_nested_groups_and_no_base_group(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                secs = lua.execute("""
                    local u = get_ui()
                    local out = {}
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.sec:IsShown() then
                            out[#out + 1] = { r.sec:GetText(), r.secSum:GetText(), r.gact:IsShown() }
                        end
                    end
                    return out
                """)
                got = [(secs[i][1], secs[i][2], secs[i][3]) for i in range(1, len(secs) + 1)]
                labels = [g[0] for g in got]
                self.assertEqual(labels, [
                    "OPEN",
                    "SERVICES",
                    "Alchemy",
                    "└ Potions",
                    "└ Raid",
                    "Mining",
                ])
                # Base Group never renders as a section
                self.assertNotIn("Base Group", labels)
                # OPEN / SERVICES are not batchable; real groups are
                self.assertFalse(got[0][2])
                self.assertFalse(got[1][2])
                self.assertTrue(got[2][2])
                # OPEN header shows live wants + COD counts
                self.assertIn("want", got[0][1])
                self.assertIn("COD", got[0][1])

    def test_section_folding_and_collapse_all(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                before, after_fold, after_collapse, after_expand = lua.execute("""
                    local u = get_ui()
                    local function countItems()
                        local n = 0
                        for _, r in ipairs(u.rows) do
                            if r:IsShown() and r.item:IsShown() then n = n + 1 end
                        end
                        return n
                    end
                    local b = countItems()
                    -- fold Mining section
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.sec:IsShown() and r.sec:GetText() == "Mining" then
                            r.fold:OnClick()
                            break
                        end
                    end
                    local af = countItems()
                    -- Collapse all
                    u.collapseBtn:OnClick()
                    local ac = countItems()
                    -- Expand all
                    u.collapseBtn:OnClick()
                    local ae = countItems()
                    return b, af, ac, ae
                """)
                self.assertEqual(before - after_fold, 2)  # Copper Ore + Tin Ore hidden
                self.assertEqual(after_collapse, 0)
                self.assertEqual(after_expand, before)

    def test_item_expand_shows_wants_commits_claims_and_cods_claimable_inline(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                prefixes, claims_len, claimed_oid, claimed_units, det_shown = lua.execute("""
                    local u = get_ui()
                    -- expand item 301 (Ungrouped Want Item: has my prepaid order + commit + COD + Alice's want)
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Ungrouped Want Item" then
                            r.fold:OnClick()
                            break
                        end
                    end
                    local pfx = {}
                    local aliceClaimBtn
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.prefix:IsShown() then
                            pfx[#pfx + 1] = r.prefix:GetText()
                            if r.prefix:GetText() == "WANT" and r.claim:IsShown() then
                                aliceClaimBtn = r.claim
                            end
                        end
                    end
                    u.claimQty:SetText("3")
                    if aliceClaimBtn then aliceClaimBtn:OnClick() end
                    return pfx, #CLAIMS, CLAIMS[1] and CLAIMS[1].oid, CLAIMS[1] and CLAIMS[1].units, u.det[1]:IsShown()
                """)
                got_pfx = [prefixes[i] for i in range(1, len(prefixes) + 1)]
                # Mine order first, its commit nested under it, then Alice's WANT, then inbound COD
                self.assertEqual(got_pfx[:4], ["MINE", "CLAIM", "WANT", "COD"])
                self.assertTrue(det_shown)
                self.assertEqual((claims_len, claimed_oid, claimed_units), (1, "o-other-301", 3))

    def test_safe_intent_cycle_draft_drawer_never_auto_posts(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                res = lua.execute("""
                    local u = get_ui()
                    local function findCopper()
                        for _, r in ipairs(u.rows) do
                            if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Copper Ore" then
                                return r
                            end
                        end
                    end
                    local steps = {}
                    -- 1. off -> buy draft (NO order posted, drawer auto-opens)
                    findCopper().intent:OnClick()
                    steps[1] = { findCopper().intent.text:GetText(), #POSTS, u.open, u.det[1].b[1].text:GetText() }
                    -- 2. buy draft -> prepaid draft (NO order posted)
                    findCopper().intent:OnClick()
                    steps[2] = { findCopper().intent.text:GetText(), #POSTS, u.open, u.det[1].b[1].text:GetText() }
                    -- 3. prepaid draft -> craft (staged, shopDirty = true, NO order posted)
                    findCopper().intent:OnClick()
                    steps[3] = { findCopper().intent.text:GetText(), #POSTS, GM.db.shopDirty }
                    -- 4. craft -> sell (staged)
                    findCopper().intent:OnClick()
                    steps[4] = { findCopper().intent.text:GetText(), #POSTS, GM.db.shopDirty }
                    -- 5. sell -> off
                    findCopper().intent:OnClick()
                    steps[5] = { findCopper().intent.text:GetText(), #POSTS }
                    -- 6. cycle to buy draft again and explicitly confirm POST BUY in drawer
                    findCopper().intent:OnClick()
                    u.det[1].b[1]:OnClick()
                    steps[6] = { #POSTS, POSTS[1] and POSTS[1].id, POSTS[1] and POSTS[1].mats }
                    return steps
                """)
                self.assertEqual(tuple(res[1].values()), ("BUY?", 0, "i:201", "POST BUY"))
                self.assertEqual(tuple(res[2].values()), ("PREPAID?", 0, "i:201", "POST PREPAID"))
                self.assertEqual(tuple(res[3].values()), ("CRAFT •", 0, True))
                self.assertEqual(tuple(res[4].values()), ("SELL •", 0, True))
                self.assertEqual(tuple(res[5].values()), ("—", 0))
                self.assertEqual(tuple(res[6].values()), (1, 201, "crafter"))

    def test_post_strip_and_publish_bar_are_decoupled(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    -- Stage a standing craft intent so shopDirty = true
                    GM.Writs.SetIntent("i:202", "craft", { price = 8000 })
                    GM.OrdersUI.Refresh()
                    local dirtyText = u.dirty:GetText()
                    -- Drop ungrouped item 401 into Ad-Hoc Post Strip, switch to prepaid, post
                    GM.OrdersUI.SetItem(401)
                    u.postQty:SetText("4")
                    u.postPrice:SetCopper(9500)
                    u.postTtl:SetText("12")
                    u.postMats:OnClick()
                    local btnLbl = u.postBtn.text:GetText()
                    u.postBtn:OnClick()
                    local postCount, pubAfterPost = #POSTS, #PUBLISHES
                    local p1 = POSTS[1]
                    -- Now click PUBLISH: publishes standing intents ONLY, never posts another buy order
                    u.publishBtn:OnClick()
                    local postAfterPub, pubAfterPub = #POSTS, #PUBLISHES
                    local cleanText = u.dirty:GetText()
                    return dirtyText, btnLbl, postCount, pubAfterPost,
                           p1.id, p1.qty, p1.ppu, p1.ttl, p1.mats,
                           postAfterPub, pubAfterPub, cleanText
                """)
                (dirty_txt, btn_lbl, post_cnt, pub_after_post,
                 p_id, p_qty, p_ppu, p_ttl, p_mats,
                 post_after_pub, pub_after_pub, clean_txt) = out
                self.assertIn("unpublished", dirty_txt)
                self.assertEqual(btn_lbl, "POST PREPAID")
                self.assertEqual((post_cnt, pub_after_post), (1, 0))
                self.assertEqual((p_id, p_qty, p_ppu, p_ttl, p_mats),
                                 (401, 4, 9500, 12 * 3600, "prepaid"))
                self.assertEqual((post_after_pub, pub_after_pub), (1, 1))
                self.assertEqual(clean_txt, "● Roster live")

    def test_unified_search_and_catalogue_tail_cap(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    -- 1. Search by #itemID for Base Only Item (#401)
                    u.filter:SetText("#401")
                    local byId = {}
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() then
                            byId[#byId + 1] = r.item:GetText()
                        end
                    end
                    -- 2. Broad search hitting > 50 ungrouped catalogue items
                    u.filter:SetText("widget bulk")
                    local disp = GM.OrdersUI.SpineDisp(GM.OrdersUI.Refresh and {
                        boards = {"main"}, board = "main", orders = {}, me = ME,
                        wantsByItem = {}, mineByItem = {}, oweByItem = {},
                        codByItem = {}, cods = {}, ucods = {},
                    })
                    local catItems, moreEntry = 0, nil
                    for _, e in ipairs(disp) do
                        if e.catalog then catItems = catItems + 1 end
                        if e.more then moreEntry = { e.cap, e.more } end
                    end
                    -- 3. Clear button resets search
                    u.filterClear:OnClick()
                    return byId[1], catItems, moreEntry[1], moreEntry[2], u.filter:GetText()
                """)
                self.assertEqual(out, ("Base Only Item", 50, 50, 70, ""))

    def test_review_regressions(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    -- 1. SetItem resets price when switching to another item
                    GM.OrdersUI.SetItem(101)
                    local p1 = u.postPrice:GetCopper()
                    GM.OrdersUI.SetItem(201)
                    local p2 = u.postPrice:GetCopper()
                    -- 2. Publish works on additional boards even after shopDirty clears
                    u.publishBtn:OnClick()
                    local pub1 = #PUBLISHES
                    u.publishBtn:OnClick()
                    local pub2 = #PUBLISHES
                    -- 3. Draft Enter-commit does not pollute W.Terms after CLEAR
                    local copperRow
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Copper Ore" then
                            copperRow = r; break
                        end
                    end
                    copperRow.intent:OnClick() -- off -> buy draft
                    u.det[1].qty:SetText("99")
                    u.det[1].qty:OnEnterPressed()
                    copperRow.intent:OnClick() -- buy -> prepaid draft preserves edited qty
                    local keptQty = u.det[1].qty:GetText()
                    u.det[1].b[2]:OnClick() -- CLEAR
                    local leakedQty = GM.Writs.Terms("i:201").qty
                    -- 4. Explicit Base Group item (401) is still searchable in CATALOGUE MATCHES
                    GM.Groups.GroupForItem = function(id)
                        if id == 401 then return "Base Group" end
                        return nil
                    end
                    u.filter:SetText("#401")
                    local baseFound = false
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Base Only Item" then
                            baseFound = true
                        end
                    end
                    -- 6. Folding OPEN during search does not leak OPEN items into CATALOGUE MATCHES
                    u.filter:SetText("ungrouped want")
                    u.collapseBtn:OnClick()
                    local catLeaked = false
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.sec:IsShown() and r.sec:GetText() == "CATALOGUE MATCHES (ungrouped)" then
                            catLeaked = true
                        end
                    end
                    u.filterClear:OnClick()
                    -- 7. Clicking an expanded item name closes its drawer
                    local firstItem
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() then firstItem = r; break end
                    end
                    firstItem.nameBtn:OnClick()
                    local openAfter1 = u.open
                    firstItem.nameBtn:OnClick()
                    local openAfter2 = u.open
                    return p1, p2, pub1, pub2, keptQty, leakedQty, baseFound, catLeaked,
                           openAfter1 ~= nil, openAfter2 == nil
                """)
                self.assertEqual(out, (5101, 5201, 1, 2, "99", None, True, False, True, True))

    def test_batch_row_enter_does_not_overwrite_previous_det_row_terms(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                qty, ttl = lua.execute("""
                    local u = get_ui()
                    -- Expand Copper Ore (i:201) so u.det[1] binds DetRow OnEnterPressed
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Copper Ore" then
                            r.fold:OnClick()
                            break
                        end
                    end
                    -- Collapse item drawer and open Mining BATCH drawer reusing u.det[1]
                    u.open = nil
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.sec:IsShown() and r.sec:GetText() == "Mining" then
                            r.gact:OnClick()
                            break
                        end
                    end
                    u.det[1].qty:SetText("77")
                    u.det[1].qty:OnEnterPressed()
                    u.det[1].ttl:SetText("48")
                    u.det[1].ttl:OnEnterPressed()
                    local t = GM.db.shopTerms["i:201"]
                    return t and t.qty, t and t.ttl
                """)
                self.assertIsNone(qty)
                self.assertIsNone(ttl)

    def test_live_order_drawer_enter_does_not_write_shop_terms_or_dirty(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    -- Give item 301 (which has live order o-mine-301) a standing craft intent
                    GM.db.shopTerms["i:301"] = {
                        intent = "craft", price = 25000, qty = 2, ttl = 12, note = "orig",
                    }
                    GM.db.shopDirty = false
                    GM.OrdersUI.Refresh()
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Ungrouped Want Item" then
                            r.fold:OnClick()
                            break
                        end
                    end
                    local d = u.det[1]
                    d.qty:SetText("99")
                    d.qty:OnEnterPressed()
                    d.ttl:SetText("72")
                    d.ttl:OnEnterPressed()
                    d.price:SetCopper(88000)
                    d.price.g:OnEnterPressed()
                    d.price.s:OnEnterPressed()
                    d.price.c:OnEnterPressed()
                    d.note:SetText("mutated")
                    d.note:OnEnterPressed()
                    local t = GM.db.shopTerms["i:301"]
                    return t.qty, t.ttl, t.price, t.note, GM.db.shopDirty
                """)
                self.assertEqual(out, (2, 12, 25000, "orig", False))

    def test_search_matching_only_unmatched_cod_keeps_open_header(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                rows = lua.execute("""
                    local u = get_ui()
                    u.filter:SetText("mystery")
                    local out = {}
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() then
                            if r.sec:IsShown() then
                                out[#out + 1] = { "sec", r.sec:GetText() }
                            elseif r.prefix:IsShown() then
                                out[#out + 1] = { r.prefix:GetText(), r.ctxt:GetText() }
                            elseif r.item:IsShown() then
                                out[#out + 1] = { "item", r.item:GetText() }
                            end
                        end
                    end
                    return out
                """)
                got = [(rows[i][1], rows[i][2]) for i in range(1, len(rows) + 1)]
                self.assertEqual(len(got), 2)
                self.assertEqual(got[0], ("sec", "OPEN"))
                self.assertEqual(got[1][0], "COD")
                self.assertIn("Mystery COD", got[1][1])

    def test_claim_button_text_width_resets_after_mine_row(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                lua, _ = make_env(runtime)
                out = lua.execute("""
                    local u = get_ui()
                    -- 1. Expand item 302 so MineRow widens r.claim (66) and r.claim.text (58)
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Ungrouped Claim Item" then
                            r.fold:OnClick()
                            break
                        end
                    end
                    local mineW, mineTextW
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.prefix:IsShown() and r.prefix:GetText() == "OWE" then
                            mineW, mineTextW = r.claim.width, r.claim.text.width
                            break
                        end
                    end
                    -- 2. Collapse 302, expand 301, and widen every row's claim.text to 58 first
                    --    so WantRow must reset both r.claim and r.claim.text
                    for _, r in ipairs(u.rows) do
                        r.claim:SetWidth(66)
                        r.claim.text:SetWidth(58)
                    end
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.item:IsShown() and r.item:GetText() == "Ungrouped Want Item" then
                            r.fold:OnClick()
                            break
                        end
                    end
                    local wantW, wantTextW
                    for _, r in ipairs(u.rows) do
                        if r:IsShown() and r.prefix:IsShown() and r.prefix:GetText() == "WANT" then
                            wantW, wantTextW = r.claim.width, r.claim.text.width
                            break
                        end
                    end
                    -- 3. MeshSearchPaint must also reset both r.claim and r.claim.text
                    u.rows[1].claim:SetWidth(66)
                    u.rows[1].claim.text:SetWidth(58)
                    GM.Orders.SearchRows = function()
                        return {
                            { board = "main", oid = "o-mesh-1", rem = 5, ppu = 10000,
                              poster = "Alice", backed = true },
                        }, 3
                    end
                    u.mesh = true
                    u.searchItem = 301
                    GM.OrdersUI.Refresh()
                    local meshW, meshTextW = u.rows[1].claim.width, u.rows[1].claim.text.width
                    return mineW, mineTextW, wantW, wantTextW, meshW, meshTextW
                """)
                self.assertEqual(out, (66, 58, 52, 44, 52, 44))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default=None, help="git ref to load Lua sources from")
    args, rest = ap.parse_known_args()
    REF = args.ref
    unittest.main(argv=[sys.argv[0]] + rest)
