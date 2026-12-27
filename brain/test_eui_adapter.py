#!/usr/bin/env python3
"""Sim tests for Core/EUI.lua (EllesmereUI adapter, theme adoption, fonts/LSM)."""

import argparse
import subprocess
from pathlib import Path

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parents[1]


def source(path, ref=None):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


BASE_LOADER = """
local origCF = CreateFrame
function CreateFrame(...)
    local f = origCF(...)
    local mt = getmetatable(f).__index
    for _, name in ipairs({"SetJustifyV", "SetMaxLines", "SetMultiLine",
        "SetScrollChild", "SetVerticalScroll"}) do
        mt[name] = mt[name] or function() end
    end
    mt.SetChecked = mt.SetChecked or function(self, v) self._checked = not not v end
    mt.GetChecked = mt.GetChecked or function(self) return not not self._checked end
    mt.GetStringHeight = mt.GetStringHeight or function(self) return self.fontSize or 10 end
    mt.GetRight = mt.GetRight or function(self) return self:GetWidth() end
    return f
end
function GetLocale() return "enUS" end
"""


def make_env(runtime, ref=None, pre_lua=""):
    lua = runtime()
    for name in ("wow_stub.lua", "ui_frames.lua"):
        lua.execute(source(f"brain/sim/{name}", ref))
    lua.execute(BASE_LOADER)
    if pre_lua:
        lua.execute(pre_lua)
    for path in (
        "Libs/LibStub",
        "Core/Core",
        "Core/Theme",
        "Text/Text",
        "Widgets/Backend",
    ):
        lua.execute(source(f"addons/GoblinUI/{path}.lua", ref), name=f"@GoblinUI/{path}.lua")
    gm = lua.globals().GM
    for name in ("Core/Theme", "Core/EUI", "Core/GoblinUIHost", "Core/Time", "Core/Model", "Core/Widgets"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua", ref), "GoblinMind", gm, name=f"@{name}.lua")
    return lua, gm


SCENARIO_ABSENT = """
local loadAddOnCalls = 0
LoadAddOn = function() loadAddOnCalls = loadAddOnCalls + 1 end
C_AddOns = { LoadAddOn = function() loadAddOnCalls = loadAddOnCalls + 1 end }

local origAccent = GM.C.accent
local origFont = GM.FONT
local origTheme = GM.ui.themeId

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("absent: Detected() is false", GM.EUI.Detected(), false)
check("absent: Enabled() is false", GM.EUI.Enabled(), false)
check("absent: Apply() returns false", GM.EUI.Apply(), false)
check("absent: never calls LoadAddOn", loadAddOnCalls, 0)
check("absent: GM.C.accent unchanged", GM.C.accent, origAccent)
check("absent: GM.FONT unchanged", GM.FONT, origFont)
check("absent: GoblinUI theme unchanged", GM.ui.themeId, origTheme)
"""


SCENARIO_DETECT_AND_SYNC = """
-- Stub LibSharedMedia-3.0
local lsmCalls = {}
local lsm = LibStub:NewLibrary("LibSharedMedia-3.0", 1)
function lsm:Register(mediatype, key, data)
    lsmCalls[#lsmCalls + 1] = { mediatype = mediatype, key = key, data = data }
    return true
end

-- Stub open/closed views to verify repaint poke
local refreshed = {}
GM.View = {
    Keys = function() return { "openWin", "closedWin" } end,
    IsShown = function(k) return k == "openWin" end,
    Refresh = function(k) refreshed[k] = (refreshed[k] or 0) + 1 end,
}

-- Create an existing FontString, static accent Button, and HoverTint row before EUI applies
local host = CreateFrame("Frame", nil, UIParent)
local fs = GM.MakeFontString(host, GM.FONT, 11, "text")
local expBtn = GM.Widgets.Button(host, { w = 90, h = 22, size = 10, textColor = "contLowest", fill = "accent", label = "EXPORT" })
local stockBtnR = expBtn._gmBg.color[1]
-- Button whose label color was overridden after creation (e.g. CraftingUI qplanBtn)
local qplan = GM.Widgets.ActionBtn(host, "Add craftable steps", 175)
GM.Panel(qplan, "accent")
local darkR, darkG, darkB = GM.RGB("contLowest")
qplan.text:SetTextColor(darkR, darkG, darkB)
-- Custom color swatch (e.g. Gather overlay / Ledger char swatch)
local swatch = GM.Widgets.RowButton(host, { w = 16, h = 16, fill = "contHigh" })
swatch._gmCustomBg = true
swatch._gmBg:SetColorTexture(0.91, 0.22, 0.33)
local row1 = CreateFrame("Button", nil, host)
GM.Widgets.HoverTint(row1)
local stockHoverR = row1.hl.color[1]

local refreshCb = nil
local curAccent = { 0.05, 0.10, 0.35 } -- low-contrast dark navy
local curBg = { 0.05, 0.06, 0.10 }
local curFill = { 0.14, 0.16, 0.24 }
local curFont = "Interface\\\\AddOns\\\\EllesmereUI\\\\Media\\\\Inter.ttf"
local curTheme = "EllesmereUI"
local THEME_PRESETS = {
	EllesmereUI = { r = 0.05, g = 0.82, b = 0.62 }, -- teal
	Horde       = { r = 1.00, g = 0.35, b = 0.12 }, -- orange
}

EllesmereUI = {
    GetAccentColor = function() return curAccent[1], curAccent[2], curAccent[3] end,
    GetDarkModeBg = function() return curBg[1], curBg[2], curBg[3] end,
    GetDarkModeFill = function() return curFill[1], curFill[2], curFill[3] end,
    DarkenColor = function(r, g, b, f) return r * (f or 0.45), g * (f or 0.45), b * (f or 0.45) end,
    CurrentFontPath = function() return curFont end,
    RegisterDarkModeRefresh = function(fn) refreshCb = fn end,
    GetActiveTheme = function() return curTheme end,
    ResolveThemeColor = function(name)
        local p = THEME_PRESETS[name]
        if p then return p.r, p.g, p.b end
        return 0.8, 0.8, 0.8
    end,
    _accentElements = { _idx = {} },
}

local stockPos, stockErr, stockWarn = GM.C.pos, GM.C.err, GM.C.warn
local stockAlliance, stockHorde, stockSecondary = GM.C.alliance, GM.C.horde, GM.C.secondary
local stockAccent = GM.C.accent
local stockFont = GM.FONT

-- Stock fill luminances: adoption may recast hue but must never
-- brighten a surface past its stock value (the washout guard).
local function hexlum(hex)
	local r = tonumber(hex:sub(1, 2), 16) / 255
	local g = tonumber(hex:sub(3, 4), 16) / 255
	local b = tonumber(hex:sub(5, 6), 16) / 255
	local function lin(c)
		if c <= 0.04045 then return c / 12.92 end
		return ((c + 0.055) / 1.055) ^ 2.4
	end
	return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
end
local stockFillLum = {}
for _, k in ipairs({ "surface", "surfaceVariant", "contLowest",
	"contLow", "contMedium", "contHigh", "contHighest" }) do
	stockFillLum[k] = hexlum(GM.C[k])
end

-- Late-loading EUI on ADDON_LOADED
fire_event("ADDON_LOADED", "EllesmereUI")

check("detected after ADDON_LOADED", GM.EUI.Detected(), true)
check("enabled by default when detected", GM.EUI.Enabled(), true)
check("GoblinUI theme switched to ellesmere", GM.ui.themeId, "ellesmere")
check("GM.ui:Hex matches GM.C.accent", GM.ui:Hex("accent"), GM.C.accent)
check("accent changed from stock gold", GM.C.accent ~= stockAccent, true)
-- Raw dark navy #0d1a59 would fail 4.5:1; must be clamped/lightened
check("low-contrast navy was clamped", GM.C.accent ~= "0d1a59", true)
check("semantic pos preserved", GM.C.pos, stockPos)
check("semantic err preserved", GM.C.err, stockErr)
check("semantic warn preserved", GM.C.warn, stockWarn)
check("semantic alliance preserved", GM.C.alliance, stockAlliance)
check("semantic horde preserved", GM.C.horde, stockHorde)
check("semantic secondary preserved", GM.C.secondary, stockSecondary)
check("font adopted from CurrentFontPath", GM.FONT, curFont)
check("existing fontstring updated by FixupFonts", fs.font, curFont)
check("LSM registered GoblinMind Montserrat", #lsmCalls, 1)
check("LSM key name", lsmCalls[1].key, "GoblinMind Montserrat")
check("LSM mediatype", lsmCalls[1].mediatype, "font")
check("LSM path is vendored Montserrat", lsmCalls[1].data, stockFont)
check("RegisterDarkModeRefresh hooked", type(refreshCb), "function")
check("open view repainted", (refreshed.openWin or 0) >= 1, true)
check("closed view not repainted", refreshed.closedWin or 0, 0)

-- Existing hover row and static accent button recolored on apply
local euiHoverR = row1.hl.color[1]
check("existing HoverTint recolored on apply", euiHoverR ~= stockHoverR, true)
local euiBtnR = expBtn._gmBg.color[1]
check("existing static button recolored on apply", math.abs(euiBtnR - stockBtnR) > 0.01, true)
check("overridden button label color not clobbered by RepaintTheme",
    math.abs(qplan.text.color[1] - darkR) < 0.001, true)
check("custom swatch _gmBg preserved across RepaintTheme",
    math.abs(swatch._gmBg.color[1] - 0.91) < 0.001, true)

-- Adopted fills: recolored but never brighter than stock (washout guard)
for k, l in pairs(stockFillLum) do
	check("fill " .. k .. " not brighter than stock",
	    hexlum(GM.C[k]) <= l + 0.001, true)
end

-- Label created while EUI shares one font path restores to Regular, not SemiBold
local euiLabel = GM.MakeFontString(host, GM.FONT, 11, "text")

-- Runtime flip via RegisterDarkModeRefresh — fills follow the THEME
-- color now, so flip the theme too (accent-only flips don't move fills)
curAccent = { 0.20, 0.90, 0.40 }
curBg = { 0.08, 0.04, 0.04 }
curFill = { 0.22, 0.10, 0.10 }
curTheme = "Horde"
curFont = nil -- nil degrades back to vendored Montserrat
local prevOpenCount = refreshed.openWin
refreshCb()

check("runtime flip updated accent", GM.C.accent == GM.ui:Hex("accent"), true)
check("runtime flip fell back to vendored Montserrat on nil font", GM.FONT, stockFont)
check("runtime flip poked open view again", refreshed.openWin > prevOpenCount, true)
local row2 = CreateFrame("Button", nil, host)
GM.Widgets.HoverTint(row2)
check("new HoverTint uses refreshed contHighest",
    math.abs(row2.hl.color[1] - row1.hl.color[1]) < 0.001, true)
check("hover color actually changed on dark-mode flip",
    math.abs(row2.hl.color[1] - euiHoverR) > 0.01, true)

-- Live theme pick: our _accentElements callback re-applies the palette
-- and fills recast toward the newly resolved theme color
check("callback registered in _accentElements",
    #EllesmereUI._accentElements >= 1, true)
local prevFill = GM.C.contHighest
curTheme = "EllesmereUI"
EllesmereUI._accentElements[1].fn()
check("theme pick recast contHighest", GM.C.contHighest ~= prevFill, true)
for k, l in pairs(stockFillLum) do
	check("post-theme fill " .. k .. " still <= stock",
	    hexlum(GM.C[k]) <= l + 0.001, true)
end

-- Opting out via ellesmereTheme pref restores exact stock Goblin gold
GM.Model.SetPref("ellesmereTheme", false)
check("Enabled() false after pref=false", GM.EUI.Enabled(), false)
GM.EUI.Apply()
check("opt-out restores stock accent", GM.C.accent, stockAccent)
check("opt-out restores stock font", GM.FONT, stockFont)
check("opt-out restores EUI-created regular label to Montserrat Regular", euiLabel.font, stockFont)
check("opt-out restores goblinmind theme", GM.ui.themeId, "goblinmind")
check("opt-out restores stock hover color",
    math.abs(row1.hl.color[1] - stockHoverR) < 0.001, true)
check("opt-out restores static button fill",
    math.abs(expBtn._gmBg.color[1] - stockBtnR) < 0.001, true)

-- PLAYER_LOGIN respects pref=false and stays on stock
fire_event("PLAYER_LOGIN")
check("PLAYER_LOGIN respects opt-out pref", GM.C.accent, stockAccent)

-- Opting back in re-applies EUI
GM.Model.SetPref("ellesmereTheme", true)
GM.EUI.Apply()
check("opt-in re-applies ellesmere theme", GM.ui.themeId, "ellesmere")
"""


SCENARIO_BROKEN_EUI = """
-- Every EUI API method throws or returns garbage — adapter must degrade silently
EllesmereUI = {
    GetAccentColor = function() error("boom accent") end,
    GetDarkModeBg = function() error("boom bg") end,
    GetDarkModeFill = function() return "not", "a", "number" end,
    DarkenColor = function() error("boom darken") end,
    CurrentFontPath = function() error("boom font") end,
    RegisterDarkModeRefresh = function() error("boom hook") end,
}

local stockAccent = GM.C.accent
local stockFont = GM.FONT
fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("broken EUI: Apply still succeeds safely", GM.EUI.Detected(), true)
check("broken EUI: accent falls back to stock", GM.C.accent, stockAccent)
check("broken EUI: font falls back to vendored Montserrat", GM.FONT, stockFont)
"""


SCENARIO_SAVED_OPTOUT_BEFORE_CORE_DB = """
-- EUI.lua registers ADDON_LOADED before Core/Core.lua assigns GM.db.
-- With EllesmereUI already loaded and saved ellesmereTheme = false in
-- GoblinMindSettings, ADDON_LOADED("GoblinMind") must not transiently
-- apply the ellesmere theme while GM.db is still nil.
EllesmereUI = {
    GetAccentColor = function() return 0.20, 0.80, 0.90 end,
    GetDarkModeBg = function() return 0.05, 0.06, 0.10 end,
    GetDarkModeFill = function() return 0.14, 0.16, 0.24 end,
    DarkenColor = function(r, g, b, f) return r * (f or 0.45), g * (f or 0.45), b * (f or 0.45) end,
    CurrentFontPath = function() return "Interface\\\\AddOns\\\\EllesmereUI\\\\Media\\\\Inter.ttf" end,
    RegisterDarkModeRefresh = function() end,
}

GoblinMindSettings = { ellesmereTheme = false }
GM.db = nil

local stockAccent = GM.C.accent
local stockFont = GM.FONT
local setThemeCalls = {}
local origSetTheme = GM.ui.SetTheme
function GM.ui:SetTheme(id)
    setThemeCalls[#setThemeCalls + 1] = id
    return origSetTheme(self, id)
end

fire_event("ADDON_LOADED", "GoblinMind")

check("early opt-out: Detected() is true", GM.EUI.Detected(), true)
check("early opt-out: Enabled() is false while GM.db is nil", GM.EUI.Enabled(), false)
check("early opt-out: theme stayed goblinmind", GM.ui.themeId, "goblinmind")
check("early opt-out: no transient SetTheme call", #setThemeCalls, 0)
check("early opt-out: accent stayed stock", GM.C.accent, stockAccent)
check("early opt-out: font stayed stock", GM.FONT, stockFont)

-- Core/Core.lua then binds GM.db and PLAYER_LOGIN fires
GM.db = GoblinMindSettings
fire_event("PLAYER_LOGIN")
check("early opt-out: still goblinmind after PLAYER_LOGIN", GM.ui.themeId, "goblinmind")
check("early opt-out: still stock accent after PLAYER_LOGIN", GM.C.accent, stockAccent)
"""


SCENARIO_ALL_BLACK_CONTRAST = """
local function hexToLum(hex)
    local r = tonumber(string.sub(hex, 1, 2), 16) / 255
    local g = tonumber(string.sub(hex, 3, 4), 16) / 255
    local b = tonumber(string.sub(hex, 5, 6), 16) / 255
    local function lin(c)
        if c <= 0.04045 then return c / 12.92 end
        return ((c + 0.055) / 1.055) ^ 2.4
    end
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
end

local function contrast(h1, h2)
    local l1, l2 = hexToLum(h1), hexToLum(h2)
    if l1 > l2 then l1, l2 = l2, l1 end
    return (l2 + 0.05) / (l1 + 0.05)
end

local curAccent = { 0, 0, 0 }
EllesmereUI = {
    GetAccentColor = function() return curAccent[1], curAccent[2], curAccent[3] end,
    GetDarkModeBg = function() return 0, 0, 0 end,
    GetDarkModeFill = function() return 0, 0, 0 end,
    DarkenColor = function(r, g, b, f) return r * (f or 0.45), g * (f or 0.45), b * (f or 0.45) end,
    CurrentFontPath = function() return nil end,
    RegisterDarkModeRefresh = function() end,
}

local pal = GM.EUI.Palette()
for _, key in ipairs({
    "surface", "surfaceVariant", "contLowest", "contLow",
    "contMedium", "contHigh", "contHighest",
}) do
    local c = contrast(pal.accent, pal[key])
    check("all-black: accent vs " .. key .. " >= 4.5", c >= 4.5, true)
end
local darkRatio = contrast(pal.accent, pal.accentDark)
check("all-black: accent vs accentDark >= 4.5", darkRatio >= 4.5, true)

-- Also verify a near-black colored accent on all-black surfaces
curAccent = { 0, 0, 0.2 }
local palBlue = GM.EUI.Palette()
local blueDarkRatio = contrast(palBlue.accent, palBlue.accentDark)
check("dark-blue on black: accent vs accentDark >= 4.5", blueDarkRatio >= 4.5, true)
"""


def run(label, runtime, ref):
    failures = []

    def check(name, actual, expected):
        ok = actual == expected
        if not ok:
            failures.append(name)
        print(
            f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual!r}"
            + ("" if ok else f" (expected {expected!r})")
        )

    for scenario in (
        SCENARIO_ABSENT,
        SCENARIO_DETECT_AND_SYNC,
        SCENARIO_BROKEN_EUI,
        SCENARIO_SAVED_OPTOUT_BEFORE_CORE_DB,
        SCENARIO_ALL_BLACK_CONTRAST,
    ):
        lua, _ = make_env(runtime, ref)
        lua.globals().check = check
        lua.execute(scenario)

    return not failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args = parser.parse_args()
    results = (
        run("Lua 5.1", lua51.LuaRuntime, args.ref),
        run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref),
    )
    raise SystemExit(0 if all(results) else 1)
