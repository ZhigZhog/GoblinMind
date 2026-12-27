#!/usr/bin/env python3
"""Sim tests for E3: Goblin gold inside EllesmereUI (one-shot sync + injected preset)."""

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
GoblinMindSettings = {}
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
        "Layout/Layout",
        "Text/Text",
        "Widgets/Backend",
        "Widgets/Panels",
        "Widgets/Controls",
        "Widgets/Overlays",
    ):
        lua.execute(source(f"addons/GoblinUI/{path}.lua", ref), name=f"@GoblinUI/{path}.lua")
    gm = lua.globals().GM
    gm.db = lua.globals().GoblinMindSettings
    for name in ("Core/Theme", "Core/EUI", "Core/GoblinUIHost", "Core/Time", "Core/Model", "Core/Widgets"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua", ref), "GoblinMind", gm, name=f"@{name}.lua")
    return lua, gm


SCENARIO_PRESET_LIFECYCLE = """
THEME_PRESETS = {
    Default  = { 0.35, 0.45, 0.65 },
    Crimson  = { 0.72, 0.14, 0.18 },
    Obsidian = { 0.05, 0.06, 0.08 },
    Midnight = { 0.09, 0.11, 0.22 },
}
THEME_ORDER = { "Default", "Crimson", "Obsidian", "Midnight" }
_THEME_BG_FILES = {
    Default  = "bg-default.tga",
    Crimson  = "bg-crimson.tga",
    Obsidian = "bg-obsidian.tga",
    Midnight = "bg-midnight.tga",
}

EllesmereUI = {
    GetAccentColor = function() return 0.35, 0.45, 0.65 end,
    GetDarkModeBg = function() return 0.05, 0.06, 0.08 end,
    GetDarkModeFill = function() return 0.12, 0.14, 0.18 end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("preset: registered at login", GM.EUI.PresetRegistered(), true)
check("preset: THEME_PRESETS populated", type(THEME_PRESETS["GoblinMind"]), "table")
check_near("preset: gold R", THEME_PRESETS["GoblinMind"][1], 225 / 255, 1e-6)
check_near("preset: gold G", THEME_PRESETS["GoblinMind"][2], 186 / 255, 1e-6)
check_near("preset: gold B", THEME_PRESETS["GoblinMind"][3], 0, 1e-6)
check("preset: appended to THEME_ORDER", THEME_ORDER[5], "GoblinMind")
check("preset: THEME_ORDER length 5", #THEME_ORDER, 5)
check("preset: bg file points to darkest EUI bg", _THEME_BG_FILES["GoblinMind"], "bg-obsidian.tga")
local darkName, darkBg = GM.EUI.DarkestPreset()
check("preset: DarkestPreset skips GoblinMind", darkName, "Obsidian")
check("preset: DarkestPreset bg", darkBg, "bg-obsidian.tga")

-- Idempotency: repeated RegisterPreset does not duplicate THEME_ORDER entry
check("preset: idempotent re-register", GM.EUI.RegisterPreset(), true)
check("preset: no duplicate in THEME_ORDER", #THEME_ORDER, 5)

-- Mutate THEME_ORDER around GoblinMind (add after, remove before) then unregister
THEME_ORDER[#THEME_ORDER + 1] = "CustomUser"
table.remove(THEME_ORDER, 2) -- remove "Crimson"
-- Now: Default, Obsidian, Midnight, GoblinMind, CustomUser
check("preset: unregister returns true", GM.EUI.UnregisterPreset(), true)
check("preset: PresetRegistered false after unregister", GM.EUI.PresetRegistered(), false)
check("preset: THEME_PRESETS cleaned", THEME_PRESETS["GoblinMind"], nil)
check("preset: _THEME_BG_FILES cleaned", _THEME_BG_FILES["GoblinMind"], nil)
check("preset: THEME_ORDER length 4 after unregister", #THEME_ORDER, 4)
check("preset: THEME_ORDER[1] intact", THEME_ORDER[1], "Default")
check("preset: THEME_ORDER[2] intact", THEME_ORDER[2], "Obsidian")
check("preset: THEME_ORDER[3] intact", THEME_ORDER[3], "Midnight")
check("preset: THEME_ORDER[4] intact", THEME_ORDER[4], "CustomUser")

-- Re-register after unregister appends cleanly
check("preset: re-register after unregister", GM.EUI.RegisterPreset(), true)
check("preset: THEME_ORDER length 5 again", #THEME_ORDER, 5)
check("preset: THEME_ORDER[5] is GoblinMind", THEME_ORDER[5], "GoblinMind")
"""


SCENARIO_PREF_GATING_AND_SYNC = """
THEME_PRESETS = {
    Slate    = { 0.20, 0.24, 0.28 },
    Obsidian = { 0.04, 0.05, 0.06 },
}
THEME_ORDER = { "Slate", "Obsidian" }
_THEME_BG_FILES = {
    Slate    = "bg-slate.tga",
    Obsidian = "bg-obsidian.tga",
}

local calls = {}
local curR, curG, curB = 0.20, 0.24, 0.28
local activeTheme = "Slate"
local refreshCb = nil

EllesmereUI = {
    GetAccentColor = function() return curR, curG, curB end,
    GetDarkModeBg = function() return 0.04, 0.05, 0.06 end,
    GetDarkModeFill = function() return 0.12, 0.14, 0.16 end,
    RegisterDarkModeRefresh = function(cb) refreshCb = cb end,
    SetActiveTheme = function(name)
        calls[#calls + 1] = { op = "theme", name = name }
        activeTheme = name
        -- Simulate EUI resetting accent to that preset's color when switching theme
        local p = THEME_PRESETS[name]
        if p then curR, curG, curB = p[1], p[2], p[3] end
    end,
    SetAccentColor = function(r, g, b)
        calls[#calls + 1] = { op = "accent", r = r, g = g, b = b }
        curR, curG, curB = r, g, b
        if refreshCb then refreshCb() end
    end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

-- Tier 1: one-shot sync activates OUR preset (gold + darkest backdrop
-- in one named entry), then enforces the Goblin gold accent
check("sync: returns true when enabled", GM.EUI.SyncToEUI(), true)
check("sync: two calls made", #calls, 2)
check("sync: SetActiveTheme called first", calls[1].op, "theme")
check("sync: GoblinMind preset activated", calls[1].name, "GoblinMind")
check("sync: SetAccentColor called second", calls[2].op, "accent")
check_near("sync: gold R passed", calls[2].r, 225 / 255, 1e-6)
check_near("sync: gold G passed", calls[2].g, 186 / 255, 1e-6)
check_near("sync: gold B passed", calls[2].b, 0, 1e-6)
check("sync: final activeTheme is GoblinMind", activeTheme, "GoblinMind")
check_near("sync: final accent is gold R", curR, 225 / 255, 1e-6)

-- Pref off: removes preset cleanly and gates SyncToEUI
GM.Model.SetPref("ellesmereTheme", false)
GM.EUI.Apply()
check("pref-off: preset removed from THEME_PRESETS", THEME_PRESETS["GoblinMind"], nil)
check("pref-off: preset removed from _THEME_BG_FILES", _THEME_BG_FILES["GoblinMind"], nil)
check("pref-off: preset removed from THEME_ORDER", #THEME_ORDER, 2)
check("pref-off: PresetRegistered is false", GM.EUI.PresetRegistered(), false)
check("pref-off: RegisterPreset blocked", GM.EUI.RegisterPreset(), false)

local beforeCalls = #calls
check("pref-off: SyncToEUI blocked", GM.EUI.SyncToEUI(), false)
check("pref-off: SyncToEUI makes no EUI calls", #calls, beforeCalls)

-- Pref back on: re-injects preset and re-enables SyncToEUI
GM.Model.SetPref("ellesmereTheme", true)
GM.EUI.Apply()
check("pref-on: preset restored", THEME_PRESETS["GoblinMind"] ~= nil, true)
check("pref-on: THEME_ORDER length 3", #THEME_ORDER, 3)
check("pref-on: SyncToEUI works again", GM.EUI.SyncToEUI(), true)
"""


SCENARIO_PREF_OFF_ON_RELOAD = """
GoblinMindSettings = { ellesmereTheme = false }
THEME_PRESETS = { Dark = { 0.05, 0.05, 0.05 } }
THEME_ORDER = { "Dark" }
_THEME_BG_FILES = { Dark = "bg-dark.tga" }

EllesmereUI = {
    GetAccentColor = function() return 0.2, 0.6, 0.9 end,
    SetAccentColor = function() error("should not be called") end,
    SetActiveTheme = function() error("should not be called") end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("reload pref-off: PresetRegistered false", GM.EUI.PresetRegistered(), false)
check("reload pref-off: THEME_PRESETS untouched", THEME_PRESETS["GoblinMind"], nil)
check("reload pref-off: THEME_ORDER untouched", #THEME_ORDER, 1)
check("reload pref-off: _THEME_BG_FILES untouched", _THEME_BG_FILES["GoblinMind"], nil)
check("reload pref-off: SyncToEUI false", GM.EUI.SyncToEUI(), false)
"""


SCENARIO_ABSENT = """
THEME_PRESETS = { Dark = { 0.05, 0.05, 0.05 } }
THEME_ORDER = { "Dark" }
_THEME_BG_FILES = { Dark = "bg-dark.tga" }

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("absent: PresetRegistered false", GM.EUI.PresetRegistered(), false)
check("absent: RegisterPreset false", GM.EUI.RegisterPreset(), false)
check("absent: SyncToEUI false", GM.EUI.SyncToEUI(), false)
check("absent: THEME_PRESETS untouched", THEME_PRESETS["GoblinMind"], nil)
check("absent: THEME_ORDER untouched", #THEME_ORDER, 1)
"""


SCENARIO_NAMED_RGB_AND_PCALL_SAFETY = """
-- 1. Named {r,g,b} preset entries
THEME_PRESETS = {
    Bright = { r = 0.8, g = 0.8, b = 0.8 },
    Void   = { r = 0.03, g = 0.03, b = 0.05 },
}
THEME_ORDER = { "Bright", "Void" }
_THEME_BG_FILES = {
    Bright = "bg-bright.tga",
    Void   = "bg-void.tga",
}

local accentCalls = 0
EllesmereUI = {
    GetAccentColor = function() return 0.5, 0.5, 0.5 end,
    SetActiveTheme = function() error("boom theme") end,
    SetAccentColor = function(r, g, b)
        accentCalls = accentCalls + 1
        check_near("pcall: accent R still passed after theme error", r, 225 / 255, 1e-6)
        check_near("pcall: accent G still passed after theme error", g, 186 / 255, 1e-6)
        check_near("pcall: accent B still passed after theme error", b, 0, 1e-6)
    end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("named: preset uses r key", type(THEME_PRESETS["GoblinMind"].r), "number")
check_near("named: gold r", THEME_PRESETS["GoblinMind"].r, 225 / 255, 1e-6)
check("named: bg file from darkest Void", _THEME_BG_FILES["GoblinMind"], "bg-void.tga")

-- SetActiveTheme throws, SetAccentColor still succeeds via pcall
check("pcall: SyncToEUI survives SetActiveTheme error", GM.EUI.SyncToEUI(), true)
check("pcall: SetAccentColor still ran", accentCalls, 1)

-- SetAccentColor throws -> caught by pcall, returns false
EllesmereUI.SetAccentColor = function() error("boom accent") end
check("pcall: SyncToEUI catches SetAccentColor error", GM.EUI.SyncToEUI(), false)

-- Missing SetActiveTheme -> SetAccentColor still succeeds
EllesmereUI.SetActiveTheme = nil
local called2 = false
EllesmereUI.SetAccentColor = function() called2 = true end
check("pcall: SyncToEUI works without SetActiveTheme", GM.EUI.SyncToEUI(), true)
check("pcall: SetAccentColor ran without SetActiveTheme", called2, true)

-- Atomic rollback when THEME_ORDER rejects writes
GM.EUI.UnregisterPreset()
THEME_ORDER = setmetatable({}, {
    __newindex = function() error("read-only order") end,
})
check("pcall: RegisterPreset catches read-only THEME_ORDER", GM.EUI.RegisterPreset(), false)
check("pcall: THEME_PRESETS rolled back on partial failure", THEME_PRESETS["GoblinMind"], nil)
check("pcall: _THEME_BG_FILES rolled back on partial failure", _THEME_BG_FILES["GoblinMind"], nil)
check("pcall: PresetRegistered false after failed register", GM.EUI.PresetRegistered(), false)
"""


SCENARIO_SETTINGS_BUTTON = """
-- Minimal stubs so System/Settings.lua can build and click ui.euiSync / ui.euiTheme
GM.View = GM.View or {
    Register = function() end,
    Keys = function() return {} end,
    IsShown = function() return false end,
    Refresh = function() end,
}
GM.Tooltip = GM.Tooltip or {
    CurrentPreset = function() return "simple" end,
    ApplyPreset = function() end,
    OptionEntries = function() return {} end,
    Rows = function() return {} end,
}
GM.Ticker = GM.Ticker or {
    DEF_W = 240, DEF_H = 24, DEF_FS = 11,
    Opts = function() return { w = 240, h = 24, fs = 11, alpha = 70, hover = 100, items = {} } end,
    Apply = function() end,
}
GM.Options = GM.Options or {
    For = function() return {} end,
    Tabs = function() return {} end,
    TuningValue = function() return 0 end,
}
GM.Prices = GM.Prices or { CustomSources = function() return {} end }
GM.L = GM.L or function(s) return s end
GM.ItemNameOr = GM.ItemNameOr or function(id) return tostring(id) end

THEME_PRESETS = { Dark = { 0.04, 0.04, 0.05 }, Light = { 0.6, 0.6, 0.6 } }
THEME_ORDER = { "Light", "Dark" }
_THEME_BG_FILES = { Dark = "bg-dark.tga", Light = "bg-light.tga" }

local syncCount = 0
local lastTheme, lastR, lastG, lastB = nil, nil, nil, nil
EllesmereUI = {
    GetAccentColor = function() return 0.3, 0.6, 0.9 end,
    GetDarkModeBg = function() return 0.04, 0.04, 0.05 end,
    GetDarkModeFill = function() return 0.12, 0.12, 0.15 end,
    SetActiveTheme = function(t) lastTheme = t end,
    SetAccentColor = function(r, g, b)
        syncCount = syncCount + 1
        lastR, lastG, lastB = r, g, b
    end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

GM.Settings.Show()
local ui = nil
local idx = 1
while true do
    local name, val = debug.getupvalue(GM.Settings.Refresh, idx)
    if not name then break end
    if name == "ui" then ui = val break end
    idx = idx + 1
end
check("settings: ui table found", type(ui), "table")
check("settings: euiSync button exists", ui.euiSync ~= nil, true)
check("settings: euiSync shown when enabled", ui.euiSync:IsShown(), true)

-- Click the one-shot sync button
ui.euiSync:Click()
check("settings: click called SetAccentColor", syncCount, 1)
check("settings: click selected GoblinMind preset", lastTheme, "GoblinMind")
check_near("settings: click passed gold R", lastR, 225 / 255, 1e-6)
check_near("settings: click passed gold G", lastG, 186 / 255, 1e-6)
check_near("settings: click passed gold B", lastB, 0, 1e-6)

-- Uncheck euiTheme -> hides euiSync and removes preset
ui.euiTheme:SetChecked(false)
ui.euiTheme:Click()
check("settings: uncheck hides euiSync", ui.euiSync:IsShown(), false)
check("settings: uncheck removes preset", THEME_PRESETS["GoblinMind"], nil)
check("settings: uncheck cleans THEME_ORDER", #THEME_ORDER, 2)

-- Re-check euiTheme -> shows euiSync and restores preset
ui.euiTheme:SetChecked(true)
ui.euiTheme:Click()
check("settings: recheck shows euiSync", ui.euiSync:IsShown(), true)
check("settings: recheck restores preset", THEME_PRESETS["GoblinMind"] ~= nil, true)
check("settings: recheck restores THEME_ORDER", #THEME_ORDER, 3)
"""


SCENARIO_DARK_BACKDROP_VS_ACCENT = """
-- Stock-like EllesmereUI presets where THEME_PRESETS holds accent colors:
-- "Dark" has a brighter accent than "Midnight", yet "Dark" is the darker backdrop.
THEME_PRESETS = {
    Default  = { 0.35, 0.55, 0.85 },
    Midnight = { 0.12, 0.16, 0.45 },
    Dark     = { 0.70, 0.72, 0.75 },
}
THEME_ORDER = { "Default", "Midnight", "Dark" }
_THEME_BG_FILES = {
    Default  = "bg-default.tga",
    Midnight = "bg-midnight.tga",
    Dark     = "bg-dark.tga",
}
local pickedTheme = nil
EllesmereUI = {
    GetAccentColor = function() return 0.35, 0.55, 0.85 end,
    SetActiveTheme = function(t) pickedTheme = t end,
    SetAccentColor = function() end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

local name, bg = GM.EUI.DarkestPreset()
check("backdrop: Dark beats Midnight despite brighter accent", name, "Dark")
check("backdrop: GoblinMind bg uses Dark artwork", _THEME_BG_FILES["GoblinMind"], "bg-dark.tga")
check("backdrop: SyncToEUI picks GoblinMind", GM.EUI.SyncToEUI(), true)
check("backdrop: SetActiveTheme received GoblinMind", pickedTheme, "GoblinMind")
"""


SCENARIO_SYNC_REPAINTS_WITHOUT_CALLBACK = """
-- SetAccentColor does NOT notify RegisterDarkModeRefresh: SyncToEUI must still
-- repaint GoblinMind immediately so GM.C.accent reflects Goblin gold.
THEME_PRESETS = { Dark = { 0.70, 0.72, 0.75 } }
THEME_ORDER = { "Dark" }
_THEME_BG_FILES = { Dark = "bg-dark.tga" }

local curR, curG, curB = 0.20, 0.60, 0.90
EllesmereUI = {
    GetAccentColor = function() return curR, curG, curB end,
    GetDarkModeBg = function() return 0.04, 0.05, 0.06 end,
    GetDarkModeFill = function() return 0.12, 0.14, 0.16 end,
    RegisterDarkModeRefresh = function() end,
    SetActiveTheme = function() end,
    SetAccentColor = function(r, g, b)
        curR, curG, curB = r, g, b
        -- Intentionally do NOT invoke any dark-mode refresh callback
    end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

local beforeAccent = GM.C.accent
check("repaint: initial accent is EUI blue, not gold", beforeAccent ~= "e1ba00", true)
check("repaint: SyncToEUI returns true", GM.EUI.SyncToEUI(), true)
check("repaint: GM.C.accent updated to Goblin gold immediately", GM.C.accent, "e1ba00")
"""


SCENARIO_OPTOUT_WITH_GOBLINMIND_ACTIVE = """
-- If the player opted out while GoblinMind was selected in EllesmereUI,
-- UnregisterPreset switches EUI to the darkest fallback theme before deleting
-- the preset (and handles a re-entrant refresh callback cleanly).
THEME_PRESETS = {
    Default = { 0.35, 0.55, 0.85 },
    Dark    = { 0.70, 0.72, 0.75 },
}
THEME_ORDER = { "Default", "Dark" }
_THEME_BG_FILES = {
    Default = "bg-default.tga",
    Dark    = "bg-dark.tga",
}

local activeTheme = "Default"
local refreshCb = nil
local setCalls = {}
EllesmereUI = {
    GetAccentColor = function() return 0.35, 0.55, 0.85 end,
    GetActiveTheme = function() return activeTheme end,
    RegisterDarkModeRefresh = function(cb) refreshCb = cb end,
    SetActiveTheme = function(name)
        -- Verify GoblinMind preset is still present when switching away
        setCalls[#setCalls + 1] = { name = name, presetStillPresent = THEME_PRESETS["GoblinMind"] ~= nil }
        activeTheme = name
        if refreshCb then refreshCb() end
    end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

-- User selects GoblinMind in EllesmereUI, then opts out in GoblinMind Settings
activeTheme = "GoblinMind"
GM.Model.SetPref("ellesmereTheme", false)
GM.EUI.Apply()

check("optout-active: SetActiveTheme called once", #setCalls, 1)
check("optout-active: switched to Dark fallback", activeTheme, "Dark")
check("optout-active: preset still present during switch", setCalls[1].presetStillPresent, true)
check("optout-active: THEME_PRESETS cleaned after switch", THEME_PRESETS["GoblinMind"], nil)
check("optout-active: THEME_ORDER cleaned after switch", #THEME_ORDER, 2)
check("optout-active: _THEME_BG_FILES cleaned after switch", _THEME_BG_FILES["GoblinMind"], nil)
"""


def run_scenario(runtime, label, name, code, ref=None, pre_lua="", extra_modules=()):
    lua, gm = make_env(runtime, ref=ref, pre_lua=pre_lua)
    for mod in extra_modules:
        lua.execute(source(f"addons/GoblinMind/{mod}.lua", ref), "GoblinMind", gm, name=f"@{mod}.lua")
    failures = []
    passed = [0]

    def check(desc, got, expected):
        if got != expected:
            failures.append(f"[{label}/{name}] {desc}: got {got!r}, expected {expected!r}")
        else:
            passed[0] += 1

    def check_near(desc, got, expected, tol=1e-6):
        if got is None or abs(got - expected) > tol:
            failures.append(f"[{label}/{name}] {desc}: got {got!r}, expected {expected!r} (±{tol})")
        else:
            passed[0] += 1

    lua.globals().check = check
    lua.globals().check_near = check_near
    lua.execute(code)
    return passed[0], failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default=None)
    args = ap.parse_args()

    all_failures = []
    for label, rt in (("Lua 5.1", lua51.LuaRuntime), ("LuaJIT 2.1", luajit21.LuaRuntime)):
        total = 0
        for sname, scode, pre, mods in (
            ("preset_lifecycle", SCENARIO_PRESET_LIFECYCLE, "", ()),
            ("pref_gating_and_sync", SCENARIO_PREF_GATING_AND_SYNC, "", ()),
            ("pref_off_on_reload", SCENARIO_PREF_OFF_ON_RELOAD, "GoblinMindSettings = { ellesmereTheme = false }", ()),
            ("absent", SCENARIO_ABSENT, "", ()),
            ("named_rgb_and_pcall_safety", SCENARIO_NAMED_RGB_AND_PCALL_SAFETY, "", ()),
            ("dark_backdrop_vs_accent", SCENARIO_DARK_BACKDROP_VS_ACCENT, "", ()),
            ("sync_repaints_without_callback", SCENARIO_SYNC_REPAINTS_WITHOUT_CALLBACK, "", ()),
            ("optout_with_goblinmind_active", SCENARIO_OPTOUT_WITH_GOBLINMIND_ACTIVE, "", ()),
            ("settings_button", SCENARIO_SETTINGS_BUTTON, "", ("System/Settings",)),
        ):
            p, fails = run_scenario(rt, label, sname, scode, ref=args.ref, pre_lua=pre, extra_modules=mods)
            total += p
            all_failures.extend(fails)
        print(f"{label}: {total} checks passed")

    if all_failures:
        for f in all_failures:
            print("FAIL:", f)
        raise SystemExit(1)
    print("OK: test_eui_gold")


if __name__ == "__main__":
    main()
