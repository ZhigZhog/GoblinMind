local _, GM = ...

-- Reset planner (model). A reset buys out a suppressed ladder and
-- relists at the pre-suppression anchor. The mod only supervises:
-- Intel's ladder walk qualifies opportunities, the user picks one,
-- PlanQueue runs it click by click. Every buy — the sweep, each
-- defense, the unwind — is a plan the user emits and executes.
--
-- Qualification is all of: the ladder under the anchor fits the
-- remaining exposure headroom (riskBudget × gold minus every tracked
-- position), velocity clears the veln confidence floor, and the
-- margin after AH cut and deposit meets minProfitMargin. Scope is
-- fungible stock (stackables — commodities on Forever); gear is out.

GM.Reset = {}
local R = GM.Reset
local floor, ceil, max, min = math.floor, math.ceil, math.max, math.min
local tinsert = table.insert
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

local function AuctionCut() return GM.Options.TuningValue("ah.model.cut") end
local DAY = 86400

R.opps = {}     -- itemID -> qualified opportunity (latest ladder)
R.rejects = {}  -- itemID -> reason, for signaled items that failed to qualify

local function Pref(k) return GM.Model and GM.Model.Pref(k) end
local Now = GM.Time.Now

local function StoredPositions()
	return GoblinMindHistory and GoblinMindHistory.resets
end

function R.Positions()
	GoblinMindHistory = GoblinMindHistory or {}
	GoblinMindHistory.resets = GoblinMindHistory.resets or {}
	return GoblinMindHistory.resets
end

local function StoredOpps()
	local byScope = GoblinMindHistory and GoblinMindHistory.resetOpps
	return byScope and byScope[GM.Scope()]
end

local function MeetsMargin(opp)
	return opp.margin >= (Pref("minProfitMargin") or 0)
end

local function LadderFresh(opp)
	if (opp.cut or 0.05) ~= AuctionCut()
		or (opp.minVelEvents or 5) ~= GM.Options.TuningValue("ah.model.velocityEvents") then
		return false
	end
	return not opp.fromBook or GM.AH.BookSnapshotFresh(opp.t)
end

local function EmittedVendorInfinite(id)
	local vInf = GoblinMindDB and GoblinMindDB.vendorInf
	return vInf and vInf[id]
end

function R.RestoreOpps()
	local saved = StoredOpps()
	if not saved then return end
	local positions = StoredPositions() or {}
	local book = GM.AH.book or {}
	for id, opp in pairs(saved) do
		if not EmittedVendorInfinite(id) and not positions[id]
			and book[id] and GM.AH.BookSnapshotFresh(opp.t) then
			if MeetsMargin(opp) then
				opp.fromBook = true
				if LadderFresh(opp) then R.opps[id] = opp end
			end
		else
			saved[id] = nil
		end
	end
end

local function SaveOpp(id, opp)
	local saved = StoredOpps()
	if not saved then
		if not opp then return end
		local scope = GM.Scope()
		GoblinMindHistory.resetOpps = GoblinMindHistory.resetOpps or {}
		saved = {}
		GoblinMindHistory.resetOpps[scope] = saved
	end
	saved[id] = opp
end

local function Held(pos) return max(0, (pos.bought or 0) - (pos.sold or 0)) end

-- planned capital not yet spent: the live reset plan's unclicked buy
-- legs for this item. Derived, never stored — a skipped, cleared or
-- superseded plan releases its reserve by construction
function R.Reserved(id)
	local PQ = GM.PlanQueue
	local plan = PQ and PQ.plan
	if not (plan and plan.reset == id) then return 0 end
	local sum = 0
	for i = PQ.stepIndex or 1, #plan.steps do
		local s = plan.steps[i]
		if s.kind == "buy" then
			sum = sum + (s.total or (s.unit or 0) * (s.qty or 0))
		end
	end
	return sum
end

-- capital still at risk: planned buys not yet clicked plus the cost
-- basis of every unit bought and not yet sold
function R.PositionExposure(pos)
	return R.Reserved(pos.itemID) + floor((pos.basis or 0) * Held(pos))
end

function R.Exposure(except)
	local sum = 0
	for id, pos in pairs(StoredPositions() or {}) do
		if id ~= except then sum = sum + R.PositionExposure(pos) end
	end
	return sum
end

function R.Headroom(gold, except)
	gold = gold or GetMoney()
	return max(0, floor(gold * (Pref("riskBudget") or 0)) - R.Exposure(except))
end

-- the floor the target never drops under: basis × (1 + minProfitMargin)
function R.Target(anchor, basis, margin)
	local fl = basis and basis > 0 and ceil(basis * (1 + margin)) or 0
	return max(anchor or 0, fl)
end

local function Velocity(id)
	local plan = GM.Trade and GM.Trade.PlanVelocity
	if plan then return plan(id) end
	local e = GM.ItemEntry(id)
	return e and e.vel, false
end

-- the lots a buy may take: listed by someone else, with a buyout
function R.Honest(l)
	local out = {}
	for _, a in ipairs(l) do
		if not a.own and not a.bidOnly and a.unit and a.unit > 0
			and a.qty and a.qty > 0 then
			out[#out + 1] = a
		end
	end
	return out
end
local Honest = R.Honest

local function Signal(id)
	local e = GM.ItemEntry(id)
	return e and type(e.reset) == "table" and e.reset or nil
end

function R.CheckPayload()
	local malformed
	for _, row in pairs(GM.EmittedItems() or {}) do
		local sig = row.reset
		if sig ~= nil then
			if type(sig) == "table" and type(sig.a) == "number"
				and type(sig.as) == "string" then return end
			malformed = true
		end
	end
	if malformed then
		GM.Print("reset data is out of date — run the current GoblinMind watcher, then /reload")
	end
end

-- a reset buys the whole ladder into one position — the group's
-- postCap is a total-listed budget, so a sweep larger than the cap
-- can never list what it bought; don't suggest it
local function FitsPostCap(id, qty)
	local ops = GM.Groups and GM.Groups.GetOps
		and GM.Groups.GetOps(id, "auctioning")
	local cap = ops and tonumber(ops.postCap)
	return not (cap and cap > 0 and qty > cap)
end

local function Qualify(id, l, sig, ctx)
	local anchor = sig and type(sig.a) == "number" and sig.a
	if not anchor then return nil, "no anchor" end
	if not (GM.AH.IsCommodity and GM.AH.IsCommodity(id)) then
		return nil, "unstackable"
	end
	if EmittedVendorInfinite(id) or (GM.Vendoring
		and GM.Vendoring.IsVendorInfinite
		and GM.Vendoring.IsVendorInfinite(id)) then
		return nil, "vendor infinite supply"
	end
	local ladder, qty, cost = {}, 0, 0
	for _, a in ipairs(Honest(l)) do
		if a.unit >= anchor then break end
		ladder[#ladder + 1] = a
		qty, cost = qty + a.qty, cost + a.unit * a.qty
	end
	if qty == 0 then return nil, "nothing under the anchor" end
	local vel, thin = Velocity(id)
	if not vel or vel <= 0 then return nil, "no velocity" end
	if thin then return nil, "thin velocity" end
	local gold = ctx.gold or GetMoney()
	local headroom = R.Headroom(gold)
	if cost > headroom then return nil, "over exposure headroom" end
	if not FitsPostCap(id, qty) then return nil, "sweep exceeds post cap" end
	local margin = Pref("minProfitMargin") or 0
	local avg = cost / qty
	local target = R.Target(anchor, avg, margin)
	local dep = (GM.AH.DepositCost and GM.AH.DepositCost(id, qty)) or 0
	local cut = AuctionCut()
	local proceeds = target * (1 - cut) - dep / qty
	local m = (proceeds - avg) / avg
	if m < margin then return nil, "under margin floor" end
	return {
		itemID = id, qty = qty, cost = cost, avg = ceil(avg),
		anchor = anchor, target = target, margin = m, deposit = dep,
		profit = floor(proceeds * qty - cost), vel = vel,
		cut = cut ~= 0.05 and cut or nil,
		minVelEvents = GM.Model.Pref("tuning.ah.model.velocityEvents")
			and GM.Options.TuningValue("ah.model.velocityEvents") or nil,
		-- the brain's modeled EV (demand sell-through × undercut risk)
		-- rides when the emit carried it — display + plan value only,
		-- it is never a qualification gate
		mev = sig.ev, muc = sig.uc, meq = sig.eq,
		days = qty / vel, headroom = headroom, lots = #ladder,
		cheapest = ladder[1].unit, t = ctx.t or Now(),
	}
end

-- pure qualification over one sorted ladder. Returns opp | nil, reason
function R.Qualify(id, l, ctx)
	return Qualify(id, l, Signal(id), ctx or {})
end

-- the defense read: new supply under the reset price
local function Threat(pos, l)
	local cut = pos.target * (1 - (Pref("resetDefendPct") or 0))
	local qty, cost = 0, 0
	for _, a in ipairs(Honest(l)) do
		if a.unit >= cut then break end
		qty, cost = qty + a.qty, cost + a.unit * a.qty
	end
	return qty > 0 and { qty = qty, cost = cost } or nil
end

-- Intel.AnalyzeLadder's hook: the ladder is sorted and in hand
function R.OnLadder(id, l, scanT, fromBook)
	if not (id and l) then return end
	local pos = R.Positions()[id]
	if pos then
		local best = Honest(l)[1]
		pos.marketBest = best and best.unit or nil
		pos.threat = Threat(pos, l)
		pos.seen = scanT
		return
	end
	local sig = Signal(id)
	local opp, why = Qualify(id, l, sig, { t = scanT })
	if opp then opp.fromBook = fromBook end
	R.opps[id] = opp
	SaveOpp(id, fromBook and opp or nil)
	R.rejects[id] = not opp and sig and next(sig) and why or nil
end

-- a targeted scan newer than the book: OnLadder already read its
-- ladder, which the book never gets
local function ScanFresh(id)
	return GM.AH.ScanAge and GM.AH.ScanAge(id) < math.huge
		and GM.AH.FreshSource(id) == "scan"
end

-- sold units come from the ledger's sell journal since tracking began
function R.Sync(pos)
	local st = GM.Ledger and GM.Ledger.Stats and GM.Ledger.Stats(pos.itemID)
	local sold = min(pos.bought or 0, max(0, (st and st.sellQ or 0) - (pos.sellBase or 0)))
	if sold > (pos.sold or 0) then
		pos.sold = sold
		pos.lastSale = Now()
	end
	local stale = (Pref("resetStaleDays") or 3) * DAY
	pos.stale = Now() - (pos.lastSale or pos.t0 or Now()) > stale or nil
	-- reconcile listed units to the auction snapshot — posts through
	-- other paths never hit OnStepDone but are position reality
	pos.posted = (GM.Inventory and GM.Inventory.PostedQty
		and GM.Inventory.PostedQty(pos.itemID)) or pos.posted
	-- live threat read: re-evaluate undercutting supply from the
	-- persisted book before each AH repaint, not just scan ticks — book
	-- lots carry no own-flag, so ListedAt filters our own listings
	local l = not ScanFresh(pos.itemID) and GM.AH.BookAsks
		and GM.AH.BookAsks(pos.itemID)
	if l then
		local clean = {}
		for _, a in ipairs(l) do
			if not (GM.Inventory and GM.Inventory.ListedAt
				and GM.Inventory.ListedAt(pos.itemID, a.unit)) then
				clean[#clean + 1] = a
			end
		end
		local best = clean[1]
		pos.marketBest = best and best.unit or pos.marketBest
		pos.threat = Threat(pos, clean)
	end
	-- abandoned: the plan left the queue (skipped, cleared, replaced)
	-- before any buy landed — nothing held, nothing at risk
	if (pos.bought or 0) == 0 and R.Reserved(pos.itemID) == 0 then
		R.Positions()[pos.itemID] = nil
		return "dropped"
	end
	-- won: every unit acquired has sold
	if (pos.bought or 0) > 0 and pos.sold >= pos.bought then
		R.Positions()[pos.itemID] = nil
		local est = floor(((st and st.sellAvg) or pos.target or 0)
			* pos.sold * (1 - AuctionCut())) - (pos.cost or 0)
		GM.Print(format("%sreset closed — %s: sold %d · est. profit %s%s|r",
			GM.CC("pos"), (GM.ItemName and GM.ItemName(pos.itemID)
				or tostring(pos.itemID)),
			pos.sold, est >= 0 and "+" or "-",
			GM.Money(math.abs(est))))
		return "won"
	end
end

function R.SyncAll()
	for _, pos in pairs(R.Positions()) do R.Sync(pos) end
end

local function Link(id) return GM.ItemLink and GM.ItemLink(id) end

local function StackSize(id)
	local ops = GM.Groups and GM.Groups.GetOps and GM.Groups.GetOps(id, "auctioning")
	local s = ops and tonumber(ops.stackSize)
	if s and s > 0 then return s end
	local _, _, _, _, _, _, _, maxStack = GetInfo(id)
	return maxStack and maxStack > 1 and maxStack or nil
end

-- the multistack post leg: one step per stack, each repriced at its click
local function PostSteps(steps, id, qty, unit, extra)
	local stack = StackSize(id) or qty
	local rem = qty
	while rem > 0 do
		local n = min(rem, stack)
		local s = { kind = "post", itemID = id, item = Link(id), qty = n,
			unit = unit, reprice = true, reset = id, commodity = true }
		for k, v in pairs(extra or {}) do s[k] = v end
		tinsert(steps, s)
		rem = rem - n
	end
end

local function BuyLeg(steps, id, qty, cost, extra)
	local s = { kind = "buy", itemID = id, item = Link(id), qty = qty,
		unit = ceil(cost / qty), total = cost, commodity = true, reset = id }
	for k, v in pairs(extra or {}) do s[k] = v end
	tinsert(steps, s)
	tinsert(steps, { kind = "mailcollect", itemID = id, item = Link(id),
		qty = qty, bagBase = GM.BagCount and GM.BagCount(id) or 0,
		name = "collect from mail" })
end

local function Plan(id, steps, what, spend, ev)
	return { itemID = id, mode = "reset", reset = id, steps = steps,
		spend = spend or 0, ev = ev or 0, name = what }
end

-- empty carried-bag slots — the physical bound on one sweep cycle.
-- EachBagSlot skips empties by design, so count them directly.
-- nil = the client can't say (no container API)
function R.FreeCarry()
	local num = C_Container and C_Container.GetContainerNumSlots
	local info = C_Container and C_Container.GetContainerItemInfo
	if not (num and info) then return nil end
	local free = 0
	for _, bag in ipairs(GM.CarriedContainerList()) do
		for slot = 1, num(bag) or 0 do
			if not ((info(bag, slot) or {}).itemID) then
				free = free + 1
			end
		end
	end
	return free
end

-- user-picked: emit the sweep + relist and start tracking. The ladder
-- sweeps in carry-sized batches — buy what fits, collect, post it,
-- then the emptied bags take the next batch.
function R.Emit(id)
	local opp = R.opps[id]
	if not opp then return nil, "no qualified reset for this item" end
	if not LadderFresh(opp) then return nil, "reset ladder expired — scan again" end
	if R.Positions()[id] then return nil, "already tracking this reset" end
	if opp.cost > R.Headroom() then return nil, "over exposure headroom" end
	if not FitsPostCap(id, opp.qty) then return nil, "sweep exceeds post cap" end
	if not MeetsMargin(opp) then return nil, "under margin floor" end
	local free = R.FreeCarry()
	if free == 0 then
		return nil, "bags full — the sweep collects into your bags; free a slot"
	end
	local _, _, _, _, _, _, _, maxStack = GetInfo(id)
	local cap = free and free * (maxStack or 1) or opp.qty
	local steps, rem = {}, opp.qty
	while rem > 0 do
		local n = min(rem, cap)
		BuyLeg(steps, id, n, ceil(opp.cost * n / opp.qty))
		PostSteps(steps, id, n, opp.target)
		rem = rem - n
	end
	local plan = Plan(id, steps, "reset", opp.cost, opp.mev or opp.profit)
	local ok, err = GM.PlanQueue.Enqueue(plan)
	if not ok then return nil, err end
	local st = GM.Ledger and GM.Ledger.Stats and GM.Ledger.Stats(id)
	R.Positions()[id] = {
		itemID = id, t0 = Now(), anchor = opp.anchor, target = opp.target,
		basis = 0, cost = 0, avg = opp.avg,
		bought = 0, posted = 0, sold = 0, sellBase = st and st.sellQ or 0,
	}
	R.opps[id] = nil
	SaveOpp(id, nil)
	return plan
end

-- follow-up buyout of supply under the reset price, bounded by the
-- headroom left after every tracked position (this one included)
function R.Defend(id)
	local pos = R.Positions()[id]
	local th = pos and pos.threat
	if not th then return nil, "nothing listed under the reset price" end
	local room = R.Headroom()
	if room <= 0 then return nil, "no exposure headroom left" end
	local qty, cost = th.qty, th.cost
	if cost > room then
		local unit = cost / qty
		qty = floor(room / unit)
		cost = ceil(qty * unit)
		if qty <= 0 then return nil, "headroom can't cover one unit" end
	end
	local steps = {}
	BuyLeg(steps, id, qty, cost, { defense = true })
	PostSteps(steps, id, qty, pos.target)
	local ok, err = GM.PlanQueue.Enqueue(Plan(id, steps, "defend", cost,
		floor(pos.target * (1 - AuctionCut()) * qty - cost)))
	if not ok then return nil, err end
	pos.threat = nil
	return true
end

-- abort: cancel our listings and relist everything at market-best,
-- even under basis — recovering capital beats waiting on a dead thesis
function R.Abort(id)
	local pos = R.Positions()[id]
	if not pos then return nil, "not tracking this item" end
	-- the live sweep or defense dies with the thesis: its buys must not
	-- stay one click from spending on an untracked item
	local PQ = GM.PlanQueue
	if PQ.plan and PQ.plan.reset == id then
		-- an unconfirmed quote belongs to the dropped buy (it expires
		-- server-side, as on Skip); a confirmed one is a purchase in
		-- flight that the success event still has to book
		local pc = GM.AH.pendingConfirm
		if pc and pc.itemID == id and not pc.sent and not pc.marketAsk then
			GM.AH.pendingConfirm = nil
		end
		PQ.Dequeue("clear")
	end
	local held = Held(pos)
	local steps, listed = {}, 0
	for fp, a in pairs(GM.Inventory and GM.Inventory.auctions or {}) do
		if a.itemID == id and not a.sold and (a.qty or 0) > 0 then
			-- a.keys = one key per identical listing collapsed into
			-- this row — each needs its own cancel
			for _, k in ipairs(a.keys or { a.aid or a.idx or fp }) do
				tinsert(steps, { kind = "cancel", auctionID = k, itemID = id,
					item = Link(id), qty = a.qty, unit = a.buyout })
				listed = listed + a.qty
			end
		end
	end
	if #steps > 0 or held > 0 then
		-- cancelled listings come back through the mail on this client;
		-- the collect waits on what was listed, not what's already bagged
		if #steps > 0 then
			tinsert(steps, { kind = "mailcollect", itemID = id,
				item = Link(id), qty = listed,
				bagBase = GM.BagCount and GM.BagCount(id) or 0,
				name = "collect from mail" })
		end
		local e = GM.ItemEntry(id)
		PostSteps(steps, id, held, pos.marketBest or (e and e.mb) or pos.anchor,
			{ unwind = true })
		local ok, err = GM.PlanQueue.Enqueue(Plan(id, steps, "unwind"))
		if not ok then return nil, err end
	end
	R.Positions()[id] = nil
	return true
end

-- PlanQueue: every executed step of a reset plan lands here
function R.OnStepDone(step)
	local pos = R.Positions()[step.reset]
	if not pos then return end
	if step.kind == "buy" then
		local cost = step.total or (step.unit or 0) * (step.qty or 0)
		pos.bought = (pos.bought or 0) + (step.qty or 0)
		pos.cost = (pos.cost or 0) + cost
		pos.basis = pos.cost / max(pos.bought, 1)
		pos.target = R.Target(pos.anchor, pos.basis, Pref("minProfitMargin") or 0)
	elseif step.kind == "post" then
		pos.posted = (pos.posted or 0) + (step.qty or 0)
	end
end

-- click-time price for a reset post. Normal leg: the target, or hold
-- while new supply sits under it (that calls for a defense, not a
-- relist). Unwind leg: market-best minus undercut, wherever it lands —
-- abort already dropped the position, so it must not need one.
function R.RepriceStep(step)
	local pos = R.Positions()[step.reset]
	local cheapest
	if pos and ScanFresh(step.itemID) then
		cheapest = pos.marketBest
	elseif GM.Auctioning and GM.Auctioning.MarketCheapest then
		cheapest = GM.Auctioning.MarketCheapest(step.itemID)
	end
	if step.unwind then
		local ops = GM.Groups and GM.Groups.GetOps
			and GM.Groups.GetOps(step.itemID, "auctioning")
		local under = ops and tonumber(GM.Groups.EvalOp(ops, "undercut", step.itemID)) or 1
		if cheapest then step.unit = max(1, cheapest - under) end
		return step.unit
	end
	if not pos then return nil, "reset no longer tracked" end
	-- supply the live sweep has yet to buy is ours, not a threat: a
	-- multi-batch sweep relists batch 1 before buying batch 2
	local cut = pos.target * (1 - (Pref("resetDefendPct") or 0))
	if cheapest and cheapest < cut and R.Reserved(step.reset) == 0 then
		return nil, "supply listed under the reset price — defend first"
	end
	step.unit = pos.target
	return step.unit
end

-- RESCAN on a reset plan re-reads the ladder (Intel re-runs the hook);
-- the plan stands and each click reprices
function R.Rescan(plan, onDone)
	local id = plan and plan.reset
	if not (id and GM.AH.ScanItem) then return end
	GM.AH.ScanItem(id, GetInfo(id), function()
		R.SyncAll()
		if onDone then onDone() end
	end)
end

-- view model: opportunities by profit, positions with live state
-- the brain's solver portfolio for this scope: ranked picks it would
-- spend the risk budget on. Display-only — execution stays click-gated
-- and every buy still re-checks live headroom at its own click.
function R.Plan()
	local db = GoblinMindDB
	local r = db and db.realms and db.realms[GM.Scope()]
	local p = r and r.plan
	if type(p) == "table" and type(p.p) == "table" then return p end
end

function R.PlanRank()
	local plan = R.Plan()
	if not plan then return nil end
	local rank = {}
	for _, pick in ipairs(plan.p) do rank[pick.i] = pick.r end
	return rank
end

function R.Data()
	local opps, rows = {}, {}
	for _, o in pairs(R.opps) do
		if LadderFresh(o) and MeetsMargin(o) then opps[#opps + 1] = o end
	end
	local rank = R.PlanRank()
	for _, o in ipairs(opps) do o.prank = rank and rank[o.itemID] end
	-- solver picks first in portfolio order, then the leftovers by
	-- deterministic profit — the queue is the solver's sequence
	table.sort(opps, function(a, b)
		if (a.prank ~= nil) ~= (b.prank ~= nil) then return a.prank ~= nil end
		if a.prank and b.prank and a.prank ~= b.prank then
			return a.prank < b.prank end
		return a.profit > b.profit
	end)
	for _, p in pairs(StoredPositions() or {}) do
		local row = {}
		for k, v in pairs(p) do row[k] = v end
		row.exposure = R.PositionExposure(p)
		rows[#rows + 1] = row
	end
	table.sort(rows, function(a, b) return (a.t0 or 0) < (b.t0 or 0) end)
	return { opps = opps, positions = rows, headroom = R.Headroom(),
		exposure = R.Exposure() }
end

-- positions the user has to look at: under attack or gone stale
function R.Alerts()
	local n = 0
	for _, p in pairs(R.Positions()) do
		if p.threat or p.stale then n = n + 1 end
	end
	return n
end
