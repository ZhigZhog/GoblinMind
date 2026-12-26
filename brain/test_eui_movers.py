#!/usr/bin/env python3
"""Sim tests for E2: EllesmereUI unlock-mode movers and window position persistence."""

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
        "Text/Text",
        "Widgets/Backend",
    ):
        lua.execute(source(f"addons/GoblinUI/{path}.lua", ref), name=f"@GoblinUI/{path}.lua")
    gm = lua.globals().GM
    gm.db = lua.globals().GoblinMindSettings
    for name in ("Core/Theme", "Core/EUI", "Core/GoblinUIHost", "Core/Time", "Core/Model", "Core/Widgets"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua", ref), "GoblinMind", gm, name=f"@{name}.lua")
    return lua, gm


STUB_WINDOWS = """
local function makeStubMod(modName, frameName, x, y)
    local built = nil
    GM[modName] = {
        GetFrame = function()
            if not built then
                built = GM.Widgets.Window({
                    name = frameName, title = frameName,
                    w = 500, h = 400, x = x or 0, y = y or 0,
                })
            end
            return built
        end,
    }
end
makeStubMod("AHUI",       "GoblinMindAH",        -40, -10)
makeStubMod("PlanQueue",  "GoblinMindPlanFrame",   0,   0)
makeStubMod("CraftingUI", "GoblinMindCrafts",      0,   0)
makeStubMod("OrdersUI",   "GoblinMindOrders",      0,   0)
makeStubMod("MailUI",     "GoblinMindMail",      -80, -20)
makeStubMod("Overview",   "GoblinMindOverview",   60,  20)
"""


SCENARIO_UNLOCK_MOVERS = STUB_WINDOWS + """
local regElements, regFolder = nil, nil
local unregistered = {}
local listenerOwner, listenerFn = nil, nil

EllesmereUI = {
    GetAccentColor = function() return 0.9, 0.7, 0.1 end,
    GetDarkModeBg = function() return 0.05, 0.06, 0.08 end,
    GetDarkModeFill = function() return 0.12, 0.14, 0.18 end,
    RegisterUnlockElements = function(elems, folder)
        regElements = elems
        regFolder = folder
    end,
    UnregisterUnlockElement = function(key)
        unregistered[#unregistered + 1] = key
    end,
    RegisterUnlockModeListener = function(owner, fn)
        listenerOwner = owner
        listenerFn = fn
    end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("registered folder is GoblinMind", regFolder, "GoblinMind")
check("registered 6 unlock elements", regElements and #regElements or 0, 6)
check("unlock mode listener owner", listenerOwner, "GoblinMind")
check("unlock mode listener is function", type(listenerFn), "function")

local byKey = {}
for _, el in ipairs(regElements) do
    byKey[el.key] = el
end

for _, k in ipairs({
    "GoblinMindAH", "GoblinMindPlanFrame", "GoblinMindCrafts",
    "GoblinMindOrders", "GoblinMindMail", "GoblinMindOverview",
}) do
    local el = byKey[k]
    check("element exists: " .. k, el ~= nil, true)
    check("element has label: " .. k, type(el.label) == "string" and #el.label > 0, true)
    local f = el.getFrame()
    check("getFrame returns frame: " .. k, f ~= nil and f.name == k, true)
end

-- Arity tolerance on savePosition (4-arg, 6-arg forms, table, invalid)
local ah = byKey["GoblinMindAH"]
check("loadPosition initially nil", ah.loadPosition(), nil)

-- 4-arg form: (point, relPoint, x, y)
check("savePosition 4-arg returns true", ah.savePosition("TOPLEFT", "BOTTOMLEFT", 120, 480), true)
local p = ah.loadPosition()
check("4-arg point", p.point, "TOPLEFT")
check("4-arg relPoint", p.relPoint, "BOTTOMLEFT")
check("4-arg x", p.x, 120)
check("4-arg y", p.y, 480)

-- Mutating returned loadPosition copy must not mutate SavedVariables
p.x = 9999
check("loadPosition returns defensive copy", ah.loadPosition().x, 120)

-- 6-arg form A: (point, relPoint, x, y, scale, extra)
check("savePosition 6-arg (trailing scale)", ah.savePosition("BOTTOMRIGHT", "BOTTOMRIGHT", -40, 60, 1.0, "HIGH"), true)
p = ah.loadPosition()
check("6-arg A point", p.point, "BOTTOMRIGHT")
check("6-arg A x", p.x, -40)
check("6-arg A y", p.y, 60)

-- 6-arg form B: (point, relTo, relPoint, x, y, scale)
check("savePosition 6-arg (with relTo)", ah.savePosition("CENTER", UIParent, "CENTER", 80, -30, 1.0), true)
p = ah.loadPosition()
check("6-arg B point", p.point, "CENTER")
check("6-arg B relPoint", p.relPoint, "CENTER")
check("6-arg B x", p.x, 80)
check("6-arg B y", p.y, -30)

-- 6-arg form C: (point, nil, relPoint, x, y, scale)
check("savePosition 6-arg (nil relTo)", ah.savePosition("TOP", nil, "TOP", 15, -25, 1.0), true)
p = ah.loadPosition()
check("6-arg C point", p.point, "TOP")
check("6-arg C x", p.x, 15)
check("6-arg C y", p.y, -25)

-- 6-arg form D: (key, point, relTo, relPoint, x, y)
check("savePosition 6-arg (leading key)", ah.savePosition("GoblinMindAH", "LEFT", UIParent, "LEFT", 50, 10), true)
p = ah.loadPosition()
check("6-arg D point", p.point, "LEFT")
check("6-arg D x", p.x, 50)
check("6-arg D y", p.y, 10)

-- Table form
check("savePosition table form", ah.savePosition({ point = "RIGHT", relPoint = "RIGHT", x = -12, y = 24 }), true)
p = ah.loadPosition()
check("table point", p.point, "RIGHT")
check("table x", p.x, -12)
check("table y", p.y, 24)

-- Invalid / NaN args do not error or clobber saved position
check("invalid nil args rejected", ah.savePosition(nil, nil, nil, nil), false)
check("invalid NaN rejected", ah.savePosition("CENTER", "CENTER", 0/0, 10), false)
check("saved position intact after invalid calls", ah.loadPosition().x, -12)

-- applyPosition re-anchors frame to saved position
local ahFrame = ah.getFrame()
ah.applyPosition()
local pt, peer, rp, ax, ay = ahFrame:GetPoint(1)
check("applyPosition point", pt, "RIGHT")
check("applyPosition peer is UIParent", peer == UIParent, true)
check("applyPosition relPoint", rp, "RIGHT")
check("applyPosition x", ax, -12)
check("applyPosition y", ay, 24)

-- clearPosition clears SV and restores default anchor (-40, -10)
ah.clearPosition()
check("clearPosition removes SV entry", ah.loadPosition(), nil)
pt, _, rp, ax, ay = ahFrame:GetPoint(1)
check("clearPosition restores default point", pt, "CENTER")
check("clearPosition restores default x", ax, -40)
check("clearPosition restores default y", ay, -10)

-- Unlock mode listener: open dims shown windows, leaves hidden windows hidden, discard rolls back
local planEl = byKey["GoblinMindPlanFrame"]
local planFrame = planEl.getFrame()
planFrame:Show()
planFrame:SetAlpha(1)
ah.savePosition("CENTER", "CENTER", 100, 50)
ah.applyPosition()

listenerFn(true)
check("IsUnlocked true on open", GM.EUI.IsUnlocked(), true)
check("shown window dimmed on unlock open", math.abs(planFrame:GetAlpha() - 0.55) < 0.01, true)
check("hidden AH window stays hidden on unlock open", ahFrame:IsShown(), false)

-- Mutate positions during unlock mode, then discard
ah.savePosition("TOPLEFT", "TOPLEFT", 300, -200)
ah.applyPosition()
planEl.savePosition("BOTTOM", "BOTTOM", 0, 99)
planEl.applyPosition()

listenerFn(false, "discard")
check("IsUnlocked false after discard", GM.EUI.IsUnlocked(), false)
check("dimmed alpha restored after discard", planFrame:GetAlpha(), 1)
check("discard rolled back AH x to 100", ah.loadPosition().x, 100)
check("discard rolled back AH y to 50", ah.loadPosition().y, 50)
pt, _, _, ax, ay = ahFrame:GetPoint(1)
check("discard snapped AH frame back to x=100", ax, 100)
check("discard cleared newly-added plan pos", planEl.loadPosition(), nil)
pt, _, _, ax, ay = planFrame:GetPoint(1)
check("discard snapped plan frame back to default x=0", ax, 0)

-- Unlock mode save persists changes
listenerFn(true)
planEl.savePosition("TOPRIGHT", "TOPRIGHT", -30, -40)
listenerFn(false, "save")
check("save keeps plan pos in SV", planEl.loadPosition().x, -30)
pt, _, _, ax, ay = planFrame:GetPoint(1)
check("save applied plan pos to frame", ax, -30)

-- Regression: untouched docked window (CraftingUI TileForeign beside Writs) stays docked on discard/save/exit
local craftsEl = byKey["GoblinMindCrafts"]
local craftsFrame = craftsEl.getFrame()
local ordersFrame = byKey["GoblinMindOrders"].getFrame()
craftsEl.savePosition("CENTER", "CENTER", 55, 66)
craftsFrame:ClearAllPoints()
craftsFrame:SetPoint("TOPLEFT", ordersFrame, "TOPRIGHT", 8, 0)
listenerFn(true)
listenerFn(false, "discard")
local cpt, cpeer, crp, cx, cy = craftsFrame:GetPoint(1)
check("discard keeps untouched docked crafts anchored to orders", cpeer == ordersFrame, true)
check("discard keeps untouched docked crafts point", cpt, "TOPLEFT")
check("discard keeps untouched docked crafts x", cx, 8)
listenerFn(true)
planEl.savePosition("TOPLEFT", "TOPLEFT", 12, -14)
listenerFn(false, "save")
cpt, cpeer, crp, cx, cy = craftsFrame:GetPoint(1)
check("save keeps untouched docked crafts anchored to orders", cpeer == ordersFrame, true)
check("save keeps untouched docked crafts x", cx, 8)
listenerFn(true)
listenerFn(false, "exit")
cpt, cpeer, crp, cx, cy = craftsFrame:GetPoint(1)
check("exit keeps untouched docked crafts anchored to orders", cpeer == ordersFrame, true)
check("exit keeps untouched docked crafts x", cx, 8)

-- UnregisterMovers cleans up all 6 keys
check("UnregisterMovers returns true", GM.EUI.UnregisterMovers(), true)
check("UnregisterUnlockElement called 6 times", #unregistered, 6)
"""


SCENARIO_ABSENT_WINPOS = """
fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("absent: Detected false", GM.EUI.Detected(), false)
check("absent: RegisterMovers returns false", GM.EUI.RegisterMovers(), false)

-- Dragging a W.Window persists to GoblinMindSettings.winPos even without EUI
local f1 = GM.Widgets.Window({ name = "GoblinMindMail", title = "MAIL", w = 560, h = 480, x = -80, y = -20 })
f1:ClearAllPoints()
f1:SetPoint("TOPLEFT", UIParent, "BOTTOMLEFT", 220, 640)
f1._scripts.OnDragStop(f1)

check("drag stop wrote GoblinMindSettings.winPos", GoblinMindSettings.winPos ~= nil, true)
check("drag stop saved x", GoblinMindSettings.winPos.GoblinMindMail.x, 220)
check("drag stop saved y", GoblinMindSettings.winPos.GoblinMindMail.y, 640)

-- Simulating a fresh session: new W.Window with same name restores saved position
local f2 = GM.Widgets.Window({ name = "GoblinMindMail", title = "MAIL", w = 560, h = 480, x = -80, y = -20 })
local pt, _, rp, rx, ry = f2:GetPoint(1)
check("new session restored point", pt, "TOPLEFT")
check("new session restored relPoint", rp, "BOTTOMLEFT")
check("new session restored x", rx, 220)
check("new session restored y", ry, 640)
"""


SCENARIO_BROKEN_UNLOCK = STUB_WINDOWS + """
EllesmereUI = {
    GetAccentColor = function() return 0.9, 0.7, 0.1 end,
    RegisterUnlockElements = function() error("boom unlock") end,
    RegisterUnlockModeListener = function() error("boom listener") end,
    UnregisterUnlockElement = function() error("boom unreg") end,
}

fire_event("ADDON_LOADED", "GoblinMind")
fire_event("PLAYER_LOGIN")

check("broken unlock: RegisterMovers degrades cleanly", GM.EUI.RegisterMovers(), false)
check("broken unlock: WinPos still persists", GM.WinPos.Save("GoblinMindAH", "CENTER", "CENTER", 11, 22), true)
check("broken unlock: WinPos loads", GM.WinPos.Load("GoblinMindAH").x, 11)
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

    for scenario in (SCENARIO_UNLOCK_MOVERS, SCENARIO_ABSENT_WINPOS, SCENARIO_BROKEN_UNLOCK):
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
