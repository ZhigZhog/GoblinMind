#!/usr/bin/env python3
"""Regression tests for 1.1 QA Lane 1 boundary enforcement findings."""

import argparse
from pathlib import Path
import re
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8"
        )
    return (ROOT / path).read_text(encoding="utf-8")


def list_addon_lua(ref):
    if ref:
        out = subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", ref, "addons/GoblinMind"],
            cwd=ROOT,
            encoding="utf-8",
        )
        return sorted(p for p in out.splitlines() if p.endswith(".lua"))
    return sorted(
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in (ROOT / "addons" / "GoblinMind").rglob("*.lua")
    )


def strip_lua_comments(src):
    lines = []
    for line in src.splitlines():
        out = []
        in_str = None
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            if in_str:
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(line[i + 1])
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ('"', "'"):
                    in_str = ch
                    out.append(ch)
                elif ch == "-" and i + 1 < n and line[i + 1] == "-":
                    break
                else:
                    out.append(ch)
            i += 1
        lines.append("".join(out))
    return "\n".join(lines)


SCENARIO_GATHER_HUD = r"""
local noop = function() end
local loose = { __index = function() return noop end }
local function Loose(o) return setmetatable(o, loose) end
local origCF = CreateFrame
CreateFrame = function(...)
	local f = Loose(origCF(...))
	local tex = f.CreateTexture
	function f:CreateTexture(...) return Loose(tex(self, ...)) end
	function f:CreateFontString(...) return Loose(tex(self, ...)) end
	function f:CreateLine(...) return Loose(tex(self, ...)) end
	return f
end
UIParent = CreateFrame("Frame", "UIParent")
GM.Time = { Now = function() return 100 end }
GM.Cmd = function() end
GM.View = { Refresh = function() end }
GM.Widgets = {
	RowButton = function(parent, opts)
		local r = CreateFrame("Button", nil, parent)
		r:SetScript("OnClick", opts.onClick)
		return r
	end,
}

local wowCalls = 0
UnitPosition = function() wowCalls = wowCalls + 1; return 5000, 5000, 0, 1 end
C_Map = { GetBestMapForUnit = function() wowCalls = wowCalls + 1; return 1419 end }
GetPlayerFacing = function() wowCalls = wowCalls + 1; return 0 end
GM.HealCont = function() wowCalls = wowCalls + 1 end
GM.WorldPos = function() wowCalls = wowCalls + 1; return 5010, 5000 end

local prefs = {}
local nodeRec = { kind = "herb", name = "Peacebloom", map = 1419, x = 0.4, y = 0.4 }
local modelCalls = { get = 0, set = 0, pose = 0, nearby = 0, pos = 0 }
GM.Gather = {
	KINDS = { "herb" },
	KindDefs = { herb = { node = true } },
	DataV = function() return 1 end,
	OverlayPref = function(k) modelCalls.get = modelCalls.get + 1; return prefs[k] end,
	SetOverlayPref = function(k, v) modelCalls.set = modelCalls.set + 1; prefs[k] = v end,
	PlayerPose = function() modelCalls.pose = modelCalls.pose + 1; return 5000, 5000, 1, 1419, 0 end,
	NodeLayerSig = function() return "herb," end,
	NearbyNodes = function(n, w, c, r)
		modelCalls.nearby = modelCalls.nearby + 1
		return { { nd = nodeRec, map = 1419, n = 5020, w = 5000 } }
	end,
	NodeWorldPos = function() modelCalls.pos = modelCalls.pos + 1; return 5020, 5000 end,
	NodeDepleted = function() return false end,
	LinkPos = function(m, nd) return m, nd.x, nd.y end,
	NavTarget = function() return nil end,
}

GoblinMindGather = nil
load_hud()
local H = GM.GatherHUD

H.SetEnabled(true)
H.SetRange(300)
H.SetAlpha(0.5)
check("GatherHUD settings delegate to model (no GoblinMindGather global)",
	GoblinMindGather == nil and prefs.hud == true and prefs.hudRange == 300 and prefs.alphaHud == 0.5,
	true)
check("GatherHUD getters read via model OverlayPref",
	H.Enabled() == true and H.Range() == 300 and H.Alpha() == 0.5 and modelCalls.get >= 3,
	true)

local rows = H.Rows()
check("GatherHUD.Rows returns nearby node from model",
	type(rows) == "table" and #rows == 1 and rows[1].nd.name == "Peacebloom",
	true)
check("GatherHUD.Rows makes zero direct WoW pos/map/facing/HealCont calls",
	wowCalls == 0 and modelCalls.pose >= 1 and modelCalls.nearby >= 1,
	true)
check("GatherHUD.Rows does not mutate node record coords",
	nodeRec.n == nil and nodeRec.w == nil,
	true)
"""


SCENARIO_AH_DISPATCH = r"""
local now = 100
GetTime = function() return now end
SlashCmdList = {}
GM.Print = function() end
GM.CC = function() return "" end
GM.Cmd = function() end
GM.PlanQueue = { ScanStatus = function() end }
GM.Scope = function() return "Test-Alliance" end

local ready = false
local moreCalls = 0
local repCalls = 0
local timers = {}
GM.Time = {
	Now = function() return now end,
	Since = function(t) return now - (t or 0) end,
	After = function(delay, fn)
		timers[#timers + 1] = { at = now + delay, fn = fn }
	end,
}
local function advance(dt)
	local target = now + dt
	local safety = 0
	while safety < 50 do
		safety = safety + 1
		local bestIdx, bestAt
		for i = 1, #timers do
			if timers[i].at <= target and (not bestAt or timers[i].at < bestAt) then
				bestIdx, bestAt = i, timers[i].at
			end
		end
		if not bestIdx then break end
		if bestAt > now then now = bestAt end
		local job = table.remove(timers, bestIdx)
		job.fn()
	end
	now = target
end

C_AuctionHouse = {
	IsThrottledMessageSystemReady = function() return ready end,
	HasFullBrowseResults = function() return false end,
	RequestMoreBrowseResults = function() moreCalls = moreCalls + 1 end,
	GetBrowseResults = function()
		return { { itemKey = { itemID = 100 }, minPrice = 500, totalQuantity = 2 } }
	end,
	GetNumReplicateItems = function() return 0 end,
	GetReplicateItemInfo = function() end,
	ReplicateItems = function() repCalls = repCalls + 1 end,
}

load_ah()

-- 1. ShopMore must wait on GM.AH.Dispatch readiness gate
GM.AH.shop.paging = true
GM.AH.ShopMore()
check("ShopMore holds RequestMoreBrowseResults while throttled", moreCalls, 0)
ready = true
advance(2.0)
check("ShopMore dispatches RequestMoreBrowseResults once ready", moreCalls, 1)

-- 1b. Queuing a listing search behind ShopMore must not strand pagination
ready = false
moreCalls = 0
local followSearchRan = false
GM.AH.shop.paging = true
GM.AH.ShopMore()
GM.AH.Dispatch("search", function() followSearchRan = true end)
ready = true
advance(4.0)
check("ShopMore still pages when a search is queued behind it", moreCalls, 1)
check("Queued search behind ShopMore also dispatches", followSearchRan, true)

-- 2. BrowseStep and its 4s retry must wait on GM.AH.Dispatch readiness gate,
--    and the 4s watchdog must start at actual send, not enqueue
ready = false
moreCalls = 0
GM.AH.open = true
GM.AH.shop.paging = nil
GM.AH.browse = { book = {}, rows = {}, seen = 0, tries = 0, t = now }
GM.AH.OnBrowseResults()
check("BrowseStep holds RequestMoreBrowseResults while throttled", moreCalls, 0)
advance(4.1)
check("BrowseStep 4s retry holds RequestMoreBrowseResults while throttled", moreCalls, 0)
ready = true
advance(3.9)
check("BrowseStep sends once and does not retry before 4s after actual send", moreCalls, 1)
advance(0.5)
check("BrowseStep retries after full 4s response window elapses", moreCalls, 2)

-- 2b. Closing neutral AH mid-browse cancels pending retries and does not publish
local savedAfterClose = false
local origSaveBook = GM.AH.SaveBook
GM.AH.SaveBook = function(...)
	savedAfterClose = true
	if origSaveBook then return origSaveBook(...) end
end
GM.AH.neutralHouse = true
fire_event("AUCTION_HOUSE_CLOSED")
check("AUCTION_HOUSE_CLOSED clears in-flight browse state", GM.AH.browse, nil)
local callsAtClose = moreCalls
advance(20.0)
check("Closed AH cancels pending browse retries", moreCalls, callsAtClose)
check("Closed AH does not publish stalled browse book", savedAfterClose, false)
GM.AH.SaveBook = origSaveBook

-- 3. DumpRows ReplicateItems must wait on GM.AH.Dispatch readiness gate
ready = false
repCalls = 0
GM.AH.open = true
GM.AH.DumpRows()
check("DumpRows holds ReplicateItems while throttled", repCalls, 0)
ready = true
advance(4.0)
check("DumpRows dispatches ReplicateItems once ready", repCalls, 1)
"""


SCENARIO_MONEY_AND_PRINT_AND_AUDIT = r"""
local rawPrints = {}
local origPrint = print
print = function(...)
	rawPrints[#rawPrints + 1] = table.concat({ ... }, " ")
end

local moneyRegs = 0
local origCF = CreateFrame
CreateFrame = function(...)
	local f = origCF(...)
	local origReg = f.RegisterEvent
	f.RegisterEvent = function(self, ev)
		if ev == "PLAYER_MONEY" then moneyRegs = moneyRegs + 1 end
		return origReg(self, ev)
	end
	return f
end

SlashCmdList = {}
_NAME = "Main"
function GetRealmName() return "Realm" end
function UnitClass() return "Warrior", "WARRIOR", 1 end
GM.Inventory = { OwnedLoaded = function() return false end }

load_core_stack()
print = origPrint

check("Core.lua emits zero raw print calls on load", #rawPrints, 0)

GM.db._money = 100
fire_event("ADDON_LOADED", "GoblinMind")
check("Only Ledger registers PLAYER_MONEY across Core+Ledger+Budgets", moneyRegs, 1)

GM.db._money = 550
fire_event("PLAYER_MONEY")
local ch = GoblinMindSettings.chars["Main-Realm"]
check("Budgets still receives money updates via GM.Ledger.OnMoney", ch and ch.g, 550)

-- Audit completion message must not name brain.log
date = os.date
local printed = {}
GM.Print = function(msg) printed[#printed + 1] = tostring(msg) end
GM.CC = function() return "" end
GM.Codec = { Hex = function(s) return s end }
local auditFn
GM.Cmd = function(name, fn) if name == "audit" then auditFn = fn end end
load_audit()
auditFn()
local sawBrainLog = false
for _, line in ipairs(printed) do
	if line:find("brain%.log") then sawBrainLog = true end
end
check("Audit completion output does not reference brain.log", sawBrainLog, false)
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

    # 1. GatherHUD MVC
    lua = runtime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    hud_src = source("addons/GoblinMind/Gather/GatherHUD.lua", ref)
    lua.globals().check = check
    lua.globals().load_hud = lambda: lua.execute(
        hud_src, "GoblinMind", lua.globals().GM, name="@GatherHUD.lua"
    )
    lua.execute(SCENARIO_GATHER_HUD)

    # 2. AH.lua dispatch
    lua = runtime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    ah_src = source("addons/GoblinMind/Model/AH.lua", ref)
    lua.globals().check = check
    lua.globals().load_ah = lambda: lua.execute(
        ah_src, "GoblinMind", lua.globals().GM, name="@AH.lua"
    )
    lua.execute(SCENARIO_AH_DISPATCH)

    # 3. Raw print + single PLAYER_MONEY listener + Audit ship boundary
    lua = runtime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    core_src = source("addons/GoblinMind/Core/Core.lua", ref)
    ledger_src = source("addons/GoblinMind/Model/Ledger.lua", ref)
    budgets_src = source("addons/GoblinMind/Model/Budgets.lua", ref)
    audit_src = source("addons/GoblinMind/System/Audit.lua", ref)
    lua.globals().check = check

    def load_core_stack():
        for name, src in (
            ("Core/Core.lua", core_src),
            ("Model/Ledger.lua", ledger_src),
            ("Model/Budgets.lua", budgets_src),
        ):
            lua.execute(src, "GoblinMind", lua.globals().GM, name=f"@{name}")

    lua.globals().load_core_stack = load_core_stack
    lua.globals().load_audit = lambda: lua.execute(
        audit_src, "GoblinMind", lua.globals().GM, name="@Audit.lua"
    )
    lua.execute(SCENARIO_MONEY_AND_PRINT_AND_AUDIT)

    # 4. Static source boundary checks on the addon tree at `ref`
    money_files = []
    brain_log_files = []
    for rel in list_addon_lua(ref):
        code = strip_lua_comments(source(rel, ref))
        if re.search(r'["\']PLAYER_MONEY["\']', code):
            money_files.append(Path(rel).name)
        if "brain.log" in code:
            brain_log_files.append(Path(rel).name)
    check(
        "PLAYER_MONEY only referenced in Ledger.lua",
        money_files,
        ["Ledger.lua"],
    )
    check(
        "No executable addon Lua references brain.log",
        brain_log_files,
        [],
    )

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
