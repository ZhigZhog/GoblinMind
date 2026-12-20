local _, GM = ...

-- Price history — self-recorded market-value snapshots. TSM's AppData
-- exposes no per-item series, so we keep our own: one global snapshot
-- whenever at least MIN_GAP has passed (login + an hourly ticker).
-- Each item stores a packed "t.p.s.n,…" string (supply + lots came
-- with the market terminal; the parser tolerates old "t.p" points)
-- so the SavedVariable stays small.

GM.History = {}

local MAX_AGE = 8 * 86400 -- keep a week plus margin
local MAX_PTS = 56      -- per-item cap — 7d at the 3h minimum gap
local MIN_GAP = 3 * 3600
local SLICE_MS = 6      -- per-frame budget when spreading a snapshot
local CHECK_EVERY = 16

local function NowMs()
	if debugprofilestop then return debugprofilestop() end
	return GetTime() * 1000
end

local snapGen = 0

local function PruneRemoved(history, items, now)
	local cutoff = now - MAX_AGE
	for id, s in pairs(history) do
		if items[id] == nil then
			local latest = tonumber(s:match("^.*,(%d+)%.") or s:match("^(%d+)%."))
			if not latest or latest < cutoff then history[id] = nil end
		end
	end
end

-- One-shot heal: the emit's healHist lists iids whose recorded
-- series must be dropped (data-model bugs can poison mkt — e.g.
-- lot-total prices read as per-unit, or an ask ceiling folded as
-- "the market"). Every store is scrubbed (db.items + xitems scopes)
-- and db.healT stamps the applied emit so the pass is idempotent.
local function HealFromEmit(db)
	local hh = GoblinMindDB and GoblinMindDB.healHist
	if not hh or not hh.t or (db.healT or 0) >= hh.t then return end
	local n = 0
	local function scrub(tbl)
		if not tbl then return end
		for _, iid in ipairs(hh.iids or {}) do
			if tbl[iid] then tbl[iid] = nil; n = n + 1 end
		end
	end
	scrub(db.items)
	for scope, tbl in pairs(db.xitems or {}) do scrub(tbl) end
	db.healT = hh.t
	if n > 0 and GM.Print then
		GM.Print("price history healed: " .. n .. " series dropped")
	end
end

function GM.History.Init()
	snapGen = snapGen + 1
	GoblinMindHistory = GoblinMindHistory or { items = {}, lastT = 0 }
	GM.History.db = GoblinMindHistory
	HealFromEmit(GoblinMindHistory)
	GM.History.Snapshot()
	GM.Time.After(3600, GM.History.Tick)
end

function GM.History.Tick()
	GM.History.Snapshot()
	GM.Time.After(3600, GM.History.Tick)
end

-- The series store for a scope: the player's FACTION scope keeps the
-- legacy db.items table; every other scope lives in db.xitems[scope].
-- "Active scope writes db.items" mixed markets whenever a snapshot
-- fired inside a goblin session — the store must answer by scope
-- name, never by which market happened to be open.
local function storeFor(scope, create)
	local db = GM.History.db
	if not db or not scope then return nil end
	local fscope = (GM.ScopeFac and GM.ScopeFac(GM.Faction()))
		or GM.ScopeFor(GM.Faction())
	if scope == fscope then return db.items end
	db.xitems = db.xitems or {}
	if create and not db.xitems[scope] then db.xitems[scope] = {} end
	return db.xitems[scope]
end

function GM.History.Snapshot()
	local db = GM.History.db
	if not db then return end
	HealFromEmit(db)
	local now = time()
	if now - (db.lastT or 0) < MIN_GAP then return end
	local items = GM.EmittedItems()
	if not items then return end
	local startMs = NowMs()
	db.lastT = now
	local book = GM.AH and GM.AH.book
	-- series sets: the PLAYER-FACTION scope keeps writing db.items
	-- (the legacy store every consumer already reads); EVERY other
	-- scope — neutral, cross-faction — writes db.xitems[scope].
	-- Keyed by scope, not by activity: at a goblin house the active
	-- scope IS -Neutral, and stamping its prices into db.items was
	-- the faction-series poisoning MarketFaction exists to prevent.
	local ownScope = GM.Scope()
	local sets = { { tbl = storeFor(ownScope, true), items = items,
		own = true } }
	local realms = GoblinMindDB and GoblinMindDB.realms
	if realms then
		for scope, rd in pairs(realms) do
			if scope ~= ownScope and rd.items then
				sets[#sets + 1] = { tbl = storeFor(scope, true),
					items = rd.items, scope = scope }
			end
		end
	end
	-- flatten to a (set, id) work queue — the chunk budget is shared
	-- across scopes
	local jobs, n = {}, 0
	for _, set in ipairs(sets) do
		PruneRemoved(set.tbl, set.items, now)
		for id in pairs(set.items) do
			n = n + 1
			jobs[n] = { set = set, id = id }
		end
	end
	snapGen = snapGen + 1
	local gen = snapGen
	local i = 1
	local firstDeadline = startMs + SLICE_MS
	local inStep, reentered = false, false
	local function Step()
		if gen ~= snapGen or GM.History.db ~= db then return end
		if inStep then
			reentered = true
			return
		end
		local deadline = firstDeadline or (NowMs() + SLICE_MS)
		firstDeadline = nil
		local checks = 0
		while i <= n do
			local job = jobs[i]
			i = i + 1
			local id, set = job.id, job.set
			local p, b
			if set.own then
				p = GM.Price("dbmarket", id)
				b = book and book[id]
			else
				-- foreign scope: its own emitted row via the X.A read
				-- layer; supply tail from ITS stored book, never the
				-- live one. A young scope emits wall-only rows —
				-- mbx/mb carry the market read until p/mkt warm up.
				local e = GM.ItemEntryFor
					and GM.ItemEntryFor(set.scope, id)
				p = e and (e.p or e.mkt or e.mbx or e.mb)
				local sb = GM.db and GM.db.books
					and GM.db.books[set.scope]
				b = sb and sb.items
					and (sb.items[id] or sb.items[tostring(id)])
			end
			-- no model price yet? the observed wall IS the series on
			-- a young market — the same read NormalRef posts against.
			-- (-1 is the "no second rung" sentinel, not a price.)
			if not p and b then
				p = (b.mbx and b.mbx > 0 and b.mbx)
					or (b.mb and b.mb > 0 and b.mb)
			end
			if p then
				local tail = b and ("." .. (b.sup or 0) .. "." .. (b.n or 0))
					or ""
				local s = set.tbl[id]
				set.tbl[id] = GM.History.Prune(
					(s and s .. "," or "") .. now .. "." .. floor(p) .. tail, now)
			end
			checks = checks + 1
			if checks == CHECK_EVERY then
				checks = 0
				if i <= n and NowMs() >= deadline and GM.Time and GM.Time.After then
					reentered = false
					inStep = true
					GM.Time.After(0, Step)
					inStep = false
					if not reentered then return end
					deadline = NowMs() + SLICE_MS
				end
			end
		end
	end
	Step()
end

-- drop points older than MAX_AGE, cap the string at MAX_PTS points
function GM.History.Prune(s, now)
	local keep, n = {}, 0
	for pt in s:gmatch("[^,]+") do
		local t = tonumber(pt:match("^(%d+)"))
		if t and now - t <= MAX_AGE then
			n = n + 1
			keep[n] = pt
		end
	end
	if n > MAX_PTS then
		return table.concat(keep, ",", n - MAX_PTS + 1, n)
	end
	return table.concat(keep, ",")
end

-- { {t, p, s, n}, ... } ascending over the last maxAge seconds —
-- s/n are nil on points written before the supply fields existed
local function parsePoints(s, maxAge)
	if not s then return {} end
	local cutoff = time() - (maxAge or MAX_AGE)
	local out = {}
	for pt in s:gmatch("[^,]+") do
		local t, p, sup, n = pt:match("^(%d+)%.(%d+)%.?(%d*)%.?(%d*)")
		t, p = tonumber(t), tonumber(p)
		if t and p and t >= cutoff then
			out[#out + 1] = { t = t, p = p,
				s = tonumber(sup), n = tonumber(n) }
		end
	end
	table.sort(out, function(a, b) return a.t < b.t end)
	return out
end

function GM.History.Points(itemID, maxAge)
	return GM.History.PointsFor(GM.Scope(), itemID, maxAge)
end

-- Points for ANY scope — routed through storeFor so each market's
-- series comes from its own store. Empty table when the scope has
-- no series (no neutral data is a blank line, never a faction one).
function GM.History.PointsFor(scope, itemID, maxAge)
	local tbl = storeFor(scope)
	return parsePoints(tbl and tbl[itemID], maxAge)
end
