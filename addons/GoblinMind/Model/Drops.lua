local _, GM = ...

-- Live drop-rate capture: loot windows attribute to a source per
-- slot when the modern API exists (GetLootSourceInfo), else per
-- window via the loot target — this client ships the old surface.
-- Rates mature in SavedVariables — see
-- WoWVault/Proposals/drop-rates-proposal.md.
--
-- Store shape:
--   GM.db.drops[itemID][srcKey]  = { k = windows containing item,
--                                   q = total qty }
--   GM.db.dropsN[srcKey]         = windows seen from that source
--   GM.db.dropsName[srcKey]      = display name (hit-sources only)
--
-- srcKey = "c<npcID>" | "o<objectID>" | "i<itemID>" — creature,
-- game object (nodes/chests/fishing), or container item.
--
-- Denominator caveat: dropsN counts windows with >=1 attributable
-- item slot. A window that yields nothing readable (money-only or
-- already-empty corpse) can't be attributed — rates are measured
-- per yielding window, not per kill. Rates rank sources against
-- each other under the same convention, which is all the tooltip
-- needs.

GM.Drops = {}
local D = GM.Drops

local MAX_SOURCES = 5      -- stored sources per item

local PREFIX = { Creature = "c", Vehicle = "c", GameObject = "o",
	Item = "i" }

local function SrcKey(guid)
	-- a secret GUID can't split — strsplit is a conversion
	if not guid or (issecretvalue and issecretvalue(guid)) then
		return
	end
	local t, _, _, _, _, id = strsplit("-", guid)
	-- modern GUID: Type-0-server-inst-zoneUID-unitID-spawnUID —
	-- field 6 is the type's numeric id for every mapped prefix
	local p = PREFIX[t]
	if p and id then return p .. id end
end

local function ItemOfLink(link)
	if type(link) ~= "string" then return end
	if issecretvalue and issecretvalue(link) then
		-- a secret link can't be pattern-matched, but the item API
		-- consumes secrets — the ID comes back a plain number
		return GetItemInfoInstant and GetItemInfoInstant(link)
	end
	local ok, id = pcall(function()
		return tonumber(link:match("item:(%d+)"))
	end)
	return (ok and id) or (GetItemInfoInstant and GetItemInfoInstant(link))
end

-- keep a src map to MAX_SOURCES entries by hit count; called after
-- every write so the SV stays bounded
local function PruneItem(map)
	local n = 0
	for _ in pairs(map) do n = n + 1 end
	if n <= MAX_SOURCES then return end
	local ranked = {}
	for src, st in pairs(map) do
		tinsert(ranked, { src = src, k = st.k or 0 })
	end
	table.sort(ranked, function(a, b) return a.k > b.k end)
	for i = MAX_SOURCES + 1, #ranked do
		map[ranked[i].src] = nil
	end
end

-- per-slot GUID attribution when the modern API exists; this client
-- ships the old loot surface instead (GetLootSlotLink, name at slot
-- pos 2, no GetLootSourceInfo), so the fallback attributes the whole
-- window to the loot target — GUID-parseable unit -> c/o/i key,
-- else name-keyed "n<name>" (merges same-named mobs/objects, which
-- is also the display granularity)
local function WinSource()
	for _, unit in ipairs({ "target", "mouseover" }) do
		local g = UnitGUID and UnitGUID(unit)
		local k = g and SrcKey(g)
		if k then
			-- the display name can be a secret under taint —
			-- store nil rather than hand the caller a value
			-- that throws on any conversion
			local nm = UnitName and UnitName(unit)
			return k, (nm and not (issecretvalue
				and issecretvalue(nm))) and nm or nil
		end
		local nm = UnitName and UnitName(unit)
		if nm and not (issecretvalue and issecretvalue(nm)) then
			-- "n"..name: the key embeds the name, so it must be
			-- a plain string — a secret name can't concat
			return "n" .. nm, nm
		end
	end
end

local function SlotSource(i)
	if not GetLootSourceInfo then return end
	local g = GetLootSourceInfo(i)
	if type(g) == "table" then g = g[1] end
	return SrcKey(g)
end

local lastLoot -- { sig, t } — LOOT_READY+LOOT_OPENED double-fire guard
local evCache   -- SrcEV cache, defined with the farm-cost section
	            -- below; forward-declared so Record can invalidate it

-- THE loot-window decode — the single parse every consumer derives
-- from (this module's drop store AND Gather's yield records), so a
-- window can never produce two disagreeing item maps. Returns:
--   { n, items = {itemID -> qty}, hits = {itemID -> {qty, srcs}},
--     winSrc, winName, firstID }
-- items is the flat per-item map (quest items filtered);
-- hits keeps the per-slot source attribution the rate store needs.
function D.ReadWindow()
	if not (GetNumLootItems and GetLootSlotInfo) then return end
	local n = GetNumLootItems()
	if not n or n < 1 then return end
	local winSrc, winName = WinSource()
	local items, hits, firstID = {}, {}, nil
	for i = 1, n do
		-- slot 2 is the item NAME on this client, not a link
		local _, lName, lQty, _, _, _, isQuest
			= GetLootSlotInfo(i)
		local link = GetLootSlotLink and GetLootSlotLink(i) or lName
		local id = ItemOfLink(link) or ItemOfLink(lName)
		if id and not isQuest then
			firstID = firstID or id
			-- secret quantity can't convert — the parse is pcall'd
			local okQ, q0 = pcall(tonumber, lQty)
			local q = (okQ and q0) or 1
			items[id] = (items[id] or 0) + q
			local src = SlotSource(i) or winSrc
			if src then
				local h = hits[id]
				if not h then
					h = { qty = 0, srcs = {} }
					hits[id] = h
				end
				h.qty = h.qty + q
				h.srcs[src] = true
			end
		end
	end
	if not firstID then return end
	return { n = n, items = items, hits = hits,
		winSrc = winSrc, winName = winName, firstID = firstID }
end

local function Record()
	if not GM.db then return end
	local w = D.ReadWindow()
	if not w then return end
	local n, hits = w.n, w.hits
	if not next(hits) then return end

	-- dedup: same window reported by both loot events (or a re-open
	-- within the same instant) records once
	local t = GetTime and GetTime() or 0
	local sig = n .. ":" .. w.firstID
	if lastLoot and lastLoot.sig == sig and t - lastLoot.t < 0.5 then
		return
	end
	lastLoot = { sig = sig, t = t }

	local winSrcSet = {}
	for _, h in pairs(hits) do
		for src in pairs(h.srcs) do winSrcSet[src] = true end
	end

	GM.db.drops = GM.db.drops or {}
	GM.db.dropsN = GM.db.dropsN or {}
	GM.db.dropsName = GM.db.dropsName or {}
	-- scope the backend attributes these observations to — the
	-- watcher uploads the whole store under this realm
	GM.db.dropsScope = GM.Scope and GM.Scope()

	for src in pairs(winSrcSet) do
		GM.db.dropsN[src] = (GM.db.dropsN[src] or 0) + 1
		-- name-keyed sources carry the name in the key; GUID-keyed
		-- get the best-effort target name (hit-sources only)
		if not GM.db.dropsName[src] then
			if src:sub(1, 1) == "n" then
				GM.db.dropsName[src] = src:sub(2)
			elseif winName and src:sub(1, 1) ~= "i" then
				GM.db.dropsName[src] = winName
			end
		end
	end

	for id, h in pairs(hits) do
		local m = GM.db.drops[id]
		if not m then m = {} GM.db.drops[id] = m end
		for src in pairs(h.srcs) do
			local st = m[src]
			if not st then st = { k = 0, q = 0 } m[src] = st end
			st.k = st.k + 1
			st.q = st.q + h.qty
		end
		PruneItem(m)
	end
	evCache = {} -- every write moves a rate — EV per window is stale
end

-- ranked sources for a tooltip: { {src, name, rate, k, n, q, low,
-- crowd} } — only sources past the observation floor rank.
-- Merges local observations with backend crowd stats: the server's
-- per-install snapshots include this account's last uploaded
-- contribution (dropsAck), so the effective count = crowd + un-uploaded local
-- delta — never double-counted.
function D.TopSources(itemID, count)
	local displayFloor = GM.Options.TuningValue("gather.drops.displayFloor")
	local approxFloor = GM.Options.TuningValue("gather.drops.approxFloor")
	local m = GM.db and GM.db.drops and GM.db.drops[itemID]
	local sc = GM.Scope and GM.Scope()
	local realm = sc and GoblinMindDB and GoblinMindDB.realms
		and GoblinMindDB.realms[sc]
	local rd = realm and realm.drops
	local ackScope = GoblinMindDB and GoblinMindDB.dropsAck
		and GoblinMindDB.dropsAck[sc]
	local ack = ackScope and GM.db and ackScope[GM.db.dropsAccount]
	local rid = tostring(itemID)
	local rdd = rd and rd.d and rd.d[rid]
	local ad = ack and ack.d and ack.d[rid]
	-- emulator-table seed (import_drop_db.py → dropSources): fills
	-- sources nobody has observed yet. Same srcKey scheme — a live or
	-- crowd row for a srcKey always wins it, since this realm's
	-- measured rates are the truth the emulator table approximates
	local st = GoblinMindDB and GoblinMindDB.dropSources
		and GoblinMindDB.dropSources[itemID]
	if not (m or rdd or st) then return end
	local nL = GM.db and GM.db.dropsN or {}
	local nR = rd and rd.n or {}
	local an = ack and ack.n or {}
	local namesL = GM.db and GM.db.dropsName or {}
	local namesR = rd and rd.names or {}
	local srcs = {}
	if m then for src in pairs(m) do srcs[src] = true end end
	if rdd then for src in pairs(rdd) do srcs[src] = true end end
	local out = {}
	for src in pairs(srcs) do
		local lk = m and m[src] and m[src].k or 0
		local lq = m and m[src] and m[src].q or 0
		local rk = rdd and rdd[src] and rdd[src].k or 0
		local rq = rdd and rdd[src] and rdd[src].q or 0
		local n = (nR[src] or 0)
			+ math.max(0, (nL[src] or 0) - (an[src] or 0))
		local k = rk + math.max(0, lk - (ad and ad[src] and ad[src].k or 0))
		local q = rq + math.max(0, lq - (ad and ad[src] and ad[src].q or 0))
		if n >= displayFloor and k > 0 then
			tinsert(out, {
				src = src,
				name = namesL[src] or namesR[src],
				rate = k / n,
				k = k, q = q, n = n,
				low = n < approxFloor,
				crowd = (rk > 0 or (nR[src] or 0) > 0) or nil,
			})
		end
	end
	if st then for _, r in ipairs(st) do
		if not srcs[r.src] then
			tinsert(out, {
				src = r.src, name = r.name,
				rate = (r.chance or 0) / 100,
				k = 0, q = 0, n = 0,
				low = true, static = true, via = r.via,
			})
		end
	end end
	if #out == 0 then return end
	table.sort(out, function(a, b)
		if a.rate ~= b.rate then return a.rate > b.rate end
		return (a.static and 1 or 0) < (b.static and 1 or 0)
	end)
	while #out > (count or 3) do tremove(out) end
	return out
end

-- ============ farm-derived cost ============

-- expected copper per loot window on a source — Σ over every item
-- it has yielded of (qty/window × ItemVal). Local observations
-- only: crowd and static rows carry no per-source item map, so a
-- remote source can't price a window. Cache until a window write
-- or a change to the pricing inputs used by Gather.ItemVal.
evCache = evCache or {}
local evRules
local function RefreshEVCache()
	local tuning = GM.Options.TuningValue
	local rules = table.concat({
		tuning("ah.pricing.vendorReject"),
		tuning("ah.pricing.farmVendorCap"),
		tuning("ah.pricing.farmAskCap"),
	}, "|")
	if evRules ~= rules then evCache, evRules = {}, rules end
end

local function SrcEV(src)
	if evCache[src] then return evCache[src] end
	local n = GM.db and GM.db.dropsN and GM.db.dropsN[src]
	local val = GM.Gather and GM.Gather.ItemVal
	if not (n and n > 0 and val) then return end
	local ev = 0
	for id, map in pairs(GM.db.drops or {}) do
		local st = map[src]
		if st and (st.q or 0) > 0 then
			ev = ev + (val(id) or 0) * st.q / n
		end
	end
	evCache[src] = ev
	return ev
end

-- farm-derived cost of one unit: expected total loot value over
-- the windows needed to farm it — windows-per-unit × the source's
-- window EV, cheapest observed source wins. nil when no source has
-- enough local samples (below the floor a lucky streak
-- prices a mat at pennies)
function D.FarmCost(itemID)
	local m = GM.db and GM.db.drops and GM.db.drops[itemID]
	local nL = GM.db and GM.db.dropsN or {}
	if not m then return end
	local displayFloor = GM.Options.TuningValue("gather.drops.displayFloor")
	local best, ready
	for src, st in pairs(m) do
		local n, q = nL[src] or 0, st.q or 0
		if n >= displayFloor and q > 0 then
			if not ready then
				RefreshEVCache()
				ready = true
			end
			local sev = SrcEV(src)
			if sev then
				local c = (n / q) * sev
				if not best or c < best then best = c end
			end
		end
	end
	return best
end

local f = CreateFrame("Frame")
pcall(f.RegisterEvent, f, "PLAYER_LOGIN")
-- this client fires LOOT_OPENED (GatherLite et al); LOOT_READY is
-- the modern twin — register both and dedup inside Record
pcall(f.RegisterEvent, f, "LOOT_OPENED")
pcall(f.RegisterEvent, f, "LOOT_READY")
f:SetScript("OnEvent", function(_, event)
	if event == "PLAYER_LOGIN" then
		-- The first character's GUID seeds a key shared via account SV.
		if GM.db and UnitGUID then
			local g = UnitGUID("player")
			if g and not (issecretvalue and issecretvalue(g)) then
				GM.db.dropsAccount = GM.db.dropsAccount or g
			end
		end
		return
	end
	local ok, err = pcall(Record)
	if not ok then GM.Print(GM.CC("err") .. "drop capture: " ..
		tostring(err):sub(1, 80) .. "|r") end
end)
