"""Orders picker recovery tests and isolated GET_ITEM_INFO_RECEIVED benchmark.

    python -X utf8 brain/test_orders_name_walk.py --ref origin/main

Core, ViewMgr and OrdersUI run unchanged. The WoW frame, item cache,
catalogue and timer API are simulated; no live client is used.
"""

import argparse
from pathlib import Path
import statistics
import subprocess
from time import perf_counter

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parents[1]
ADDON = Path("addons/GoblinMind")
STUB = ROOT / "brain" / "sim" / "wow_stub.lua"

SETUP = """
local function noop() end
local trade, pickerButtons = nil, {}
local methods = {}
for method in ("SetSize SetPoint SetWidth SetWordWrap SetJustifyH SetClipsChildren "
    .. "EnableMouseWheel SetAllPoints SetColorTexture SetTextColor ClearAllPoints"):gmatch("%S+") do
    methods[method] = noop
end
function methods:Show() self.shown = true end
function methods:Hide() self.shown = false end
function methods:SetShown(shown) self.shown = shown end
function methods:IsShown() return self.shown end
function methods:GetHeight() return 368 end
function methods:GetText() return self.value or "" end
function methods:SetScript(key, fn) self._scripts[key] = fn end
function methods:SetText(text)
    self.value = text
    local change = self._scripts.OnTextChanged
    if change then change(self) end
end
function methods:CreateTexture() return CreateFrame("Texture") end
function CreateFrame(kind, _, parent)
    local frame = setmetatable({_scripts = {}}, {__index = methods})
    if trade and parent == trade and kind == "Button" then
        pickerButtons[#pickerButtons + 1] = frame
    end
    return frame
end

function visiblePickerRows()
    local rows = {}
    for _, button in ipairs(pickerButtons) do
        if button:IsShown() and button.itemID then rows[#rows + 1] = button end
    end
    return rows
end

GM.MakeFontString = function() return CreateFrame("FontString") end
GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
    BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
    Row = function(parent) return CreateFrame("Frame", nil, parent) end,
    TextRow = function(parent, opts)
        local row = CreateFrame("Button", nil, parent)
        if opts.icon then row.icon = CreateFrame("Texture", nil, row) end
        for _, col in ipairs(opts.cols) do row[col.key] = GM.MakeFontString() end
        row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        return row
    end,
    Button = function(parent)
        local b = CreateFrame("Button", nil, parent)
        b.text = GM.MakeFontString()
        b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        return b
    end,
    Window = function() return CreateFrame("Frame") end,
    TitledPanel = function(_, title)
        local panel = CreateFrame("Frame")
        panel.title, panel.count = GM.MakeFontString(), GM.MakeFontString()
        if title == "TRADE" then trade = panel end
        return panel
    end,
    ActionBtn = function(_, label)
        local button = CreateFrame("Button")
        button.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        button.text = GM.MakeFontString()
        if label == "FIND ITEM" then mode = button end
        return button
    end,
    HintEdit = function(_, _, hint, onChange)
        local edit = CreateFrame("EditBox")
        edit.hint = GM.MakeFontString()
        edit:SetScript("OnTextChanged", function(self)
            self.hint:SetShown(self:GetText() == "")
            if onChange then onChange(self) end
        end)
        if hint == "filter by name or item id" then query = edit end
        return edit
    end,
    PageTabs = function() return {set = noop} end,
    ItemSlot = function()
        local slot = CreateFrame("Frame")
        slot.icon, slot.iconBtn = CreateFrame("Texture"), CreateFrame("Button")
        slot.name, slot.sub = GM.MakeFontString(), GM.MakeFontString()
        return slot
    end,
    GoldEdit = function() return CreateFrame("EditBox") end,
}

local catalog = {}
for id = 1, CATALOG_SIZE do catalog[id] = true end
local function empty() return {} end
GM.Orders = {
    Generated = function() return 1 end,
    Catalog = function() return catalog end,
    ClearAcked = noop, ReserveSync = noop, MyUUID = noop, Underfunded = noop,
    Boards = empty, InboxCODs = empty, ReserveTotal = function() return 0 end,
}
GM.Writs = {ShopDirty = function() return false end}
GM.Groups = {db = {groups = {}}}
GM.db = {}

local after = GM.Time.After
local pending = {}
GM.Time.Coalesced = function(key, delay, fn)
    if pending[key] then return end
    pending[key] = true
    after(delay, function()
        pending[key] = nil
        fn()
    end)
end

function burst()
    for id = 1, 8 do fire_event("GET_ITEM_INFO_RECEIVED", id, true) end
    _NOW.t = _NOW.t + 0.25
    assert(run_due() == 1, "expected one Core item-info callback")
    _NOW.t = _NOW.t + 0.25
    run_due()
end

function bursts(count)
    for i = 1, count do burst() end
end

function startPicker()
    GM.View.Show("orders")
    mode._scripts.OnClick(mode)
    assert(#visiblePickerRows() > 0, "expected initial picker rows")
end
"""

RECOVERY = """
local function matchedName(id, expected)
    local rows = visiblePickerRows()
    assert(#rows == 1 and rows[1].itemID == id, "expected only item " .. id)
    local name = rows[1].name:GetText()
    assert(name == expected, "expected picker row name " .. expected .. ", got " .. name)
    return name
end
local nameReads = 0
local name = GM.ItemName
GM.ItemName = function(id)
    nameReads = nameReads + 1
    return name(id)
end
query:SetText("linen")
assert(#visiblePickerRows() == 0, "linen matched before its name was available")
GM.View.Hide("orders")
ITEM_DB[CATALOG_SIZE] = {name = "Linen Cloth"}
nameReads = 0
bursts(2)
local hiddenReads = nameReads
GM.View.Show("orders") -- no new burst on reopen
local reopened = matchedName(CATALOG_SIZE, "Linen Cloth")

mode._scripts.OnClick(mode) -- SEARCH picker uses the same name index
query:SetText("copper")
assert(#visiblePickerRows() == 0, "copper matched before its name was available")
ITEM_DB[CATALOG_SIZE - 1] = {name = "Copper Bar"}
burst()
local visible = matchedName(CATALOG_SIZE - 1, "Copper Bar")
return hiddenReads, reopened, visible
"""


def source(filename, ref):
    path = (ADDON / filename).as_posix()
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def picker(runtime, ref, size):
    lua = runtime.LuaRuntime()
    lua.execute(STUB.read_text(encoding="utf-8"))
    lua.execute("SlashCmdList = {}; print = function() end")
    lua.execute(source("Core/Codec.lua", ref), "GoblinMind", lua.globals().GM)
    lua.execute(source("Core/Core.lua", ref), "GoblinMind", lua.globals().GM)
    lua.globals().CATALOG_SIZE = size
    lua.execute(SETUP)
    for filename in ("Core/ViewMgr.lua", "Commerce/OrdersUI.lua"):
        lua.execute(source(filename, ref), "GoblinMind", lua.globals().GM)
    lua.globals().startPicker()
    return lua


def benchmark(runtime, ref, visibility):
    lua = picker(runtime, ref, 7441)
    lua.execute('query:SetText("no matching name")')
    if visibility == "hidden":
        lua.execute('GM.View.Hide("orders")')
    run = lua.globals().bursts
    run(10)
    samples = []
    for _ in range(9):
        start = perf_counter()
        run(40)
        samples.append((perf_counter() - start) * 1000 / 40)
    return statistics.median(samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="also test and benchmark a before git ref")
    args = parser.parse_args()
    ref = subprocess.check_output(
        ["git", "rev-parse", "--short", args.ref], cwd=ROOT, encoding="utf-8"
    ).strip() if args.ref else None
    print("Median ms/burst (7,441 unresolved items; 9 batches of 40 bursts, 8 events each)")
    print("| Runtime | View | " + (f"Before ({ref}) | " if ref else "") + "Working tree |")
    print("| --- | --- | " + ("---: | " if ref else "") + "---: |")
    checks = []
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT", luajit21)):
        refs = (ref, None) if ref else (None,)
        for revision in refs:
            reads, reopened, visible = picker(runtime, revision, 4).execute(RECOVERY)
            if revision is None:
                assert reads == 0, f"hidden bursts still read {reads} names on {name}"
            checks.append(f"{name} {revision or 'working tree'}: {reads} hidden name reads; "
                          f"reopen: {reopened}; visible burst: {visible}")
        for visibility in ("hidden", "visible"):
            results = [benchmark(runtime, revision, visibility) for revision in refs]
            print(f"| {name} | {visibility} | " + " | ".join(f"{ms:.4f}" for ms in results) + " |")
    print("\n".join(checks))


if __name__ == "__main__":
    main()
