-- ================================================================
-- Intel.lua — INTERNAL BUILD ONLY: solver/manipulation detection.
-- Marks book rows that look algorithmically posted (step-chain
-- undercuts, bait lots, seller walls) and accumulates a persistent
-- suspect table on sellers. Loads before Sniper.lua so marks land
-- on the shared row objects before any consumer diffs them.
-- ================================================================

local GM = GoblinMind
local I = {}
GM.Intel = I

local floor = math.floor

I.marks = {}    -- bookKey -> { bait=?, steps=?, walls={seller=n}, wallHist={seller={...}} }
I.suspects = nil -- seller -> { score, last, obs, scanB } (persisted in SV)

local LEGACY_BUCKET = 900
local WALL_EXPIRE = 604800 -- drop wall history unseen for 7d
local itemRevision = 0
local itemMarks = {}

local function Tuning(key) return GM.Options.TuningValue("ah.intel." .. key) end

local function Rules()
	return {
		stepGap = Tuning("stepGap"), stepPct = Tuning("stepPct"),
		stepMin = Tuning("stepMin"), stepSellerShare = Tuning("stepSellerShare"),
		baitDrop = Tuning("baitDrop"), baitMedian = Tuning("baitMedian"),
		wallMin = Tuning("wallMin"), wallShare = Tuning("wallShare"),
		wallTop = floor(Tuning("wallTop")), wallTopMin = Tuning("wallTopMin"),
		wallTopShare = Tuning("wallTopShare"), wallHeldShare = Tuning("wallHeldShare"),
		suspectAt = Tuning("suspectAt"), obsMin = Tuning("obsMin"),
		halfLife = Tuning("suspectHalfLife"), bucketSize = floor(Tuning("obsBucket")),
		baitPoints = Tuning("baitPoints"), stepPoints = Tuning("stepPoints"),
		wallPoints = Tuning("wallPoints"),
	}
end

local function Suspects()
	GoblinMindHistory = GoblinMindHistory or {}
	GoblinMindHistory.suspects = GoblinMindHistory.suspects or {}
	I.suspects = GoblinMindHistory.suspects
	return I.suspects
end

-- wall history: itemID -> seller -> { first, seen, scans, n, sig, replenished }
local function Walls()
	GoblinMindHistory = GoblinMindHistory or {}
	GoblinMindHistory.wallHist = GoblinMindHistory.wallHist or {}
	return GoblinMindHistory.wallHist
end

-- lazy decay on read: the stored score is the accumulator, the
-- effective score fades so reputation isn't permanent
local function EffScore(e, now, halfLife)
	if not e then return 0 end
	local age = math.max(0, (now or time()) - (e.last or 0))
	return (e.score or 0) * 0.5 ^ (age / (halfLife or Tuning("suspectHalfLife")))
end

local function NewObservation(e, scanB, scanT, width, previousT)
	local previous = e.scanB
	local previousWidth = e.scanBW or LEGACY_BUCKET
	if previous and previousWidth ~= width then
		previous = floor((e.scanBT or previousT or previous * previousWidth) / width)
	end
	e.scanB = scanB
	e.scanBW = width ~= LEGACY_BUCKET and width or nil
	e.scanBT = width ~= LEGACY_BUCKET and scanT or nil
	return previous ~= scanB
end

local function Bump(seller, pts, scanB, scanT, state)
	if not seller or seller == "" then return end
	local s = state.suspects
	local e = s[seller]
	if not e then e = { score = 0, obs = 0 } s[seller] = e end
	e.score = EffScore(e, state.now, state.rules.halfLife) + pts
	if NewObservation(e, scanB, scanT, state.rules.bucketSize, e.last) then
		e.obs = (e.obs or 0) + 1
	end
	e.last = state.now
end

function I.Score(seller)
	local e = I.suspects and seller and I.suspects[seller]
	return e and floor(EffScore(e) + 0.5) or 0
end

local function IsSuspect(e, now, rules)
	if not e then return false end
	return EffScore(e, now, rules and rules.halfLife) >= (rules and rules.suspectAt or Tuning("suspectAt"))
		and (e.obs or 0) >= (rules and rules.obsMin or Tuning("obsMin"))
end

function I.IsSuspect(seller)
	return IsSuspect(I.suspects and seller and I.suspects[seller])
end

function I.WallInfo(id, seller)
	local h = GoblinMindHistory and GoblinMindHistory.wallHist
	return h and h[id] and h[id][seller] or nil
end

-- a wall that reappears across scans needs history: scans counts
-- distinct observation windows; a churned fingerprint set while the
-- lot count holds = the wall is being reposted as it sells
local function RecordWall(id, seller, l, n, scanT, scanB, state, checkpoint)
	local hist = state.wallHist
	if not hist then
		hist = state.items and Walls() or {}
		state.wallHist = hist
	end
	local hi = hist[id]
	if not hi then hi = {} hist[id] = hi end
	local e = hi[seller]
	if e and not state.items and (e.seen or 0) > scanT then return e end
	local sig = {}
	for _, r in ipairs(l) do
		checkpoint()
		if r.seller == seller then
			local fp = tostring(r.qty) .. ":" .. tostring(r.unit)
				.. ":" .. tostring(r.tl or "?")
			sig[fp] = (sig[fp] or 0) + 1
		end
	end
	if not e then
		e = { first = scanT, scans = 0 }
		hi[seller] = e
	elseif e.seen and e.seen ~= scanT then
		-- churn check on the PREVIOUS fingerprint set — most of it
		-- gone while the wall still stands = selling + reposting
		local held, prev = 0, 0
		for fp, cnt in pairs(e.sig or {}) do
			checkpoint()
			prev = prev + cnt
			held = held + math.min(cnt, sig[fp] or 0)
		end
		e.replenished = prev > 0 and held / prev < state.rules.wallHeldShare or nil
	end
	if NewObservation(e, scanB, scanT, state.rules.bucketSize, e.seen) then
		e.scans = (e.scans or 0) + 1
	end
	e.seen, e.n, e.sig = scanT, n, sig
	return e
end

-- one bookKey's sorted ask ladder: bait / step-chains / walls /
-- solver marks — shared by the book pass and per-item targeted
-- scans. marks key PER VARIANT (a suffixed ladder describes that
-- variant's market, not the itemID-wide one); wallHist keeps
-- itemID granularity — the relist pattern is a seller's record
-- across the whole item, not per suffix
local function AnalyzeLadder(bk, l, scanT, state, checkpoint)
	local rules = state.rules
	local scanB = floor(scanT / rules.bucketSize)
	local id = GM.AH and GM.AH.BookID and GM.AH.BookID(bk) or bk
	local m = {}
	-- bait: a lone cheap lot far under the next ask OR the book's own
	-- median — posted to drag snipers/solvers to a low reference
	if #l >= 2 and not l[1].own and l[2].unit > 0 then
		local med = l[math.ceil(#l / 2)].unit
		if l[1].unit <= l[2].unit * rules.baitDrop
			or l[1].unit <= med * rules.baitMedian then
			l[1].bait = true
			m.bait = true
			Bump(l[1].seller, rules.baitPoints, scanB, scanT, state)
		end
	end
	-- step chains: long runs of asks 1c apart (or a uniform micro-
	-- stride — same small delta repeated) read as repricing bots;
	-- humans round to silver. Attribution gate: the rungs have to be
	-- one seller's ladder — a chain spread across many sellers is an
	-- organic staircase (a 14-seller price tier isn't bot work), and
	-- a fully anonymous run can't be exonerated so it still flags
	local run, prevGap = 1, nil
	local function CloseRun(hi)
		if run >= rules.stepMin then
			local byS, named, top = {}, 0, 0
			for j = hi - run + 1, hi do
				checkpoint()
				local s = l[j].seller
				if s and s ~= "?" then
					byS[s] = (byS[s] or 0) + 1
					named = named + 1
				end
			end
			local topS
			for s, n in pairs(byS) do
				checkpoint()
				if n > top then top, topS = n, s end
			end
			if named == 0 or top >= math.ceil(run * rules.stepSellerShare) then
				for j = hi - run + 1, hi do
					checkpoint()
					l[j].step = true
				end
				-- the suspect point belongs to the laddering account —
				-- a bystander lot inside its rungs isn't evidence
				Bump(topS or "?", rules.stepPoints, scanB, scanT, state)
				m.steps = (m.steps or 0) + run
			end
		end
		run = 1
	end
	for i = 2, #l do
		checkpoint()
		local g = l[i].unit - l[i - 1].unit
		if g == rules.stepGap
			or (g > 0 and g == prevGap
				and g <= math.max(rules.stepGap, l[i].unit * rules.stepPct)) then
			run = run + 1
		else
			CloseRun(i - 1)
		end
		prevGap = g
	end
	CloseRun(#l)
	-- walls: one seller choking the top of the book — either >=half
	-- the cheapest WALL_TOP asks, or WALL_MIN+ lots at 35% book share
	local bySeller, topCount = {}, {}
	for _, r in ipairs(l) do
		checkpoint()
		local s = r.seller
		-- "?" = redacted/unknown — grouping unknowns fabricates a
		-- shared-seller wall out of unrelated listings
		if s and s ~= "?" then
			bySeller[s] = (bySeller[s] or 0) + 1
		end
	end
	local topN = math.min(#l, rules.wallTop)
	for i = 1, topN do
		local s = l[i].seller
		if s and s ~= "?" then topCount[s] = (topCount[s] or 0) + 1 end
	end
	for seller, n in pairs(bySeller) do
		checkpoint()
		local top = topCount[seller] or 0
		if (n >= rules.wallMin and n >= #l * rules.wallShare)
			or (top >= rules.wallTopMin and top >= topN * rules.wallTopShare) then
			m.walls = m.walls or {}
			m.walls[seller] = n
			local e = RecordWall(id, seller, l, n, scanT, scanB, state, checkpoint)
			m.wallHist = m.wallHist or {}
			m.wallHist[seller] = { scans = e.scans,
				age = e.seen - e.first, replenished = e.replenished }
			Bump(seller, rules.wallPoints, scanB, scanT, state)
			for _, r in ipairs(l) do
				checkpoint()
				if r.seller == seller then r.wall = true end
			end
		end
	end
	-- already-suspect sellers get every row flagged outright
	for _, r in ipairs(l) do
		checkpoint()
		if r.seller and IsSuspect(state.suspects[r.seller], state.now, rules) then r.solver = true end
	end
	state.marks[bk] = m
	-- reset qualification rides the same walk: the sorted ladder is
	-- already in hand. Variant keys aren't fungible — base items only
	if GM.Reset and bk == id then GM.Reset.OnLadder(id, l, scanT, not state.items) end
end

local function Noop() end
local function ByUnit(a, b) return a.unit < b.unit end

local function CopyEntries(entries, checkpoint)
	local copy = {}
	for key, entry in pairs(entries or {}) do
		local e = {}
		for k, v in pairs(entry) do e[k] = v end
		copy[key] = e
		checkpoint()
	end
	return copy
end

-- mark row objects in place; the book pass hands the same tables to
-- every subscriber, so flags are visible downstream for free
local function Analyze(rows, _, yieldIfNeeded)
	local checkpoint = yieldIfNeeded or Noop
	local scanT = GM.AH.bookT or time()
	local rules = Rules()
	local startRevision = itemRevision
	local byItem = {}
	for _, r in ipairs(rows) do
		checkpoint()
		local k = r.bk or r.id
		if k then
			local l = byItem[k]
			if not l then l = {} byItem[k] = l end
			l[#l + 1] = r
		end
	end
	for _, l in pairs(byItem) do
		GM.AH.SortBookRows(l, ByUnit, yieldIfNeeded)
		checkpoint()
	end

	-- Targeted item analysis stays synchronous. If it landed while
	-- we were yielding, rebase on its history rather than overwrite it.
	local state, revision
	repeat
		revision = itemRevision
		local history = GoblinMindHistory or {}
		state = { marks = {}, now = revision == startRevision and scanT or time(), rules = rules,
			suspects = CopyEntries(history.suspects, checkpoint) }
		if history.wallHist then
			state.wallHist = {}
			for id, hi in pairs(history.wallHist) do
				state.wallHist[id] = CopyEntries(hi, checkpoint)
				checkpoint()
			end
		end
		for k, l in pairs(byItem) do
			AnalyzeLadder(k, l, scanT, state, checkpoint)
		end
		-- Prune wall history not confirmed by this snapshot for a week.
		if state.wallHist then
			for id, hi in pairs(state.wallHist) do
				for seller, e in pairs(hi) do
					if scanT - (e.seen or 0) > WALL_EXPIRE then
						hi[seller] = nil
					end
					checkpoint()
				end
				if not next(hi) then state.wallHist[id] = nil end
				checkpoint()
			end
		end
		for bk, changed in pairs(itemMarks) do
			if changed > startRevision then state.marks[bk] = I.marks[bk] end
			checkpoint()
		end
		if revision ~= itemRevision then
			for _, r in ipairs(rows) do
				r.bait, r.step, r.wall, r.solver = nil, nil, nil, nil
				checkpoint()
			end
		end
	until revision == itemRevision
	itemMarks = {}
	GoblinMindHistory = GoblinMindHistory or {}
	GoblinMindHistory.suspects, GoblinMindHistory.wallHist = state.suspects, state.wallHist
	I.suspects, I.marks = state.suspects, state.marks
end

-- targeted per-item scans (the market page's ask ladder) feed the
-- same marks + suspect table — intel no longer waits on full books.
-- `key` carries the itemKey a variant scan ran on so its marks land
-- under that variant's bookKey, not the itemID-wide mark
function I.AnalyzeItem(id, asks, scanT, key)
	if not (id and asks and asks[1]) then return end
	itemRevision = itemRevision + 1
	local state = { items = true, marks = I.marks, suspects = Suspects(),
		now = time(), wallHist = GoblinMindHistory.wallHist, rules = Rules() }
	table.sort(asks, ByUnit)
	local bk = GM.AH and GM.AH.BookKey and GM.AH.BookKey(id, key) or id
	AnalyzeLadder(bk, asks, scanT or state.now, state, Noop)
	itemMarks[bk] = itemRevision
end

-- marks read: the variant's own mark first, itemID fallback so a
-- ladder that only ever minted the item-wide row still answers.
-- The old suffix-0 caveat is gone — variants mint their own marks.
function I.Mark(bookKey)
	local m = I.marks[bookKey]
	if m then return m end
	local id = GM.AH and GM.AH.BookID and GM.AH.BookID(bookKey)
		or bookKey
	return id ~= bookKey and I.marks[id] or nil
end

-- first subscriber: flags exist before sniper/shopping consume rows
GM.AH.bookSubs[#GM.AH.bookSubs + 1] = Analyze

-- short flag string for a marked row, or nil when clean
function I.FlagsFor(r)
	if not r then return nil end
	local f = {}
	if r.bait then f[#f + 1] = "bait" end
	if r.solver then f[#f + 1] = "solver" end
	if r.wall then f[#f + 1] = "wall" end
	if r.step then f[#f + 1] = "step" end
	if #f == 0 then return nil end
	return table.concat(f, "·")
end

-- /goblin intel — top suspects by decayed score
function I.Dump()
	local s = I.suspects or Suspects()
	local list = {}
	local halfLife = Tuning("suspectHalfLife")
	local suspectAt, obsMin = Tuning("suspectAt"), Tuning("obsMin")
	for name, e in pairs(s) do
		list[#list + 1] = { name = name, e = e, sc = floor(EffScore(e, nil, halfLife) + 0.5) }
	end
	table.sort(list, function(a, b) return a.sc > b.sc end)
	if #list == 0 or list[1].sc <= 0 then
		GM.Print("intel: no suspects yet — run a book scan")
		return
	end
	GM.Print("intel suspects:")
	for i = 1, math.min(15, #list) do
		local e = list[i]
		if e.sc <= 0 then break end
		GM.Print(format("  %s%s|r — score %d across %d obs, last seen %s",
			GM.CC(e.sc >= suspectAt and (e.e.obs or 0) >= obsMin
				and "warn" or "textDim"),
			e.name, e.sc, e.e.obs or 0, date("%H:%M", e.e.last or 0)))
	end
end
