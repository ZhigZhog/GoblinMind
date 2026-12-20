local _, GM = ...

-- ================================================================
-- TradePlan.lua — GM.Trade.LevelPlan, the profit-seeking
-- skill-up path solver. Model-only: no frames, no WoW API calls
-- at load; every input is a runtime read through a narrow seam
-- so the sim can fixture each one.
--
-- The question: NOT "cheapest way to 300" but "what do I craft
-- from A to B such that the path nets the most gold". Skill-ups
-- are the constraint, profit is the objective. Levels are
-- monotonic — the walk is per-level argmax, no DP needed, cycles
-- impossible by construction.
--
-- Chance model: vmangos stepped truth, verified in Player.cpp —
--   SkillGainChance stepped 100/75/25/0 across orange/yellow/
--   green/gray; edges yellow=min_value, green=(min+max)/2,
--   gray=max_value (skill_line_ability, emitted as skillBands).
--   Flagged on the plan as _model — when observed rates ever
--   land, the flag is how consumers know what they're reading.
--
-- Owned mats: greedy consumption in walk order — a copper bar in
-- your bank is free to the FIRST step that needs it, not to
-- every step at once. Candidates rank with coverage peeked (not
-- consumed); only a committed step consumes.
--
-- Velocity: selling 40 units of a vel=2/day item is fantasy
-- revenue. Units past vel*horizonDays price at the haircut
-- (marginal — you depress your own ask), never excluded
-- outright: marginal revenue still counts, it just can't carry
-- a fantasy path.
--
-- Velocity confidence: the delta engine pairs its measured vel
-- with veln, the confident sale events behind it. Below
-- minVelEvents in the window the bulk rate is noise (one 234-unit
-- disappearance reads as 234/day), so the plan trusts only one
-- unit per event per day of the window. vel without veln (TSM
-- region rate, personal ledger) carries no sample count and
-- passes through unchanged.
-- ================================================================

local T = GM.Trade or {}
GM.Trade = T
local tinsert, floor, ceil = table.insert, math.floor, math.ceil
local min, max = math.min, math.max

-- ============ band math (exposed for the sim) ============

-- vmangos UpdateCraftSkill edges: yellow = min_value,
-- green = (min+max)/2, gray = max_value
local function BandEdges(b)
	return b.min, floor((b.min + b.max) / 2), b.max
end

-- stepped server truth: orange 100%, yellow 75%, green 25%, gray 0
local function Chance(b, s)
	local y, g, gy = BandEdges(b)
	if s >= gy then return 0 end
	if s >= g then return 0.25 end
	if s >= y then return 0.75 end
	return 1.0
end
T.PlanChance = Chance

local function BandColor(b, s)
	local y, g, gy = BandEdges(b)
	if s >= gy then return "gray" end
	if s >= g then return "green" end
	if s >= y then return "yellow" end
	return "orange"
end
T.BandColor = BandColor

-- band preference on the RANK score, never the committed math: the
-- chance model already prices expected casts (green recipes even earn
-- a volume bonus — 4x casts per level is 4x units to sell), so a raw
-- argmax actively prefers green profitable recipes. This prices the
-- preference: orange favored, yellow neutral, green penalized.
-- Sign-aware scaling — a penalty weight must shrink profit AND
-- deepen loss; multiplying a negative net by w<1 would make a bad
-- recipe look better. opts.bandWeight overrides per call.
local function WeightedNet(net, w)
	if net >= 0 then return net * w end
	return net / w
end

-- ============ seams (fixture points — never re-derive) ============

local function Recipes()
	return GoblinMindCrafting and GoblinMindCrafting.recipes or {}
end

-- recipe producing itemID that the player KNOWS — unlearned rows
-- aren't craft paths. Local scan on purpose: depending on
-- Crafting.lua's scan order would couple load order for a 4-line
-- lookup, and the sim doesn't load Crafting.
local function RecipeForItem(itemID)
	for id, r in pairs(Recipes()) do
		if r.itemID == itemID and not r.unlearned then return id, r end
	end
end

local function Owned(id)
	if GM.Crafting and GM.Crafting.Available then
		return GM.Crafting.Available(id) or 0
	end
	if GM.Inventory and GM.Inventory.Count then
		local c = GM.Inventory.Count(id)
		return (c and (c.allTotal or c.total)) or 0
	end
	return 0
end

-- mat price with the craft leg — min(AH, vendor-buy, farm, craft
-- cost), depth-bounded and cycle-guarded. "mine + smelt the bar"
-- vs "buy the bar" is the same cost question to the model.
-- Returns price, src — src in "ah|vendor|farm|craft|vendorfloor".
local function MatPriceChain(itemID, depth, chain)
	local ah = GM.Price and GM.Price("dbmarket", itemID)
	local vb = GM.Price and GM.Price("vendorbuy", itemID)
	local fc = GM.Drops and GM.Drops.FarmCost
		and GM.Drops.FarmCost(itemID)
	local best, src
	for _, leg in ipairs({ { ah, "ah" }, { vb, "vendor" }, { fc, "farm" } }) do
		local p, tag = leg[1], leg[2]
		if p and p > 0 and (not best or p < best) then
			best, src = p, tag
		end
	end
	-- craft leg: known recipe outputs this item. Cycles break by
	-- chain membership — a recipe needing itself transitively
	-- prices at the non-craft legs instead.
	if depth < 2 and not chain[itemID] then
		local _, rr = RecipeForItem(itemID)
		if rr and rr.mats then
			chain[itemID] = true
			local cost, unpriced = 0, false
			for _, m in ipairs(rr.mats) do
				local p = MatPriceChain(m.id, depth + 1, chain)
				if not p then unpriced = true break end
				cost = cost + p * (m.qty or 1)
			end
			chain[itemID] = nil
			if not unpriced then
				local perUnit = cost / (rr.numMade or 1)
				if not best or perUnit < best then
					best, src = perUnit, "craft"
				end
			end
		end
	end
	if not best then
		local vs = GM.VendorSellPrice and GM.VendorSellPrice(itemID)
		if vs then best, src = vs, "vendorfloor" end
	end
	return best, src
end

-- output value per unit: market less the AH cut; unpriced falls
-- to the vendor floor (no cut — a merchant always pays); neither
-- → nil (never fabricated — the unpriced lane below)
local function OutputValue(itemID, ahCut)
	local mkt = GM.Price and GM.Price("dbmarket", itemID)
	if mkt and mkt > 0 then return mkt * (1 - ahCut), "ah" end
	local vs = GM.VendorSellPrice and GM.VendorSellPrice(itemID)
	if vs then return vs, "vendor" end
	return nil
end

-- planning velocity: (vel, thin) — thin when veln is below the
-- floor and the cap replaced the claimed rate
local VEL_WINDOW_DAYS = 7 -- brain VEL_DAYS: the window veln counts over
local function PlanVelocity(itemID, minEvents)
	local vel = GM.Price and GM.Price("dbregionsalerate", itemID)
	if not vel then return nil end
	local e = GM.ItemEntry and GM.ItemEntry(itemID)
	local n = e and e.veln
	if n and n < (minEvents or GM.Options.TuningValue("ah.model.velocityEvents")) then
		local capped = n / VEL_WINDOW_DAYS
		if capped < vel then return capped, true end
	end
	return vel, false
end
T.PlanVelocity = PlanVelocity

-- learn cost: cheapest trainer cost across recipeSources rows;
-- nil when rows carry none (never fabricated)
local function LearnCost(recipeID)
	local srcs = GoblinMindDB and GoblinMindDB.recipeSources
		and GoblinMindDB.recipeSources[recipeID]
	if not srcs then return nil end
	local best
	for _, s in ipairs(srcs) do
		if s.cost and (not best or s.cost < best) then best = s.cost end
	end
	return best
end

-- ============ the solver ============

-- GM.Trade.LevelPlan(prof, fromLvl, toLvl, opts) -> plan | nil, err
--   prof: registry id ("blacksmithing") or display name
--   opts: horizonDays, ahCut, haircut, minVelEvents,
--         bandWeight ({orange,yellow,green}
--         rank-score multipliers overriding Craft's Tuning weights)
function T.LevelPlan(prof, fromLvl, toLvl, opts)
	opts = opts or {}
	local tuningValue = GM.Options.TuningValue
	local horizon = opts.horizonDays or tuningValue("craft.plan.horizonDays")
	local ahCut = opts.ahCut or tuningValue("ah.model.cut")
	local haircut = opts.haircut or tuningValue("craft.plan.haircut")
	local minVelEvents = opts.minVelEvents or tuningValue("ah.model.velocityEvents")
	local bandW = {
		orange = tuningValue("craft.bandWeight.orange"),
		yellow = tuningValue("craft.bandWeight.yellow"),
		green = tuningValue("craft.bandWeight.green"),
	}
	if opts.bandWeight then
		for k, v in pairs(opts.bandWeight) do
			if type(v) == "number" and v > 0 then bandW[k] = v end
		end
	end
	if type(fromLvl) ~= "number" or type(toLvl) ~= "number"
		or fromLvl >= toLvl then
		return nil, "bad range"
	end
	local sk = T.Skills[prof] or T.SkillForName and T.SkillForName(prof)
	if not sk or not sk.craft then return nil, "not a crafting skill" end

	-- ---- universe: captured recipes for this prof ----
	local uni, noBand, noMats = {}, 0, 0
	for id, r in pairs(Recipes()) do
		local recipeSkill = type(r.prof) == "string"
			and (T.Skills[r.prof:lower()] or T.SkillForName(r.prof))
		if recipeSkill == sk and r.itemID then
			local b = T.Bands(id)
			if not b then
				noBand = noBand + 1
			elseif not r.mats or not r.mats[1] then
				noMats = noMats + 1
			else
				local specBlocked = false
				if r.unlearned and T.SpecReq then
					local specID, _, specKnown = T.SpecReq(id)
					if specID and specKnown ~= true then
						specBlocked = true
					end
				end
				if not specBlocked then
					uni[#uni + 1] = {
						id = id, r = r, band = b,
						req = (T.ReqSkill and T.ReqSkill(id, r.req))
							or max(b.req or 0, r.req or 0),
					}
				end
			end
		end
	end

	-- ---- price memo: invariant within one walk — the candidate
	-- loop would otherwise re-derive identical chains once per
	-- recipe per level (recipes x levels x mats blowup) ----
	local memo = {}
	local function MPC(id)
		local m = memo[id]
		if not m then
			local p, s = MatPriceChain(id, 0, {})
			m = { p, s }
			memo[id] = m
		end
		return m[1], m[2]
	end
	local velMemo = {}
	local function Vel(itemID)
		local v = velMemo[itemID]
		if not v then
			v = { PlanVelocity(itemID, minVelEvents) }
			velMemo[itemID] = v
		end
		return v[1], v[2]
	end

	-- ---- owned pool: lazy per-item, consumed by committed steps ----
	local pool = {}
	local function poolTake(id, want)
		if pool[id] == nil then pool[id] = Owned(id) end
		local take = min(want, pool[id])
		pool[id] = pool[id] - take
		return take
	end
	local function poolPeek(id, want)
		if pool[id] == nil then pool[id] = Owned(id) end
		return min(want, pool[id])
	end

	-- stock already owned competes for the same sell-through — it
	-- counts against each item's vel cap before the plan produces
	-- one more unit (same rule the craft queue's suggest runs)
	local outOwned = {}
	local function outBase(id)
		if outOwned[id] == nil then outOwned[id] = Owned(id) end
		return outOwned[id]
	end

	-- per-craft mat cost with coverage peeked — ranking sees the
	-- pool as it stands at this level but only commits consume
	local function CostPerCraft(u)
		local cost = 0
		for _, m in ipairs(u.r.mats) do
			local p = MPC(m.id)
			local q = m.qty or 1
			local covered = poolPeek(m.id, q)
			cost = cost + (p or 0) * (q - covered)
		end
		return cost
	end

	-- ---- the walk ----
	local s = fromLvl
	local steps, learn = {}, {}
	local usedUnits = {}   -- recipeID -> output units (vel cap)
	local suggest, suggestSeen = {}, {}
	local usedCrafts = {}  -- recipeID -> crafts (cd cap)
	local totCost, totRev, totCrafts = 0, 0, 0
	local gap, learnSeen = nil, {}

	while s < toLvl do
		-- candidates craftable at s with a live skill-up chance;
		-- priced lane first, unpriced lane only as last resort
		local bestP, bestPN, bestPU -- priced: row, net/level, rec
		local bestX, bestXN         -- unlearned-priced mirror (suggestions)
		local bestU, bestUC        -- unpriced: row, cost/level
		local bestPC, bestPCN, bestPCU -- vel-capped priced fallback
		local bestCU, bestCUC      -- vel-capped unpriced fallback
		-- learned-first: unlearned recipes are gap-fill, never
		-- primary picks. A plan routing through the trainer while a
		-- known recipe skill-ups reads as broken even when the margin
		-- math favors it — and rare-item vel data is usually fantasy,
		-- which is exactly what unlearned high-ticket recipes carry
		local hasLearned = false
		for _, u in ipairs(uni) do
			if not u.r.unlearned and s >= u.req
				and Chance(u.band, s) > 0 then
				local cdCap = u.r.cd and u.r.cd > 0
					and (usedCrafts[u.id] or 0) >= horizon
				if not cdCap then hasLearned = true break end
			end
		end
		for _, u in ipairs(uni) do
			-- evaluate everything: excluded unlearned rows still price
			-- out so the suggestion mirror can compare against the pick
			local excluded = hasLearned and u.r.unlearned
			if s >= u.req and Chance(u.band, s) > 0 then
				local cdCapped = u.r.cd and u.r.cd > 0
					and (usedCrafts[u.id] or 0) >= horizon
				if not cdCapped then
					-- sell-through bound: once the plan (plus stock
					-- already owned) reaches vel*horizon units the
					-- market can't absorb more — a 40-unit plan on a
					-- 4/day item is fantasy revenue. Capped recipes
					-- defer to anything uncapped; they only serve
					-- when no other path exists at this level.
					local vel = Vel(u.r.itemID)
					local velCapped, cap = false
					if vel then
						cap = max(1, floor(vel * horizon))
						velCapped = outBase(u.r.itemID)
							+ (usedUnits[u.r.itemID] or 0) >= cap
					end
					local nup = u.r.nup or 1
					local eC = 1 / (Chance(u.band, s) * nup)
					local w = bandW[BandColor(u.band, s)] or 1
					local units = (u.r.numMade or 1) * eC
					local costPC = CostPerCraft(u)
					local val = OutputValue(u.r.itemID, ahCut)
					if val then
						-- velocity haircut on the marginal units
						local revPC = val * (u.r.numMade or 1)
						if vel then
							local used = outBase(u.r.itemID)
								+ (usedUnits[u.r.itemID] or 0)
							local over = max(0,
								min(units, used + units - cap))
							if over > 0 and units > 0 then
								revPC = revPC * (1 - (over / units)
									* (1 - haircut))
							end
						end
						local net = WeightedNet((revPC - costPC) * eC, w)
						if velCapped then
							if not excluded
								and (not bestPCN or net > bestPCN) then
								bestPC, bestPCN = u, net
								bestPCU = { eC = eC }
							end
						elseif not excluded
							and (not bestPN or net > bestPN) then
							bestP, bestPN = u, net
							bestPU = { eC = eC }
						end
						if u.r.unlearned and not velCapped
							and (not bestXN or net > bestXN) then
							bestX, bestXN = u, net
						end
					else
						-- unpriced lane: cheapest expected cost per
						-- level — never ranked on invented revenue.
						-- /w tilts the same direction: green's score
						-- inflates, orange's shrinks
						local cpl = costPC * eC / w
						if velCapped then
							if not excluded
								and (not bestCUC or cpl < bestCUC) then
								bestCU, bestCUC = u, cpl
							end
						elseif not excluded
							and (not bestUC or cpl < bestUC) then
							bestU, bestUC = u, cpl
						end
					end
				end
			end
		end

		-- vel-capped priced beats unpriced-uncapped — marginal haircut
		-- revenue is still honest revenue; the unpriced lane is a
		-- guaranteed write-off and stays last resort
		local pick, eC
		if bestP then
			pick, eC = bestP, bestPU.eC
		elseif bestPC then
			pick, eC = bestPC, bestPCU.eC
		elseif bestU then
			pick, eC = bestU, 1 / (Chance(bestU.band, s)
				* (bestU.r.nup or 1))
		elseif bestCU then
			pick, eC = bestCU, 1 / (Chance(bestCU.band, s)
				* (bestCU.r.nup or 1))
		end
		if not pick then gap = s break end

		-- world-schematic suggestion: an excluded unlearned recipe that
		-- MATERIALLY beats the pick earns a recommendation — 1.5x net
		-- per level, because acquisition has a real cost the model
		-- can't price (travel, camping a drop, vendor restock timers)
		if bestX and bestXN and bestXN > 0 then
			local pickNet = bestPN or 0
			if bestXN > max(pickNet * 1.5, pickNet + 200) then
				if not suggestSeen[bestX.id] then
					suggestSeen[bestX.id] = true
					tinsert(suggest, {
						recipeID = bestX.id, name = bestX.r.name,
						srcTxt = bestX.r.srcTxt, atLvl = s,
						net = floor(bestXN),
						over = pickNet > 0 and floor(pickNet) or nil,
					})
				end
			end
		end

		-- ---- commit one level of the winner ----
		local r = pick.r
		local crafts = ceil(eC)
		local units = (r.numMade or 1) * crafts
		-- units are keyed by ITEM, not recipe — two recipes producing
		-- the same output compete for the same sell-through
		usedUnits[r.itemID] = (usedUnits[r.itemID] or 0) + units
		usedCrafts[pick.id] = (usedCrafts[pick.id] or 0) + crafts

		local stepCost = 0
		for _, m in ipairs(r.mats) do
			local q = (m.qty or 1) * crafts
			local p = MPC(m.id)
			local covered = poolTake(m.id, q)
			stepCost = stepCost + (p or 0) * (q - covered)
		end

		-- revenue at whole-craft granularity with the haircut
		local stepRev, note = 0, nil
		local val = OutputValue(r.itemID, ahCut)
		if val then
			local vel, thin = Vel(r.itemID)
			if vel then
				local cap = max(1, floor(vel * horizon))
				local usedAfter = outBase(r.itemID)
					+ usedUnits[r.itemID]
				local over = min(units, max(0, usedAfter - cap))
				stepRev = val * ((units - over) + over * haircut)
				if over > 0 then
					note = thin and "marginal past sell-through (thin sales data)"
						or "marginal past sell-through"
				end
			else
				stepRev = val * units
			end
		else
			note = "unpriced — cheapest known level"
		end
		if r.cd and r.cd > 0 then
			note = (note and note .. "; " or "") .. "cooldown-capped"
		end

		totCost = totCost + stepCost
		totRev = totRev + stepRev
		totCrafts = totCrafts + crafts

		local top = steps[#steps]
		if top and top.recipeID == pick.id and top.note == note then
			top.qty = top.qty + crafts
			top.skillups = top.skillups + 1
			top.toLvl = s + 1
		else
			tinsert(steps, {
				recipeID = pick.id, name = r.name,
				qty = crafts, learnAt = s, skillups = 1, toLvl = s + 1,
				unlearned = r.unlearned or nil, note = note,
			})
		end
		if r.unlearned and not learnSeen[pick.id] then
			learnSeen[pick.id] = true
			local cost = LearnCost(pick.id)
			tinsert(learn, {
				recipeID = pick.id, name = r.name,
				srcTxt = r.srcTxt, cost = cost, learnAt = s,
			})
			totCost = totCost + (cost or 0)
		end
		s = s + 1
	end

	-- ---- consolidated mats: total need vs initial ownership ----
	local matTot = {}
	for _, st in ipairs(steps) do
		local r = Recipes()[st.recipeID]
		for _, m in ipairs(r and r.mats or {}) do
			local t = matTot[m.id]
			if not t then
				local p, msrc = MPC(m.id)
				t = { itemID = m.id, qty = 0, price = p, src = msrc,
					have = Owned(m.id) }
				matTot[m.id] = t
			end
			t.qty = t.qty + (m.qty or 1) * st.qty
		end
	end
	local mats = {}
	for _, t in pairs(matTot) do tinsert(mats, t) end
	table.sort(mats, function(a, b) return a.itemID < b.itemID end)

	local profit = totRev - totCost
	local honest
	if gap then
		honest = "no craftable recipe at skill " .. gap
	elseif profit < 0 then
		honest = "no profitable path"
	end
	return {
		steps = steps, learn = learn, mats = mats,
		suggest = suggest,
		totals = {
			cost = floor(totCost + 0.5),
			revenue = floor(totRev + 0.5),
			profit = floor(profit + 0.5),
			crafts = totCrafts,
			horizonDays = horizon,
		},
		honest = honest,
		reached = s, -- where the walk stopped (= toLvl unless gap)
		noBand = noBand, noMats = noMats, -- coverage honesty counters
		_model = "vmangos-stepped",
	}
end

function T.PlanShortfalls(plan)
	local shortfalls = {}
	for _, m in ipairs(plan.mats or {}) do
		local short = (m.qty or 0) - (m.have or 0)
		if short > 0 then
			tinsert(shortfalls, {
				itemID = m.itemID, qty = short,
				price = m.price, src = m.src,
			})
		end
	end
	table.sort(shortfalls, function(a, b) return a.itemID < b.itemID end)
	return shortfalls
end

-- QueuePlan(plan) — the P5 hand-off: every craft step into the
-- crafting queue through C.QueueSet (its own gate drops unlearned
-- recipes — those stay informational in the plan's learn list).
-- Returns a summary: queued/skipped counts + the consolidated
-- farm-sourced mats (src == "farm") minus current ownership — the
-- gather-route hand-off record, one table shaped for whoever
-- consumes it (footer line today, a route step tomorrow — no new
-- machinery here, the megaplan says the step record IS the
-- hand-off). Farm qty is the shortfall, not the gross need —
-- gathering what you already own is wasted advice.
function T.QueuePlan(plan)
	if type(plan) ~= "table" or type(plan.steps) ~= "table" then
		return nil, "no plan"
	end
	if not (GM.Crafting and GM.Crafting.QueueSet) then
		return nil, "crafting queue unavailable"
	end
	local queued, skipped = 0, 0
	local seq, totals, order = {}, {}, {}
	for _, st in ipairs(plan.steps) do
		local rid = st.recipeID
		if st.unlearned then
			skipped = skipped + 1
		else
			if not totals[rid] then tinsert(order, rid) end
			totals[rid] = (totals[rid] or 0) + st.qty
			queued = queued + 1
		end
		tinsert(seq, { recipeID = rid, qty = st.qty })
	end
	for _, rid in ipairs(order) do GM.Crafting.QueueSet(rid, totals[rid]) end
	-- the ordering stamp: a level plan is a SEQUENCE — later recipes
	-- require the skill the earlier ones earn. QueueEmit reads this
	-- to emit per-recipe segments instead of one consolidated batch
	if queued > 0 and GoblinMindCrafting then
		GoblinMindCrafting.queueSeq = seq
	end
	local farm = {}
	for _, m in ipairs(T.PlanShortfalls(plan)) do
		if m.src == "farm" then
			tinsert(farm, m)
		end
	end
	return { queued = queued, skipped = skipped, farm = farm }
end
