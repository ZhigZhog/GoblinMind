#!/usr/bin/env python
"""Compare Groups catalogue wheel paints against a baseline Git ref.

Run from the repo root: python brain/sim/bench_groups_scroll.py origin/main
Requires lupa with Lua 5.1 and LuaJIT 2.1 runtimes.
"""

import argparse
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[2]
UI = "addons/GoblinMind/GroupsUI.lua"
SAMPLES = 7

WIDGETS = """
local function noop() end
local widget = {}
for _, method in ipairs({
    "SetPoint", "ClearAllPoints", "SetSize", "SetWidth", "SetHeight",
    "SetTextColor", "SetFrameLevel", "SetJustifyH", "SetWordWrap",
    "EnableMouseWheel", "EnableMouse", "SetFrameStrata", "SetAllPoints",
    "SetColorTexture",
}) do
    widget[method] = noop
end
widget.__index = widget
local function Widget() return setmetatable({ scripts = {} }, widget) end
function widget:GetFrameLevel() return 1 end
function widget:SetText(text) self.textValue = text end
function widget:GetText() return self.textValue or "" end
function widget:SetScript(event, fn) self.scripts[event] = fn end
function widget:SetAction(fn) self:SetScript("OnClick", fn) end
function widget:SetShown(shown) self.shown = shown end
function widget:Show() self.shown = true end
function widget:Hide() self.shown = false end
function widget:SetItem(item) self.id = item.id end
widget.CreateTexture = Widget
local panels = {}
function CreateFrame(_, _, parent)
    local frame = Widget()
    if parent and parent == panels.CATALOGUE then parent.ownedButton = frame end
    return frame
end

GM.Widgets = {
	-- W.FitCount/W.RowAt mirrors (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = panel and panel.GetHeight and panel:GetHeight() or 0
		if h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
	RowAt = function(pool, i, make)
		local r = pool[i]
		if not r then r = make(i); pool[i] = r end
		return r
	end,
    Panel = function(parent) return CreateFrame("Frame", nil, parent) end,
    RowButton = function(parent) return CreateFrame("Button", nil, parent) end,
    Button = function(parent)
        local b = CreateFrame("Button", nil, parent)
        b.text = Widget()
        b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        b.SetControlSelected = noop
        return b
    end,
    Window = Widget, XBtn = Widget, Tip = noop, Tooltip = noop, HoverTint = noop,
    ActionBtn = function()
        local b = Widget()
        b.text = Widget()
        return b
    end,
    Edit = function(parent, opts)
        local box = Widget()
        parent.editBox = box
        box:SetScript("OnTextChanged", opts.onChange)
        return box
    end,
    DirtyEditBox = function(parent)
        local box = Widget()
        parent.editBox = box
        return box
    end,
    ColPanel = function(_, _, _, title)
        local p = Widget()
        p.titleFs, p.count, p.rows = Widget(), Widget(), {}
        panels[title] = p
        return p
    end,
    ItemRow = function(parent)
        local row = Widget()
        row.name, row.vel = Widget(), Widget()
        parent.rows[#parent.rows + 1] = row
        return row
    end,
    ScrollText = function(count, offset, rows, total)
        count:SetText(format("%d-%d/%d", offset + 1, min(offset + rows, total), total))
    end,
}
function GM.MakeFontString(parent)
    local label = Widget()
    if parent == panels.CATALOGUE and not parent.hint then parent.hint = label end
    return label
end
GM.Panel = noop
GM.NameOr = GM.ItemNameOr
GM.EmittedItems = function() return GoblinMindDB and GoblinMindDB.items end
GM.ItemEntry = function(id) return GoblinMindDB.items and GoblinMindDB.items[id] end
GM.Money = tostring
GM.Inventory = {}
local owned = {}
GM.BagItems = function() return owned end

local view
GM.View.Register = function(_, def) view = def end
local deferred
GM.Time.Debounce = function(_, _, fn) deferred = fn end

function prepare()
    GoblinMindGroups = { shippedV = GM.Groups.SHIPPED_VERSION }
    GM.Groups.Init()
    GM.Groups.Ensure("Assigned")
    local items = {}
    GoblinMindDB.items = items
    for id = 1, 9000 do
        items[id] = { p = id }
        ITEM_DB[id] = { name = format("%s %04d", id <= 8700 and "Match" or "Other", id) }
        if id % 2 == 0 then owned[id] = true end
        if id % 3 == 0 then GM.Groups.Assign(id, "Assigned") end
    end
    view.Show()
    local cat = panels.CATALOGUE
    local wheel = cat.scripts.OnMouseWheel
    local search = cat.editBox
    local function setSearch(text)
        search:SetText(text)
        search.scripts.OnTextChanged(search, true)
    end
    local function flushSearch()
        local fn = assert(deferred)
        deferred = nil
        fn()
    end
    local ownedButton = assert(cat.ownedButton)

    local function snapshot(cases, label, shown, ungrouped)
        local vm = view.Data()
        assert(#vm.catList == shown and vm.ungrouped == ungrouped, label)
        local hint = format("%d shown · %d ungrouped · click adds", shown, ungrouped)
        view.Refresh(vm)
        assert(cat.hint:GetText() == hint, label)
        wheel(cat, -1)
        assert(cat.hint:GetText() == hint, label)
        cases[#cases + 1] = { label, shown, vm.ungrouped, vm }
    end

    return function(paints)
        for i = 1, paints do wheel(cat, i % 2 == 0 and 1 or -1) end
    end, function()
        setSearch("match")
        flushSearch()
    end, function()
        local cases = {}
        snapshot(cases, "Search: match", 8700, 5800)
        setSearch("no results")
        wheel(cat, -1)
        assert(cat.hint:GetText() == "8700 shown · 5800 ungrouped · click adds")
        flushSearch()
        assert(cat.hint:GetText() == "0 shown · 0 ungrouped · click adds")
        snapshot(cases, "Search: no results", 0, 0)
        setSearch("match")
        flushSearch()
        ownedButton.scripts.OnClick()
        snapshot(cases, "Owned only", 4350, 2900)
        GM.Groups.Assign(2, "Assigned")
        snapshot(cases, "Assign item 2", 4350, 2899)
        GM.Groups.Unassign(2)
        snapshot(cases, "Unassign item 2", 4350, 2900)
        ownedButton.scripts.OnClick()
        snapshot(cases, "Owned only off", 8700, 5800)
        GoblinMindDB.items = nil
        setSearch("")
        flushSearch()
        snapshot(cases, "Catalogue unavailable", 0, 0)
        return cases
    end
end
"""


def load(runtime, groups, stub, source):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(stub)
    lua.execute(groups, "GoblinMind", lua.globals().GM)
    lua.execute(WIDGETS)
    lua.execute(source, "GoblinMind", lua.globals().GM)
    paint, search, check = lua.globals().prepare()
    search()
    paint(200)
    return paint, check


def results(runtime, check):
    def unpack(value):
        if runtime.lua_type(value) == "table":
            return {key: unpack(child) for key, child in value.items()}
        return value

    cases = check()
    return [tuple(unpack(cases[i][j]) for j in range(1, 5))
            for i in range(1, len(cases) + 1)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", help="Git ref with the old GroupsUI.lua")
    parser.add_argument("--paints", type=int, default=1000)
    args = parser.parse_args()
    if args.paints <= 0:
        parser.error("--paints must be positive")

    before = subprocess.check_output(
        ["git", "show", f"{args.baseline}:{UI}"], cwd=ROOT, encoding="utf-8"
    )
    after = (ROOT / UI).read_text(encoding="utf-8")
    groups = (ROOT / "addons/GoblinMind/Groups.lua").read_text(encoding="utf-8")
    stub = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
    print(f"Median of {SAMPLES} runs of {args.paints:,} wheel paints; "
          "8,700 matches, 20 visible rows, stubbed WoW widgets.\n")
    print("| Runtime | Before total (ms) | After total (ms) | "
          "Before ms/paint | After ms/paint | Speedup |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for label, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        states = [load(runtime, groups, stub, source) for source in (before, after)]
        timings = [[], []]
        for sample in range(SAMPLES):
            for i in ((0, 1) if sample % 2 == 0 else (1, 0)):
                paint, _ = states[i]
                start = perf_counter()
                paint(args.paints)
                timings[i].append((perf_counter() - start) * 1000)
        old_ms, new_ms = map(median, timings)
        print(f"| {label} | {old_ms:.3f} | {new_ms:.3f} | "
              f"{old_ms / args.paints:.4f} | {new_ms / args.paints:.4f} | "
              f"{old_ms / new_ms:.2f}x |")
        old, new = [results(runtime, check) for _, check in states]
        for old_case, new_case in zip(old, new, strict=True):
            assert old_case == new_case, f"{label}: {old_case[0]} view-model mismatch"

    print("\nGroups Data() output and painted counts agree in both runtimes.\n")
    print("| State | Shown | Before ungrouped | After ungrouped |")
    print("| --- | ---: | ---: | ---: |")
    for (label, shown, old_count, _), (_, _, new_count, _) in zip(old, new):
        print(f"| {label} | {shown:,} | {old_count:,} | {new_count:,} |")


if __name__ == "__main__":
    main()
