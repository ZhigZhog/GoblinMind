local _, GM = ...

-- Part 6b: sniper feed. ReplicateItems dumps the entire book (read
-- query, safe on a timer — TSM does the same). Results carry link +
-- stackSize + buyout but NO auctionID, so hits only DETECT: a buy
-- or bid click re-queries the item's book for the next click —
-- detection and purchase stay separate hardware clicks.

GM.Sniper = { hits = {}, snapshot = nil, lastT = 0 }
local N = GM.Sniper

-- shared filter state — SniperUI toggles these, task surfaces read
-- them through PendingCount so "N sniper hits" always means the
-- actionable feed, not the raw row dump. SOON defaults on: sniping
-- targets listings expiring inside 2h, not the whole book.
N.filters = { soon = true }

-- cheapest actionable price for a hit: a +1c bid when the listing
-- carries bid data, else the lot buyout
local function ActionCost(h)
	local live = h.live
	local bid = (live and ((live.bid and live.bid > 0 and live.bid + 1) or live.minBid))
		or (h.bid and h.bid > 0 and h.bid + 1)
	local lot = (live and live.total) or ((h.unit or math.huge) * (h.qty or 1))
	return math.min(bid or math.huge, lot or math.huge)
end

local function PassSoon(h, live, now)
	if not now then return true end
	-- soon = expiring inside 2h. Estimates count (transition-pinned
	-- or midpoint); a 0 tl means "field unpopulated" — not
	-- "expires now" — and nil means no data (commodities) — both
	-- can never be "expiring", so they hide.
	local tl = (live and live.tl and live.tl > 0 and live.tl)
		or (h.tlex and h.tlex > now and (h.tlex - now))
		or (h.tl and h.tl > 0 and h.tl)
	return tl and tl <= 7200 or false
end

local function PassFilters(h, bid, money, now)
	-- biddable = the listing has a bid path: live data confirmed an
	-- auctionID, or the snapshot carried a bid field at all
	if bid and not ((h.live and h.live.id) or h.bid ~= nil
			or (h.live and h.live.minBid)) then
		return false
	end
	if money and ActionCost(h) > money then return false end
	return PassSoon(h, h.live, now)
end

local function FilterContext()
	local f = N.filters
	if not f then return end
	return f.bid, f.gold and (GetMoney and GetMoney() or 0), f.soon and GetTime()
end

function N.PassFilters(h)
	return PassFilters(h, FilterContext())
end

function N.PassSoon(h, live)
	return PassSoon(h, live, N.filters.soon and GetTime())
end

function N.PendingCount()
	local n = 0
	for _, h in ipairs(N.hits) do
		if not h.done and N.PassFilters(h) then n = n + 1 end
	end
	return n
end

local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo
local Now = debugprofilestop or function() return GetTime() * 1000 end
local CAP = 50

-- ============ replicate scan ============

function N.Scan()
	GM.AH.FullScan() -- shared book pass; subscribers get the raw rows
end

-- price cap for a hit: sniper.belowPrice expr, else belowPct of market
local function PriceCap(itemID, ops, bk)
	local cap = GM.Groups.EvalOp(ops, "belowPrice", itemID)
	-- corrupted market data can explode the expression into
	-- e+45-scale caps — a cap above ~1M gold flags every listing as
	-- a hit, so treat it as no usable cap
	if cap and cap > 1e10 then return nil end
	if cap then return cap end
	local e = GM.ItemEntry(itemID, bk)
	local m = GM.Price("dbmarket", itemID)
	local pct = tonumber(ops.belowPct) or 20
	return m and floor(m * (1 - pct / 100)) or nil
end

local function ByDiscount(a, b)
	local ap, bp = a.pct or 999, b.pct or 999
	if ap ~= bp then return ap < bp end
	return a.key < b.key
end

-- Uncapped, deduplicated alerts in reverse insertion order so a filter
-- change can re-rank them without fetching another snapshot.
local candidates, filterVersion = {}, 0

local function ResolveName(h)
	-- Leave unresolved names to SniperUI's async item data refresh.
	local ok, name = pcall(GetInfo, h.itemID)
	return (ok and type(name) == "string" and name ~= "" and name) or GM.LinkName(h.link)
end

local function SelectHits(source, checkpoint)
	local bid, money, now = FilterContext()
	local filtering = bid or money or now
	local eligible, filtered = {}, 0
	-- Keep a small prefix plus room for any displayed hits that
	-- are dismissed between slices. Reuse the same sliced sort to
	-- prune batches, then skip discounts worse than the cutoff.
	local limit, cutoff = CAP + #N.hits, nil
	for i = #source, 1, -1 do
		local h = source[i]
		if not h.done then
			if not filtering or PassFilters(h, bid, money, now) then
				if not cutoff or ByDiscount(h, cutoff) then
					eligible[#eligible + 1] = h
					if #eligible == limit + 128 then
						GM.AH.SortBookRows(eligible, ByDiscount, checkpoint, limit)
						cutoff = eligible[limit]
						for j = #eligible, limit + 1, -1 do eligible[j] = nil end
					end
				end
			else
				filtered = filtered + 1
			end
		end
		if checkpoint then checkpoint() end
	end
	GM.AH.SortBookRows(eligible, ByDiscount, checkpoint, limit)
	local hits = {}
	for _, h in ipairs(eligible) do
		if not h.done then
			h.name = h.name or ResolveName(h)
			hits[#hits + 1] = h
		end
		if #hits == CAP then break end
	end
	return hits, filtered
end

function N.SetFilter(key, enabled)
	N.filters[key] = enabled
	filterVersion = filterVersion + 1
	local source, version = candidates, filterVersion
	local checks, deadline = 0, 0
	local worker = coroutine.create(function()
		local hits, filtered = SelectHits(source, function()
			checks = checks + 1
			if checks == 32 then
				checks = 0
				if Now() >= deadline then coroutine.yield() end
			end
		end)
		N.hits, N.filtered = hits, filtered
		GM.View.Refresh("sniper")
	end)
	local function Slice()
		if version ~= filterVersion or source ~= candidates then return end
		deadline = Now() + 8
		local ok, err = coroutine.resume(worker)
		if not ok then error(err) end
		if coroutine.status(worker) ~= "dead" then GM.Time.After(0, Slice) end
	end
	Slice()
end

function N.Collect(rows, _, checkpoint)
	local now = {}
	local previous, scanT = N.snapshot, GM.AH.bookT

	-- hit eval is heavy (GetOps+EvalOp per row) — cache the cap per
	-- itemID and spread the work across frames
	local caps, hits, lastReport, bad, nFresh = {}, {}, 0, 0, 0
	-- one bad row must not kill the chain — an error inside the
	-- slice means GM.After never reschedules and the last
	-- "evaluating" line freezes forever (bid-only rows carry nil
	-- unit: the `c.unit <= cap` compare throws). pcall each row
	-- and count the skips for the completion line
	local function EvalRow(r)
		-- cap cache keys by book key — variants of one item get
		-- their own cap (a cheap "of the Owl" lot must not undercut-
		-- flag against the base item's market)
		local ck = r.bk or r.id
		local cap = caps[ck]
		if cap == nil then
			cap = PriceCap(r.id, GM.Groups.GetOps(r.id, "sniper"), r.bk) or false
			caps[ck] = cap
		end
		if cap and r.unit and r.unit <= cap then
			local m = GM.Price("dbmarket", r.id)
			hits[#hits + 1] = {
				itemID = r.id, bk = r.bk, qty = r.qty, unit = r.unit,
				key = r.key, bid = r.bid, tl = r.tl, tlex = r.tlex, link = r.link,
				cap = cap, pct = m and m > 0 and (r.unit / m * 100) or nil,
				hit = true,
			}
		end
	end
	for i, r in ipairs(rows) do
		now[r.key] = true
		if r.id and not r.own and (not previous or not previous[r.key]) then
			nFresh = nFresh + 1
			if not pcall(EvalRow, r) then bad = bad + 1 end
		end
		if checkpoint then
			checkpoint()
			if i < #rows and i % 32 == 0 then
				local t = Now()
				if t - lastReport > 400 then
					lastReport = t
					GM.PlanQueue.Progress(i / #rows)
					GM.PlanQueue.ScanStatus(GM.CC("textDim") ..
						format("sniper: evaluating %d/%d listings|r", i, #rows))
				end
			end
		end
	end

	-- Keep one row per key at its last array slot, but upgrade the
	-- kept row to the SOONEST expiry — identical link/stack/buyout
	-- lots differ only in time-left, and urgency is what the sniper
	-- surfaces (the old last-wins dedupe kept whichever the buffer
	-- ordered last; two sellers' identical lots could mask a SOON).
	-- tlex is absolute GetTime-based, tl is seconds-left — normalize
	-- to "expires in" before comparing
	local now_ = GetTime()
	local function ExpIn(h)
		return (h.tlex and h.tlex - now_) or (h.tl and h.tl > 0 and h.tl)
			or math.huge
	end
	local seen, nextCandidates = {}, {}
	for i = #hits, 1, -1 do
		local h = hits[i]
		local j = seen[h.key]
		if not j then
			seen[h.key] = i
		elseif ExpIn(h) < ExpIn(hits[j]) then
			hits[j] = h
		end
		if checkpoint then checkpoint() end
	end
	for i = #hits, 1, -1 do
		if seen[hits[i].key] == i then
			nextCandidates[#nextCandidates + 1] = hits[i]
		end
		if checkpoint then checkpoint() end
	end
	for _, h in ipairs(candidates) do
		if not h.done and not seen[h.key] and (not previous or now[h.key]) then
			seen[h.key] = true
			nextCandidates[#nextCandidates + 1] = h
		end
		if checkpoint then checkpoint() end
	end
	local version, filtered
	repeat
		version = filterVersion
		hits, filtered = SelectHits(nextCandidates, checkpoint)
	until version == filterVersion
	candidates, N.hits, N.filtered = nextCandidates, hits, filtered
	N.snapshot, N.lastT = now, scanT
	GM.PlanQueue.Progress(nil)

	local msg = previous
		and format("sniper: %d new listings, %d hits", nFresh, #hits)
		or format("sniper: book primed — %d auctions, %d hits", #rows, #hits)
	if bad and bad > 0 then
		msg = msg .. format(" · %d skipped", bad)
	end
	GM.Shopping.Status(GM.CC("textDim") .. msg .. "|r")
	-- progress reported through ScanStatus, so completion has to go
	-- through it too — otherwise the last "evaluating" line stays
	-- frozen in the AH footer / planner summary
	GM.PlanQueue.ScanStatus(GM.CC("textDim") .. msg .. "|r")
	GM.View.Refresh("sniper")
end

GM.AH.bookSubs[#GM.AH.bookSubs + 1] = N.Collect

-- ============ auto-refresh while the sniper pane is open ============

local autoOn = false
function N.AutoRunning() return autoOn end

-- the auto loop lives while the sniper feed window is open
local function AnySniperUI()
	return GM.View.IsShown("sniper")
end

function N.StartAuto()
	if autoOn then return end
	autoOn = true
	local function loop()
		if not AnySniperUI() then
			autoOn = false
			return
		end
		if GM.AH.open then N.Scan() end
		local rt = tonumber(GM.Groups.GetOps(nil, "sniper").refreshTime) or 60
		-- replicate scans are the heaviest thing we do — 5 min floor
		GM.Time.After(math.max(rt, 300), loop)
	end
	loop()
end
