#!/usr/bin/env python
"""Exercise Sniper's registered view and read the painted row names."""

from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addons/GoblinMind"
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")

SETUP = r'''
local function noop() end
local widgetMethods = {
	SetPoint = noop, SetSize = noop, EnableMouseWheel = noop,
	SetEnabled = noop, SetTextColor = noop, SetZebra = noop, Add = noop,
	SetControlEnabled = noop,
	SetControlText = function(self, text) self.text:SetText(text) end,
	SetAction = function(self, fn) self:SetScript("OnClick", fn) end,
	SetColorTexture = noop, SetAlpha = noop,
	SetText = function(self, text) self.value = text end,
	SetShown = function(self, shown) self.shown = shown end,
	Show = function(self) self.shown = true end,
	Hide = function(self) self.shown = false end,
	IsShown = function(self) return self.shown end,
	SetItem = function(self, item) self.item = item end,
}
local createFrame = CreateFrame
function CreateFrame(...)
	local frame = createFrame(...)
	frame.Hide = widgetMethods.Hide
	return setmetatable(frame, { __index = widgetMethods })
end

local rows = {}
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
	Window = function() return CreateFrame("Frame") end,
	Btn = function(_, _, _, click)
		local button = CreateFrame("Button")
		button.text = CreateFrame()
		button:SetScript("OnClick", click)
		return button
	end,
	Tip = noop, ScrollText = noop, HoverTint = noop, ModifiedClick = noop,
	NewAppearance = function(row, key)
		if key and row.appearanceKey ~= key then row.appearances = (row.appearances or 0) + 1 end
		row.appearanceKey = key
	end,
	XBtn = function() return CreateFrame("Button") end,
	ColumnRow = function(_, spec)
		local row = CreateFrame("Frame")
		row.name = CreateFrame()
		row.bg = CreateFrame()
		for _, col in ipairs(spec.cols) do row[col.key] = CreateFrame() end
		rows[#rows + 1] = row
		return row
	end,
}
GM.MakeFontString = function() return CreateFrame() end
GM.ui = {
	AttachRoot = function() return CreateFrame() end,
	Row = function() return CreateFrame() end,
	Text = function() return CreateFrame() end,
	Adopt = function(_, frame) return frame end,
}
GM.AH = { open = true, bookSubs = {} }
GM.MoneyShort = tostring
GM.ItemQuality, GM.LinkQuality, GM.QualityColor = noop, noop, noop
GM.Ctx = function(hit)
	if hit.itemID == 999 then error("unresolvable item") end
	return { name = hit.name }
end

local function hit(itemID, name, unit, tl)
	return { itemID = itemID, name = name, unit = unit, cap = 100, tl = tl }
end
return {
	seed = function()
		GM.Sniper.hits = {
			hit(123, "Ore", 10, 60),
			hit(123, "Ore", 11, 7200),
			hit(123, "Ore", 12, 7201),
			hit(123, "Ore", 13, 60),
			hit(124, "Cloth", 14, 60),
		}
		GM.Sniper.hits[4].done = true
		GM.View.Show("sniper")
	end,
	seedBadRow = function()
		GM.Sniper.hits = { hit(999, "Bad", 9, 60), hit(124, "Cloth", 14, 60) }
		GM.View.Show("sniper")
	end,
	repaint = function() fire_event("AUCTION_HOUSE_SHOW") end,
	dismiss = function()
		local button = rows[1].x
		button._scripts.OnClick(button)
	end,
	text = function(i)
		local row = rows[i]
		if row:IsShown() then return row.name.value:gsub("|r", ""), row.unit.value end
	end,
	appearances = function(i) return rows[i].appearances or 0 end,
}
'''


def make_view(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    view = lua.execute(SETUP)
    for module in ("ViewMgr", "Sniper", "SniperUI"):
        source = (ADDON / f"{module}.lua").read_text(encoding="utf-8")
        lua.execute(source, "GoblinMind", lua.globals().GM)
    return view


def badge_repaint(runtime):
    view = make_view(runtime)
    view.seed()
    snapshots = [view.text(1)]
    for _ in range(3):
        view.repaint()
        snapshots.append(view.text(1))
    assert snapshots == [("Ore ×2", "10")] * 4, f"row across paints: {snapshots}"
    assert view.text(2) == ("Cloth", "14")
    assert view.appearances(1) == view.appearances(2) == 1
    return "Ore ×2 on all four paints; Cloth has no badge"


def dismiss_siblings(runtime):
    view = make_view(runtime)
    view.seed()
    view.dismiss()
    assert view.text(1) == ("Ore", "11"), f"promoted row: {view.text(1)}"
    assert view.appearances(1) == 2, "the new representative should animate once"
    view.dismiss()
    assert view.text(1) == ("Cloth", "14"), f"remaining row: {view.text(1)}"
    assert view.appearances(1) == 2, "an already-present hit must not animate after moving"
    assert view.text(2) is None, "no Ore rows should remain"
    view.dismiss()
    assert view.text(1) is None, "the empty feed should hide the last row"
    return "dismissing promotes the next sibling without a badge, then empties the feed"


def isolate_bad_row(runtime):
    view = make_view(runtime)
    view.seedBadRow()
    assert view.text(1) is None, "the row with an item lookup error should be hidden"
    assert view.text(2) == ("Cloth", "14"), "the other row should still paint"
    return "an item lookup error hides only its own row"


if __name__ == "__main__":
    failures = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for check in (badge_repaint, dismiss_siblings, isolate_bad_row):
            try:
                result = check(runtime)
            except AssertionError as error:
                failures += 1
                print(f"{name} FAIL {check.__name__}: {error}")
            else:
                print(f"{name} PASS {check.__name__}: {result}")
    raise SystemExit(bool(failures))
