local _, GM = ...

-- Buyout ladder (model). Buys every honest ask from the cheapest up
-- to a unit-price ceiling, optionally capped at a quantity, outside
-- reset planning: no anchor, no relist, no tracked position. Lot
-- filtering and the free-bag count are the reset sweep's own helpers,
-- and the plan runs click by click in PlanQueue like every other buy.

GM.Ladder = {}
local LD = GM.Ladder
local floor, ceil, min = math.floor, math.ceil, math.min
local tinsert = table.insert
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

local function ByUnit(a, b) return a.unit < b.unit end

-- the lots a buyout takes: honest asks at or under maxUnit, cheapest
-- first, until maxQty units, the gold, or the free bag slots run out
-- (collected stock stays in the bags, so they bound the whole ladder).
-- Commodities fill level by level, so the last level may be taken in
-- part; other items buy whole lots and need the auction id only a
-- live scan carries. Returns lots, qty, cost, commodity, skipped
-- (lots with no id)
function LD.Select(id, asks, opts)
	local commodity = GM.AH.IsCommodity and GM.AH.IsCommodity(id) or false
	local stack = opts.stack or 1
	local want = opts.maxQty or math.huge
	if commodity and opts.slots then want = min(want, opts.slots * stack) end
	local gold = opts.gold or GetMoney()
	local honest = GM.Reset.Honest(asks or {})
	table.sort(honest, ByUnit)
	local lots, qty, cost, used, skipped = {}, 0, 0, 0, 0
	for _, a in ipairs(honest) do
		if a.unit > opts.maxUnit or qty >= want then break end
		if commodity then
			local n = min(a.qty, want - qty, floor((gold - cost) / a.unit))
			if n <= 0 then break end
			tinsert(lots, { unit = a.unit, qty = n, total = a.unit * n })
			qty, cost = qty + n, cost + a.unit * n
		elseif not a.id then
			skipped = skipped + 1
		else
			local total = a.total or a.unit * a.qty
			local slots = ceil(a.qty / stack)
			if qty + a.qty <= want and cost + total <= gold
				and (not opts.slots or used + slots <= opts.slots) then
				tinsert(lots, { unit = a.unit, qty = a.qty, total = total, id = a.id })
				qty, cost, used = qty + a.qty, cost + total, used + slots
			end
		end
	end
	return lots, qty, cost, commodity, skipped
end

-- emit the buyout plan for one item's scanned ask ladder.
-- opts = { maxUnit = copper ceiling per unit, maxQty = optional cap,
--   key = the scanned variant's itemKey, kept for RESCAN }
function LD.Emit(id, asks, opts)
	opts = opts or {}
	if not (id and opts.maxUnit and opts.maxUnit > 0) then
		return nil, "set a unit-price ceiling for the ladder"
	end
	if opts.maxQty and opts.maxQty <= 0 then return nil, "quantity must be positive" end
	local pc = GM.AH.pendingConfirm
	if pc and pc.sent and pc.itemID == id then
		return nil, "wait for the current purchase to finish"
	end
	local free = GM.Reset.FreeCarry()
	if free == 0 then
		return nil, "bags full — the ladder collects into your bags; free a slot"
	end
	local _, _, _, _, _, _, _, maxStack = GetInfo(id)
	local lots, qty, cost, commodity, skipped = LD.Select(id, asks, {
		maxUnit = opts.maxUnit, maxQty = opts.maxQty, gold = opts.gold,
		slots = free, stack = maxStack and maxStack > 0 and maxStack or 1 })
	if qty == 0 then
		return nil, skipped > 0 and "scan the item — book lots can't be bought out"
			or "nothing you can afford is listed at or under that price"
	end
	local link = GM.ItemLink and GM.ItemLink(id)
	local steps = {}
	if commodity then
		-- one purchase: the server fills cheapest-first, so the quote
		-- should match the selected lots' total; maxUnit refuses a
		-- quote that drifted past the ceiling
		tinsert(steps, { kind = "buy", itemID = id, item = link, qty = qty,
			unit = ceil(cost / qty), total = cost, commodity = true, ladder = true,
			maxUnit = opts.maxUnit })
	else
		for _, lot in ipairs(lots) do
			tinsert(steps, { kind = "buy", itemID = id, item = link, qty = lot.qty,
				unit = lot.unit, total = lot.total, auctionID = lot.id, ladder = true })
		end
	end
	tinsert(steps, { kind = "mailcollect", itemID = id, item = link, qty = qty,
		bagBase = GM.BagCount and GM.BagCount(id) or 0, name = "collect from mail" })
	local plan = { itemID = id, mode = "ladder", name = "buyout ladder",
		itemKey = opts.key, steps = steps, spend = cost, qty = qty,
		maxUnit = opts.maxUnit, maxQty = opts.maxQty }
	local ok, err = GM.PlanQueue.Enqueue(plan)
	if not ok then return nil, err end
	-- a quote the replaced plan staged would be confirmed under this
	-- one (the planner matches quotes by item); it expires server-side
	if pc and not pc.sent and not pc.marketAsk and pc.itemID == id then
		GM.AH.pendingConfirm = nil
	end
	return plan
end

-- a skipped buy takes its units out of the collect
function LD.OnSkip(plan, idx)
	local step = plan.steps[idx]
	for i = idx + 1, #plan.steps do
		local c = plan.steps[i]
		if c.kind == "mailcollect" then
			c.qty = c.qty - step.qty
			if c.qty <= 0 then table.remove(plan.steps, i) end
			break
		end
	end
	plan.spend = math.max(0, (plan.spend or 0) - (step.total or 0))
	plan.qty = math.max(0, (plan.qty or 0) - step.qty)
end

-- RESCAN re-reads the ladder and re-emits what is still listed under
-- the ceiling; units already bought come off the quantity cap
function LD.Rescan(plan, onDone)
	local PQ = GM.PlanQueue
	local id = plan.itemID
	local bought = 0
	for i = 1, (PQ.stepIndex or 1) - 1 do
		local s = plan.steps[i]
		if s and s.kind == "buy" then bought = bought + (s.qty or 0) end
	end
	local maxQty = plan.maxQty and plan.maxQty - bought
	if maxQty and maxQty <= 0 then return nil, "ladder quantity already bought" end
	GM.AH.ScanItem(id, GetInfo(id), function(asks)
		local ok, err = LD.Emit(id, asks,
			{ maxUnit = plan.maxUnit, maxQty = maxQty, key = plan.itemKey })
		if onDone then onDone(ok, err) end
	end, plan.itemKey)
	return true
end
