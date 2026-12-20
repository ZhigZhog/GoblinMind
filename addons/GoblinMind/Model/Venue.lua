local _, GM = ...

-- Venue — the second model next to the main one. For a sellable
-- item the question isn't only "what is it worth" but "WHICH house
-- wins" — the neutral (goblin) market is a real venue both
-- factions can post to, with its own price, its own velocity, and
-- its own cut.
--
-- The model compares expected proceeds net of each house's cut and
-- the client's own deposit figure, gated by the same veln floor
-- TradePlan applies. A venue whose velocity is unproven can inform
-- but never verdict — its answer stays advisory text.
--
-- Advisory, never authoritative: the verdict surfaces as a planner
-- sub-line and a `house` tag on post steps. It never silently
-- reroutes a listing — the Execute guard warns on a house
-- mismatch and falls back to the open venue.

GM.Venue = {}
local V = GM.Venue
local floor = math.floor
local format = string.format
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

-- THE names for the AH take — mirror-state rule: one semantic, one
-- accessor. NEUTRAL_CUT is classic's goblin 15% — VERIFY on Forever:
-- the ledger's withheld amount on a real neutral sale is the truth
-- source; reconcile this constant once one exists.
V.FACTION_CUT = 0.05
V.NEUTRAL_CUT = 0.15

local function Tuning(key) return GM.Options.TuningValue(key) end

function V.Cut(house)
	return house == "neutral" and V.NEUTRAL_CUT or V.FACTION_CUT
end

-- THE neutral-side switch: one pref owns the whole goblin market.
-- Every second-market surface — tooltip line, market sibling reads,
-- the chart's faint series, X-Scan, verdicts, mule routes — gates
-- on this accessor, never on the pref directly.
function V.Enabled()
	return not (GM.Model and GM.Model.Pref
		and GM.Model.Pref("neutralAH") == false)
end

-- Reaching the goblin houses means surviving contested ~40
-- territory — below that a toon can't make the trip and the only
-- neutral leg left is mail to an alt who CAN stand there.
-- Access answers "how does a neutral leg get executed from this
-- seat": "self" = go yourself (level, or already standing there —
-- presence trumps the gate, it governs REACHING not being),
-- "mail" = the alt works the neutral leg, nil = no path.
local SELF_LEVEL = 40
function V.Access()
	if (GM.MarketFaction and GM.MarketFaction() == "Neutral")
		or (UnitLevel and UnitLevel("player") or 0) >= SELF_LEVEL then
		return "self"
	end
	for ck, ch in pairs(GM.Model and GM.Model.Chars
			and GM.Model.Chars() or {}) do
		if type(ch) == "table" and (ch.lvl or 0) >= SELF_LEVEL
			and not (GM.IsSelfCharKey and GM.IsSelfCharKey(ck)) then
			return "mail", ch.n or ck
		end
	end
	return nil
end

-- classic postage prices per attachment slot, and a full stack
-- rides one slot — the mule cost is 30c per stack mailed, never
-- per unit
local MAIL_SLOT_COPPER = 30
local function MailCost(itemID, qty)
	local stack = select(8, GetInfo(itemID)) or 20
	return MAIL_SLOT_COPPER * math.ceil(qty / math.max(stack, 1))
end

local function confident(e, minEvents)
	return (e and e.veln or 0) >= (minEvents or Tuning("ah.model.velocityEvents"))
end

-- the ACHIEVABLE sell unit: model price capped by the observed ask
-- wall — posting above the cheapest non-own lot moves nothing, so a
-- stale/thin-scope model price (neutral p can sit 20x over the real
-- market) can't inflate a verdict or a route's advertised sell.
-- mbx (cheapest excluding ours) is the wall — own posts never bound
-- us; its math.huge sentinel falls through to the model read.
local function sellRef(e)
	if not e then return nil end
	local p = e.p or e.mkt
	local wall = (e.mbx and e.mbx < math.huge) and e.mbx or e.mb
	if p and wall then return math.min(p, wall) end
	return p or wall
end

-- the OTHER market relative to position is GM.XScope() — position-
-- aware since the goblin-house self-comparison fix: standing at a
-- neutral house the sibling is the faction scope

-- expected proceeds for qty units at a house: price × (1 − cut) −
-- deposit. The deposit figure is house-blind here — the client's
-- own calc only knows the open house, and guessing a neutral
-- surcharge would double-penalize the venue on an assumption
local function netProceeds(price, cut, qty, dep)
	if not price then return nil end
	return price * qty * (1 - cut) - (dep or 0)
end

-- The planner's venue answer for itemID:
--   {house="faction"|"neutral", net, vel, conf, why, hasX} or nil
-- net  = expected proceeds for qty at the winning house
-- vel  = the winner's measured sales/day (0 = unmeasured)
-- conf = "high"|"low" — low means advisory-only (veln under floor)
-- hasX = a neutral market read exists at all — surfaces use it to
--        show the line only when the second opinion is real
-- why  = the verdict in words, for the plan summary
function V.Best(itemID, qty)
	qty = (qty and qty > 0) and qty or 1
	local own = GM.ItemEntry and GM.ItemEntry(itemID)
	local fp = own and sellRef(own)
	if not fp then return nil end
	-- position-aware: standing at a goblin house, "your market" IS
	-- neutral — own side takes its cut, the sibling is the faction
	-- house. At the faction AH it's the mirror image.
	local atN = GM.MarketFaction() == "Neutral"
	local ownHouse = atN and "neutral" or "faction"
	local xHouse = atN and "faction" or "neutral"
	local dep = GM.AH.DepositCost and GM.AH.DepositCost(itemID, qty) or 0
	local ownNet = netProceeds(fp, V.Cut(ownHouse), qty, dep)
	local xscope = GM.XScope()
	local x = xscope and GM.ItemEntryFor
		and GM.ItemEntryFor(xscope, itemID)
	local xpRaw = x and (x.p or x.mkt or x.mb)
	local xp = x and sellRef(x)
	-- the neutral side can be switched off whole, or unreachable:
	-- no route under 40 unless an alt can mail. A disabled side
	-- hides the read entirely (hasX false); an unreachable real
	-- read stays advisory (hasX true) with the reason named.
	local access, mailTo = V.Access()
	local xBlocked = xHouse == "neutral" and not V.Enabled()
	if not xp or xBlocked then
		return { house = ownHouse, net = ownNet, vel = own.vel or 0,
			conf = confident(own) and "high" or "low", hasX = false,
			why = xBlocked and "neutral AH off in settings"
				or format("no %s market data", xHouse) }
	end
	if xHouse == "neutral" and not access then
		return { house = ownHouse, net = ownNet, vel = own.vel or 0,
			conf = confident(own) and "high" or "low", hasX = true,
			why = format("level %d or a %d+ alt to reach %s",
				SELF_LEVEL, SELF_LEVEL, xHouse) }
	end
	local mailLeg = xHouse == "neutral" and access == "mail"
	local xNet = netProceeds(xp, V.Cut(xHouse), qty, dep)
		- (mailLeg and MailCost(itemID, qty) or 0)
	local ownRate, xRate = own.vel or 0, x.vel or 0
	-- a sibling price that exists only to move gold can't host a
	-- verdict — house stays home, the why names the suspicion
	if V.SuspectSell(itemID, xpRaw, own.mkt or own.p) then
		return { house = ownHouse, net = ownNet, vel = ownRate,
			conf = "low", hasX = true, suspect = true,
			why = format("%s price looks manufactured — laundering?",
				xHouse) }
	end
	if not confident(x) then
		-- a sibling read that can't carry a verdict is still worth
		-- surfacing — as the advisory it is, not as a destination
		local pct = xNet and ownNet and ownNet > 0
			and (xNet / ownNet - 1) * 100 or nil
		return { house = ownHouse, net = ownNet, vel = ownRate,
			conf = "low", hasX = true,
			why = pct and format("%s %+d%% net · unproven sales",
					xHouse, floor(pct + 0.5))
				or format("%s velocity unproven", xHouse) }
	end
	if xNet and ownNet and xNet > ownNet * (1 + Tuning("ah.venue.deadband")) then
		return { house = xHouse, net = xNet, vel = xRate,
			conf = "high", hasX = true,
			mailTo = mailLeg and mailTo or nil,
			why = format("%s %+d%% net%s%s", xHouse,
				floor((xNet / ownNet - 1) * 100 + 0.5),
				xRate < ownRate and " · slower"
					or xRate > ownRate and " · faster" or "",
				mailLeg and (" · mail to " .. (mailTo or "alt")) or "") }
	end
	return { house = ownHouse, net = ownNet, vel = ownRate,
		conf = "high", hasX = true,
		why = format("%s AH wins", ownHouse) }
end

-- MIN_SPREAD: the disagreement floor. An arb must clear 10% on the
-- buy price to make the list — below that, posting risk + deposit +
-- the second trip eat the margin. MIN_TOT: the trip floor — realizable
-- profit under ~5g isn't worth the flight to the other house.

-- Laundering detection: a "spread" whose sell side is >20× the
-- buy-side market AND >50× vendor isn't demand — it's a gold
-- transfer parked on a junk item (the classic cross-faction wash:
-- list trash at 5g on Blackwater, the accomplice buys it). Bait is
-- always vendor-floor stock — real goods hold value across houses,
-- so the double-anchor check can't flag a legitimately dear item.

-- Is this sell price manufactured? EVERY present anchor (buy-side
-- market, vendor floor) must fail to clear its multiple. Crucially,
-- an unresolved vendor is UNKNOWN, not absent — VendorSellPrice
-- returns nil both for unvendable items and unloaded item info, and
-- WoW evicts GetItemInfo under cache pressure. Convicting on the
-- market anchor alone while vendor is merely unloaded is what
-- flipped rows suspect↔listed every eviction cycle. So:
--   vendor loaded & fails to clear   → may convict
--   vendor known-absent (unvendable) → market alone may convict
--   vendor unresolved                → defer to the memoized verdict
-- Once judged on real anchors the verdict sticks — missing anchors
-- can't reverse it, but fresh evidence always re-judges.
local suspectMemo = {}
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo
-- Forever throws (not nils) on unresolvable item ids — an unguarded
-- call inside the scan turns every bad id into a per-bucket error
local function infoResolved(id)
	if not GetInfo then return false end
	local ok, r = pcall(GetInfo, id)
	return ok and r ~= nil
end
local memoMarket, memoVendor, memoReject
local function LaunderingRules()
	local market = Tuning("ah.venue.launderMarket")
	local vendor = Tuning("ah.venue.launderVendor")
	local reject = Tuning("ah.pricing.vendorReject")
	if market ~= memoMarket or vendor ~= memoVendor or reject ~= memoReject then
		suspectMemo = {}
		memoMarket, memoVendor, memoReject = market, vendor, reject
	end
	return market, vendor, reject
end

local function SuspectSell(itemID, sellPrice, anchorMkt, marketMultiple, vendorMultiple)
	if not (sellPrice and sellPrice > 0) then
		return suspectMemo[itemID] or false
	end
	local resolved = infoResolved(itemID)
	local vendor
	if resolved and GM.VendorSellPrice then
		local ok, v = pcall(GM.VendorSellPrice, itemID)
		vendor = ok and v or nil
	end
	if vendor and vendor > 0
		and sellPrice <= vendor * vendorMultiple then
		suspectMemo[itemID] = false
		return false
	end
	if anchorMkt and anchorMkt > 0
		and sellPrice <= anchorMkt * marketMultiple then
		suspectMemo[itemID] = false
		return false
	end
	if (vendor and vendor > 0)
		or (resolved and anchorMkt and anchorMkt > 0) then
		suspectMemo[itemID] = true
		return true
	end
	return suspectMemo[itemID] or false
end

function V.SuspectSell(itemID, sellPrice, anchorMkt)
	local market, vendor = LaunderingRules()
	return SuspectSell(itemID, sellPrice, anchorMkt, market, vendor)
end

-- The planner's venue warning — the armed-step gate. Returns
-- button text + hover detail when the open house is the WRONG
-- venue for the armed step:
--   post steps — the X.D verdict's house vs the open house
--   buy steps  — the other market's ask is meaningfully cheaper
-- Advisory by construction: a low-confidence verdict or missing
-- asks can't warn. The caller arms a confirm; the second click
-- falls through to the normal loss/budget checks.
function V.Warn(step, key)
	if not (step and GM.AH and GM.AH.open) then return nil end
	local atNeutral = GM.MarketFaction() == "Neutral"
	if step.kind == "post" and step.itemID then
		local open = atNeutral and "neutral" or "faction"
		-- a tagged step (mule route or verdict) IS the intent — warn
		-- even when the model would disagree; untagged steps fall
		-- back to the confident verdict like before
		local want = step.house
		local v = V.Best(step.itemID, step.qty)
		if not want and v and v.hasX and v.conf == "high" then
			want = v.house
		end
		if not want or want == open then return nil end
		-- an armed neutral intent the side can't honor gets its own
		-- text — "travel" advice for a route that can't exist is worse
		-- than no warning
		if want == "neutral" then
			if not V.Enabled() then
				return "BLACKWATER OFF",
					"neutral AH is off in settings"
			end
			if not V.Access() then
				return "BLACKWATER UNREACHABLE",
					format("needs level %d or a %d+ alt to reach",
						SELF_LEVEL, SELF_LEVEL)
			end
		end
		local name = want == "neutral" and "BLACKWATER" or "FACTION"
		-- two returns: button label + hover detail. The exec button is
		-- a fixed 190px — "FACTION +11% net · slower · CONFIRM" still
		-- bled past both edges even shrunk to 9px, so the why (net %,
		-- velocity, mail leg) lives on the tooltip instead
		return "POST AT " .. name,
			(v and v.house == want and v.why
				and v.why:gsub("^%S+%s*", "")) or nil
	end
	if step.kind == "buy" and step.itemID then
		-- house-tagged buys are the caller's hard block (ExecuteNext's
		-- book binding) — this gate only compares the two markets'
		-- asks for UNTAGGED buys; the whole advisory dies with the
		-- neutral side
		if step.house or not V.Enabled() then return nil end
		local here = GM.ItemEntry
			and GM.ItemEntry(step.itemID, key)
		local other = GM.XScope()
		local there = other and GM.ItemEntryFor
			and GM.ItemEntryFor(other, step.itemID, key)
		local ha, ta = here and here.mb, there and there.mb
		if ha and ta and ha > 0 and ta < ha * (1 - Tuning("ah.venue.buyWarning")) then
			return "BUY AT " .. (atNeutral and "FACTION" or "BLACKWATER"),
				format("asks −%d%% on the other market",
					floor((1 - ta / ha) * 100 + 0.5))
		end
	end
	return nil
end

-- The scanner: every item where the two markets disagree enough to
-- make a mule run. The trade is honest — you PAY the cheaper house's
-- ask (mb) and EARN the dearer house's market net of ITS cut.
-- Direction:
--   "bF>sN" = buy at faction, sell at neutral (neutral pays more)
--   "bN>sF" = buy at neutral, sell at faction (faction pays more)
-- Load size is the mule's reality — qty caps at the smallest of:
--   what the player's gold buys, the buy-side book's listed supply,
--   and what the sell-side moves in a day (its vel, min 1).
-- Ranked by REALIZABLE profit (gain × qty) like the reset planner's
-- opp list — per-unit margin breaks ties. Rows:
--   {id, dir, buy, sell, qty, gain, tot, pct, vel, conf}
-- conf = "high" only when BOTH legs clear the veln floor.
-- Read-only: surfaces flags, never plans.
local function scanSpreads(minSpread, minTotal, minEvents, marketMultiple, vendorMultiple)
	-- the whole side can be off (toggle) or unreachable (under 40,
	-- no registered 40+ alt) — either way no routes to show
	if not V.Enabled() then return { {}, 0 } end
	local access, mailTo = V.Access()
	if not access then return { {}, 0 } end
	local xscope = GM.XScope()
	local t = GM.EmittedItems and GM.EmittedItems()
	local xt = xscope and GM.EmittedItemsFor
		and GM.EmittedItemsFor(xscope)
	if not (t and xt) then return { {}, 0 } end
	local gold = (GetMoney and GetMoney()) or 0
	-- e is the own-market row, x the sibling — venue names/cuts bind
	-- by position: at a goblin house own IS neutral
	local atN = GM.MarketFaction() == "Neutral"
	local ownL, xL = atN and "N" or "F", atN and "F" or "N"
	local ownH, xH = atN and "neutral" or "faction",
		atN and "faction" or "neutral"
	local ownCut = V.Cut(ownH)
	local xCut = V.Cut(xH)
	local out, nSuspect = {}, 0
	for id, e in pairs(t) do
		if type(id) == "number" and e then
			local x = xt[id]
			-- model row required to qualify (book-only items can't
			-- price a route), then the achievable sell caps at the
			-- observed ask wall
			local fp = (e.p or e.mkt) and sellRef(e)
			local xp = x and (x.p or x.mkt) and sellRef(x)
			local oAsk, xAsk = e.mb, x and x.mb
			if fp and xp then
				-- each direction: gain = sellNet − buyAsk. Under mail
				-- access the alt only works the NEUTRAL leg — a remote
				-- buy can't be driven from this seat, so that
				-- candidate dies before the max picks it
				local oSell = fp * (1 - ownCut)
				local xSell = xp * (1 - xCut)
				local gO2X = (ownH ~= "neutral" or access == "self")
					and oAsk and xSell - oAsk or nil
				local gX2O = (xH ~= "neutral" or access == "self")
					and xAsk and oSell - xAsk or nil
				local dir, buy, sell, gain, bSup, sVel, bMkt, bH, sH, pU
				if gO2X and (not gX2O or gO2X >= gX2O) then
					dir = "b" .. ownL .. ">s" .. xL
					buy, sell, gain = oAsk, xSell, gO2X
					bSup, sVel, bMkt = e.sup, x.vel or 0, e.mkt or e.p
					bH, sH, pU = ownH, xH, xp
				elseif gX2O then
					dir = "b" .. xL .. ">s" .. ownL
					buy, sell, gain = xAsk, oSell, gX2O
					bSup, sVel, bMkt = x.sup, e.vel or 0, x.mkt or x.p
					bH, sH, pU = xH, ownH, fp
				end
				if gain and buy and buy > 0
					and gain / buy >= minSpread then
					-- a sell side that only exists to move gold isn't
					-- a route — count it, don't list it
					if SuspectSell(id, sell, bMkt, marketMultiple, vendorMultiple) then
						nSuspect = nSuspect + 1
					else
						local qty = math.min(floor(gold / buy),
							math.max(floor(sVel), 1))
						if bSup then qty = math.min(qty, bSup) end
						-- postage is a fixed leg cost — it shrinks the
						-- route total, never the per-unit margin
						local tot = gain * qty
							- (access == "mail" and MailCost(id, qty) or 0)
						if qty >= 1 and tot >= minTotal then
							out[#out + 1] = {
								id = id, dir = dir, buy = buy,
								sell = sell, qty = qty, gain = gain,
								tot = tot, pct = gain / buy,
								buyHouse = bH, sellHouse = sH,
								postUnit = pU,
								mailTo = access == "mail"
									and mailTo or nil,
								vel = math.min(e.vel or 0, x.vel or 0),
								conf = (confident(e, minEvents) and confident(x, minEvents))
									and "high" or "low",
							}
						end
					end
				end
			end
		end
	end
	table.sort(out, function(a, b)
		if a.tot ~= b.tot then return a.tot > b.tot end
		return a.pct > b.pct
	end)
	return { out, nSuspect }
end

-- the whole emitted table + suspect checks are a real scan — don't
-- re-pay it on a clock. The only inputs are the market pair, the
-- player's gold (load size), and the emit payload itself (dataAge
-- minute ticks on a fresh emit); recompute when the signature
-- moves, serve the cached rows otherwise.
local lastKey, lastRes
function V.Spreads()
	local scope = GM.Scope()
	local xs = GM.XScope()
	local gold = (GetMoney and GetMoney()) or 0
	local minSpread = Tuning("ah.venue.minSpread")
	local minTotal = Tuning("ah.venue.minTotal")
	local minEvents = Tuning("ah.model.velocityEvents")
	local marketMultiple, vendorMultiple, reject = LaunderingRules()
	-- enabled/access ride the signature — a pref flip or a level-up
	-- can't serve yesterday's routes
	local key = format("%s|%s|%d|%d|%d|%s",
		tostring(scope), tostring(xs), floor(gold / 10000),
		floor((GM.DataAgeFor and GM.DataAgeFor(scope) or 0) / 60),
		floor((xs and GM.DataAgeFor and GM.DataAgeFor(xs) or 0) / 60),
		tostring(V.Enabled() and V.Access() or "off"))
		.. "|" .. table.concat({ minSpread, minTotal, minEvents, marketMultiple, vendorMultiple, reject }, "|")
	if key ~= lastKey then
		lastKey = key
		lastRes = scanSpreads(minSpread, minTotal, minEvents, marketMultiple, vendorMultiple)
	end
	return lastRes[1], lastRes[2]
end
