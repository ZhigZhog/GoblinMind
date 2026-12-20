#!/usr/bin/env python
"""Drive real guild bank tab painting on Lua 5.1 and LuaJIT.

Run `python brain/test_gbank_tab_icons.py [--ref <git-ref>]` to check the
working tree or GBankUI.lua at the given ref.
"""

import argparse
from pathlib import Path
import subprocess
import sys
import unittest

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
GBANK_UI = "addons/GoblinMind/Bank/GBankUI.lua"
WOW_STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21))

TABS = (
    ("Trade Goods", r"Interface\Icons\INV_Misc_Herb_11"),
    ("Supplies", r"Interface\Icons\INV_Potion_54"),
    ("Treasury", r"Interface\Icons\INV_Misc_Coin_01"),
)

SETUP = """
local function noop() end
local widget = {}
widget.__index = widget
for _, method in ipairs({
    "SetSize", "SetPoint", "SetWidth", "SetJustifyH", "SetWordWrap",
    "EnableMouseWheel", "SetScript",
}) do
    widget[method] = noop
end
local function Widget(parent)
    local frame = setmetatable({ parent = parent }, widget)
    return frame
end
function widget:CreateTexture() return Widget(self) end
function widget:GetParent() return self.parent end
function widget:SetShown(shown) self.shown = shown end
function widget:Show() self:SetShown(true) end
function widget:Hide() self:SetShown(false) end
function widget:SetText(text) self.label = text end
function widget:SetTextColor(r) self.color = r end
function widget:SetTexture(texture) self.texture = texture end
function widget:SetDesaturated(value) self.desaturated = value end

local buttons = {}
local createEventFrame = CreateFrame
function CreateFrame(kind, name, parent)
    if not parent then return createEventFrame(kind, name, parent) end
    return Widget(parent)
end

local layout = { Add = noop }
GM.ui = {
    AttachRoot = function() return layout end,
    Row = function() return layout end,
    Adopt = noop,
}
GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
    Panel = function(parent) return CreateFrame("Frame", nil, parent) end,
    RowButton = function(parent) return CreateFrame("Button", nil, parent) end,
    Button = function(parent)
        local b = Widget(parent)
        b.text = Widget(b)
        b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        b.SetControlSelected = function(self, selected)
            self.text:SetTextColor(GM.RGB(selected and "accent" or "textDim"))
        end
        return b
    end,
    -- TextRow stub mirroring the real contract: icon → row.icon,
    -- cols → row[key], act/lead → named row.* button children
    TextRow = function(parent, opts)
        opts = opts or {}
        local row = CreateFrame("Button", nil, parent)
        row.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
        if opts.icon then row.icon = Widget(row) end
        local store = row
        if opts.cells then store = {} row[opts.cells] = store end
        for _, col in ipairs(opts.cols or {}) do store[col.key] = Widget(row) end
        for _, key in ipairs({ "lead", "act" }) do
            local spec = opts[key]
            if spec then
                local b = Widget(row)
                b.text = Widget(b)
                b.SetAction = function(self, fn) self:SetScript("OnClick", fn) end
                row[spec.key or key] = b
            end
        end
        return row
    end,
    Window = function() return Widget() end,
    Btn = function(parent) return Widget(parent) end,
    Tip = function(frame, tip)
        frame.tip = tip
        if frame.icon then buttons[#buttons + 1] = frame end
    end,
    EnsureSwitchBtn = noop, Zebra = noop, HoverTint = noop,
    ModifiedClick = noop, ScrollText = noop,
}
GM.MakeFontString = Widget
GM.Panel = noop
GM.RGB = function(key) return key end
GM.Banking = { BagSlots = function() return {} end }
GM.FramePark = { Park = noop }
local view
GM.View.Register = function(_, def) view = def end

local tabs, active = {}, 2
GuildBankFrame = { IsShown = function() return true end }
GetCurrentGuildBankTab = function() return active end
GetNumGuildBankTabs = function() return #tabs end
GetNumGuildBankSlots = function() return 0 end
QueryGuildBankTab = noop

local function tabInfo(i)
    return tabs[i][1], tabs[i][2]
end

return function(data, current, apiAvailable, open)
    tabs, active = data, current
    GetGuildBankTabInfo = apiAvailable and tabInfo or nil
    if open then
        fire_event("GUILDBANKFRAME_OPENED")
    else
        view.Refresh(view.Data())
    end
    local painted = {}
    for _, button in ipairs(buttons) do
        local tooltip = button.tip()
        painted[#painted + 1] = {
            label = button.text.label, texture = button.icon.texture,
            desaturated = button.icon.desaturated, color = button.text.color,
            name = tooltip and tooltip[1],
        }
    end
    return painted
end
"""


def gbank_source(ref=None):
    if ref is None:
        return (ROOT / GBANK_UI).read_text(encoding="utf-8")
    return subprocess.check_output(
        ["git", "show", f"{ref}:{GBANK_UI}"], cwd=ROOT, encoding="utf-8"
    )


def make_view(runtime, source):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(WOW_STUB)
    draw = lua.execute(SETUP)
    lua.execute(source, "GoblinMind", lua.globals().GM)

    def paint(tabs=TABS, current=2, api_available=True, open=False):
        data = lua.table_from([lua.table_from(tab) for tab in tabs])
        buttons = draw(data, current, api_available, open)
        return [dict(buttons[i]) for i in range(1, len(buttons) + 1)]

    return paint


class GBankTabIcons(unittest.TestCase):
    source = None

    def test_open_paints_each_tab_texture(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                buttons = make_view(runtime, self.source or gbank_source())(open=True)
                self.assertEqual([b["label"] for b in buttons], ["1", "2", "3"])
                self.assertEqual([b["name"] for b in buttons], [tab[0] for tab in TABS])
                self.assertEqual([b["desaturated"] for b in buttons], [True, False, True])
                self.assertEqual([b["color"] for b in buttons], ["textDim", "accent", "textDim"])
                self.assertEqual([b.get("texture") for b in buttons], [tab[1] for tab in TABS])
                print(f"  {name}: tab textures painted", file=sys.stderr)

    def test_repaint_updates_existing_tab_textures(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                paint = make_view(runtime, self.source or gbank_source())
                paint(open=True)
                tabs = (TABS[1], TABS[2], TABS[0])
                buttons = paint(tabs, current=1)
                self.assertEqual([b["desaturated"] for b in buttons], [False, True, True])
                self.assertEqual([b.get("texture") for b in buttons], [tab[1] for tab in tabs])

    def test_open_without_tab_info_api_still_paints_numbers(self):
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                buttons = make_view(runtime, self.source or gbank_source())(
                    api_available=False, open=True
                )
                self.assertEqual([b["label"] for b in buttons], ["1", "2", "3"])
                self.assertEqual([b.get("texture") for b in buttons], [None, None, None])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="test GBankUI.lua at this git ref")
    args, rest = parser.parse_known_args()
    GBankTabIcons.source = gbank_source(args.ref)
    unittest.main(argv=[sys.argv[0], "-v", *rest])
