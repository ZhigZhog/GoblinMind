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

function GM.History.Init()
	snapGen = snapGen + 1
	GoblinMindHistory = GoblinMindHistory or { items = {}, lastT = 0 }
	GM.History.db = GoblinMindHistory
	GM.History.Snapshot()
	GM.Time.After(3600, GM.History.Tick)
end

function GM.History.Tick()
	GM.History.Snapshot()
	GM.Time.After(3600, GM.History.Tick)
end

function GM.History.Snapshot()
	local db = GM.History.db
	if not db then return end
	local now = time()
	if now - (db.lastT or 0) < MIN_GAP then return end
	local items = GM.EmittedItems()
	if not items then return end
	local startMs = NowMs()
	PruneRemoved(db.items, items, now)
	db.lastT = now
	local book = GM.AH and GM.AH.book
	local keys, n = {}, 0
	for id in pairs(items) do
		n = n + 1
		keys[n] = id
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
			local id = keys[i]
			i = i + 1
			local p = GM.Price("dbmarket", id)
			if p then
				local b = book and book[id]
				local tail = b and ("." .. (b.sup or 0) .. "." .. (b.n or 0))
					or ""
				local s = db.items[id]
				db.items[id] = GM.History.Prune(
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
function GM.History.Points(itemID, maxAge)
	local s = GM.History.db and GM.History.db.items[itemID]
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
