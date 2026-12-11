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

-- THE names for the AH take — mirror-state rule: one semantic, one
-- accessor. NEUTRAL_CUT is classic's goblin 15% — VERIFY on Forever:
-- the ledger's withheld amount on a real neutral sale is the truth
-- source; reconcile this constant once one exists.
V.FACTION_CUT = 0.05
V.NEUTRAL_CUT = 0.15

local MIN_VEL_EVENTS = 5 -- TradePlan's veln floor (same contract)
local DEADBAND = 0.02    -- net must beat the incumbent by 2% — the
                         -- model shouldn't flip venues on noise

function V.Cut(house)
	return house == "neutral" and V.NEUTRAL_CUT or V.FACTION_CUT
end

local function confident(e)
	return (e and e.veln or 0) >= MIN_VEL_EVENTS
end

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
	local fp = own and (own.p or own.mkt or own.mb)
	if not fp then return nil end
	local dep = GM.AH.DepositCost and GM.AH.DepositCost(itemID, qty) or 0
	local fNet = netProceeds(fp, V.FACTION_CUT, qty, dep)
	local xscope = GM.XScope and GM.XScope()
	local x = xscope and GM.ItemEntryFor
		and GM.ItemEntryFor(xscope, itemID)
	local xp = x and (x.p or x.mkt or x.mb)
	if not xp then
		return { house = "faction", net = fNet, vel = own.vel or 0,
			conf = confident(own) and "high" or "low", hasX = false,
			why = "no neutral market data" }
	end
	local nNet = netProceeds(xp, V.NEUTRAL_CUT, qty, dep)
	local fRate, nRate = own.vel or 0, x.vel or 0
	if not confident(x) then
		-- a neutral read that can't carry a verdict is still worth
		-- surfacing — as the advisory it is, not as a destination
		local pct = nNet and fNet and fNet > 0
			and (nNet / fNet - 1) * 100 or nil
		return { house = "faction", net = fNet, vel = fRate,
			conf = "low", hasX = true,
			why = pct and format("neutral %+d%% net · unproven sales",
					floor(pct + 0.5))
				or "neutral velocity unproven" }
	end
	if nNet and fNet and nNet > fNet * (1 + DEADBAND) then
		return { house = "neutral", net = nNet, vel = nRate,
			conf = "high", hasX = true,
			why = format("neutral %+d%% net%s",
				floor((nNet / fNet - 1) * 100 + 0.5),
				nRate < fRate and " · slower"
					or nRate > fRate and " · faster" or "") }
	end
	return { house = "faction", net = fNet, vel = fRate,
		conf = "high", hasX = true, why = "faction AH wins" }
end

-- MIN_SPREAD: the disagreement floor. An arb must clear 10% on the
-- buy price to make the list — below that, posting risk + deposit +
-- the second trip eat the margin.
local MIN_SPREAD = 0.10

-- The scanner: every item where the two markets disagree enough to
-- trade on. The trade is honest — you PAY the cheaper house's ask
-- (mb) and EARN the dearer house's market net of ITS cut. Direction:
--   "bF>sN" = buy at faction, sell at neutral (neutral pays more)
--   "bN>sF" = buy at neutral, sell at faction (faction pays more)
-- Ranked by per-unit gain × the thinnest leg's velocity — an arb a
-- market can't fill isn't an arb. Rows:
--   {id, dir, buy, sell, gain, pct, vel, conf}
-- buy/sell = unit prices · gain = sell − buy per unit · pct = gain/buy
-- vel = min(faction vel, neutral vel) · conf = "high" only when BOTH
-- legs clear the veln floor. Read-only: surfaces flags, never plans.
function V.Spreads()
	local xscope = GM.XScope and GM.XScope()
	local t = GM.EmittedItems and GM.EmittedItems()
	local xt = xscope and GM.EmittedItemsFor
		and GM.EmittedItemsFor(xscope)
	if not (t and xt) then return {} end
	local out = {}
	for id, e in pairs(t) do
		if type(id) == "number" and e then
			local x = xt[id]
			local fp = e.p or e.mkt
			local xp = x and (x.p or x.mkt)
			local fAsk, nAsk = e.mb, x and x.mb
			if fp and xp then
				-- each direction: gain = sellNet − buyAsk
				local gF2N = fAsk and xp * (1 - V.NEUTRAL_CUT) - fAsk
				local gN2F = nAsk and fp * (1 - V.FACTION_CUT) - nAsk
				local dir, buy, sell, gain
				if gF2N and (not gN2F or gF2N >= gN2F) then
					dir, buy, sell, gain =
						"bF>sN", fAsk, xp * (1 - V.NEUTRAL_CUT), gF2N
				elseif gN2F then
					dir, buy, sell, gain =
						"bN>sF", nAsk, fp * (1 - V.FACTION_CUT), gN2F
				end
				if gain and buy and buy > 0
					and gain / buy >= MIN_SPREAD then
					out[#out + 1] = {
						id = id, dir = dir, buy = buy, sell = sell,
						gain = gain, pct = gain / buy,
						vel = math.min(e.vel or 0, x.vel or 0),
						conf = (confident(e) and confident(x))
							and "high" or "low",
					}
				end
			end
		end
	end
	table.sort(out, function(a, b)
		-- gain × thinnest velocity; a tie keeps the wider spread first
		local sa, sb = a.gain * a.vel, b.gain * b.vel
		if sa ~= sb then return sa > sb end
		return a.pct > b.pct
	end)
	return out
end
