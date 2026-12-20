#!/usr/bin/env python
"""Reset planner: qualification math, plan emit, tracking, defense,
unwind — the real Intel/Reset/PlanQueue Lua under the WoW stub.

    python brain/test_reset_planner.py
"""

import argparse
from pathlib import Path
import subprocess

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
SETUP = r'''
local function noop() end
COMMANDS = {}
GM.Cmd = function(name, fn) COMMANDS[name] = fn end
GM.L = function(s) return s end
GM.View.Register = noop
GM.Time.Now = time
GM.Time.Since = function(t) return time() - t end
GM.Scope = function() return "Normal-Alliance" end
GM.ItemName = function(id) return "Item " .. id end
GM.ItemLink = function(id) return "item:" .. id end
GM.Money = function(c) return tostring(c) end
ITEM_DB[123] = { name = "Frostweave", stack = 10 }
ITEM_DB[456] = { name = "Sword", stack = 1 }
ENTRY, VEL, SOLD, OPS = {}, {}, 0, {}
GM.ItemEntry = function(id) return ENTRY[id] end
GM.EmittedItems = function() return ENTRY end
GM.Price = function(src, id) if src == "dbregionsalerate" then return VEL[id] end end
GM.Model = { Pref = function(k) return GoblinMindSettings[k] end,
	SetPref = function(k, v) GoblinMindSettings[k] = v end }
GM.Ledger = { Stats = function() return { sellQ = SOLD } end }
GM.Groups = { GetOps = function() return OPS end,
	EvalOp = function(ops, f) return ops[f] end,
	IsProtected = function() return false end }
GM.CanonicalizeScopes = function() return false end
GM.Inventory = { auctions = {}, ListedAt = function() return false end,
	Count = function() return {} end, QueryOwned = noop }
GM.BagCount = function() return 0 end
GM.VendorSellPrice = function() return nil end
GoblinMindHistory = {}
GoblinMind = GM
FREE = 99
GM.CarriedContainerList = function() return { 0 } end
C_Container = { GetContainerNumSlots = function() return FREE end,
	GetContainerItemInfo = function() return nil end }
'''
SCENARIO = r'''
local R, PQ = GM.Reset, GM.PlanQueue
PQ.Refresh = function() end
PQ.Enqueue = function(plan)
	for i, s in ipairs(plan.steps) do
		local ok, err = PQ.ValidateStep(s)
		if not ok then return nil, "step " .. i .. ": " .. err end
	end
	PQ.plan, PQ.stepIndex = plan, 1
	return true
end
GM.AH.DepositCost = function(_, q) return q end -- 1c/unit
local id = 123
local function reset(gold)
	GoblinMindSettings._money = gold or 100000
	GoblinMindSettings.riskBudget = 0.40
	GoblinMindSettings.minProfitMargin = 0.10
	GoblinMindSettings.resetStaleDays = 3
	GoblinMindSettings.resetDefendPct = 0.02
	GoblinMindHistory.resets = {}
	R.opps, R.rejects = {}, {}
	ENTRY[id] = { reset = { a = 1000 }, veln = 14 }
	VEL[id], SOLD, OPS = 20, 0, { stackSize = 10 }
	GM.Inventory.auctions = {}
	FREE = 99
end
local function ladder()
	return { { unit = 300, qty = 10 }, { unit = 320, qty = 10 },
		{ unit = 900, qty = 4, own = true }, { unit = 1200, qty = 5 } }
end
local function why(itemID, l)
	local opp, reason = R.Qualify(itemID or id, l or ladder())
	return opp and "qualified" or reason
end

reset()
local opp = R.Qualify(id, ladder())
check("qualifies: ladder under the anchor, own lot skipped",
	opp and (opp.qty .. "u cost " .. opp.cost .. " target " .. opp.target), "20u cost 6200 target 1000")
check("margin is after 5% cut and deposit",
	opp and string.format("%.4f", opp.margin), string.format("%.4f", (1000 * 0.95 - 1 - 310) / 310))

reset() ENTRY[id].veln = 2
check("thin velocity (veln 2 < 5) rejects however cheap", why(), "thin velocity")
reset() VEL[id] = nil
check("no velocity rejects", why(), "no velocity")

reset(10000)
check("ladder cost over riskBudget x gold rejects", why(), "over exposure headroom")
reset()
GoblinMindHistory.resets[999] = { itemID = 999, basis = 350, bought = 100, sold = 0 }
check("tracked positions eat the headroom (40000 - 35000 < 6200)", why(), "over exposure headroom")
GoblinMindHistory.resets[999].basis = 330
check("headroom left covers it (40000 - 33000 >= 6200)", why(), "qualified")

reset() ENTRY[id].reset.a = 340
check("target floored at cost x (1+margin) still fails the floor after cut",
	why(), "under margin floor")
reset() ENTRY[id].reset.a = 400
check("same ladder clears the floor at anchor 400", why(), "qualified")

reset() OPS.postCap = 19
check("sweep over the post cap rejects", why(), "sweep exceeds post cap")
OPS.postCap = 20
check("sweep at the post cap qualifies", why(), "qualified")
OPS.postCap = 0
check("postCap 0 means no cap", why(), "qualified")
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
OPS.postCap = 19
check("emit re-checks the cap on a stale opp", select(2, R.Emit(id)),
	"sweep exceeds post cap")

reset()
ENTRY[456] = { reset = { a = 1000 }, veln = 14 } VEL[456] = 20
check("unstackable gear is out of scope", why(456), "unstackable")
ENTRY[id].reset = nil
check("no in-house anchor, no reset", why(), "no anchor")

ENTRY[id].reset = { below = 300, ev = 50, maxN = 10 }
R.OnLadder(id, ladder(), time())
check("legacy signal records no anchor", R.rejects[id], "no anchor")
R.OnLadder(456, ladder(), time())
check("signaled noncommodity records unstackable", R.rejects[456], "unstackable")
ENTRY[id].reset.a = 200
R.OnLadder(id, ladder(), time())
check("signaled ladder above anchor records no bargain", R.rejects[id], "nothing under the anchor")
ENTRY[id].reset = {}
R.OnLadder(id, ladder(), time())
check("empty reset table clears the previous rejection", R.rejects[id], nil)

-- the reserve lives in the queue: a plan that leaves unclicked strands nothing
reset()
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
FREE = 1
local function legs(plan, from)
	local t = {}
	for i = from or 1, #plan.steps do
		local s = plan.steps[i]
		t[#t + 1] = s.kind .. (s.auctionID and (" " .. s.auctionID) or "") .. ":" .. s.qty
	end
	return table.concat(t, ",")
end
check("one free slot sweeps in stack-sized batches", legs(R.Emit(id)),
	"buy:10,mailcollect:10,post:10,buy:10,mailcollect:10,post:10")
local mbx0 = ENTRY[id].mbx
ENTRY[id].mbx = 1
check("a batch relist doesn't hold on the sweep's own unbought supply",
	R.RepriceStep(PQ.plan.steps[3]) ~= nil, true)
ENTRY[id].mbx = mbx0
PQ.SkipStep()
check("skipping a reset buy drops its collect + relist", legs(PQ.plan, PQ.stepIndex),
	"buy:10,mailcollect:10,post:10")
check("the skipped batch's reserve is released", R.Reserved(id), 3100)
PQ.Dequeue("clear")
R.SyncAll()
check("cleared before any buy: position dropped, exposure 0",
	tostring(GoblinMindHistory.resets[id]) .. " " .. R.Exposure(), "nil 0")
FREE = 0
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
check("full bags refuse the sweep", select(2, R.Emit(id)),
	"bags full — the sweep collects into your bags; free a slot")
FREE = 99
R.Emit(id)
local hit, rescan0, open0 = nil, R.Rescan, GM.AH.open
R.Rescan = function() hit = true end
PQ.itemID, PQ.itemFresh, GM.AH.open = id, true, true
pcall(PQ.Rescan)
R.Rescan, GM.AH.open = rescan0, open0
PQ.itemID, PQ.itemFresh = nil, nil
GM.AH.pendingConfirm = { itemID = id, qty = 10, quote = 3100 }
check("rescan of a reset plan opened on its own item keeps the plan",
	tostring(hit) .. " " .. tostring(PQ.plan and PQ.plan.mode), "true reset")
hit = nil
R.Rescan = function() hit = true end
GM.AH.open = false
pcall(PQ.Rescan)
R.Rescan, GM.AH.open = rescan0, open0
check("rescan with the AH closed queues no reset search", hit, nil)
assert(R.Abort(id))
check("abort before any buy clears the sweep, nothing to unwind",
	tostring(PQ.plan) .. " " .. tostring(GoblinMindHistory.resets[id]), "nil nil")
check("abort drops the sweep's staged quote", GM.AH.pendingConfirm, nil)
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
R.Emit(id)
local sent = { itemID = id, qty = 10, quote = 3100, sent = true }
GM.AH.pendingConfirm = sent
assert(R.Abort(id))
check("abort keeps a confirmed quote awaiting the server", GM.AH.pendingConfirm == sent, true)
GM.AH.pendingConfirm = nil

-- the real reset rescan reconciles before asking its caller to repaint
reset()
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
R.Emit(id)
PQ.Dequeue("exec")
SOLD = 1
local scan0, refresh0 = GM.AH.ScanItem, GM.View.Refresh
local rescanned, repainted
GM.AH.ScanItem = function(itemID, _, done)
	rescanned = itemID
	done()
end
GM.View.Refresh = function(key)
	repainted = key .. ":" .. GoblinMindHistory.resets[id].sold
end
GM.AH.open = true
PQ.Rescan()
GM.AH.open, GM.AH.ScanItem, GM.View.Refresh = open0, scan0, refresh0
check("rescan completion reconciles before repainting the AH",
	tostring(rescanned) .. " " .. tostring(repainted), "123 ah:1")
PQ.Dequeue("clear")

-- a rescan's ladder outranks the stale book behind the relist hold
reset()
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
R.Emit(id)
PQ.Dequeue("exec")
local p3, post, mbx1 = GoblinMindHistory.resets[id], PQ.plan.steps[3], ENTRY[id].mbx
ENTRY[id].mbx = 1
check("a stale book under the cut holds the relist", R.RepriceStep(post), nil)
GM.Intel.AnalyzeItem(id, { { unit = p3.target, qty = 5 } }, _NOW.t)
GM.AH.scanT[id] = time()
R.SyncAll()
check("a fresh rescan without the cheap supply releases the hold",
	R.RepriceStep(post), p3.target)
ENTRY[id].mbx = mbx1
GM.AH.scanT[id] = nil
PQ.Dequeue("clear")

-- detection rides Intel's ladder walk
reset()
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
check("Intel.AnalyzeItem qualifies through AnalyzeLadder", R.opps[id] and R.opps[id].qty, 20)

-- user picks it: buy sweep, collect, multistack posts at the target
local plan = R.Emit(id)
local kinds = {}
for _, s in ipairs(plan.steps) do kinds[#kinds + 1] = s.kind .. ":" .. s.qty .. "@" .. (s.unit or "") end
check("emit = one commodity buy, collect, per-stack reprice posts",
	table.concat(kinds, ","), "buy:20@310,mailcollect:20@,post:10@1000,post:10@1000")
check("plan routes through the reset executor", plan.mode .. " " .. tostring(plan.steps[3].reprice), "reset true")
local pos = GoblinMindHistory.resets[id]
check("position reserves the planned cost", R.PositionExposure(pos), 6200)
check("double emit refused", select(2, R.Emit(id)) or R.Emit(id), "no qualified reset for this item")

-- executor clicks land in the tracker
PQ.Dequeue("exec") -- buy
check("buy click: bought, basis, reserve released",
	pos.bought .. " " .. pos.basis .. " " .. R.Reserved(id) .. " " .. R.PositionExposure(pos), "20 310 0 6200")
PQ.Dequeue("exec") -- collect
PQ.Dequeue("exec") -- post
check("post click counts posted", pos.posted, 10)

-- click-time reprice: hold while supply sits under the reset price
ENTRY[id].mbx = 500
local step = plan.steps[4]
check("reset post holds under fresh undercut", select(2, R.RepriceStep(step)),
	"supply listed under the reset price — defend first")
ENTRY[id].mbx = 990
check("a 1% undercut is under the 2% defend threshold: posts at target", R.RepriceStep(step), 1000)

-- defense: new supply under the reset price, bounded by headroom
GoblinMindSettings._money = 30000 -- headroom 12000 - 6200 = 5800
R.OnLadder(id, { { unit = 500, qty = 30 }, { unit = 1000, qty = 5, own = true } }, _NOW.t)
check("threat read from the ladder", pos.threat and pos.threat.qty, 30)
assert(R.Defend(id))
local d = PQ.plan.steps[1]
check("defense buy capped by remaining headroom", d.kind .. " " .. d.qty .. " " .. d.total, "buy 11 5500")
check("total exposure stays within riskBudget", R.Exposure() <= 30000 * 0.40, true)
PQ.Dequeue("exec")
check("defense buy raises the position", pos.bought .. " " .. pos.cost, "31 11700")
check("target never under basis x (1+margin)", pos.target >= math.ceil(pos.basis * 1.1), true)

-- stale thesis: no sale for longer than resetStaleDays
_NOW.t = _NOW.t + 4 * 86400
R.SyncAll()
check("no sale for 4 days > 3 = stale warning", pos.stale, true)
check("alerts count the stale position", R.Alerts(), 1)

-- abort: cancel every listing, collect what was listed, relist what's held
GM.Inventory.auctions = { fp1 = { itemID = id, qty = 10, buyout = 1000, aid = 77, keys = { 77, 78 } } }
assert(R.Abort(id))
local u = PQ.plan.steps
check("unwind cancels each collapsed listing, collects the listed units, relists the held",
	legs(PQ.plan), "cancel 77:10,cancel 78:10,mailcollect:20,post:10,post:10,post:10,post:1")
check("abort ends tracking", GoblinMindHistory.resets[id], nil)
ENTRY[id].mbx, OPS.undercut = 200, 1
check("unwind post reprices with no tracked position, under basis", R.RepriceStep(u[4]), 199)

-- win: every unit bought has sold
reset()
GM.Intel.AnalyzeItem(id, ladder(), _NOW.t)
R.Emit(id)
PQ.Dequeue("exec")
SOLD = 20
R.SyncAll()
check("all units sold ends tracking", GoblinMindHistory.resets[id], nil)

reset()
local scope, bookT = GM.Scope(), time()
local book = { [id] = { mb = 300 } }
GM.AH.bookT = bookT
GM.db.books = { [scope] = { t = bookT, items = book } }
local rows = ladder()
for _, row in ipairs(rows) do row.id = id end
local function saved()
	local byScope = GoblinMindHistory.resetOpps
	return byScope and byScope[scope] and byScope[scope][id]
end
GM.AH.bookSubs[1](rows, book)
check("book opportunity saved with ladder timestamp", saved() and saved().t == bookT, true)
R.opps = {}
fire_event("PLAYER_LOGIN")
check("login restores qualified opportunity for the current fresh book",
	R.opps[id] and R.opps[id].qty, 20)
check("queuing a reset removes its stored opportunity", R.Emit(id) ~= nil and saved() == nil, true)

reset()
PQ.plan = nil
GM.AH.bookSubs[1](rows, book)
assert(saved())
R.opps = {}
GoblinMindDB = { vendorInf = { [id] = 1 } }
check("fresh ladder rejects emitted unlimited stock", why(), "vendor infinite supply")
fire_event("PLAYER_LOGIN")
check("login drops saved opportunities for emitted unlimited stock",
	R.opps[id] == nil and saved() == nil, true)
local vendorPlan, vendorErr = R.Emit(id)
check("restored unlimited stock cannot queue a reset",
	vendorPlan and "queued" or vendorErr, "no qualified reset for this item")
GoblinMindDB = nil

reset()
PQ.plan = nil
GM.AH.bookSubs[1](rows, book)
R.opps = {}
GoblinMindSettings.minProfitMargin = 3
fire_event("PLAYER_LOGIN")
check("login rejects a saved opportunity below the new margin floor", R.opps[id] == nil, true)

reset()
GM.AH.bookSubs[1](rows, book)
R.opps = {}
fire_event("PLAYER_LOGIN")
GoblinMindSettings.minProfitMargin = 3
R.opps[124] = { itemID = 124, margin = 1, profit = 1000 }
R.opps[125] = { itemID = 125, margin = 2, profit = 500 }
R.opps[126] = { itemID = 126, margin = 3, profit = 100 }
local visible = R.Data().opps
check("raised margin keeps the only eligible reset above the three-row cutoff",
	visible[1].itemID .. ":" .. #visible, "126:1")
local marginPlan, marginErr = R.Emit(id)
check("sweep rechecks margin raised after restore",
	marginPlan and "queued" or marginErr, "under margin floor")

reset()
GM.AH.bookSubs[1](rows, book)
R.opps = {}
GM.db.books[scope].t = bookT + 1
fire_event("PLAYER_LOGIN")
check("login discards opportunity from a different book snapshot",
	R.opps[id] == nil and saved() == nil, true)
GM.db.books[scope].t, GM.AH.bookT = bookT, bookT
GM.AH.bookSubs[1](rows, book)
R.opps = {}
local now = _NOW.t
_NOW.t = bookT + 901
fire_event("PLAYER_LOGIN")
check("login prunes opportunity past the book ask horizon",
	R.opps[id] == nil and saved() == nil, true)
_NOW.t = now

GM.AH.bookSubs[1](rows, book)
R.opps = {}
fire_event("PLAYER_LOGIN")
check("fresh restored book opportunity is visible", #R.Data().opps, 1)
_NOW.t = bookT + 901
check("restored opportunity leaves the view when its book expires", #R.Data().opps, 0)
local stalePlan, staleErr = R.Emit(id)
check("restored opportunity cannot queue after its book expires",
	stalePlan and "queued" or staleErr, "reset ladder expired — scan again")
_NOW.t = now
GoblinMindHistory.resets = {}

GM.AH.bookSubs[1](rows, book)
GM.Intel.AnalyzeItem(id, ladder(), bookT)
check("targeted ladder remains session-local even with the same timestamp",
	R.opps[id] ~= nil and saved() == nil, true)
PQ.plan = nil
'''

PAYLOAD_SCENARIO = r'''
local function warned()
	_PRINTS = {}
	fire_event("PLAYER_LOGIN")
	for _, line in ipairs(_PRINTS) do
		if line:find("reset data is out of date", 1, true) then return true end
	end
	return false
end
ENTRY = { [123] = { reset = { below = 300, ev = 50, maxN = 10 } } }
check("login warns about an all-legacy reset payload", warned(), true)
ENTRY[456] = { reset = { a = 500, as = "hist" } }
check("login does not warn about a payload with an in-house reset signal", warned(), false)
ENTRY = { [123] = { mb = 300 } }
check("login does not warn about a payload with no reset signals", warned(), false)
'''

VIEW_SCENARIO = r'''
local R, V = GM.Reset, GM.View
local id = 123
local pos = {itemID = id, bought = 2, sold = 0, basis = 310,
	target = 1000, lastSale = time()}
GoblinMindHistory.resets = {[id] = pos}
GoblinMindSettings._money, GoblinMindSettings.riskBudget = 100000, 0.4
SOLD = 1
R.opps = {}

local open = GM.AH.open
GM.AH.open = false
COMMANDS.reset()
check("reset still warns when the AH session is closed",
	_PRINTS[#_PRINTS]:find("open the auction house", 1, true) ~= nil, true)
R.rejects = { [123] = "no anchor", [456] = "no anchor" }
if COMMANDS["reset dump"] then COMMANDS["reset dump"]() end
check("reset dump reports the reason and count without opening the AH",
	_PRINTS[#_PRINTS]:find("no anchor", 1, true) ~= nil
		and _PRINTS[#_PRINTS]:find("(2)", 1, true) ~= nil, true)
GM.AH.open = open

-- Run the registered AH preparation through the real registry, but
-- paint just the reset data so the test needs no WoW frame layout.
local ah = V.Def("ah")
local shown, vm = true
V.Register("ah", {Prepare = ah.Prepare, Data = R.Data,
	Refresh = function(data) vm = data end,
	IsShown = function() return shown end})
V.Refresh("ah")
check("AH repaint projects reconciled sold/exposure/headroom",
	#vm.positions .. " " .. vm.positions[1].sold .. " " .. vm.exposure .. " " .. vm.headroom,
	"1 1 310 39690")

SOLD = 2
shown = false
V.Refresh("ah")
check("hidden AH repaint does not reconcile", GoblinMindHistory.resets[id] == pos, true)
shown = true
V.Refresh("ah")
check("AH repaint drops a sold position and releases exposure",
	#vm.positions .. " " .. vm.exposure .. " " .. vm.headroom, "0 0 40000")

GoblinMindHistory.resets = {[id] = pos}
pos.sold = 0
local prints = #_PRINTS
local data = R.Data()
check("Data alone neither reconciles nor announces a sale",
	tostring(GoblinMindHistory.resets[id] == pos) .. " " .. pos.sold .. " "
		.. (#_PRINTS - prints) .. " " .. #data.positions, "true 0 0 1")
GoblinMindHistory = nil
R.Data()
check("Data alone does not initialize saved variables", GoblinMindHistory == nil, true)
'''

LABEL_SCENARIO = r'''
local R, RU = GM.Reset, GM.ResetUI
local visible, reads, labels = true, 0, {}
local function noop() end
local function region()
	return setmetatable({
		IsVisible = function() return visible end,
		HasFocus = function() return false end,
		SetText = function(_, text) labels[#labels + 1] = text end,
	}, {__index = function() return noop end})
end
CreateFrame, GM.MakeFontString, GM.Panel = region, region, noop
GM.Widgets.EditBox = region
function RESET_TEST_BTN()
	local button = region()
	button.text = region()
	return button
end
local function itemName(id)
	reads = reads + 1
	if id == 123 then return "Frostweave" end
end
GM.Model.ItemName = itemName
GM.Ctx = function(id) return {name = itemName(id)} end
GM.Model.Resets = R.Data
GM.QHex = function(id) if id == 123 then return "|cff0070dd" end end
GoblinMindHistory = {resets = {[456] = {
	itemID = 456, target = 1000, bought = 2, sold = 0, basis = 310, t0 = time(),
}}}
SOLD = 0
local function opportunity(id, profit)
	return {itemID = id, qty = 2, avg = 310, cost = 620, target = 1000,
		margin = 1.2, profit = profit}
end
R.opps = {opportunity(123, 42), opportunity(789, 3), opportunity(890, 2),
	opportunity(901, 1)}
RU.Build()

visible = false
RU.Refresh(RU.Data())
check("hidden reset section does not look up item names", reads, 0)
visible = true
local vm = RU.Data()
local before = reads
RU.Refresh(vm)
local names = {}
for _, label in ipairs(labels) do
	if label:find("Frostweave", 1, true) or label:match("^item %d+") then
		names[#names + 1] = label
	end
end
check("reset labels preserve quality, uncached fallbacks, and the three-row cap",
	table.concat(names, ", "), "|cff0070ddFrostweave|r, item 789|r, item 890|r, item 456")
check("reset data resolves only the displayed rows", reads, 4)
check("painting a supplied reset view model does not query names", reads - before, 0)
'''


def run(label, runtime, ref):
    results = []

    def check(name, actual, expected):
        ok = actual == expected
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {label} {name}: {actual}"
              + ("" if ok else f" (expected {expected})"))

    lua = runtime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute(SETUP)
    def load(module):
        path = f"addons/GoblinMind/{module}"
        source = (subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT)
                  .decode("utf-8") if ref else (ROOT / path).read_text(encoding="utf-8"))
        lua.execute(source, "GoblinMind", lua.globals().GM, name=f"@{module}")

    for module in ("Model/AH.lua", "Model/Auctioning.lua", "Model/TradePlan.lua", "Plan/PlanQueue.lua",
                   "Model/Intel.lua", "Model/Reset.lua"):
        load(module)
    lua.globals().check = check
    lua.execute(SCENARIO)
    lua.execute(PAYLOAD_SCENARIO)
    if not ref:
        lua.execute(r"""
        local function asks(seller)
            return { { unit = 60, qty = 1, seller = seller },
                     { unit = 100, qty = 1, seller = "Other" } }
        end
        local I = GM.Intel
        local id = 73999
        local original = asks("TuningBait")
        I.AnalyzeItem(id, original, _NOW.t)
        check("default classifies 60% bait", original[1].bait, true)
        GM.Model.SetPref("tuning.ah.intel.baitDrop", 0.55)
        local changed = asks("TuningBait")
        I.AnalyzeItem(id, changed, _NOW.t)
        check("changed bait ceiling applies on the next scan", changed[1].bait, nil)
        GM.Model.SetPref("tuning.ah.intel.baitDrop", nil)
        """)
    lua.execute("""GM.Widgets = {
	-- W.FitCount mirror (real impls live in Widgets.lua)
	FitCount = function(panel, top, rowH, fallback, bottom)
		local h = (type(panel) == 'table' and panel.GetHeight and panel:GetHeight()) or 0
		if type(h) ~= "number" or h <= 0 then return fallback end
		return math.max(0, math.floor((h - top - (bottom or 8)) / rowH))
	end,
        BindCommit = function(edit, fn) edit:SetScript("OnEnterPressed", fn) end,
        Btn = function(...) return RESET_TEST_BTN(...) end,
        Button = function(...) return RESET_TEST_BTN(...) end,
        Panel = function(...) return CreateFrame("Frame", nil, ...) end,
        TextRow = function(parent, opts)
            local row = CreateFrame("Frame", nil, parent)
            for _, col in ipairs(opts.cols) do row[col.key] = GM.MakeFontString(row) end
            return row
        end,
        SetPanelShown = function(frame, shown) frame:SetShown(shown) end,
        NewAppearance = function() end,
    }""")
    for module in ("Core/ViewMgr.lua", "AH/AHUI.lua", "Plan/ResetUI.lua"):
        load(module)
    lua.execute(VIEW_SCENARIO)
    lua.execute(LABEL_SCENARIO)
    print(f"{label}: {sum(results)}/{len(results)} checks passed")
    return all(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load addon Lua at this git ref")
    args = parser.parse_args()
    results = (run("Lua 5.1", lua51.LuaRuntime, args.ref),
               run("LuaJIT 2.1", luajit21.LuaRuntime, args.ref))
    raise SystemExit(0 if all(results) else 1)
