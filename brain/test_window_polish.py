"""Exercise Reset, Shopping and My Auctions with the real GoblinUI layout."""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21
from sim.goblinui import load_goblinui


ROOT = Path(__file__).resolve().parents[1]
SIM = ROOT / "brain" / "sim"
MODELS = r"""
local function noop() end
DEFAULT_CHAT_FRAME = { AddMessage = noop }
GM.Cmd = noop
C_AuctionHouse = {}
GM.FramePark = { Park = noop, Restore = noop }
GM.AH = { open = true, shop = {}, shopSubs = {},
    ShopState = function() return {kind = "none"} end,
    BookLive = function() return true end }
GM.PlanQueue = {}
GM.Writs = {}
GM.Reset = { SyncAll = noop, Data = function()
    return {opps = opportunities or {}, positions = positions or {},
        headroom = 250000, exposure = 0}
end }
GM.Ctx = function(id) return {name = GM.ItemName(id)} end
GM.ItemName = GM.ItemNameOr
GM.NameColor = function(_, role) return GM.RGB(role or "text") end
GM.QHex = function() end
GM.Inventory = { QueryOwned = noop, QueryBids = noop,
    RefreshOwned = noop, RefreshBids = noop, MineRows = function() return {} end,
    BidRows = function() return {} end, OwnedAt = function() return owned_at end }
GM.Auctioning = { BagItems = function() return {} end,
    QueueScan = function(id) scanned = id end }
GM.Price = function() return 2000 end
GM.Groups = { GetOps = function() return {} end, EvalOp = function() end }
GM.MarketUI = { Build = function(parent) return CreateFrame("Frame", nil, parent) end,
    Refresh = noop }
ITEM_DB[123] = { name = "Copper Ore" }
function flush_ui()
    for _, f in ipairs(_FRAMES) do
        if f:IsVisible() and f._scripts.OnUpdate then f._scripts.OnUpdate(f, 0) end
    end
end
profile_ms = 0
function debugprofilestop() return profile_ms end
function ah_session(open)
    GM.AH.open = open
    fire_event(open and "AUCTION_HOUSE_SHOW" or "AUCTION_HOUSE_CLOSED")
    _NOW.t = _NOW.t + 0.25
    run_due()
end
"""


def window_runtime(runtime, ref=None, standalone=False):
    lua = runtime.LuaRuntime()
    for name in ("wow_stub.lua", "ui_frames.lua"):
        lua.execute((SIM / name).read_text(encoding="utf-8"))
    lua.execute(MODELS)

    def load(path, *args):
        source = (subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT)
                  .decode("utf-8") if ref else (ROOT / path).read_text(encoding="utf-8"))
        lua.execute(source, *args, name=f"@{path}")

    if standalone:
        lua.globals().GM = None
    load_goblinui(lua, ref)
    if standalone:
        return lua
    for module in ("Theme", "Time", "GoblinUIHost", "ViewMgr", "Model", "Widgets",
                   "Dashboard", "ResetUI", "AHUI", "Shopping", "MyAuctions", "WritsUI",
                   "TaskListUI"):
        load(f"addons/GoblinMind/{module}.lua", "GoblinMind", lua.globals().GM)
    return lua


SCENARIO = r"""
local W = GM.Widgets
check("Button option restores selection ink after hover",
    W.Button ~= nil and (function()
        local b = W.Button(UIParent, { w = 40, h = 20, label = "x", textColor = "textDim",
            hoverColor = "text", selectedColor = "accent", hoverSelected = true })
        local function color(key)
            local r, g, v = GM.RGB(key)
            return b.text.color[1] == r and b.text.color[2] == g and b.text.color[3] == v
        end
        b:SetControlSelected(true)
        local selected = color("accent")
        b._scripts.OnEnter(b)
        local hovered = color("text")
        b._scripts.OnLeave(b)
        return selected and hovered and color("accent")
    end)())
check("Tooltip replacement preserves widget hooks and managed rich content",
    W.RichHintShow ~= nil and (function()
        local calls = 0
        local b = W.Button(UIParent, { w = 40, h = 20, label = "x",
            onEnter = function() calls = calls + 1 end })
        local makeFont = b.CreateFontString
        local parent = UIParent
        local frame
        GM.ui:Tip(b, { title = "old", body = "old" })
        GM.ui:Tip(b, { title = "Info", body = "Details", glossary = {{"A", "Definition"}} })
        local create = CreateFrame
        CreateFrame = function(kind, name, owner, template)
            local f = create(kind, name, owner, template)
            f.CreateFontString = function(self, ...)
                local fs = makeFont(self, ...)
                fs.GetStringHeight = function() return 12 end
                return fs
            end
            if owner == parent then frame = f end
            return f
        end
        b._scripts.OnEnter(b)
        CreateFrame = create
        local shown = calls == 1 and frame:IsShown() and frame._ttl:GetText() == "Info"
            and frame._body:GetText():find("Definition", 1, true)
        b._scripts.OnLeave(b)
        return shown and not frame:IsShown()
    end)())
check("Modal owns dialog geometry and escape registration",
    W.Modal ~= nil and (function()
        local d = W.Modal({ name = "WidgetTestModal", w = 81, h = 54, y = 40, escape = true })
        return d:GetWidth() == 81 and d:GetHeight() == 54 and d.points[1].y == 40
            and not d:IsShown() and UISpecialFrames[#UISpecialFrames] == "WidgetTestModal"
    end)())
check("Native check dispatch observes the checkbox state",
    W.CheckButton ~= nil and (function()
        local value
        local b = W.CheckButton(UIParent, { w = 18, h = 18, label = "COD",
            onClick = function(self) value = self:GetChecked() end })
        b.GetChecked = function() return true end
        b._scripts.OnClick(b)
        return b:GetWidth() == 18 and b.text:GetText() == "COD" and value == true
    end)())
check("Passive row shells retain their requested dimensions",
    W.Row ~= nil and (function()
        local row = W.Row(UIParent, { w = 684, h = 15 })
        return row:GetWidth() == 684 and row:GetHeight() == 15 and not row._scripts.OnClick
    end)())
check("GoblinUI popups and hover tint delegate to canonical widget behavior",
    W.OverlayMenu ~= nil and (function()
        local anchor = CreateFrame("Frame", nil, UIParent)
        local picked = 0
        local menu = GM.ui:PopupMenu(anchor, {
            { label = "Disabled", disabled = true, onClick = function() picked = -1 end },
            { label = "Pick", onClick = function() picked = picked + 1 end },
        })
        local disabled, enabled = menu._items[1], menu._items[2]
        disabled:Click()
        if picked ~= 0 or not menu:IsShown() then return false end
        enabled:Click()
        local tint = GM.ui:HoverTint(anchor, { a = 0.07 })
        anchor._scripts.OnEnter(anchor)
        local lit = tint:IsShown()
        anchor._scripts.OnLeave(anchor)
        return picked == 1 and not menu:IsShown() and lit and not tint:IsShown()
    end)())
check("Interactive rows share native geometry, highlight and synchronous click dispatch",
    W.RowButton ~= nil and (function()
        local clicked
        local row = W.RowButton(UIParent, { w = 120, h = 16, stripe = 2,
            highlight = true, onClick = function(self) clicked = self end })
        row:Click()
        return clicked == row and row:GetWidth() == 120 and row:GetHeight() == 16
            and row.bg ~= nil and row.hl ~= nil and row.text == nil
    end)())
check("Canonical field labels preserve the Settings label geometry",
    W.FieldLabel ~= nil and (function()
        local regular = W.FieldLabel(UIParent, "regular", nil, 26)
        local column = W.FieldLabel(UIParent, "column", 320, 50, 170)
        return regular.points[1].x == 12 and regular.points[1].y == -26
            and regular:GetWidth() == 200 and regular.justify == "LEFT"
            and column.points[1].x == 320 and column.points[1].y == -50
            and column:GetWidth() == 170 and column:GetText() == "column"
    end)())
check("Canonical plain edits retain custom ink and commit on Enter",
    W.Edit ~= nil and (function()
        local value
        local edit = W.Edit(UIParent, { w = 34, h = 16, textColor = "accent",
            text = "42", noFocusTint = true, nativeInsets = true,
            onCommit = function(self) value = self:GetText() end })
        edit._scripts.OnEnterPressed(edit)
        local r, g, b = GM.RGB("accent")
        return value == "42" and edit._scripts.OnEditFocusGained == nil
            and edit.color[1] == r and edit.color[2] == g and edit.color[3] == b
    end)())
check("edit commit binding dispatches the latest callback with its input",
    W.BindCommit ~= nil and (function()
        local edit = W.EditBox(UIParent, 70)
        local text
        edit:SetText("updated")
        W.BindCommit(edit, function() error("stale callback") end)
        W.BindCommit(edit, function(self) text = self:GetText() end)
        edit._scripts.OnEnterPressed(edit)
        return text == "updated"
    end)())
check("search callbacks see hint state already repainted by the widget",
    W.Edit ~= nil and (function()
        local hintHidden
        local edit = W.HintEdit(UIParent, 70, "filter", function(self)
            hintHidden = not self.hint:IsShown()
        end)
        edit:SetText("query")
        edit._scripts.OnTextChanged(edit, true)
        return hintHidden == true
    end)())
check("marked placeholder clears on focus without repainting a search mark",
    W.Edit ~= nil and (function()
        local edit = W.Edit(UIParent, { w = 70, mode = "mark", hint = "name",
            focusPlaceholder = true, markOnChange = false })
        local before = edit.mark.color
        if edit:GetText() ~= "name" then return false end
        edit._scripts.OnEditFocusGained(edit)
        edit._scripts.OnTextChanged(edit, true)
        return edit:GetText() == "" and edit.dirty and edit.mark.color == before
    end)())
check("selectable read-only edit restores changed text only for user edits",
    W.Edit ~= nil and (function()
        local highlighted = 0
        local edit = W.Edit(UIParent, { w = 70, readOnlyText = function() return "path" end })
        edit.HighlightText = function() highlighted = highlighted + 1 end
        edit._scripts.OnEditFocusGained(edit)
        edit:SetText("programmatic")
        edit._scripts.OnTextChanged(edit, false)
        if edit:GetText() ~= "programmatic" then return false end
        edit._scripts.OnTextChanged(edit, true)
        return edit:GetText() == "path" and highlighted == 2
    end)())
check("planner and managed progress bars share fill behavior without changing endpoints",
    W.Progress ~= nil and (function()
        local bar = W.Progress(UIParent, { height = 2 })
        W.SetProgress(bar, 100, 0.4, true)
        local visible = bar:IsShown() and bar:GetWidth() == 40 and bar:GetHeight() == 2
        W.SetProgress(bar, 100, 1, true)
        local managed = W.Progress(UIParent, {})
        W.SetProgress(managed, 100, 0)
        local min = managed:GetWidth()
        W.SetProgress(managed, 100, 2)
        return visible and not bar:IsShown() and min == 1 and managed:GetWidth() == 100
    end)())
check("pooled item rows can replace and clear their action",
    W.RowButton ~= nil and (function()
        local row = W.ItemRow(UIParent, {})
        local calls = 0
        row:SetAction(function(self) if self == row then calls = calls + 1 end end)
        row:Click()
        row:SetAction(function() calls = calls + 10 end)
        row:Click()
        row:SetAction(nil)
        row:Click()
        return calls == 11
    end)())
check("Settings segments preserve their geometry and repaint before notifying",
    W.BoolSegments ~= nil and (function()
        local value, notified = false, false
        local on, off
        local group = W.BoolSegments(UIParent, function()
            notified = value and on:IsControlSelected() and not off:IsControlSelected()
        end, function() return value end, function(v) value = v end)
        local buttons = {}
        for _, child in ipairs(group.children) do
            if child.kind == "Button" then table.insert(buttons, child) end
        end
        on, off = buttons[1], buttons[2]
        local initial = not on:IsControlSelected() and off:IsControlSelected()
        on:Click()
        return initial and notified and group:GetWidth() == 76 and group:GetHeight() == 18
            and on:GetWidth() == 38 and off:GetWidth() == 38 and off.points[1].x == 1
            and on.text:GetText() == "On" and off.text:GetText() == "Off"
    end)())
check("Settings cycle buttons wrap and recover from values outside the cycle",
    W.CycleButton ~= nil and (function()
        local value, notifications = "custom", 0
        local button = W.CycleButton(UIParent, function() notifications = notifications + 1 end,
            84, function() return value end, function(v) value = v end,
            {"simple", "trader"}, {custom = "Custom", simple = "Simple"})
        local initial = button.text:GetText()
        button:Click()
        local first = button.text:GetText()
        button:Click()
        local second = button.text:GetText()
        button:Click()
        return initial == "Custom" and first == "Simple" and second == "trader"
            and value == "simple" and notifications == 3 and button:GetWidth() == 84
    end)())
check("Chart labels use the shared widget and retain their art anchors",
    W.ChartLabel ~= nil and (function()
        local art = {}
        local label = W.ChartLabel(UIParent, art, 17, 29, "now", "textDim", 8, "RIGHT")
        local point = label.points[1]
        return art[1] == label and label:GetText() == "now" and label.justify == "RIGHT"
            and point.point == "BOTTOMRIGHT" and point.rel == "BOTTOMLEFT"
            and point.x == 17 and point.y == 29
    end)())
check("Plain rows share a widget with fixed or dual-anchored columns",
    W.TextRow ~= nil and (function()
        local row = W.TextRow(UIParent, { h = 20, cols = {
            { key = "a", left = 8, w = 100, align = "LEFT" },
            { key = "b", left = 120, right = -30, align = "RIGHT" },
        } })
        return row:GetHeight() == 20 and row.a:GetWidth() == 100
            and row.b.points[1].x == 120 and row.b.points[2].x == -30
    end)())
local calls = 0
local button_factory = W.Button
if button_factory then
    W.Button = function(...)
        calls = calls + 1
        return button_factory(...)
    end
end
local clicked
local ctxButton = GM.ui:Button(UIParent, {text = "auto", variant = "ghost",
    onClick = function(node) clicked = node end})
local segments = GM.ui:SegmentedControl(UIParent, {options = {"A", "B"}})
W.Button = button_factory
check("GoblinUI interactive controls share the W.Button factory", calls == 3)
local width, height = ctxButton:measure()
ctxButton.button:Click()
ctxButton:SetBusy(true, "busy")
ctxButton:SetText("changed")
ctxButton:SetBusy(false)
segments._segs[2]:Click()
check("GoblinUI adapters retain button and segment APIs",
    clicked == ctxButton and width > 0 and height > 0
    and ctxButton:GetText() == "changed" and segments:GetValue() == 2)

local edit_factory, edit_calls = W.Edit, 0
if edit_factory then
    W.Edit = function(...)
        edit_calls = edit_calls + 1
        return edit_factory(...)
    end
end
local changed, committed
local edit = GM.ui:EditBox(UIParent, {placeholder = "hint",
    onChange = function(text) changed = text end,
    onCommit = function(text) committed = text end})
W.Edit = edit_factory
local eb = edit.editBox
local hint_shown = edit.placeholder:IsShown()
eb:SetText("input")
eb._scripts.OnTextChanged(eb, true)
local dirty = edit:IsDirty()
eb._scripts.OnEnterPressed(eb)
check("GoblinUI edit keeps its placeholder, dirty and commit contract",
    hint_shown and dirty and not edit:IsDirty() and changed == "input" and committed == "input")
check("GoblinUI edit uses W.Edit", edit_calls == 1)

local panel_factory, panel_calls = W.Panel, 0
if panel_factory then
    W.Panel = function(...)
        panel_calls = panel_calls + 1
        return panel_factory(...)
    end
end
local managed = GM.ui:Panel(UIParent, {title = "Depth", slim = true, pad = "xs"})
W.Panel = panel_factory
managed:SetCount(12)
check("GoblinUI panel retains its header, count and managed body",
    managed._header:GetHeight() == 22 and managed._titleFS:GetText() == "Depth"
    and tonumber(managed._countFS:GetText()) == 12
    and managed.body.frame:GetParent() == managed._bodyFrame)
check("GoblinUI panel shares the W.Panel factory", panel_calls == 1)

local window_factory, window_calls = W.Window, 0
W.Window = function(...)
    window_calls = window_calls + 1
    return window_factory(...)
end
local managed_window = GM.ui:Window(nil, {title = "Chart", width = 320, height = 240})
W.Window = window_factory
managed_window:Show()
local close = find_text(managed_window.header, "×")
local shown = managed_window:IsShown()
close.parent:Click()
check("GoblinUI window retains managed chrome and close behavior",
    shown and not managed_window:IsShown()
    and managed_window.titleFS:GetText() == "Chart"
    and managed_window.frame:GetWidth() == 320 and managed_window.frame:GetHeight() == 240)
check("GoblinUI window uses W.Window", window_calls == 1)

local panel, title = W.TitledPanel(UIParent, "x", 12, -24, 101, 88)
check("Titled panel retains native header, count, size and anchors",
    panel.title == title and title:GetText() == "x" and panel.count ~= nil
    and panel:GetWidth() == 101 and panel:GetHeight() == 88
    and panel.points[1].x == 12 and panel.points[1].y == -24)
local column = W.ColPanel(UIParent, 13, 100, "x", 0, 0)
check("Column panel retains its header and column anchors",
    column.titleFs:GetText() == "x" and column.count ~= nil and column:GetWidth() == 100
    and column.points[1].x == 13 and column.points[1].y == 0 and column.points[2].y == 0)
check("Both panel presets use one constructor API", type(W.Panel) == "function")

check("Time budgets guarded fade, slide and pulse draws", W.Anim ~= nil and GM.Time.FrameJob ~= nil)
if W.Anim then
    local frame = CreateFrame("Frame", nil, UIParent)
    local slide, errors, deferred, runs = nil, 0, 0, 0
    local function advance(dt)
        _NOW.t = _NOW.t + dt
        flush_ui()
    end
    W.Anim(frame, {from = 0, to = 1, duration = 1})
    W.Anim(frame, {kind = "slide", from = -4, to = 0, duration = 1,
        draw = function(value) slide = value end})
    advance(0.5)
    assert(frame.alpha == 0.5 and slide == -2)
    advance(0.5)
    assert(frame.alpha == 1 and slide == 0)
    W.Anim(frame, {kind = "pulse", from = 1, to = 0.5, duration = 1})
    advance(0.5)
    assert(frame.alpha == 0.5)
    advance(0.5)
    assert(frame.alpha == 1)
    W.Anim(frame, {from = 0, to = 1, duration = 1, draw = function(value)
        if value > 0 then errors = errors + 1 error("draw failed") end
    end})
    GM.Time.FrameJob(function() runs = runs + 1; profile_ms = profile_ms + 2 end)
    GM.Time.FrameJob(function() deferred = deferred + 1 end)
    advance(0.5)
    assert(errors == 1 and runs == 1 and deferred == 0)
    advance(0.5)
    assert(errors == 1 and deferred == 1)

    local hides = 0
    local function mock_bounds(node)
        node.GetCenter = function() return 120, 120 end
        node.GetFrameStrata = function() return "HIGH" end
    end
    local window, _, close = W.Window({ title = "x", onHide = function() hides = hides + 1 end })
    mock_bounds(window)
    window:Show()
    assert(window.alpha < 1)
    advance(0.2)
    assert(window.alpha == 1)
    close:Click()
    assert(not window:IsShown() and hides == 1)
    assert(window._closeSurface:IsShown())
    advance(0.2)
    assert(not window._closeSurface:IsShown())
    local animated = W.Panel(UIParent, { w = 100, h = 80, animate = true })
    mock_bounds(animated)
    animated:Hide()
    W.SetPanelShown(animated, true)
    assert(animated.alpha < 1)
    W.SetPanelShown(animated, false)
    assert(not animated:IsShown() and animated._closeSurface:IsShown())
    advance(0.2)
    assert(not animated._closeSurface:IsShown())
end

do
    local tasks = GM.TaskListUI
    local refresh = tasks.Refresh
    tasks.Refresh = function() refresh({}) end
    tasks.Show()
    local frame = GoblinMindTaskList
    local start = frame.alpha or 1
    _NOW.t = _NOW.t + 0.05
    flush_ui()
    local mid = frame.alpha or 1
    _NOW.t = _NOW.t + 0.10
    flush_ui()
    local finish = frame.alpha or 1
    tasks.Hide()
    frame:SetHeight(120)
    frame:Show()
    check("Tasks opening fade and OnShow repaint coexist",
        start < mid and mid < finish and finish == 1
        and frame:GetHeight() == 64 and (frame.alpha or 1) == start)
    tasks.Hide()
    tasks.Refresh = refresh
end

local hits = 0
local button = W.Btn(UIParent, 72, "x", function() hits = hits + 1 end)
button:Click()
check("Legacy button stays native and dispatches in the click", button:GetWidth() == 72
    and button:GetHeight() == 20 and button.text:GetText() == "x" and hits == 1)
check("Widget owns the configurable button state", type(W.Button) == "function")
if W.Button then
    local b = W.Button(UIParent, {
        w = 72, label = "x", fill = "contHigh", hoverFill = "contHighest",
        pressFill = "contMedium", selectedColor = "accent",
        disabledAlpha = 0.55, busyColor = "textDim",
        onClick = function() hits = hits + 1 end,
    })
    local function fill(key)
        local r, g, bl = GM.RGB(key)
        return b._gmBg.color[1] == r and b._gmBg.color[2] == g
            and b._gmBg.color[3] == bl
    end
    b._scripts.OnEnter(b)
    assert(fill("contHighest"))
    b._scripts.OnMouseDown(b, "LeftButton")
    assert(fill("contMedium"))
    b._scripts.OnMouseUp(b, "LeftButton")
    assert(fill("contHighest"))
    b:SetControlBusy(true, "y")
    b._scripts.OnClick(b)
    assert(hits == 1 and not b:IsEnabled() and b.text:GetText() == "y" and b.alpha == 0.55)
    b:SetControlBusy(false)
    assert(b:IsEnabled() and b.text:GetText() == "x" and b.alpha == 1)
    b:SetControlSelected(true)
    local r, g, bl = GM.RGB("accent")
    assert(b.text.color[1] == r and b.text.color[2] == g and b.text.color[3] == bl)
    b:Click()
    assert(hits == 2)
end

local V = GM.View
GM.AHUI.Show()
flush_ui()
local ah = ui_state(GM.AHUI.Refresh)
local function check_dock(expected)
    flush_ui()
    return ah.rs:GetHeight() == expected
end
local empty = check_dock(24)
    and find_text(ah.rs, "Reset planner · nothing to act on") ~= nil
local expanded, collapsed, reclaimed = false, false, false
for _, page in ipairs({"shop", "mine", "market"}) do
    ah.pageTabs.btns[page]:Click()
    flush_ui()
    local pane = page == "shop" and ah.shopRow.frame
        or page == "mine" and ah.mineCol.frame or ah.mp
    local before = pane:GetHeight()
    local toggle = find_text(ah.frame, "EXPAND")
    if toggle then
        toggle.parent:Click()
        expanded = check_dock(168) and GM.Model.Pref("resetDockExpanded") == true
        local delta = before - pane:GetHeight()
        reclaimed = (reclaimed or page == "shop") and delta == 144
        find_text(ah.frame, "COLLAPSE").parent:Click()
        collapsed = check_dock(24) and GM.Model.Pref("resetDockExpanded") == false
    end
end
check("empty Reset dock is 24 units", empty)
check("all AH tabs reclaim 144 units", reclaimed)
check("Reset expansion toggle persists", expanded and collapsed)
opportunities = {{itemID = 123, qty = 5, avg = 100, cost = 500,
    target = 250, margin = 1.1, profit = 500}}
V.Refresh("ah")
check("opportunities auto-expand and expose an action", check_dock(168)
    and find_text(ah.frame, "PLAN") ~= nil)
check("Reset PLAN action runs in the click with widget-owned feedback",
    W.Anim ~= nil and (function()
        local picked
        GM.Reset.Emit = function(id) picked = id return true end
        local button = find_text(ah.frame, "PLAN").parent
        button:Click()
        _NOW.t = _NOW.t + 0.08
        flush_ui()
        return picked == 123 and button.alpha < 1
    end)())
opportunities = nil
positions = {{itemID = 123, target = 250}}
V.Refresh("ah")
check("tracked positions auto-expand and expose an action", check_dock(168)
    and find_text(ah.frame, "ABORT") ~= nil)
if W.Anim then
    positions[1].threat = {}
    V.Refresh("ah")
    local defend = assert(find_text(ah.frame, "DEFEND")).parent
    assert(defend.alpha < 1)
    _NOW.t = _NOW.t + 0.2
    flush_ui()
    V.Refresh("ah")
    assert(defend.alpha == 1)
end
positions = nil
V.Refresh("ah")
check("automatic expansion does not change the preference", check_dock(24))

V.Show("market")
local shop = ui_state(GM.Shopping.Refresh)
GM.Shopping.itemID = 123
GM.Shopping.asks = {{itemID = 123, qty = 3, unit = 1200}}
V.Refresh("market")
check("SCAN is disabled with a reason even when results remain",
    not shop.action:IsEnabled() and find_text(shop.frame, "Target an item in PLAN to scan") ~= nil)
shop.action:Click()
check("blocked SCAN does not dispatch", scanned == nil)
GM.PlanQueue.plan = {itemID = 123}
V.Refresh("market")
shop.action:Click()
check("a plan target clears the reason and runs SCAN", scanned == 123
    and find_text(shop.frame, "Target an item in PLAN to scan") == nil)
ah_session(false)
check("closing the AH updates SCAN and its inline reason", not shop.action:IsEnabled()
    and find_text(shop.frame, "Open the Auction House") ~= nil)

owned_at = time() - 720
V.Show("auctions")
local auctions = ui_state(GM.MyAuctions.Refresh)
flush_ui()
local h = auctions.frame:GetHeight()
local foot_y = auctions.foot.points[1].y
local stalePosted = find_text(auctions.frame, "Last refreshed 12m ago") ~= nil
auctions.segs[2]:Click()
flush_ui()
check("POSTED and BAGS have the same height", auctions.frame:GetHeight() == h)
check("both My Auctions tabs leave room for a stationary footer",
    auctions.foot.points[1].y == foot_y and -foot_y + auctions.foot:GetHeight() <= h - 10)
check("both My Auctions tabs show cached freshness", stalePosted
    and find_text(auctions.frame, "Last refreshed 12m ago") ~= nil)
ah_session(true)
local liveBags = find_text(auctions.frame, "Live") ~= nil
auctions.segs[1]:Click()
check("both My Auctions tabs show live freshness", liveBags
    and find_text(auctions.frame, "Live") ~= nil)

local function wheel(frame, delta)
    frame._scripts.OnMouseWheel(frame, delta)
end
local function craft_range(expected)
    local count = shop.listCount:GetText()
    return count:find(expected, 1, true) ~= nil
        and shop.rows[1]:IsShown() and shop.rows[#shop.rows]:IsShown()
end
local recipes = {}
GM.Crafting = { List = function() return recipes end }
for id = 1, 659 do recipes[id] = { recipeID = id, itemID = 123 } end
shop.modeTabs.btns.craft:Click()
wheel(shop.list, 1)
wheel(shop.list, 1)
wheel(shop.list, 1)
check("Shopping CRAFT clamps above row 1 (got "
    .. shop.listCount:GetText():gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "") .. ")",
    craft_range("1–13 of 659") and shop.rows[1].data.recipeID == 1)
wheel(shop.list, -250)
check("Shopping CRAFT ends at row 659", craft_range("647–659 of 659")
    and shop.rows[#shop.rows].data.recipeID == 659)
recipes = { recipes[1], recipes[2] }
V.Refresh("market")
check("Shopping CRAFT reclamps on shrink", shop.listCount:GetText() == ""
    and shop.rows[1]:IsShown() and shop.rows[1].data.recipeID == 1
    and shop.rows[2]:IsShown() and not shop.rows[3]:IsShown())
shop.modeTabs.btns.shop:Click()
wheel(shop.list, 1)
check("Shopping SHOP retains its first group at the top", shop.rows[1]:IsShown()
    and shop.rows[1].data.header)

local offers, writs = {}, {}
for id = 1, 30 do
    offers[id] = { name = ("Offer %02d"):format(id), price = id }
    writs[id] = { name = "Writ " .. id, id = id, updated = 31 - id }
end
GM.Writs.Rosters = function() return {{ chars = {"Crafter"}, offers = offers }} end
GM.Writs.Writs = function() return { inb = {}, out = writs } end
GM.Writs.MyUUID = function() return "me" end
GM.Writs.Terminal = function() return false end
local wu = GM.WritsUI
local shops, myWrits = wu.Build(UIParent)
for _, fixture in ipairs({
    { "shops", shops, "SHOPS", "Offer 01", "Offer 30",
        function() offers = { offers[1] } end },
    { "writs", myWrits, "MY WRITS", "Writ 1", "Writ 30",
        function() writs = { writs[1] } end },
}) do
    local tab, pane, label, first, last, shrink = unpack(fixture)
    wu.SetTab(tab)
    wu.Paint(tab)
    wheel(pane, 1)
    check(label .. " stays at the first row when wheeling up",
        find_text(pane, first) ~= nil or find_text(pane, first .. GM.CC("textDim") .. " ·mats:buyer|r") ~= nil)
    wheel(pane, -20)
    local ui = ui_state(wu.Paint)
    local rows = tab == "shops" and ui.sRows or ui.wRows
    check(label .. " stops with the last row at the bottom",
        rows[1]:IsShown() and rows[#rows]:IsShown()
        and rows[#rows].name:GetText():find(last, 1, true) == 1)
    shrink()
    wu.Paint(tab)
    check(label .. " reclamps on shrink", rows[1]:IsShown()
        and rows[1].name:GetText():find(first, 1, true) == 1 and not rows[2]:IsShown())
end

-- Track the native offset separately from the virtualized row index.
local create = CreateFrame
function CreateFrame(kind, ...)
    local frame = create(kind, ...)
    if kind == "ScrollFrame" then
        frame.SetScrollChild = function() end
        frame.SetVerticalScroll = function(self, offset) self.nativeScroll = offset end
    end
    return frame
end
local picked
local list = GM.ui:List(UIParent, { rowHeight = 10, bindRow = function() end,
    onRowClick = function(item) picked = item end })
local items = {}
for id = 1, 20 do items[id] = id end
list.frame:SetSize(100, 30)
list:onArrange(100, 30)
list:SetItems(items)
wheel(list._sf, 1)
check("GoblinUI List clamps to the first row", list._sf.nativeScroll == 0
    and list._pool[1].item == 1)
wheel(list._sf, -20)
check("GoblinUI List clamps to the last page", list._sf.nativeScroll == 170
    and list._pool[1].item == 18 and list._pool[3].item == 20)
check("GoblinUI List positions rows in scroll-child coordinates",
    list._pool[1].frame.points[1].y == -list._sf.nativeScroll)
list:SetItems({1, 2})
check("GoblinUI List updates the native offset when items shrink",
    list._sf.nativeScroll == 0 and list._pool[1].item == 1)
list:SetItems(items)
wheel(list._sf, -20)
list.frame:SetHeight(50)
list:onArrange(100, 50)
check("GoblinUI List reclamps when the viewport grows", list._sf.nativeScroll == 150
    and list._pool[1].item == 16 and list._pool[5].item == 20)
check("GoblinUI List uses the widget action for its currently bound item",
    list._pool[1].frame.SetAction ~= nil and (function()
        list._pool[1].frame:Click()
        local first = picked
        list:SetItems({42})
        list._pool[1].frame:Click()
        return first == 16 and picked == 42
    end)())
"""


STANDALONE = r"""
local ui = LibStub("GoblinUI-1.0"):CreateContext("StandaloneFixture")
local host = ui:AttachRoot(CreateFrame("Frame", nil, UIParent), {direction = "column"})
local clicks = 0
local b = ui:Button(host, {text = "Standalone", onClick = function() clicks = clicks + 1 end})
b.button:Click()
b:SetEnabled(false)
b.button:Click()
return GM == nil and b:GetText() == "Standalone" and clicks == 1
"""


def run(runtime, label, ref):
    lua = window_runtime(runtime, ref)
    passed = []

    def check(name, result):
        passed.append(bool(result))
        print(f"{'PASS' if result else 'FAIL'} {label}: {name}")

    standalone = window_runtime(runtime, ref, standalone=True)
    ok, result = standalone.eval("pcall")(standalone.eval("function() " + STANDALONE + " end"))
    check("GoblinUI-only context constructs and dispatches a button", ok and result)
    if not ok:
        print(result)
    lua.globals().check = check
    lua.execute(SCENARIO)
    paths = ("BankUI", "MailUI", "MarketUI", "VendoringUI")
    sources = []
    for name in paths:
        path = f"addons/GoblinMind/{name}.lua"
        sources.append(subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, text=True, encoding="utf-8")
            if ref else (ROOT / path).read_text(encoding="utf-8"))
    check("Row action buttons use the canonical factory and action binding",
          all('local act = W.Button(' in source and '.act:SetAction(' in source
              and 'local act = CreateFrame("Button"' not in source for source in sources))
    print(f"{label}: {sum(passed)}/{len(passed)} checks passed")
    return all(passed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load production Lua from a Git ref")
    args = parser.parse_args()
    results = [run(lua51, "Lua 5.1", args.ref), run(luajit21, "LuaJIT 2.1", args.ref)]
    raise SystemExit(0 if all(results) else 1)
