#!/usr/bin/env python3
"""Compare hidden view repaint work against a baseline Git ref (e.g. origin/main)."""

import argparse
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[2]
ADDON = Path("addons/GoblinMind")
STUB = Path(__file__).with_name("wow_stub.lua").read_text(encoding="utf-8")

WIDGETS = r'''
local function noop() end
local widget = {}
for _, name in ipairs({
    "Add", "ClearAllPoints", "ClearFocus", "EnableKeyboard", "EnableMouse",
    "EnableMouseWheel", "RegisterForClicks", "SetAllPoints", "SetAutoFocus",
    "SetAlpha", "SetAttribute", "SetBackdrop", "SetBackdropBorderColor", "SetBackdropColor", "SetColorTexture",
    "SetEnabled", "SetFont", "SetFrameLevel", "SetFrameStrata", "SetHeight", "SetJustifyH",
    "SetMaxLetters", "SetPoint", "SetSize", "SetTextColor", "SetTextInsets",
    "SetTexture", "SetWidth", "SetWordWrap", "SetClipsChildren", "SetSpacing",
}) do widget[name] = noop end
local create = CreateFrame
function CreateFrame(kind, _, parent)
    local frame = create()
    frame.parent = parent
    frame.Hide = widget.Hide
    if kind == "ScrollFrame" then
        function frame:SetScrollChild(child) self.scrollChild = child end
    end
    return setmetatable(frame, { __index = widget })
end
function widget:CreateTexture() return CreateFrame(nil, nil, self) end
widget.CreateFontString = widget.CreateTexture
local text_writes
function capture_text() text_writes = {} end
function captured_text()
    local writes = text_writes
    text_writes = nil
    return writes
end
function widget:GetParent() return self.parent end
function widget:GetWidth() return 860 end
function widget:GetHeight() return 560 end
function widget:SetText(value)
    self.value = value
    if text_writes then text_writes[#text_writes + 1] = tostring(value) end
end
function widget:GetText() return self.value or "" end
function widget:GetStringWidth() return #tostring(self:GetText()) * 6 end
function widget:IsShown() return self.shown ~= false end
function widget:SetShown(shown)
    shown = not not shown
    local changed = shown ~= self:IsShown()
    self.shown = shown
    local script = self._scripts[shown and "OnShow" or "OnHide"]
    if changed and script then script(self) end
end
function widget:Show() self:SetShown(true) end
function widget:Hide() self:SetShown(false) end
function widget:HasFocus() return false end
function widget:GetFrameLevel() return 1 end
local function button(_, text, _, click)
    local frame = CreateFrame()
    GM.Panel(frame, "contHigh")
    frame.text = CreateFrame()
    frame.text:SetText(text)
    frame:SetScript("OnClick", click)
    frame.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
    return frame
end
local function panel()
    local frame, title = CreateFrame(), CreateFrame()
    frame.title, frame.titleFs, frame.count = title, title, CreateFrame()
    return frame, title
end
GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
    Tooltip = function(frame, opts)
        frame:HookScript("OnEnter", opts.show)
        frame:HookScript("OnLeave", opts.hide)
    end,
    BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
    Window = function(opts)
        local frame, title = panel()
        frame:Hide()
        frame:SetScript("OnHide", opts.onHide)
        return frame, title
    end,
    Btn = function(_, _, text, click) return button(nil, text, nil, click) end,
    Button = function(parent, opts)
        local b = CreateFrame("Button", nil, parent)
        if opts.fill and GM.Panel then GM.Panel(b, opts.fill) end
        b.text = b:CreateFontString()
        b.text:SetText(opts.label)
        b:SetScript("OnClick", opts.onClick)
        b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        b.SetControlSelected = noop
        return b
    end,
    Panel = function(parent, opts)
        local frame = CreateFrame("Frame", nil, parent)
        if GM.Panel then GM.Panel(frame, opts.fill, opts.border) end
        return frame
    end,
    Edit = function(parent) return CreateFrame("EditBox", nil, parent) end,
    EditBox = CreateFrame, TitledPanel = panel, ColPanel = panel, ActionBtn = button,
    Segment = button, PaintSeg = noop, AcctAdd = CreateFrame, AcctRow = CreateFrame,
    Tip = noop, ItemTooltip = noop, Zebra = noop, HoverTint = noop, ModifiedClick = noop,
    ScrollText = function(label, off, rows, total)
        label:SetText(format("%d-%d/%d", off + 1, min(off + rows, total), total))
    end,
    Footer = function(label, text) label:SetText(text) end,
    EnsureSwitchBtn = noop,
}
function GM.Widgets.RowButton(parent, opts) return GM.Widgets.Button(parent, opts) end
function GM.Widgets.TextRow(parent, opts)
    local row = GM.Widgets.RowButton(parent, opts)
    if opts.icon then row.icon = row:CreateTexture() end
    for _, col in ipairs(opts.cols) do row[col.key] = row:CreateFontString() end
    if opts.act then
        row[opts.act.key or "act"] =
            GM.Widgets.Button(row, { label = opts.act.text })
    end
    return row
end
GM.ui = { AttachRoot = CreateFrame, Row = CreateFrame, Text = CreateFrame,
    Adopt = function(_, frame) return frame end }
GM.FramePark = { Park = noop, Restore = noop }
date = os.date
print = noop
SlashCmdList = {}
function GetRealmName() return "Sim" end
C_Timer = { After = function(delay, fn)
    _TASKS[#_TASKS + 1] = { due = GetTime() + delay, fn = fn }
end }
'''

FIXTURE = r'''
local function tick(seconds)
    _NOW.t = _NOW.t + seconds
    return run_due()
end

local function setup(key, size)
    if key == "overview" then
        local tx = {}
        for i = 1, size do
            tx[i] = {
                t = time() - (size - i) * 300, i = 1 + i % 250,
                q = 1 + i % 20, u = i * 13, ty = i % 4 == 0 and "buy" or "sell",
            }
        end
        GoblinMindLedger = { byChar = { [GM.CharKey()] = { transactions = tx } } }
    elseif key == "crafting" then
        GoblinMindCrafting = { recipes = {}, queue = {} }
        for i = 1, size do
            local recipe = { itemID = 2000 + i, name = "Recipe " .. i,
                prof = "Alchemy", mats = {} }
            for j = 1, 6 do recipe.mats[j] = { id = (i - 1) * 6 + j, qty = 3 } end
            GoblinMindCrafting.recipes[i] = recipe
        end
        GM.Groups = {}
        GM.Price = function(source, id)
            if source == "dbmarket" then return id > 2000 and 2000 or 30 + id % 30 end
        end
        GM.BagCount = function(id) return id % 7 end
        GM.BankCount = function(id) return id % 4 end
    elseif key == "bank" then
        local bags, bank = {}, {}
        for i = 1, size do
            local bag, slot = math.floor((i - 1) / 25), (i - 1) % 25 + 1
            bags[i] = { itemID = i, bag = 1 + bag, slot = slot, count = 1 + i % 20 }
            bank[i] = { itemID = 200 + i, bag = 5 + bag, slot = slot, count = 1 + i % 20 }
        end
        GM.Banking = { BagSlots = function() return bags end, BankSlots = function() return bank end }
    end
end

function prepare(key, size, event, burst, age)
    setup(key, size)
    local v = GM.View
    local def = assert(v.Def(key))
    local data, repaint = assert(def.Data), assert(def.Refresh)
    local paints, wasted, ms, started = 0, 0, 0
    def.Data = function()
        if not def.IsShown() then started = bench_clock() end
        return data()
    end
    def.Refresh = function(vm)
        repaint(vm)
        paints = paints + 1
        if started then
            wasted = wasted + 1
            ms = ms + (bench_clock() - started) * 1000
            started = nil
        end
    end
    return function(close)
        local output
        if key == "bank" then fire_event("BANKFRAME_OPENED") else v.Show(key) end
        assert(v.IsShown(key))
        -- Age the view's model cache without letting Overview's 5s polling fire.
        assert(tick(age) == (key == "bank" and 1 or 0))
        local listCalls = key == "crafting" and GM.Crafting._listCalls
        paints, wasted, ms = 0, 0, 0
        for i = 1, burst do fire_event(event, 1) end
        assert(paints == 0, "event refreshed synchronously")
        if close then
            assert(tick(0.1) == 0)
            if key == "bank" then fire_event("BANKFRAME_CLOSED") else v.Hide(key) end
            assert(not v.IsShown(key))
            -- Explicit refresh and events first received while hidden do no work.
            v.Refresh(key)
            fire_event(event, 1)
            assert(paints == 0)
            assert(tick(0.25) == 1, "the queued timer must drain once")
        else
            capture_text()
            assert(tick(0.35) == 1, "the queued timer must drain once")
            assert(paints == 1 and wasted == 0, "shown view must coalesce to one repaint")
            output = captured_text()
            if key == "bank" then fire_event("BANKFRAME_CLOSED") else v.Hide(key) end
        end
        fire_event(event, 1)
        if key == "overview" then tick(5) end -- drain the unrelated 5s shown-only poll
        -- Inventory handles BAG_UPDATE separately from the view's refresh.
        assert(tick(3.1) == (key == "crafting" and 1 or 0),
            "hidden event should not queue another repaint timer")
        assert(paints == (close and wasted or 1) and wasted <= 1)
        if listCalls then
            assert(GM.Crafting._listCalls == listCalls + (age >= 3 and paints or 0),
                "unexpected Crafting.List cache state")
        end
        return wasted, ms, paints, output
    end
end
'''

SCENARIOS = (
    ("Bank: 100 bag + 100 bank stacks", "bank", 100, "PLAYERBANKSLOTS_CHANGED", 4, 0.31),
    ("Ledger Activity: 500 tx", "overview", 500, "OWNED_AUCTIONS_UPDATED", 1, 0),
    ("Ledger Activity: 5,000 tx (cap)", "overview", 5000, "OWNED_AUCTIONS_UPDATED", 1, 0),
    ("Crafting: 200 recipes, warm list", "crafting", 200, "BAG_UPDATE", 4, 0),
    ("Crafting: 200 recipes, expired list", "crafting", 200, "BAG_UPDATE", 4, 3.1),
)


def view_source(ref):
    path = ADDON / "Core/ViewMgr.lua"
    if ref is None:
        return (ROOT / path).read_text(encoding="utf-8")
    return subprocess.check_output(
        ["git", "show", f"{ref}:{path.as_posix()}"], cwd=ROOT, encoding="utf-8"
    )


def make_view(runtime, source, scenario):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.globals().bench_clock = perf_counter
    lua.execute(STUB)
    lua.execute(WIDGETS)
    gm = lua.globals().GM
    _, key, *_ = scenario
    models = {"bank": (), "overview": ("Model/Ledger",), "crafting": ("Model/Inventory", "Model/Crafting")}
    for name in ("Core/Core", "Core/Theme", "Core/Time", "Core/Model", *models[key]):
        path = ROOT / ADDON / f"{name}.lua"
        lua.execute(path.read_text(encoding="utf-8"), "GoblinMind", gm, name=f"@{path.name}")
    lua.execute(source, "GoblinMind", gm)
    name = {"bank": "Bank/BankUI", "overview": "Ledger/Overview", "crafting": "Craft/CraftingUI"}[key]
    path = ROOT / ADDON / f"{name}.lua"
    lua.execute(path.read_text(encoding="utf-8"), "GoblinMind", gm, name=f"@{path.name}")
    lua.execute(FIXTURE)
    return lua.globals().prepare(*scenario[1:])


def measure(runtime, source, scenario, samples):
    run = make_view(runtime, source, scenario)
    _, _, shown_paints, output = run(False)
    shown_text = tuple(output[i] for i in range(1, len(output) + 1))
    assert shown_text, "expected real text writes"
    for _ in range(10):
        run(True)
    results = [run(True) for _ in range(samples)]
    counts, times, _, _ = zip(*results)
    return sum(counts), median(times), shown_paints, shown_text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="compare ViewMgr.lua at this ref against the working tree")
    parser.add_argument("--samples", type=int, default=50)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    base, branch = view_source(args.base), view_source(None)
    print(f"{args.base} vs working tree; {args.samples} bursts per scenario, "
          "median hidden Data + Refresh ms per burst.")
    print("| Runtime | Scenario | Event (per burst) | Hidden repaints before → after | "
          "Hidden ms/burst before → after | Shown paints and text |")
    print("| --- | --- | --- | ---: | ---: | --- |")
    for engine, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for scenario in SCENARIOS:
            name, _, _, event, burst, _ = scenario
            before, before_ms, before_paints, before_text = measure(runtime, base, scenario, args.samples)
            after, after_ms, after_paints, after_text = measure(runtime, branch, scenario, args.samples)
            assert before_paints == after_paints and before_text == after_text, (engine, name)
            assert after == 0, (engine, name, after)
            print(f"| {engine} | {name} | {event} ×{burst} | "
                  f"{before}/{args.samples} → {after}/{args.samples} | {before_ms:.3f} → {after_ms:.3f} | "
                  f"{before_paints} → {after_paints}; {len(after_text)} text writes identical |")


if __name__ == "__main__":
    main()
