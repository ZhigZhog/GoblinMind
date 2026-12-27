#!/usr/bin/env python
"""Drive the OrdersUI unified search and [MESH] item picker under Lua 5.1 and LuaJIT, without WoW.

Run with --ref <git-ref> to exercise OrdersUI.lua from another revision.
"""

import argparse
import subprocess
import sys
import unittest
from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ORDERS_UI = "addons/GoblinMind/Commerce/OrdersUI.lua"
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))

STUB = """
local function noop() end
local function empty() return {} end
local function zero() return 0 end
local widgets = {}
function widgets:SetText(text)
    self.value = text
    if self.OnTextChanged then self:OnTextChanged() end
end
function widgets:GetText() return self.value or "" end
function widgets:SetShown(shown) self.shown = shown end
function widgets:IsShown() return self.shown end
function widgets:Show() self:SetShown(true) end
function widgets:Hide() self:SetShown(false) end
function widgets:SetScript(event, fn) self[event] = fn end
function widgets:SetSize(_, h) self.height = h end
function widgets:SetHeight(h) self.height = h end
function widgets:GetHeight() return self.height end
for _, method in ipairs({"SetPoint", "ClearAllPoints", "SetWidth", "SetWordWrap", "SetJustifyH",
        "SetClipsChildren", "EnableMouseWheel", "SetAllPoints", "SetColorTexture",
        "SetTextColor", "SetTexture", "SetDesaturated", "SetAlpha"}) do
    widgets[method] = noop
end
local function widget() return setmetatable({shown = true}, {__index = widgets}) end
widgets.CreateTexture = widget

local catalogue, names = {}, {}
for id = 1, 7441 do
    catalogue[id] = true
    names[id] = ("Supply %04d"):format(id)
end
names[7440], names[7441] = "Dust [Fine]", "Dust coarse"
local list, mode, query, back, postSlot
local rowButtons, searchRows = {}, {}
local plannerID, searchID, opsID
local modified = false

function CreateFrame(kind, _, parent)
    local w = widget()
    if kind == "Button" and list and parent == list then
        rowButtons[#rowButtons + 1] = w
    end
    return w
end
function IsModifiedClick() return modified end
GM = {
    Widgets = {
        FitCount = function(panel, top, rowH, fallback, bottom)
            local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
            if type(h) ~= "number" or h <= 0 then return fallback end
            return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
        end,
        BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
        Row = function(parent) return CreateFrame("Frame", nil, parent) end,
        TextRow = function(parent, opts)
            local row = CreateFrame("Button", nil, parent)
            row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            if opts.icon then row.icon = widget() end
            local store = row
            if opts.cells then store = {} row[opts.cells] = store end
            for _, col in ipairs(opts.cols or {}) do store[col.key] = widget() end
            for _, key in ipairs({ "lead", "act" }) do
                local spec = opts[key]
                if spec then
                    local b = widget()
                    b.text = widget()
                    b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
                    row[spec.key or key] = b
                end
            end
            return row
        end,
        Button = function(parent)
            local b = CreateFrame("Button", nil, parent)
            b.text = widget()
            b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            return b
        end,
        Window = widget, GoldEdit = widget, PageTabs = function() return {set = noop} end,
        TitledPanel = function(_, text, _, _, _, h)
            local w = widget()
            w.title, w.count, w.height = widget(), widget(), h
            if text == "STOREFRONT" then list = w end
            return w
        end,
        ActionBtn = function(_, text)
            local w = widget()
            w.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
            w.text = widget()
            w.text:SetText(text)
            if text == "MESH" then mode = w end
            if text == "« ITEMS" then back = w end
            return w
        end,
        HintEdit = function(_, _, hint, onChange)
            local w = widget()
            w.hint = widget()
            w:SetScript("OnTextChanged", function(self)
                self.hint:SetShown(self:GetText() == "")
                if onChange then onChange(self) end
            end)
            if hint == "Search groups, items, or #itemID…" then query = w end
            return w
        end,
        ItemSlot = function()
            postSlot = widget()
            postSlot.icon, postSlot.iconBtn = widget(), widget()
            postSlot.name, postSlot.sub = widget(), widget()
            return postSlot
        end,
    },
    db = {}, Groups = {db = {groups = {}}},
    Writs = {ShopDirty = function() return false end},
    View = {Register = noop}, Module = {Register = noop}, MakeFontString = widget, CC = function() return "" end,
    RGB = noop, NameColor = noop, ItemIcon = function() return 123 end,
    ItemName = function(id) return names[id] end,
    ItemNameOr = function(id) return names[id] or "item " .. id end,
    MoneyShort = tostring,
    Options = { Register = noop },
    ItemEntry = function(id) if id == 7440 then return {mkt = 42} end end,
    PlanQueue = {SetItem = function(id) plannerID = id end},
    Ops = {Click = function(id) opsID = id end},
    Orders = {
        Catalog = function() return catalogue end, Generated = function() return 1 end,
        ClearAcked = noop, ReserveSync = noop, Boards = empty, MyUUID = noop,
        InboxCODs = empty, ReserveTotal = zero, Underfunded = noop,
        SearchItem = function(id) searchID = id end,
        SearchRows = function() return searchRows end,
    },
}

local function get_ui()
    local refresh = GM.OrdersUI.Refresh
    for i = 1, math.huge do
        local name, value = debug.getupvalue(refresh, i)
        if name == "ui" then return value end
    end
end

function open_picker(mesh)
    GM.OrdersUI.Show()
    if mesh then mode:OnClick() end
end
function set_query(text) query:SetText(text) end
function scroll(delta) list:OnMouseWheel(delta) end
function picker_snapshot()
    local rows = {}
    for _, row in ipairs(rowButtons) do
        if row:IsShown() and row.itemID then
            rows[#rows + 1] = {row.itemID, row.name:GetText(), row.price:GetText()}
        end
    end
    return list.title:GetText(), rows
end
function spine_snapshot()
    local ui = get_ui()
    local secSum, rows = nil, {}
    for _, r in ipairs(ui.rows) do
        if r:IsShown() then
            if r.sec:IsShown() and r.sec:GetText() == "CATALOGUE MATCHES (ungrouped)" then
                secSum = r.secSum:GetText()
            elseif r.item:IsShown() then
                rows[#rows + 1] = { r.item:GetText(), r.status:GetText() }
            end
        end
    end
    return secSum, rows
end
function click_row(index, mod)
    local shown = {}
    for _, row in ipairs(rowButtons) do
        if row:IsShown() and row.itemID then shown[#shown + 1] = row end
    end
    assert(shown[index])
    modified = mod
    shown[index]:OnClick()
    modified = false
    return plannerID, postSlot.iconBtn.itemID, searchID, opsID
end
function click_spine_item(index, mod)
    local ui = get_ui()
    local shown = {}
    for _, r in ipairs(ui.rows) do
        if r:IsShown() and r.item:IsShown() then shown[#shown + 1] = r end
    end
    assert(shown[index])
    modified = mod
    shown[index].nameBtn:OnClick()
    modified = false
    return plannerID, postSlot.iconBtn.itemID, searchID, opsID
end
function back_to_picker() back:OnClick() end
function set_search_results(n)
    searchRows = {}
    for i = 1, n do searchRows[i] = { board = "board " .. i } end
    GM.OrdersUI.Refresh()
end
function result_snapshot()
    local ui = get_ui()
    local rows = {}
    for _, row in ipairs(ui.rows) do
        if row:IsShown() then rows[#rows + 1] = row.item:GetText() end
    end
    return rows
end
"""


def orders_source(ref=None):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{ORDERS_UI}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / ORDERS_UI).read_text(encoding="utf-8")


def open_picker(runtime, source, *, mesh=True):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    env = lua.globals()
    codec = (ROOT / "addons/GoblinMind/Core/Codec.lua").read_text(encoding="utf-8")
    lua.execute(codec, "GoblinMind", env.GM)
    lua.execute(source, "GoblinMind", env.GM)
    env.open_picker(mesh)
    return env


def snapshot(env):
    title, rows = env.picker_snapshot()
    return title, [(rows[i][1], rows[i][2], rows[i][3]) for i in range(1, len(rows) + 1)]


def spine_snap(env):
    sec_sum, rows = env.spine_snapshot()
    return sec_sum, [(rows[i][1], rows[i][2]) for i in range(1, len(rows) + 1)]


class OrdersItemPicker(unittest.TestCase):
    source = None

    @classmethod
    def setUpClass(cls):
        if cls.source is None:
            cls.source = orders_source()

    def test_find_count_excludes_nonmatches(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                # 1. [MESH] picker count
                env = open_picker(runtime, self.source, mesh=True)
                env.set_query("  DuSt  ")
                title, rows = snapshot(env)
                print(f"  {name} MESH simulated: {title} | {rows}", file=sys.stderr)
                self.assertEqual(title, "MESH SEARCH — pick an item · 2 match")
                env.set_query("missing")
                self.assertEqual(snapshot(env), ("MESH SEARCH — pick an item", []))
                # 2. Unified STOREFRONT catalogue tail count
                env2 = open_picker(runtime, self.source, mesh=False)
                env2.set_query("  DuSt  ")
                sec_sum, srows = spine_snap(env2)
                self.assertEqual(sec_sum, "2")
                self.assertEqual([r[0] for r in srows], ["Dust [Fine]", "Dust coarse"])
                env2.set_query("missing")
                self.assertEqual(spine_snap(env2), (None, []))

    def test_pick_matching_rows_and_click_targets(self):
        for name, runtime in RUNTIMES:
            for mesh in (False, True):
                with self.subTest(runtime=name, mesh=mesh):
                    env = open_picker(runtime, self.source, mesh=mesh)
                    if mesh:
                        env.set_query("  DuSt  ")
                        self.assertEqual(snapshot(env)[1], [
                            (7440, "Dust [Fine]", "42 ea"), (7441, "Dust coarse", "—"),
                        ])
                        env.set_query("[Fine]")
                        self.assertEqual(snapshot(env)[1], [(7440, "Dust [Fine]", "42 ea")])
                        env.set_query("7441")
                        self.assertEqual(snapshot(env)[1], [(7441, "Dust coarse", "—")])
                        env.set_query("missing")
                        self.assertEqual(snapshot(env), ("MESH SEARCH — pick an item", []))
                        env.set_query("dust")
                        self.assertEqual(env.click_row(1, True), (None, None, None, 7440))
                        self.assertEqual(env.click_row(2, False), (None, None, 7441, 7440))
                        self.assertEqual(snapshot(env), ("MESH SEARCH — Dust coarse · 0 listings · 0s", []))
                        env.back_to_picker()
                        self.assertEqual(snapshot(env)[0], "MESH SEARCH — pick an item · 2 match")
                    else:
                        env.set_query("  DuSt  ")
                        self.assertEqual([r[0] for r in spine_snap(env)[1]], ["Dust [Fine]", "Dust coarse"])
                        env.set_query("[Fine]")
                        self.assertEqual([r[0] for r in spine_snap(env)[1]], ["Dust [Fine]"])
                        env.set_query("#7441")
                        self.assertEqual([r[0] for r in spine_snap(env)[1]], ["Dust coarse"])
                        env.set_query("dust")
                        self.assertEqual(env.click_spine_item(1, True), (None, None, None, 7440))
                        self.assertEqual(env.click_spine_item(2, False), (7441, 7441, None, 7440))
                    print(f"  {name} {'MESH' if mesh else 'STOREFRONT'}: ok", file=sys.stderr)

    def test_blank_query_reach(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                env = open_picker(runtime, self.source, mesh=True)
                env.set_query("   ")
                title = "MESH SEARCH — pick an item · 600 match"
                self.assertEqual(snapshot(env)[0], title)
                env.scroll(100)
                first = [r[0] for r in snapshot(env)[1]]
                self.assertEqual(first[:4], [7440, 7441, 1, 2])
                nvis = len(first)
                env.scroll(-3000)
                last = [r[0] for r in snapshot(env)[1]]
                self.assertEqual(last[-1], 598)
                self.assertEqual(len(last), nvis)
                print(f"  {name} {title}: ok ({nvis} visible rows)", file=sys.stderr)

    def test_broad_query_counts_matches_but_keeps_row_cap(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                # [MESH] caps at BROWSE_MAX (600)
                env = open_picker(runtime, self.source, mesh=True)
                env.set_query("supply")
                env.scroll(-3000)
                title, rows = snapshot(env)
                self.assertEqual(rows[-1][0], 600)
                self.assertEqual(title, "MESH SEARCH — pick an item · 600 match")
                # Unified STOREFRONT caps catalogue tail at 50 of 7439
                env2 = open_picker(runtime, self.source, mesh=False)
                env2.set_query("supply")
                sec_sum, _ = spine_snap(env2)
                self.assertEqual(sec_sum, "50 of 7439")
                print(f"  {name} broad cap ok", file=sys.stderr)

    def test_search_results_reclamp_when_results_shrink(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                env = open_picker(runtime, self.source, mesh=True)
                env.set_query("dust")
                env.click_row(2, False)
                env.set_search_results(40)
                env.scroll(100)
                above = list(env.result_snapshot().values())
                env.scroll(-100)
                below = list(env.result_snapshot().values())
                env.set_search_results(2)
                shrunk = list(env.result_snapshot().values())
                print(f"  {name} MESH results: {above[0]} → "
                      f"{below[-1] if below else 'no rows'} → {len(shrunk)} rows after shrink",
                      file=sys.stderr)
                self.assertEqual(above[0], "[board 1] Dust coarse")
                self.assertEqual(below[-1], "[board 40] Dust coarse")
                self.assertEqual(shrunk, ["[board 1] Dust coarse", "[board 2] Dust coarse"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="test OrdersUI.lua at this git ref")
    args, rest = parser.parse_known_args()
    OrdersItemPicker.source = orders_source(args.ref)
    unittest.main(argv=[sys.argv[0], "-v", *rest])
