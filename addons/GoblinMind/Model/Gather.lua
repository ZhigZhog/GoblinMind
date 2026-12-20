local _, GM = ...

-- Gathering spine — tracks all four gather kinds, models them, and
-- answers "what loop / which zone is worth my time". Herb + mine are
-- POINT resources: cast -> loot gives a fixed node spot, and the
-- solver builds the max-GPM circuit through known spawns. Skinning
-- and cloth are AREA resources: kill time, not travel time, so they
-- model as hunt zones (centroid + radius + kills/min) instead of
-- routes. Passive feature — zero protected calls.
--
-- Design authority: WoWVault/Proposals/gathering-proposal.md.
-- Position/quirk knowledge: MapWise-verified UnitPosition 4-return
-- (north, west, z, continent) + native waypoint stack, all pcall'd.

GM.Gather = {}
local G = GM.Gather

GoblinMindGather = GoblinMindGather or {}
local db = GoblinMindGather

local tinsert = table.insert
local floor, sqrt = math.floor, math.sqrt
local max, min = math.max, math.min

-- record schema version: zone/yield math changed under early data
-- (pockets, per-item hits, failed-loot counting). Bump = wipe the
-- derived records so pre-change loot doesn't poison the model.
-- Nodes keep — positions are still valid; re-import is one click.
local REC_V = 5
if db.v ~= REC_V then
	db.zones, db.yields, db.resp, db.journal = {}, {}, {}, {}
	db.v = REC_V
end

-- node-record version: pre-v2 records were merged under a 40yd
-- radius — every tap within it folded onto the first sighting's
-- position, so a "node" was a group centroid a route can't
-- actually gather at. Bump = reset only the spatial records;
-- zones/yields/journal keep (kills were never group-merged).
local NODE_V = 3
if (db.nodeV or 0) < 2 then
	db.nodes, db.resp = {}, {}
end
if (db.nodeV or 0) < 3 and db.nodes then
	-- v3: corpse windows looted while a live packmate stood
	-- targeted minted nodes named after the mob ("Redridge Basher"
	-- herb). A live-recorded node whose name isn't a real node
	-- type is one of those — cull; registry names and src="gl"
	-- imports keep
	local reg = GM.Gathering and GM.Gathering.nodes
	if reg then
		for _, list in pairs(db.nodes) do
			for i = #list, 1, -1 do
				local nd = list[i]
				if nd.src ~= "gl" and nd.name
					and not reg[nd.name] then
					tremove(list, i)
				end
			end
		end
	end
	db.nodeV = NODE_V
end

-- learned item families recorded before the import/window proof
-- rules let GatherLite junk loot teach mob drops as "ore"/"herb" —
-- a corpse window of Blood Shards then verdicted as a mining tap.
-- Wipe once; genuine customs relearn off proven windows
local CAT_V = 1
if (db.catV or 0) < CAT_V then
	if GM.Gathering and GM.Gathering.ClearLearned then
		GM.Gathering.ClearLearned()
	else
		db.itemCats = nil
	end
	db.catV = CAT_V
end

-- fish nodes recorded before the school/open-water split can't be
-- trusted as pools — a lone moat spot would classify every future
-- open-water catch as a "school hit" forever via the proximity
-- test. Imported pool spawns (src="gl") keep; recorded fish nodes
-- reset once so live catches re-decide under the new classifier
if not db.fishSplitV then
	for _, list in pairs(db.nodes or {}) do
		for i = #list, 1, -1 do
			if list[i].kind == "fish" and list[i].src ~= "gl" then
				tremove(list, i)
			end
		end
	end
	db.fishSplitV = true
end

-- ======================== constants ========================

-- ======================== kind registry ========================
-- one declarative record per gather kind drives every consumer:
-- cast attribution, item-family verdicts, GatherLite imports,
-- node-vs-zone behavior, display colors/labels, layer toggles,
-- route gating. The defs themselves live on the tradeskill
-- registry (Tradeskill.lua, loaded before this file): skills
-- declare a gather facet; pseudo kinds are gather-only records.
-- Blizzard (or Forever) adding a gather type = a gather facet
-- on a skill record — nothing below changes.
--
-- fields:
--   node      — point-spawn kind (routes); false/nil = zone kind
--   area      — zone-record kind (MergeZone families)
--   cats      -- item families (GM.Gathering.ItemCat) that
--               classify a loot window as this kind
--   corpse    -- this family is corpse cargo: it can NEVER
--               classify a window on its own (cloth, flesh, and
--               fish — a dead mob legitimately carries raw fish)
--   tailKill  -- window only counts trailing a recent kill
--               (skinning: a corpse's own window carries leather)
--   keepArm   -- armed cast survives a dead-source window
--               (skin + fish: the gather isn't corpse loot even
--               when a corpse is standing there)
--   armWins   -- the cast names the object type; the item verdict
--               can't override it (a chest of ore is still a chest)
--   castIds   -- UNIT_SPELLCAST_SUCCEEDED spellIDs that arm it
--   castNames -- spell-name substrings when spellID is missing
--   glCats    -- GatherLite SV categories that import as it
local CAST_KIND = {}
local CAST_NAME = {}
local GL_KIND = {}
local CAT_KIND = {}   -- item family -> kind id

G.KindDefs = {}
G.KINDS = {}
G.KIND_COLOR = {}
G.KIND_LABEL = {}
-- node kinds build routes; area kinds build zones
G.NODE_KINDS = {}
G.AREA_KINDS = {}

function G.RegisterKind(def)
	local id = def.id
	G.KindDefs[id] = def
	table.insert(G.KINDS, id)
	G.KIND_COLOR[id] = def.color or { 1, 1, 1 }
	G.KIND_LABEL[id] = def.label or id:upper()
	if def.node then G.NODE_KINDS[id] = true end
	if def.area then G.AREA_KINDS[id] = true end
	for _, s in ipairs(def.castIds or {}) do CAST_KIND[s] = id end
	for _, p in ipairs(def.castNames or {}) do CAST_NAME[id] = p end
	for _, g in ipairs(def.glCats or {}) do GL_KIND[g] = id end
	for _, c in ipairs(def.cats or {}) do CAT_KIND[c] = id end
end

-- every skill record's gather facet registers a kind — T.Order
-- is declared to produce KINDS = herb, mine, fish, skin, hunt,
-- cloth, cook, chest exactly as before
GM.Trade.Each(function(sk)
	local d = sk.gather and sk.gather.def
	if d then G.RegisterKind(d) end
end)

-- imported GatherLite loot lists seeded whole co-loot tables into
-- node yields — a Copper Vein's Shiny Red Apple at "0%". Named
-- yields and bare gather-kind keys keep only family items +
-- non-foreign unknowns; hunt/skin/chest keys legitimately hold
-- co-loot and stay untouched
function G.HealYields()
	local reg = GM.Gathering and GM.Gathering.nodes
	local IC = GM.Gathering and GM.Gathering.ItemCat
	local vetoed = GM.Gathering and GM.Gathering.ItemVetoed
	for key, y in pairs(db.yields or {}) do
		-- fam for a bare kind key is its own family; a node name
		-- resolves through the registry table's first item
		local fam
		local def = G.KindDefs[key]
		if def and def.cats and def.cats[1] then
			fam = def.cats[1]
		elseif reg and reg[key] and reg[key][1] then
			fam = IC and IC(reg[key][1].id)
		end
		if fam and y.items then
			for id in pairs(y.items) do
				local c = IC and IC(id)
				if (c and c ~= fam) or (not c and vetoed
						and vetoed(id)) then
					y.items[id] = nil
				end
			end
		end
	end
end
local YIELD_V = 1
if (db.yieldV or 0) < YIELD_V and db.yields then
	G.HealYields()
	db.yieldV = YIELD_V
end


-- hunt = the mob-farm kind — no cast; every non-gather loot window
-- is a kill event. Meat, cloth, greens, quest drops: all yield data
-- lands on the zone so targeting can find producers of anything.
-- (Was cloth-only at first — a camp dropping cloth AND meat split
-- into two overlapping zones until the kind unified.)
-- Kind tables themselves are populated by the registry above.

-- shared display surface: UPPERCASE tag + kind color. KindCol
-- checks the settings override (GoblinMindGather.mm.col) first —
-- row tags, map labels, and disc fills all read through it so
-- one color pick applies everywhere
function G.KindLabel(k)
	return G.KIND_LABEL[k] or k
end
function G.KindCol(k)
	local ov = GM.GatherMinimap and GM.GatherMinimap.Color(k)
	return ov or G.KIND_COLOR[k] or { 1, 1, 1 }
end
function G.KindHex(k)
	local c = G.KindCol(k)
	return format("|cff%02x%02x%02x",
		floor(c[1] * 255), floor(c[2] * 255), floor(c[3] * 255))
end
-- hex-wrapped UPPERCASE label — the tag form every surface uses;
-- callers concatenate after it so it carries its own |r
function G.KindTag(k)
	return G.KindHex(k) .. G.KindLabel(k) .. "|r"
end

local WINDOW_SEC = 3        -- gather cast -> loot attribution window
local NODE_MERGE_YD = 14    -- one record ≈ one spawn point: routes
                            -- need exact stand-spots, not group
                            -- centroids (gather range ≈10yd, so one
                            -- physical node still folds approaches)
local ZONE_MERGE_YD = 150   -- kills this close join one farm zone
local FAMILY_MERGE_YD = 300 -- same creature family doubles the reach
local MOB_MERGE_YD = 500    -- a shared MOB NAME outreaches family —
                            -- "Magram Necromancer" in both camps is one
                            -- spawn population split across records
local SPAWN_TOUCH_YD = 400  -- pockets this close = the spawn fields
                            -- touch (mediates shared-name folds past
                            -- MOB_MERGE_YD)
local CAMP_R_MAX = 500      -- a camp's claimed radius, hard bound —
                            -- r rides the merge gates below, so an
                            -- uncapped fold snowballs a continent-
                            -- wide disc (the 40km r collapse)
local CAMP_YD_MAX = 800     -- absolute camp extent: kills/folds
                            -- this far from the centroid are a
                            -- different farm, whatever the pocket
                            -- chain says

-- size/age/disposition adjectives carry no species signal — strip
-- them so "Young Raptor" and "Rabid Raptor" group as raptors while
-- "Murkgill Hunter"/"Murkgill Warrior" group as murkgills
local GENERIC_MOB_WORD = {
	Young = true, Elder = true, Aged = true, Old = true,
	Greater = true, Lesser = true, Giant = true, Feral = true,
	Ferocious = true, Rabid = true, Mature = true, Hulking = true,
	Enraged = true, Crazed = true, Sickly = true, Starving = true,
	Savage = true, Dire = true, Mangy = true, Scrawny = true,
	Wretched = true, Monstrous = true, Corrupted = true,
	Black = true, Bleak = true, Dread = true,
}
local function MobGroup(name)
	for w in name:gmatch("%S+") do
		if not GENERIC_MOB_WORD[w] then return w end
	end
	return name:match("^(%S+)")
end

-- a zone's merge-identity keys: recorded creature families (new
-- kills) plus species words from its mob names (every camp ever
-- recorded — old data merges under the same rule)
local function FamKeys(zn)
	local k
	for f in pairs(zn.fams or {}) do
		k = k or {}; k[f] = true
	end
	for mob in pairs(zn.mobs or {}) do
		local g = MobGroup(mob)
		if g then k = k or {}; k[g] = true end
	end
	return k
end
local LINK_YD = 250         -- route-solver component link distance
local DEFAULT_YPU = 1500    -- yards per normalized map unit (fallback)
local SOLVE_PTS_MAX = 350   -- past this the O(n^2) solver passes
                            -- chunk frames; collapse to POIs first
local POI_YD = 45           -- sparsify cell: spawns this close act
                            -- as one route stop anyway
local PUMP_MS = 60          -- background solve budget/tick (BUILD
                            -- gets the full 200ms)
local GATHER_SEC = 2.5      -- gather cast + loot time per stop
local RESPAWN_PRIOR = 900   -- node respawn prior (learned bound wins)
local ARRIVE_YD = 20        -- waypoint advance radius
local ACTIVE_GAP = 90       -- kills this close = same farm session
local SESSION_GAP = 600     -- gaps past this = a break, not dead time
local HIST_MAX = 150        -- per-zone event log bound
local POCKET_YD = 30        -- kills within this = same mob spawn
local MOB_RESPAWN_PRIOR = 180 -- classic open-world respawn guess
local RESPAWN_OBS_MIN = 45  -- rekill gaps under this carry no info
local KILL_RATE_PRIOR = 3   -- kills/min before a zone has data
local COALESCE_S = 4        -- loot windows this close = one kill
local EMPTY_KILLS = 10      -- kills with zero yield = barren camp

-- transport modes (yards/sec) — the GPM model's travel cost;
-- db.speedIx picks which the solver assumes
G.SPEEDS = {
	{ key = "run",   name = "on foot",      yps = 7.0 },
	{ key = "mount", name = "mount +40%",   yps = 9.8 },
	{ key = "epic",  name = "mount +100%",  yps = 14.0 },
}

function G.SecondsText(s)
	if not s then return "?" end
	if s < 60 then return format("%ds", floor(s)) end
	return format("%dm%02ds", floor(s / 60), floor(s % 60))
end

-- ======================== position ========================

-- UnitPosition on Forever: (north, west, z, continent) — real yards.
-- Map coords come from the native projection when it exists.
local function PosNow()
	local ok, n, w, z, c = pcall(UnitPosition, "player")
	if not ok or type(n) ~= "number" or n == 0 then return nil end
	local p = { n = n, w = w, z = z or 0, c = c or 0 }
	if C_Map and C_Map.GetBestMapForUnit then
		local okM, mapID = pcall(C_Map.GetBestMapForUnit, "player")
		if okM and mapID then
			p.map = mapID
			-- UnitPosition's 4th is the INSTANCE id on Forever,
			-- not the continent — the map API reports the true
			-- one. Records would otherwise store c=1 on EK and
			-- read as foreign to every c-gate downstream
			p.c = GM.MapCont(mapID) or p.c
			local x, y = GM.MapPos(p.c, n, w, mapID)
			if x and x >= 0 and x <= 1
				and y >= 0 and y <= 1 then
				p.x, p.y = x, y
			end
		end
	end
	if not p.map and p.c > 1 then
		-- instance interiors resolve no map frame (GetBestMapForUnit
		-- is nil inside ZF) — UnitPosition's 4th return names the
		-- space (209 there vs 1 on the main world) and n,w are
		-- already real yards in it, so "i<id>" keys records with
		-- no projection ever needed
		p.map = "i" .. p.c
	end
	return p
end

-- overlay/HUD settings live on db.mm (shared with minimap layer toggles)
local function MM()
	db.mm = db.mm or {}
	return db.mm
end

function G.OverlayPref(k)
	return MM()[k]
end

function G.SetOverlayPref(k, v)
	MM()[k] = v
end

-- live player pose for views (HUD): world yards, map-derived continent,
-- mapID, and facing angle in radians
function G.PlayerPose()
	local ok, n, w, _, c = pcall(UnitPosition, "player")
	if not ok or type(n) ~= "number" or n == 0 then return nil end
	local mapID
	if C_Map and C_Map.GetBestMapForUnit then
		local okM, m = pcall(C_Map.GetBestMapForUnit, "player")
		if okM then mapID = m end
	end
	-- 4th return is the instance id on Forever — the map's
	-- continent is what record c-gates compare against
	c = (mapID and GM.MapCont and GM.MapCont(mapID)) or c
	local facing = GetPlayerFacing and GetPlayerFacing() or nil
	return n, w, c, mapID, facing
end

-- record world position, memoized onto the record inside the model
function G.NodeWorldPos(nd, map)
	if not nd then return nil end
	local n, w = nd.n, nd.w
	if not (n and w) and nd.x and nd.y and (nd.map or map) then
		n, w = GM.WorldPos(nd.map or map, nd.x, nd.y)
		if n and w then nd.n, nd.w = n, w end
	end
	return n, w
end

-- active node-layer signature for HUD rescan invalidation
function G.NodeLayerSig()
	local set = MM()
	local sig = ""
	for _, k in ipairs(G.KINDS or {}) do
		local def = G.KindDefs[k]
		if def and def.node and set[k] ~= false then
			sig = sig .. k .. ","
		end
	end
	return sig
end

-- full walk over db.nodes: continent-gated and radius-culled;
-- heals continent and memoizes world coords inside the model
function G.NearbyNodes(n, w, c, radius)
	local set = MM()
	local out = {}
	local lim2 = radius * radius
	for map, list in pairs(db.nodes or {}) do
		for _, nd in ipairs(list) do
			local k = nd.kind
			local def = k and G.KindDefs[k]
			if def and def.node and set[k] ~= false then
				local nn, ww = G.NodeWorldPos(nd, map)
				if nn and ww then
					GM.HealCont(nd)
					if (nd.c or c) == c then
						local dn, dw = nn - n, ww - w
						if dn * dn + dw * dw <= lim2 then
							out[#out + 1] = { nd = nd, map = map,
								n = nn, w = ww }
						end
					end
				end
			end
		end
	end
	return out
end

-- yards between two recorded positions; world coords win, else map
-- distance scaled by a zone-size fallback (honest approximation —
-- terrain detours aren't modeled)
local function DistYd(a, b)
	-- c must mean "the continent GetWorldPosFromMapPos reports for
	-- the record's own map" — UnitPosition's 4th return is the
	-- instance id on Forever and disagrees; records carrying it
	-- read as foreign everywhere. The map field is authoritative
	-- for the record's space — heal it on read
	GM.HealCont(a)
	GM.HealCont(b)
	if a.n and b.n and a.c == b.c then
		local dn, dw = a.n - b.n, a.w - b.w
		return sqrt(dn * dn + dw * dw)
	end
	if a.x and b.x and a.map == b.map then
		local dx, dy = a.x - b.x, a.y - b.y
		return sqrt(dx * dx + dy * dy) * DEFAULT_YPU
	end
end

-- ======================== transport graph ========================
-- boats/zeppelins/tram as dock-stop edges for travel-to-loop
-- costing. Baked from MapWise's RouteData (Nauticus-sourced
-- timings); when MapWise is installed its own live copy wins so
-- client-side route edits carry through. Conventions:
--   stops[i] = { c=continent, n,w=world yards, port=name, f=fac }
--   f: "A"|"H"|"AH" faction gate; ship.w = avg boarding wait;
--   ship.s[i] = ride secs stop[i] -> stop[i+1] (wraps)
local SHIPS = {
	{ k = "boat", w = 175.4, s = { 106.8, 124.0 },
	  stops = { { c = 1, n = -1005.6, w = -3841.6, port = "Ratchet", f = "AH" },
	            { c = 0, n = -14277.7, w = 582.9, port = "Booty Bay", f = "AH" } } },
	{ k = "zeppelin", w = 151.7, s = { 105.2, 78.3 },
	  stops = { { c = 0, n = -12464, w = 231.6, port = "Grom'gol", f = "H" },
	            { c = 1, n = 1360.9, w = -4631.3, port = "Orgrimmar", f = "H" } } },
	{ k = "boat", w = 164.7, s = { 104.0, 105.3 },
	  stops = { { c = 0, n = -3905.2, w = -585.8, port = "Menethil", f = "A" },
	            { c = 1, n = -4016.4, w = -4740.6, port = "Theramore", f = "A" } } },
	{ k = "boat", w = 158.1, s = { 104.5, 91.8 },
	  stops = { { c = 1, n = 8532, w = 1023.7, port = "Rut'theran", f = "A" },
	            { c = 1, n = 6594.4, w = 759.8, port = "Auberdine", f = "A" } } },
	{ k = "zeppelin", w = 167.6, s = { 119.3, 96.0 },
	  stops = { { c = 0, n = -12406.9, w = 211.8, port = "Grom'gol", f = "H" },
	            { c = 0, n = 2062.6, w = 235.3, port = "Undercity", f = "H" } } },
	{ k = "zeppelin", w = 178.1, s = { 131.1, 105.1 },
	  stops = { { c = 1, n = 1318.1, w = -4658, port = "Orgrimmar", f = "H" },
	            { c = 0, n = 2062.4, w = 293, port = "Undercity", f = "H" } } },
	{ k = "boat", w = 158.5, s = { 59.9, 137.2 },
	  stops = { { c = 1, n = -4197.3, w = 3286.6, port = "Feathermoon Isle", f = "A" },
	            { c = 1, n = -4347.8, w = 2444.4, port = "Feathermoon", f = "AH" } } },
	{ k = "boat", w = 243.1, s = { 142.3, 83.5, 81.2 },
	  stops = { { c = 0, n = -3709.5, w = -575.1, port = "Menethil", f = "A" },
	            { c = 0, n = -1102.6, w = -554.7, port = "Southshore", f = "A" },
	            { c = 1, n = 6406.2, w = 823.1, port = "Auberdine", f = "A" } } },
	{ k = "boat", w = 135.7, s = { 78.0, 73.4 },
	  stops = { { c = 1, n = -6932.6, w = -4950.8, port = "Steamwheedle", f = "AH" },
	            { c = 0, n = -8232.3, w = -5800.8, port = "Powderfuse", f = "AH" } } },
	{ k = "boat", w = 123.3, s = { 68.9, 58.0 },
	  stops = { { c = 1, n = 6548.3, w = 942.2, port = "Auberdine", f = "A" },
	            { c = 0, n = -8654.5, w = 1344.4, port = "Stormwind", f = "AH" } } },
	{ k = "zeppelin", w = 173.5, s = { 152.8, 104.6 },
	  stops = { { c = 2991, n = 1953.5, w = 1011.3, port = "Zephras Isle", f = "H" },
	            { c = 1, n = -795.1, w = 362.9, port = "Skywatch, Mulgore", f = "H" } } },
	{ k = "zeppelin", w = 176.5, s = { 124.8, 109.0 },
	  stops = { { c = 2991, n = 1850.5, w = 565.7, port = "Zephras Isle", f = "A" },
	            { c = 0, n = 546.4, w = 420.5, port = "Dalaran", f = "A" } } },
}
-- Deeprun Tram: single same-continent shortcut edge
local TRAM = { w = 71.7, s = 58.6, port = "Deeprun Tram",
	a = { c = 0, n = -8346.5, w = 514.0, port = "Stormwind" },
	b = { c = 0, n = -4840.3, w = -1330.5, port = "Ironforge" } }

local shipRows
local function ShipRows()
	if shipRows then return shipRows end
	shipRows = SHIPS
	-- MapWise installed: ride its own ship table (same data, fresher
	-- for client patches); shape {x,y} -> our {n,w}
	local ok, data = pcall(function()
		return MapWiseAPI and MapWiseAPI.RoutePlanner
			and MapWiseAPI.RoutePlanner:Data()
	end)
	if ok and type(data) == "table" and type(data.ships) == "table"
		and #data.ships > 0 then
		local rows = {}
		for _, sh in ipairs(data.ships) do
			if type(sh.stops) == "table" and #sh.stops > 1 then
				local r = { k = sh.k or "boat", w = sh.w or 120,
					s = {}, stops = {} }
				for i, st in ipairs(sh.stops) do
					r.stops[i] = { c = st.c, n = st.x, w = st.y,
						port = st.n, f = st.f or "AH" }
					r.s[i] = (sh.s and sh.s[i]) or 90
				end
				rows[#rows + 1] = r
			end
		end
		if #rows > 0 then shipRows = rows end
	end
	return shipRows
end

local function PlayerFac()
	local f = GM.Faction and GM.Faction()
	if f == "Horde" then return "H" end
	return "A"
end

-- seconds (+ via label) from world pos `from` to world pos `to`:
-- same-continent = straight walk; otherwise the cheapest
-- walk->dock->ride->dock->walk path over the ship graph. The dock
-- graph is a dozen nodes — a flat Dijkstra costs nothing. via
-- names the winning ship leg ("Ratchet boat"), nil for pure walk.
function G.TravelSec(from, to, speed)
	if not (from and from.c and to and to.c) then return nil end
	-- endpoint c gates the dock sets — heal record positions to
	-- their maps' true continent or a stale instance id hides
	-- every same-continent dock
	GM.HealCont(from)
	GM.HealCont(to)
	speed = speed or G.SPEEDS[db.speedIx or 2].yps
	local fac = PlayerFac()
	local direct = DistYd(from, to)
	local best, via = (direct and direct / speed) or math.huge

	-- flatten eligible docks into node list { ship, stopIx, c,n,w }
	local nodes, edges = {}, {}
	local function nid(ship, i) return ship * 100 + i end
	for si, sh in ipairs(ShipRows()) do
		for i, st in ipairs(sh.stops) do
			if st.f == "AH" or st.f == fac then
				nodes[nid(si, i)] = st
			end
		end
		-- consecutive-stop legs, both directions; boarding wait is
		-- charged on the walk->dock edge below
		for i = 1, #sh.stops do
			local j = i % #sh.stops + 1
			local ride = (sh.s and sh.s[i]) or 90
			local a, b = nid(si, i), nid(si, j)
			if nodes[a] and nodes[b] then
				edges[#edges + 1] = { a, b, ride, sh }
				edges[#edges + 1] = { b, a, ride, sh }
			end
		end
	end
	-- tram: one bidirectional same-continent edge
	if TRAM then
		local ta, tb = 999001, 999002
		nodes[ta], nodes[tb] = TRAM.a, TRAM.b
		edges[#edges + 1] = { ta, tb, TRAM.s, TRAM }
		edges[#edges + 1] = { tb, ta, TRAM.s, TRAM }
	end

	-- seed: walk to every same-continent dock (wait charged here)
	local dist, fromShip = {}, {}
	for id, st in pairs(nodes) do
		if st.c == from.c then
			local d = DistYd(from, st)
			if d then
				local ship = floor(id / 100)
				local wait = ship == 9990 and TRAM.w
					or (ShipRows()[ship] and ShipRows()[ship].w) or 90
				dist[id] = d / speed + wait
				fromShip[id] = ship
			end
		end
	end

	-- relax ship legs; then close on walk-out to the target
	local done = {}
	for _ = 1, 40 do
		local u, du
		for id, d in pairs(dist) do
			if not done[id] and (not du or d < du) then
				u, du = id, d
			end
		end
		if not u then break end
		done[u] = true
		for _, e in ipairs(edges) do
			if e[1] == u and nodes[e[2]] then
				local nd = du + e[3]
				if not dist[e[2]] or nd < dist[e[2]] then
					dist[e[2]] = nd
					fromShip[e[2]] = fromShip[u]
				end
			end
		end
	end
	for id, d in pairs(dist) do
		local st = nodes[id]
		if st.c == to.c then
			local walk = DistYd(st, to)
			if walk and d + walk / speed < best then
				best = d + walk / speed
				local ship = fromShip[id]
				local sh = ship == 9990 and TRAM or ShipRows()[ship]
				if sh then
					local a = nodes[id]
					via = (a and a.port or "?") .. " " .. (sh.k or "tram")
				end
			end
		end
	end
	if best == math.huge then return nil end
	return best, via
end

-- ======================== records ========================

local function NodeList(map)
	if not map then return nil end
	db.nodes = db.nodes or {}
	db.nodes[map] = db.nodes[map] or {}
	return db.nodes[map]
end

local function ZoneList(map)
	if not map then return nil end
	db.zones = db.zones or {}
	db.zones[map] = db.zones[map] or {}
	return db.zones[map]
end
G.NodeList = NodeList
G.ZoneList = ZoneList

-- re-gather at a known point = a respawn upper bound; keep the
-- fastest observed per map+kind (contested zones bias it long —
-- honest error, noted in the UI)
local function LearnRespawn(map, kind, sec)
	if sec < 30 or sec > 86400 then return end
	db.resp = db.resp or {}
	db.resp[map] = db.resp[map] or {}
	local cur = db.resp[map][kind]
	if not cur or sec < cur then db.resp[map][kind] = floor(sec) end
end

function G.RespawnSec(map, kind)
	return db.resp and db.resp[map] and db.resp[map][kind]
		or RESPAWN_PRIOR
end

-- inside the learned respawn window → the spawn is down, dim it.
-- All dim checks route here: the depletion arithmetic lived in
-- three draw paths once and drifted apart (one guarded respawn,
-- two didn't)
function G.NodeDepleted(nd, map)
	if not nd.last then return false end
	return (time() - nd.last)
		< G.RespawnSec(map, nd.kind) * 0.8
end

-- derived-data epoch: every record mutation bumps it so solved
-- routes and merged-zone caches invalidate without bookkeeping
-- per consumer. Target changes don't bump — no solved row reads
-- db.target (targeted zone rows rebuild fresh every call).
local dataV = 0
local function Bump() dataV = dataV + 1 end
-- repaint drivers poll this: an unchanged version means the last
-- paint is still true and the whole rebuild can be skipped
function G.DataV() return dataV end

-- ms clock for solver budgets — debugprofilestop where present
local PerfNow = debugprofilestop
	or function() return GetTime() * 1000 end

local function MergeNode(p, kind, name, opt)
	local list = NodeList(p.map)
	if not list then return nil end
	local now = time()
	local mergeYd = opt and opt.mergeYd or NODE_MERGE_YD
	-- stamp=false marks imports: they don't touch `last` (respawn
	-- dimming + learn bounds come from real hits only)
	local stamp = not opt or opt.stamp ~= false
	for _, nd in ipairs(list) do
		if nd.kind == kind then
			local d = DistYd(nd, p)
			if d and d <= mergeYd then
				if nd.last and stamp then
					LearnRespawn(p.map, kind, now - nd.last)
				end
				nd.hits = (nd.hits or 0) + 1
				if stamp then nd.last = now end
				-- a local gather confirming a remote record makes
				-- it our observation too -> shareable again
				nd.remote = (opt and opt.remote) or nil
				if name then nd.name = name end
				Bump()
				return nd
			end
		end
	end
	-- mergeOnly = hit-test only: a miss means no KNOWN spawn here
	-- (fishing uses it to split school catches from open water —
	-- open water is an area, not a point)
	if opt and opt.mergeOnly then return nil end
	local nd = {
		map = p.map, x = p.x, y = p.y,
		n = p.n, w = p.w, z = p.z, c = p.c,
		kind = kind, name = name, hits = 1,
		src = opt and opt.src,
		remote = (opt and opt.remote) or nil,
	}
	if stamp then nd.last = now end
	tinsert(list, nd)
	Bump()
	-- mesh sharing: live-observed NEW spawn points queue for the
	-- trickle broadcast. Remote records (opt.remote) and imports
	-- (stamp=false — GatherLite history isn't our observation to
	-- republish) never re-share, so records travel exactly one hop
	if stamp and not (opt and opt.remote) then
		G.QueueNodeShare(nd)
	end
	return nd
end

-- ======================== mesh node sharing ========================
-- trickle broadcast: locally-observed spawn points pack onto the
-- market bus ("G" kind) a few records at a time; receivers merge
-- through the same 14yd dedup a live gather uses. One hop only —
-- a shared node never re-shares, so propagation is honest
-- fan-out, not an echo storm.
local shareQ = {}
local SHARE_MAX = 8        -- records per send batch
local SHARE_QCAP = 200     -- queue bound; oldest drop first
local SHARE_SEC = 30       -- flush cadence
local REMOTE_CAP = 3000    -- remote records per map — bound on
                          -- what a flooding peer can write into us
G.sharedRx = 0

function G.QueueNodeShare(nd)
	if not (nd and nd.map and nd.x and nd.y and nd.kind) then
		return
	end
	if #shareQ >= SHARE_QCAP then tremove(shareQ, 1) end
	shareQ[#shareQ + 1] = nd
end

local function NodeWire(nd)
	local nm = (nd.name or ""):gsub("[;,|]", "")
	return format("%d;%.4f;%.4f;%.1f;%.1f;%d;%s;%s",
		nd.map, nd.x or 0, nd.y or 0,
		nd.n or 0, nd.w or 0, nd.c or 0, nd.kind or "", nm)
end

local function FlushNodeShare()
	if #shareQ == 0 then return end
	if not (GM.Mesh and GM.Mesh.Send) then
		wipe(shareQ)
		return
	end
	local recs = {}
	for _ = 1, SHARE_MAX do
		local nd = tremove(shareQ, 1)
		if not nd then break end
		recs[#recs + 1] = NodeWire(nd)
	end
	if recs[1] then GM.Mesh.Send("G", recs) end
end
GM.Time.Every("gatherNodeShare", SHARE_SEC, FlushNodeShare)

-- wire record -> MergeNode: semicolon fields, same map ids (same
-- client build), world coords carried for distance and
-- projection in the shared frame. stamp=false: remote
-- spawns don't touch our respawn learning or depletion dims.
-- opt.remote: never re-share (one hop).
function G.MeshNodeIn(f, sender)
	local map = tonumber(f[1])
	local kind = f[7]
	if not (map and kind and G.KindDefs[kind]) then return end
	local n, w = tonumber(f[4]), tonumber(f[5])
	if n == 0 then n = nil end
	if w == 0 then w = nil end
	local p = { map = map,
		x = tonumber(f[2]), y = tonumber(f[3]),
		n = n, w = w, c = tonumber(f[6]) }
	-- the cap bounds INSERTS — a peer confirming a spawn we
	-- already know merges free even past it
	if #((db.nodes or {})[map] or {}) >= REMOTE_CAP
		and not MergeNode(p, kind, nil, { mergeOnly = true }) then
		return
	end
	local nd = MergeNode(p, kind, f[8] ~= "" and f[8] or nil,
		{ stamp = false, remote = true, src = sender })
	if nd then G.sharedRx = G.sharedRx + 1 end
	return nd
end

-- ======================== presence / traffic ========================
-- every install heartbeats map + world position on the market bus;
-- receivers keep sender -> {map,n,w,t} under a TTL and the
-- leaderboard reads "N goblins farming this spot" off it — traffic
-- data to steer away from crowded zones. Coarse world yards only,
-- one hop, nothing persisted
local peers = {}
local PRES_TTL = 300      -- a heartbeat this fresh = live presence
local PRES_TICK = 30      -- timer cadence
local PRES_KEEP = 120     -- max silence before a refresh send
local PRES_MOVE = 150     -- yards moved that sends early
local presTx             -- { map, n, w, t } last sent
G.presRx = 0             -- heartbeats accepted (meshprobe reads it)

local function PresenceTick()
	if not (GM.Mesh and GM.Mesh.Send) then return end
	local p = PosNow()
	if not (p and p.map and p.n and p.w) then return end
	local t = time()
	local mv = presTx and presTx.map == p.map
		and ((p.n - presTx.n)^2 + (p.w - presTx.w)^2) ^ .5
	if presTx and mv and mv < PRES_MOVE
		and t - presTx.t < PRES_KEEP then
		return
	end
	presTx = { map = p.map, n = p.n, w = p.w, t = t }
	GM.Mesh.Send("L", {
		format("%d;%.0f;%.0f", p.map, p.n, p.w) })
end
GM.Time.Every("gatherPresence", PRES_TICK, PresenceTick)

function G.MeshPresenceIn(f, sender)
	local map = tonumber(f[1])
	local n, w = tonumber(f[2]), tonumber(f[3])
	if not (map and n and w and sender and sender ~= "") then
		return
	end
	peers[sender] = { map = map, n = n, w = w, t = time() }
	G.presRx = G.presRx + 1
end

local function PeersLive(now)
	now = now or time()
	local out, stale = {}
	for s, p in pairs(peers) do
		if now - (p.t or 0) <= PRES_TTL then
			out[#out + 1] = p
		else
			stale = stale or {}
			stale[#stale + 1] = s
		end
	end
	if stale then for _, s in ipairs(stale) do peers[s] = nil end end
	return out
end

-- live installs heard on the bus — the "how many goblins" count
function G.PeerCount()
	return #PeersLive()
end

-- "is anyone farming THIS spot": live peers within yd of a world
-- point. Continent is PROVEN through MapCont on the sender's own
-- map — a Kalimdor peer can't trip an Eastern Kingdoms count on
-- coincidental world coords
function G.CrowdNear(map, n, w, yd)
	if not (n and w and yd) then return 0 end
	local want = GM.MapCont and GM.MapCont(map)
	local cnt, y2 = 0, yd * yd
	for _, p in ipairs(PeersLive()) do
		local pc = GM.MapCont and GM.MapCont(p.map)
		if (not want or not pc or pc == want)
			and (p.n - n)^2 + (p.w - w)^2 <= y2 then
			cnt = cnt + 1
		end
	end
	return cnt
end

-- running total of qty per item + event count, on whatever table
-- gets .items/.cnt (yield record or zone record). The counter is
-- `cnt`, NOT `n` — `n` is already the north-coord field on every
-- position record
local function UpdateYield(rec, items, tail)
	Bump()
	rec.items = rec.items or {}
	rec.hits = rec.hits or {}
	for id, qty in pairs(items) do
		rec.items[id] = (rec.items[id] or 0) + qty
		-- events containing the item (vs qty) — one-off drops get
		-- hits=1 so sustained EV can exclude lottery income.
		-- tail windows skip hits: a second window of the SAME kill
		-- can't be a separate drop occurrence
		if not tail then
			rec.hits[id] = (rec.hits[id] or 0) + 1
		end
	end
	-- tail = folded window of an already-counted kill: its loot is
	-- real, but the event count must stay one-kill-one-event or
	-- drop chances halve
	if not tail then rec.cnt = (rec.cnt or 0) + 1 end
end

local function YieldRec(key)
	db.yields = db.yields or {}
	local y = db.yields[key]
	if not y then y = { items = {}, cnt = 0 } db.yields[key] = y end
	return y
end

-- forward decls — MergeZone records value at loot time, which
-- needs the price fns defined further down
local ItemVal, LootValue
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

-- each kill lands in a "pocket" — a cluster ~1 mob spawn. Pocket
-- count caps a camp's sustainable kill rate (can't kill more mobs
-- than exist), and re-killing a pocket after a gap bounds respawn:
-- the mob was back, so respawn <= the observed gap.
local function MergePocket(zn, p)
	if not (p.x or p.n) then return end
	zn.pockets = zn.pockets or {}
	local best, bd
	for _, pk in ipairs(zn.pockets) do
		local d = DistYd(p, pk)
		if d and d <= (bd or POCKET_YD) then best, bd = pk, d end
	end
	if not best then
		local cd = DistYd(zn, p)
		if cd and cd > CAMP_YD_MAX then return end
		-- the pocket's x,y frame is the KILL's map, not the
		-- zone's — cross-map merging mislabels it otherwise
		best = { map = p.map or zn.map,
			x = p.x, y = p.y, n = p.n, w = p.w, c = p.c }
		tinsert(zn.pockets, best)
	end
	local now = GetTime()
	if best.last then
		local gap = now - best.last
		if gap >= RESPAWN_OBS_MIN then
			zn.resp = min(zn.resp or 9e9, gap)
		end
	end
	best.last = now
end

-- every kill appends {t, v} — value priced at loot time — to a
-- bounded log. The diff between consecutive events IS the cycle:
-- travel, kill time, respawn waits, losing spawns to competition.
-- The 90s activeT mean erases all of it; the log keeps it.
local function ZoneEvent(zn, now, items, money)
	zn.hist = zn.hist or {}
	local hi = zn.hist
	hi[#hi + 1] = { t = now,
		v = (LootValue(items) or 0) + (money or 0) }
	if #hi > HIST_MAX then tremove(hi, 1) end
	zn.vTot = (zn.vTot or 0) + hi[#hi].v
end

-- a burst tail: the kill's event already exists — its timestamp
-- IS the kill time. Fold the tail's value into it so consecutive
-- deltas still mean kill-to-kill, not window-to-window
local function ZoneEventFold(zn, now, items, money)
	local v = (LootValue(items) or 0) + (money or 0)
	local hi = zn.hist
	if hi and #hi > 0 then
		hi[#hi].v = hi[#hi].v + v
	end
	zn.vTot = (zn.vTot or 0) + v
end

-- a kill joins a zone when it lands within merge range of the
-- centroid OR any recorded pocket — a sprawling camp (a murloc
-- beach, a raptor ridge) accumulates pockets in a chain instead
-- of splitting into two "camps" at an arbitrary centroid radius.
-- Returns the qualifying distance so the caller feeds the
-- NEAREST candidate, not the first in pair order.
local function ZoneMergeDist(zn, p, fam, mobGrp, mob)
	-- fixed reach only — gating on zn.r snowballs: every absorbed
	-- kill extends r, which extends the next merge's reach, until
	-- one "camp" swallows half the zone (the giant Witherbark disc)
	-- reach doubles for a kill of a family the camp already hunts:
	-- a murloc village sprawls past 150yd, and the shared creature
	-- type is evidence the two spots ARE the same farm. The kill's
	-- species word ("Murkgill" from "Murkgill Hunter") counts too —
	-- camps recorded before fams existed still name their mobs
	local reach = ZONE_MERGE_YD
	if fam or mobGrp then
		local fk = FamKeys(zn)
		if fk and ((fam and fk[fam]) or (mobGrp and fk[mobGrp])) then
			reach = FAMILY_MERGE_YD
		end
	end
	-- the kill's own species already on record: a roaming farmer
	-- outwalks the family reach mid-camp — a literal name match
	-- keeps the split from ever minting
	if mob and zn.mobs and zn.mobs[mob] then
		reach = max(reach, MOB_MERGE_YD)
	end
	local bd
	local d = DistYd(zn, p)
	-- the kill landed outside the camp's own extent — a pocket
	-- may reach it, but pockets only extend a camp out to the
	-- boundary, never past it
	if d and d > CAMP_YD_MAX then return nil end
	if d and d <= reach then bd = d end
	for _, pk in ipairs(zn.pockets or {}) do
		local pd = DistYd(pk, p)
		local pc = DistYd(zn, pk)
		if pd and pd <= reach and pc and pc <= CAMP_YD_MAX
			and (not bd or pd < bd) then bd = pd end
	end
	return bd
end

-- do two zones' farm areas interpenetrate? used by the coalesce
-- pass that heals splits already recorded under centroid merging.
-- Three evidence tiers: raw proximity (the original gate), a
-- shared spawn point (pockets ~a spawn apart ARE the same mob
-- recorded under two camps), and near-containment — the smaller
-- disc sitting inside the bigger one's recorded footprint is the
-- "same camp split at the border" signature. Containment can't
-- chain outward the way a raw rA+rB overlap would: it only
-- absorbs what fits inside evidence already gathered — r only
-- ever grew where a kill actually landed.
local function ZonesNear(a, b)
	local d = DistYd(a, b)
	if d and d <= ZONE_MERGE_YD then return true end
	if d then
		local lo = min(a.r or 0, b.r or 0)
		local hi = min(max(a.r or 0, b.r or 0), CAMP_R_MAX)
		if d + lo <= hi then return true end
	end
	-- min pocket-to-pocket distance gathered in the same pass as the
	-- immediate tiers — pockets are recorded kill-spots, so the
	-- closest pair is the strongest same-cloud evidence there is
	local pdMin
	for _, pk in ipairs(a.pockets or {}) do
		local pd = DistYd(pk, b)
		if pd and pd <= ZONE_MERGE_YD then return true end
		for _, qk in ipairs(b.pockets or {}) do
			local dd = DistYd(pk, qk)
			if dd and dd <= POCKET_YD * 1.5 then return true end
			if dd and (not pdMin or dd < pdMin) then pdMin = dd end
		end
	end
	-- pockets themselves interleave: a kill this close to a pocket
	-- JOINS the camp at write time, so recorded pockets this close
	-- are one kill-cloud minted under two names
	if pdMin and pdMin <= ZONE_MERGE_YD then return true end
	local shared
	for m in pairs(a.mobs or {}) do
		if (b.mobs or {})[m] then shared = true break end
	end
	-- literal shared mob name: "Groddoc Ape" credited by two camps
	-- is the same spawn population — families span maps and reach
	-- only 300yd, so wide spawn fields split into sibling records
	-- without this tier
	if shared and d and d <= MOB_MERGE_YD then return true end
	-- same species past the name reach still folds when the
	-- recorded kill-spots touch — a beach-wide Bloodsail field can
	-- leave centroids 700yd apart on pockets 300yd apart
	if shared and d and d <= CAMP_YD_MAX
		and pdMin and pdMin <= SPAWN_TOUCH_YD then return true end
	-- shared creature family widens the net: two Murkgill camps a
	-- field apart are the same murloc village. FamKeys covers both
	-- eras — fams on new records, species words from mob names on
	-- camps recorded before families existed
	if d and d <= FAMILY_MERGE_YD then
		local ka, kb = FamKeys(a), FamKeys(b)
		if ka and kb then
			for f in pairs(ka) do
				if kb[f] then return true end
			end
		end
	end
	return false
end

-- fold src into dst: counts, loot tables, mob credits, pockets,
-- and the timestamped event log all combine; respawn keeps the
-- tightest learned bound
local function FoldZone(dst, src)
	dst.kills = (dst.kills or 0) + (src.kills or 0)
	dst.activeT = (dst.activeT or 0) + (src.activeT or 0)
	dst.cnt = (dst.cnt or 0) + (src.cnt or 0)
	dst.vTot = (dst.vTot or 0) + (src.vTot or 0)
	dst.lastGT = max(dst.lastGT or 0, src.lastGT or 0)
	dst.resp = min(dst.resp or 9e9, src.resp or 9e9)
	dst.r = min(floor(max(dst.r or 0, src.r or 0,
		(DistYd(dst, src) or 0) + (src.r or 0))), CAMP_R_MAX)
	for mob, k in pairs(src.mobs or {}) do
		dst.mobs = dst.mobs or {}
		dst.mobs[mob] = (dst.mobs[mob] or 0) + k
	end
	for f, k in pairs(src.fams or {}) do
		dst.fams = dst.fams or {}
		dst.fams[f] = (dst.fams[f] or 0) + k
	end
	for t, q in pairs(src.subs or {}) do
		dst.subs = dst.subs or {}
		dst.subs[t] = (dst.subs[t] or 0) + q
	end
	for id, q in pairs(src.items or {}) do
		dst.items[id] = (dst.items[id] or 0) + q
	end
	for id, h in pairs(src.hits or {}) do
		dst.hits[id] = (dst.hits[id] or 0) + h
	end
	for _, pk in ipairs(src.pockets or {}) do
		local dup
		for _, dpk in ipairs(dst.pockets or {}) do
			local d = DistYd(dpk, pk)
			if d and d <= POCKET_YD then
				-- keep the older 'last' — a longer gap can only
				-- under-tighten the respawn bound, never inflate it
				if pk.last and (not dpk.last or pk.last < dpk.last)
					then dpk.last = pk.last end
				dup = true break
			end
		end
		if not dup then tinsert(dst.pockets, pk) end
	end
	if src.hist then
		dst.hist = dst.hist or {}
		for _, e in ipairs(src.hist) do tinsert(dst.hist, e) end
		table.sort(dst.hist, function(a, b) return a.t < b.t end)
		while #dst.hist > HIST_MAX do tremove(dst.hist, 1) end
	end
end

-- heal split camps: fold same-map same-kind zones whose recorded
-- areas interpenetrate. Idempotent — converges over repeated calls
-- global pass: the same physical camp can be recorded under
-- different mapIDs when the client's map resolution jitters, so
-- candidates come from every map's list; the continent frame is
-- what makes ZonesNear distance real
local function CoalesceZones()
	if not db.zones then return end
	local flat = {}
	for _, list in pairs(db.zones) do
		for _, zn in ipairs(list) do
			flat[#flat + 1] = zn
		end
	end
	-- heal records the avalanche already stretched: r clamps to
	-- the bound, pockets outside the extent stop counting (they
	-- belonged to camps that should never have folded — spawn
	-- geometry was the wrong thing to keep)
	for _, zn in ipairs(flat) do
		if (zn.r or 0) > CAMP_R_MAX then zn.r = CAMP_R_MAX end
		for i = #(zn.pockets or {}), 1, -1 do
			local pk = zn.pockets[i]
			local pd = DistYd(zn, pk)
			if pd and pd > CAMP_YD_MAX then
				tremove(zn.pockets, i)
			end
		end
	end
	local again = true
	while again do
		again = false
		for i = #flat, 1, -1 do
			for j = i - 1, 1, -1 do
				if flat[i].kind == flat[j].kind
					and ZonesNear(flat[j], flat[i]) then
					FoldZone(flat[j], flat[i])
					local dead = tremove(flat, i)
					for _, list in pairs(db.zones) do
						for k = #list, 1, -1 do
							if list[k] == dead then
								tremove(list, k)
								break
							end
						end
					end
					again = true
					Bump()
					break
				end
			end
			if again then break end
		end
	end
	-- barren camps self-cull: enough kills with no item drops AND
	-- no coin (vTot carries both at event time) leave a ghost blob
	-- on the map. Under the threshold a camp is still allowed to be
	-- unlucky — drop rolls are stochastic, ten misses is evidence
	for _, list in pairs(db.zones) do
		for i = #list, 1, -1 do
			local zn = list[i]
			if (zn.kills or 0) >= EMPTY_KILLS
				and not (zn.items and next(zn.items))
				and (zn.vTot or 0) == 0 then
				tremove(list, i)
				Bump()
			end
		end
	end
end

-- the subzone the player is standing in ("Witherbark Village") —
-- the landmark name a camp's disc should carry. Empty off named
-- ground; GetMinimapZoneText is the fallback on clients where
-- GetSubZoneText stays blank
local function SubZone()
	local fn = GetSubZoneText or GetMinimapZoneText
	if not fn then return nil end
	local ok, t = pcall(fn)
	-- a secret subzone name can't even survive the ~="" compare
	if ok and t and not (issecretvalue and issecretvalue(t))
		and t ~= "" then
		return t
	end
end

-- tally the kill's subzone so a camp labels itself by the landmark
-- its kills actually cluster on, not just the zone text
local function NoteSub(zn)
	local st = SubZone()
	if st then
		zn.subs = zn.subs or {}
		zn.subs[st] = (zn.subs[st] or 0) + 1
	end
end

-- dominant recorded landmark for a camp — falls back to the zone
-- text, then the generic map name
function G.ZonePlace(zn)
	local best, bq
	for t, q in pairs(zn.subs or {}) do
		if q > (bq or 0) then best, bq = t, q end
	end
	return best or zn.area
end

local function MergeZone(p, kind, items, mob, mobMoney, fam)
	local list = ZoneList(p.map)
	if not list then return nil end
	local now = GetTime()
	-- a farm is a PLACE, not a map file: Forever resolves the same
	-- spot to different mapIDs (a Riverglades beach reporting as
	-- Tanaris), so merge candidates come from EVERY map's list —
	-- the shared continent world frame is what makes distance real
	-- nearest mergeable zone wins — boundary kills feeding the
	-- first zone in pair order is how sibling camps starve each
	-- other into permanent splits
	local bestZ, bestD
	local mobGrp = mob and MobGroup(mob)
	for _, zl in pairs(db.zones) do
		for _, zn in ipairs(zl) do
			-- the record's map names its true space — heals stale
			-- c written from UnitPosition's instance id
			GM.HealCont(zn)
			if zn.kind == kind and zn.c == p.c then
				local dm = ZoneMergeDist(zn, p, fam, mobGrp, mob)
				if dm and (not bestD or dm < bestD) then
					bestZ, bestD = zn, dm
				end
			end
		end
	end
	local zn = bestZ
	if zn then
		-- one kill fires SEVERAL loot windows (the item window,
		-- the money tail, a re-open while the corpse is still
		-- targeted). Fold a burst into the last event — same or
		-- unresolvable mob within COALESCE_S is that kill's
		-- tail, not a new kill. A DIFFERENT named mob this fast
		-- is a real second kill.
		local last = zn.hist and zn.hist[#zn.hist]
		if last and (now - last.t) <= COALESCE_S
			and (not mob or not zn.lastMob or mob == zn.lastMob) then
			UpdateYield(zn, items, true)
			ZoneEventFold(zn, now, items, mobMoney)
			MergePocket(zn, p)
			return zn, true
		end
		-- kills < ACTIVE_GAP apart = one farming session —
		-- the zone's rate is kills per active second, so
		-- breaks don't dilute it
		if zn.lastGT and now - zn.lastGT < ACTIVE_GAP then
			zn.activeT = (zn.activeT or 0) + (now - zn.lastGT)
		end
		zn.lastGT = now
		zn.kills = (zn.kills or 0) + 1
		if mob then
			zn.mobs = zn.mobs or {}
			zn.mobs[mob] = (zn.mobs[mob] or 0) + 1
			zn.lastMob = mob
		end
		if fam then
			zn.fams = zn.fams or {}
			zn.fams[fam] = (zn.fams[fam] or 0) + 1
		end
		UpdateYield(zn, items)
		ZoneEvent(zn, now, items, mobMoney)
		MergePocket(zn, p)
		NoteSub(zn)
		local d = DistYd(zn, p)
		if d and d > (zn.r or 0) then
			zn.r = min(floor(d + 25), CAMP_R_MAX)
		end
		return zn
	end
	-- a proven-barren spawn can't seed a new camp: the per-mob
	-- yield rec counts its looted kills — past the threshold with a
	-- still-empty drop table, this mob produces nothing worth a map
	-- blob. Mergeable existing camps still absorb the kill (it
	-- happened there), and a kill that produced ANYTHING — items
	-- now, coin now — outranks a barren history
	if mob and (kind == "hunt" or kind == "skin")
		and not (items and next(items))
		and not (mobMoney and mobMoney > 0) then
		local y = db.yields and db.yields[kind .. ":" .. mob]
		if y and (y.cnt or 0) >= EMPTY_KILLS
			and not (y.items and next(y.items)) then
			return nil
		end
	end
	local zn = {
		map = p.map, x = p.x, y = p.y,
		n = p.n, w = p.w, z = p.z, c = p.c,
		kind = kind, r = 60, kills = 1,
		activeT = 0, lastGT = now, items = {}, cnt = 0,
		pockets = {},
		-- the area name the PLAYER sees (Riverglades) — map names
		-- can lie on custom-zone clients that reuse classic mapIDs
		area = (function()
			local fn = GetRealZoneText or GetZoneText
			local ok, t
			if fn then ok, t = pcall(fn) end
			-- a secret zone name in zn.area would poison the SV —
			-- nil is safer than an unconvertible string
			if ok and t and not (issecretvalue
				and issecretvalue(t)) then
				return t
			end
		end)(),
	}
	if mob then zn.mobs = { [mob] = 1 } zn.lastMob = mob end
	if fam then zn.fams = { [fam] = 1 } end
	UpdateYield(zn, items)
	ZoneEvent(zn, now, items, mobMoney)
	MergePocket(zn, p)
	NoteSub(zn)
	tinsert(list, zn)
	return zn
end

-- ======================== EV model ========================

-- farm EV prices at what it SELLS for: the LOWER of min buyout
-- and market — every price source can carry fantasy values on
-- items nobody lists (mkt said 14g, a feed mb said ~140g for
-- raptor flesh while the book has it at 3s). min() means the EV
-- can never be more optimistic than the most pessimistic source.
-- what one unit of an item is worth to a farmer, the GoldScout
-- way: grays are vendor trash — sell price only, never an auction
-- quote. The policy itself lives on the pricing spine
-- (GM.FarmValue in Pricing.lua) — ctx.value, zone records, and
-- farm-EV math all read the same number.
ItemVal = function(id) return GM.FarmValue and GM.FarmValue(id) end
G.ItemVal = ItemVal -- Drops.FarmCost prices windows identically

-- copper value of one loot window at record time — empty corpses
-- and money-only corpses correctly price at zero
LootValue = function(items)
	local v = 0
	for id, q in pairs(items or {}) do
		v = v + (ItemVal(id) or 0) * q
	end
	return v
end

-- Wilson score lower bound (~95%) on a drop chance — the GoldScout
-- ranking rule: the cautious end of the confidence interval, so a
-- lucky streak earns nothing against a steady farm. h events out
-- of n samples.
local WILSON_Z2 = 3.8416
local function WilsonLow(h, n)
	if not h or h <= 0 or not n or n <= 0 then return 0 end
	local p = h / n
	local den = 1 + WILSON_Z2 / n
	return max(0, (p + WILSON_Z2 / (2 * n)
		- 1.96 * sqrt(p * (1 - p) / n + WILSON_Z2 / (4 * n * n)))
		/ den)
end

-- EV of one event from a running-mean record: total qty seen over
-- events counted. Unpriced items contribute zero — never a guess.
local function ItemsEV(rec, common)
	if not rec or not rec.items or not rec.cnt or rec.cnt == 0 then
		return nil
	end
	local ev = 0
	for id, qty in pairs(rec.items) do
		-- common = repeatable income: seen in 2+ kill events (or
		-- qty>=2 on records that predate per-item hit tracking)
		local h = rec.hits and rec.hits[id]
		if not common or (h and h >= 2) or (not h and qty >= 2) then
			ev = ev + (ItemVal(id) or 0) * (qty / rec.cnt)
		end
	end
	return ev
end

-- EV of one visit to a node: observed yields beat the static loot
-- table (Gathering.lua's NODES), which beats zero.
local function NodeEV(nd)
	local key = nd.name or nd.kind
	local y = db.yields and db.yields[key]
	local ev = ItemsEV(y)
	if ev then return ev end
	local stat = GM.Gathering and GM.Gathering.nodes
		and GM.Gathering.nodes[key]
	if stat then
		local t = 0
		for _, d in ipairs(stat) do
			t = t + (ItemVal(d.id) or 0) * (d.lo + d.hi) / 2
				* d.pct / 100
		end
		return t
	end
	return 0
end

-- EV per kill at a zone
local function ZoneEV(zn)
	return ItemsEV(zn) or 0
end

-- kills/min a zone sustains: measured active rate when observed,
-- else the kill+loot+walk prior
local function ZoneRate(zn)
	if zn.activeT and zn.activeT > 30 and zn.kills > 3 then
		return zn.kills / (zn.activeT / 60)
	end
	return KILL_RATE_PRIOR
end

-- the camp's physical ceiling: pockets / respawn. nil until we've
-- seen multiple spawn pockets (can't cap a rate we can't bound)
function G.ZoneCapacity(zn)
	local np = #(zn.pockets or {})
	if np < 2 then return nil end
	return np * 60 / (zn.resp or MOB_RESPAWN_PRIOR)
end

-- what a farmer actually sustains here: grinding rate capped by
-- spawn capacity, then derated for competition
function G.ZoneSusRate(zn)
	local rate = ZoneRate(zn)
	local cap = G.ZoneCapacity(zn)
	if cap then rate = min(rate, cap) end
	return rate * G.ContF()
end

G.ZoneRate = ZoneRate
G.ZoneEV = ZoneEV
G.NodeEV = NodeEV

-- headline camp money rate: value/kill x kills/min. The tag and
-- every tooltip that quotes camp GPM reads through this so the
-- formula can't drift across surfaces
function G.ZoneGPM(zn)
	return ZoneEV(zn) * ZoneRate(zn)
end

-- worth farming TODAY: the recorded loot mix repriced at current
-- values (ItemVal = GM.FarmValue = ctx.value), quoted through the
-- cautious estimators -- Wilson-bound EV/kill (one-off lottery
-- drops don't inflate it) x the sustained rate (spawn-capped,
-- competition-derated). ZoneGPM stays as the optimistic number;
-- ZoneWall/vTot stay frozen at loot time -- the actualized record.
function G.ZoneValueNow(zn)
	return G.ZoneSusEV(zn) * G.ZoneSusRate(zn)
end

-- wall-clock truth: total looted value over the session gaps.
-- Gaps past SESSION_GAP are a real break (not respawn/competition
-- dead time) and don't count toward the session. This is the
-- "earned" figure — what the ground actually paid per minute.
function G.ZoneWall(zn)
	local hi = zn.hist
	if not hi or #hi < 2 then return nil end
	local span, v = 0, hi[1].v
	for i = 2, #hi do
		local g = hi[i].t - hi[i - 1].t
		if g <= SESSION_GAP then span = span + g end
		v = v + hi[i].v
	end
	if span < 60 then return nil end
	return { span = span, v = v, gpm = v / span * 60 }
end

-- typical per-kill cycle from the event log: median of the
-- consecutive deltas, session gaps included — a camp whose
-- respawns stall the loop shows it here
function G.ZoneCycle(zn)
	local hi = zn.hist
	if not hi or #hi < 2 then return nil end
	local gaps = {}
	for i = 2, #hi do
		local g = hi[i].t - hi[i - 1].t
		if g <= SESSION_GAP then gaps[#gaps + 1] = g end
	end
	if #gaps == 0 then return nil end
	table.sort(gaps)
	return gaps[floor(#gaps / 2) + 1]
end

-- mob label for a zone: "Screecher ×5", "Screecher ×3 · Lashtail ×2",
-- "+N" tail when a camp mixes more than two mobs
function G.ZoneMobs(zn)
	local mobs = zn.mobs
	if not mobs then return nil end
	local t = {}
	for name, n in pairs(mobs) do t[#t + 1] = { name, n } end
	table.sort(t, function(a, b) return a[2] > b[2] end)
	local s
	for i = 1, min(2, #t) do
		s = (s and (s .. " · ") or "")
			.. t[i][1] .. " ×" .. t[i][2]
	end
	if #t > 2 then s = s .. " +" .. (#t - 2) end
	return s
end
-- repeatable per-kill EV — drops the one-shot lottery items
-- gear/recipes are LOTTERY income, not farm income — the GoldScout
-- rule: "gear, recipes and gems are rare world drops" excluded from
-- the rate. A 1-in-18 BoE ring still counts in 'earned' (you did
-- loot it) but never in the repeatable projection
local LOTTERY_TYPE = { Weapon = true, Armor = true, Recipe = true }
local function ItemLottery(id)
	if not GetInfo then return false end
	local ok, t = pcall(function() return select(6, GetInfo(id)) end)
	return ok and LOTTERY_TYPE[t] or false
end

-- repeatable per-kill EV at the Wilson lower bound: each item's
-- contribution is (95%-cautious drop chance) x (avg stack when it
-- drops) x value — a 2-in-17 lucky drop earns almost nothing
function G.ZoneSusEV(zn)
	if not zn.cnt or zn.cnt == 0 then return 0 end
	local ev = 0
	for id, qty in pairs(zn.items or {}) do
		if not ItemLottery(id) then
			local h = (zn.hits and zn.hits[id]) or min(qty, zn.cnt)
			if h > 0 then
				ev = ev + WilsonLow(h, zn.cnt) * (qty / h)
					* (ItemVal(id) or 0)
			end
		end
	end
	return ev
end

-- display item for a node/zone: what the farm IS, not the jackpot
-- it lucked into — the kind's own produce family (registry cats)
-- picked by drop frequency, so a thorium vein reads as Thorium
-- Ore, not the 1% Star Ruby that out-values it per unit
-- itemIDs picked for guaranteed presence on this client
local KIND_ICON_ITEM = {
	herb = 765, mine = 2770, skin = 2318, cloth = 2589,
	fish = 6359,
}
local function BestYieldItem(items)
	local best, bv
	for id, qty in pairs(items or {}) do
		-- icon = best FARM drop; a one-off epic ring shouldn't
		-- brand the camp as a gear farm
		if not ItemLottery(id) then
			local v = (ItemVal(id) or 0) * qty
			if not bv or v > bv then best, bv = id, v end
		end
	end
	return best
end
local function ProduceItem(kind, rec)
	local def = G.KindDefs and G.KindDefs[kind]
	local IC = GM.Gathering and GM.Gathering.ItemCat
	local items = rec and rec.items
	if not (def and def.cats and IC and items) then return nil end
	local fam = {}
	for _, c in ipairs(def.cats) do fam[c] = true end
	local hits = rec.hits or {}
	local best, bh, bv
	for id, qty in pairs(items) do
		if not ItemLottery(id) and fam[IC(id)] then
			local h = hits[id] or 0
			local v = (ItemVal(id) or 0) * qty
			if h > (bh or -1) or (h == bh and v > (bv or 0)) then
				best, bh, bv = id, h, v
			end
		end
	end
	return best
end
-- same pick off the STATIC drop table — imported nodes have no
-- yield record yet, but the node name still resolves its table.
-- Non-gem bonus rolls first by pct; the tables list the node's
-- own produce before bonus rolls anyway
local function StaticProduce(kind, key)
	local stat = GM.Gathering and GM.Gathering.nodes
		and GM.Gathering.nodes[key]
	local def = G.KindDefs and G.KindDefs[kind]
	local IC = GM.Gathering and GM.Gathering.ItemCat
	if not (stat and def and def.cats and IC) then return nil end
	local fam = {}
	for _, c in ipairs(def.cats) do fam[c] = true end
	local best, bp
	for _, d in ipairs(stat) do
		if not d.gem and fam[IC(d.id)]
			and (d.pct or 0) > (bp or 0) then
			best, bp = d.id, d.pct
		end
	end
	return best or (stat[1] and stat[1].id)
end
-- icon picks memoize on the data epoch — minimap ticks call these
-- per cluster at 8Hz and the answer only changes on a mutation
local iconMemo = {}
function G.NodeIconID(nd)
	local m = iconMemo[nd]
	if m and m.v == dataV then return m.id end
	local y = db.yields and db.yields[nd.name or nd.kind]
	local id = ProduceItem(nd.kind, y)
		or (y and BestYieldItem(y.items))
		or StaticProduce(nd.kind, nd.name or nd.kind)
		or KIND_ICON_ITEM[nd.kind]
	iconMemo[nd] = { v = dataV, id = id }
	return id
end
function G.ZoneIconID(zn)
	local m = iconMemo[zn]
	if m and m.v == dataV then return m.id end
	local id = ProduceItem(G.ZoneCat(zn), zn)
		or BestYieldItem(zn.items)
		or KIND_ICON_ITEM[zn.kind]
	iconMemo[zn] = { v = dataV, id = id }
	return id
end

-- ======================== target ========================
-- one farmable at a time: an itemID the player is after (raptor
-- flesh, copper, linen). Producers stay bright, everything else
-- dims — pane + leaderboard both read this.
function G.SetTarget(id)
	db.target = id
end
function G.TargetID()
	return db.target
end

local function Produces(items, id)
	return id and items and (items[id] or 0) > 0
end

-- does this node yield the target? observed yields first, then the
-- static loot table (Gathering.lua) as the never-farmed fallback
function G.NodeTargets(nd, id)
	id = id or db.target
	if not id then return true end
	local y = db.yields and db.yields[nd.name or nd.kind]
	if Produces(y and y.items, id) then return true end
	local stat = GM.Gathering and GM.Gathering.nodes
		and GM.Gathering.nodes[nd.name or nd.kind]
	if stat then
		for _, d in ipairs(stat) do
			if d.id == id then return true end
		end
	end
	return false
end

function G.ZoneTargets(zn, id)
	id = id or db.target
	if not id then return true end
	return Produces(zn.items, id)
end

-- does a leaderboard row produce the target? rows carry either
-- .stops (routes — any stop counts) or .zone (hunt zones)
function G.RowTargets(r, id)
	id = id or db.target
	if not id then return true end
	if r.area then return G.ZoneTargets(r.zone, id) end
	for _, s in ipairs(r.stops or {}) do
		if G.NodeTargets(s, id) then return true end
	end
	return false
end

-- ======================== GatherLite import ========================

-- GL_KIND comes from the registry (glCats) — GatherLite's
-- "fishing" category now maps to the fish kind too
local GL_MERGE_YD = 8   -- import dedup: tighter than live-merge so
                        -- legit adjacent spawn points stay separate

-- display name for an imported node: object->locale name via
-- GatherLite's own tables (matches our static loot keys), else the
-- first observed loot item's name, else the kind
local function GLNodeName(e)
	if GatherLite and e.object then
		local ok, obj = pcall(
			GatherLite.GetNodeObject, GatherLite, e.object)
		if ok and obj and obj.name
			and GatherLite.translate then
			local okT, nm = pcall(GatherLite.translate,
				GatherLite, "node." .. obj.name)
			if okT and nm and nm ~= "node." .. obj.name then
				return nm
			end
		end
	end
	local l = e.loot and e.loot[1]
	return l and l.name
end

local function GLImportOne(e, kind)
	if type(e) ~= "table" or not e.mapID or not e.posX
		or not e.posY or e.posX < 0 or e.posX > 1 then
		return "skip"
	end
	-- GatherLite's worldX/Y come from a different frame than our
	-- UnitPosition n,w — but GM.WorldPos is OUR transform, so the
	-- imported record can carry real world yards. Without n,w the
	-- route solver (nd.n gate) can't see the node at all, and a
	-- live gather at the same spawn can't merge with it either
	local nw, ww, cw = GM.WorldPos(e.mapID, e.posX, e.posY)
	local before = #(db.nodes[e.mapID] or {})
	local nd = MergeNode({
		map = e.mapID, x = e.posX, y = e.posY,
		n = nw, w = ww, c = cw,
	}, kind, GLNodeName(e), { mergeYd = GL_MERGE_YD, stamp = false })
	if not nd then return "skip" end
	nd.src = nd.src or "gl"
	-- observed loot seeds the yield record under the node's name
	local items
	for _, l in ipairs(e.loot or {}) do
		local id = l.link and tonumber((l.link or ""):match("item:(%d+)"))
		if id then
			items = items or {}
			items[id] = (items[id] or 0) + (l.count or 1)
		end
	end
	if items then
		-- GatherLite loot lists hold whatever sat beside the node
		-- (a mob's apple isn't vein loot): seed + learn only what
		-- the table itself PROVES — known family members, plus
		-- unknowns that aren't provably foreign, and only when a
		-- family item vouches for the list. A loot list with no
		-- family item is co-located junk: seeds nothing, teaches
		-- nothing
		local def = G.KindDefs[kind]
		local fam = def and def.cats and def.cats[1] or kind
		local IC = GM.Gathering and GM.Gathering.ItemCat
		local vetoed = GM.Gathering and GM.Gathering.ItemVetoed
		local seed, proof
		if IC then
			for id, q in pairs(items) do
				local c = IC(id)
				if c == fam or (not c and not (vetoed
						and vetoed(id))) then
					seed = seed or {}
					seed[id] = q
					if c == fam then proof = true end
				end
			end
		end
		if seed and proof then
			UpdateYield(YieldRec(nd.name or kind), seed)
			if GM.Gathering.LearnCat then
				for id in pairs(seed) do
					if not IC(id) then
						GM.Gathering.LearnCat(id, fam)
					end
				end
			end
		end
	end
	return #(db.nodes[e.mapID] or {}) > before and "new" or "merged"
end

-- personal history from GatherLiteSettings (SV — survives even if
-- GatherLite is off) + whatever it has loaded at runtime (the
-- predefined spawn DB when its tracking enables it). Previous
-- imports are stripped first so re-running picks up DB changes;
-- src="gl" is the marker. Returns counts for reporting.
function G.ImportGatherLite()
	local stats = { new = 0, merged = 0, skipped = 0, wiped = 0 }
	local sv = GatherLiteSettings
		and GatherLiteSettings.global
		and GatherLiteSettings.global.nodes
	local rt = GatherLite and GatherLite.GetNodes
	if not sv and not rt then
		return nil, "no GatherLite data found"
	end
	-- strip prior imports (hits>1 nodes keep their learned data —
	-- they get re-merged anyway on repeat import)
	for map, list in pairs(db.nodes or {}) do
		for i = #list, 1, -1 do
			if list[i].src == "gl" and (list[i].hits or 0) <= 1 then
				tremove(list, i)
				stats.wiped = stats.wiped + 1
			end
		end
	end
	if stats.wiped > 0 then Bump() end
	if sv then
		for cat, list in pairs(sv) do
			local kind = GL_KIND[cat]
			if kind and type(list) == "table" then
				for _, e in ipairs(list) do
					local r = GLImportOne(e, kind)
					if r == "new" then stats.new = stats.new + 1
					elseif r == "merged" then stats.merged = stats.merged + 1
					else stats.skipped = stats.skipped + 1 end
				end
			end
		end
	end
	if rt then
		local ok, list = pcall(GatherLite.GetNodes, GatherLite)
		if ok and type(list) == "table" then
			for _, e in ipairs(list) do
				local kind = GL_KIND[e.type]
				if kind then
					local r = GLImportOne(e, kind)
					if r == "new" then stats.new = stats.new + 1
					elseif r == "merged" then stats.merged = stats.merged + 1
					else stats.skipped = stats.skipped + 1 end
				end
			end
		end
	end
	if GM.GatherMap then GM.GatherMap.Refresh() end
	return stats
end

function G.ZoneName(map)
	if C_Map and C_Map.GetMapInfo then
		local ok, info = pcall(C_Map.GetMapInfo, map)
		if ok and info and info.name then return info.name end
	end
	return "map " .. tostring(map)
end

-- the map the player is standing in (solver + UI context)
function G.CurrentMap()
	local p = PosNow()
	return p and p.map or nil
end

-- the player's riding skill picks the assumed travel speed —
-- no riding = on foot, basic riding = the +40% mount,
-- journeyman+ = +100%. Spell IDs first (vanilla riding spells),
-- then a spellbook scan for "Riding" + its rank word since
-- Forever may use custom IDs
function G.RidingIx()
	local known = IsSpellKnown or (C_Spell and C_Spell.IsSpellKnown)
	if known then
		if known(34091) or known(33391) then return 3 end
		if known(34090) or known(33388) then return 2 end
	end
	local tabs = GetNumSpellTabs and GetNumSpellTabs() or 0
	for t = 1, tabs do
		local _, _, off, n = GetSpellTabInfo(t)
		for s = (off or 0) + 1, (off or 0) + (n or 0) do
			local name, rank
			if GetSpellBookItemName then
				name, rank = GetSpellBookItemName(s, "spell")
			elseif GetSpellName then
				name, rank = GetSpellName(s, "spell")
			end
			local both = ((name or "") .. " " .. (rank or "")):lower()
			if both:find("riding") then
				if both:find("journeyman") or both:find("expert")
					or both:find("artisan") then
					return 3
				end
				return 2
			end
		end
	end
	return 1
end

-- transport-mode index the solver assumes: always the riding
-- skill — the UI no longer offers an override
function G.SpeedIx()
	return G.RidingIx()
end

-- contention: the share of a camp's spawns you actually get when
-- other players farm the same ground. Manual — the client can't
-- see other farmers' kills — and it derates every GPM uniformly
G.CONTS = {
	{ name = "solo", f = 1.0 },
	{ name = "shared", f = 0.6 },
	{ name = "contested", f = 0.4 },
	{ name = "packed", f = 0.25 },
}
-- crowd factor: solo by default — no UI control anymore, but the
-- model stays (db.contIx remains the programmatic override)
function G.ContIx()
	return db.contIx or 1
end
function G.ContF()
	return G.CONTS[G.ContIx()].f
end

-- ======================== route solver ========================

-- loop stats under the respawn-saturation model: when a lap runs
-- faster than nodes come back, only the elapsed fraction of stops
-- is expected to be up again — steady-state availability is
-- min(1, lapSec/respawn). This is what lets a tight circuit of
-- rich spawns beat a whole-zone traverse.
local function RouteStats(order, pts, evs, ctx)
	local travel = 0
	for i = 1, #order do
		travel = travel + DistYd(pts[order[i]],
			pts[order[i % #order + 1]])
	end
	local lapSec = travel / ctx.speed + GATHER_SEC * #order
	local ev = 0
	for _, i in ipairs(order) do ev = ev + evs[i] end
	local avail = min(1, lapSec / ctx.respawn)
	local gpm = ev * avail * 60 / lapSec
	return gpm, lapSec, travel, ev * avail
end

-- 2-opt is the only superlinear pass per loop — bound it by the
-- solve's shared deadline so a huge imported field degrades to the
-- nearest-neighbor order instead of stalling the frame
local function TwoOpt(order, pts, deadline)
	local n = #order
	local function leg(i, j)
		return DistYd(pts[order[i]], pts[order[j]]) or 1e9
	end
	local improved = true
	local passes = 0
	while improved and passes < 10 do
		if deadline and PerfNow() > deadline then return end
		improved, passes = false, passes + 1
		for i = 1, n - 2 do
			for j = i + 2, n do
				if not (i == 1 and j == n) then
					local d0 = leg(i, i + 1) + leg(j, j % n + 1)
					local d1 = leg(i, j) + leg(i + 1, j % n + 1)
					if d1 < d0 - 0.01 then
						local lo, hi = i + 1, j
						while lo < hi do
							order[lo], order[hi] =
								order[hi], order[lo]
							lo, hi = lo + 1, hi - 1
						end
						improved = true
					end
				end
			end
		end
	end
end

-- nearest-neighbor seed then 2-opt polish; returns a scored route
local function BuildLoop(set, pts, evs, ctx)
	if #set < 2 then return nil end
	local order = { set[1] }
	local used = { [set[1]] = true }
	local cur = set[1]
	for _ = 2, #set do
		-- the O(k^2) scan has no other bound — a sparsified field
		-- still costs tens of ms; past the deadline this candidate
		-- just doesn't score
		if ctx.deadline and PerfNow() > ctx.deadline then
			return nil
		end
		local best, bd
		for _, i in ipairs(set) do
			if not used[i] then
				local d = DistYd(pts[cur], pts[i]) or 1e9
				if not bd or d < bd then best, bd = i, d end
			end
		end
		tinsert(order, best)
		used[best] = true
		cur = best
	end
	TwoOpt(order, pts, ctx.deadline)
	local gpm, lapSec, yards, evEff = RouteStats(order, pts, evs, ctx)
	return {
		order = order, gpm = gpm, lapSec = lapSec,
		yards = yards, evLoop = evEff,
	}
end

-- collapse huge imported fields into points-of-interest: the
-- component/NN passes below are O(n^2) and GatherLite imports run
-- to thousands of records (6k spawns = 40M pair loops — seconds
-- in one frame). A route only needs WHERE to go: cells sum their
-- EV and keep the first record as rep so solved stops stay real
-- node refs
local function Sparsify(pts, evs, yd)
	local cell = {}
	local spts, sevs = {}, {}
	for i, nd in ipairs(pts) do
		local gx, gy, tag
		if nd.n then
			gx, gy, tag = nd.n, nd.w, "w" .. (nd.c or 0)
		else
			gx, gy, tag = (nd.x or 0) * DEFAULT_YPU,
				(nd.y or 0) * DEFAULT_YPU, "m" .. (nd.map or 0)
		end
		local k = tag .. ":" .. floor(gx / yd) .. ":" .. floor(gy / yd)
		local rep = cell[k]
		if rep then
			sevs[rep] = sevs[rep] + evs[i]
		else
			tinsert(spts, nd)
			tinsert(sevs, evs[i])
			cell[k] = #spts
		end
	end
	return spts, sevs
end

-- union-find components under LINK_YD so detached spawn pockets
-- score as their own candidate loops
local function Components(pts)
	local parent = {}
	local function find(i)
		while parent[i] ~= i do
			parent[i] = parent[parent[i]] i = parent[i]
		end
		return i
	end
	for i = 1, #pts do parent[i] = i end
	for i = 1, #pts do
		for j = i + 1, #pts do
			local d = DistYd(pts[i], pts[j])
			if d and d <= LINK_YD then
				local ra, rb = find(i), find(j)
				if ra ~= rb then parent[ra] = rb end
			end
		end
	end
	local comps = {}
	for i = 1, #pts do
		local r = find(i)
		local c = comps[r]
		if not c then c = {} comps[r] = c end
		tinsert(c, i)
	end
	local out = {}
	for _, c in pairs(comps) do tinsert(out, c) end
	return out
end

-- ======================== solve cache ========================
-- SolveRoute is a TSP over every node on a map — hundreds of
-- imported spawns cost seconds. Results key on dataV; misses and
-- TTL-expired entries queue into a pump solving ONE job per frame
-- tick, so Leaderboard (and window open) never blocks on the
-- solver. G.OnRouteSolved listeners repaint as rows stream in.
local SolveNow -- fwd: the wrapper below needs the real solver
local solveCache = {}
local SOLVE_TTL = 120 -- s; prices move without record writes
local solveQ, solveSeen, solveCbs = {}, {}, {}
local solvePump, lastCb

-- a solve's inputs, not just its epoch: respawn/speed/contention
-- can change without a record write (learned bounds, settings)
local function SolveKey(map, kind)
	return tostring(map) .. "|" .. kind .. "|" .. dataV .. "|"
		.. (db.speedIx or 2) .. "|" .. (db.contIx or 1) .. "|"
		.. tostring(G.RespawnSec(map, kind))
end

function G.OnRouteSolved(cb)
	solveCbs[#solveCbs + 1] = cb
end

local function EnqueueSolve(map, kind)
	local key = tostring(map) .. ":" .. kind
	if solveSeen[key] then return end
	solveSeen[key] = true
	solveQ[#solveQ + 1] = { map = map, kind = kind, key = key }
	if solvePump then solvePump:Show() end
end

solvePump = CreateFrame("Frame")
solvePump:Hide()
solvePump:SetScript("OnUpdate", function()
	local job = tremove(solveQ)
	if not job then solvePump:Hide() return end
	solveSeen[job.key] = nil
	G.SolveRoute(job.map, job.kind, PUMP_MS) -- writes through the cache
	local now = GetTime()
	-- stream the repaint: at most 4/s while draining, always on
	-- the last job so the final set lands promptly
	if #solveQ == 0 or now - (lastCb or 0) > 0.25 then
		lastCb = now
		for _, cb in ipairs(solveCbs) do pcall(cb) end
	end
end)

-- non-blocking read for the leaderboard: cache hit or enqueue —
-- the row simply isn't there until the pump lands it. Slightly
-- stale results still serve (a row beats a gap) while a fresh
-- solve queues behind them
local function SolveCached(map, kind)
	local e = solveCache[SolveKey(map, kind)]
	if not e or GetTime() - e.t >= SOLVE_TTL then
		EnqueueSolve(map, kind)
	end
	return e and e.r
end

-- drop pending work when the last consumer goes away (gather
-- window closed) — results are cache-only, a miss just re-enqueues
-- on the next Leaderboard
function G.CancelSolves()
	for i = #solveQ, 1, -1 do solveQ[i] = nil end
	for k in pairs(solveSeen) do solveSeen[k] = nil end
	solvePump:Hide()
end

-- the synchronous entry point (BUILD button, pump, tests): serve
-- a fresh cache hit, else solve now and write through. ms bounds
-- the solve's internal passes — pump jobs run tighter than a
-- button press so the background drain can't hitch frames
function G.SolveRoute(map, kind, ms)
	local key = SolveKey(map, kind)
	local e = solveCache[key]
	if e and GetTime() - e.t < SOLVE_TTL then
		return e.r
	end
	local r = SolveNow(map, kind, ms)
	solveCache[key] = { t = GetTime(), r = r }
	return r
end

-- pick the loop (possibly a sub-pocket of the zone) with the best
-- steady-state GPM under the given transport speed + learned
-- respawn. Stops in the result are node record refs — they survive
-- a later Solve without index remapping.
function SolveNow(map, kind, ms)
	local list = NodeList(map)
	if not list then return nil end
	local pts, evs = {}, {}
	for _, nd in ipairs(list) do
		if nd.map == map and nd.kind == kind then
			-- x,y-only records (older imports) backfill real
			-- world yards once for the solver, minimap and merge
			if not nd.n and nd.x and nd.y then
				local n, w, c = GM.WorldPos(map, nd.x, nd.y)
				if n then nd.n, nd.w, nd.c = n, w, c end
			end
			if nd.n or (nd.x and nd.y) then
				GM.HealCont(nd)
				pts[#pts + 1] = nd
				evs[#evs + 1] = NodeEV(nd)
			end
		end
	end
	if #pts < 3 then
		local def = G.KindDefs[kind]
		-- standstill kinds (fishing): the farm IS one spot —
		-- no loop to solve; the best single record is the row,
		-- gpm = spot EV over the cast cadence
		local home
		for i = 1, #pts do
			if not home or evs[i] > evs[home] then
				home = i
			end
		end
		if not (def and def.spot) or not home then return nil end
		local cyc = def.cycleSec or GATHER_SEC
		return {
			stops = { pts[home] },
			kind = kind, map = map,
			speed = G.SPEEDS[db.speedIx or 2].yps,
			respawn = G.RespawnSec(map, kind),
			gpm = evs[home] * 60 / cyc * G.ContF(),
			lapSec = cyc, yards = 0, evLoop = evs[home],
			spot = true,
		}
	end

	-- thousands of imported spawns make every O(n^2) pass below
	-- frame-killing — collapse to POIs first (EVs sum, stops stay
	-- real node refs)
	local py = POI_YD
	for _ = 1, 6 do
		if #pts <= SOLVE_PTS_MAX then break end
		pts, evs = Sparsify(pts, evs, py)
		py = py * 2
	end

	local ctx = {
		speed = G.SPEEDS[db.speedIx or 2].yps,
		respawn = G.RespawnSec(map, kind),
		-- ms cap per solve: candidate loops share the budget, so
		-- 30 scattered pockets can't each burn their own
		deadline = PerfNow() + (ms or 200),
	}

	-- Candidate sets: each local component alone, greedy merges
	-- while union GPM improves, and their union.
	local comps = Components(pts)
	table.sort(comps, function(a, b) return #a > #b end)
	local best, merged
	for _, c in ipairs(comps) do
		if PerfNow() > ctx.deadline then break end
		local r = BuildLoop(c, pts, evs, ctx)
		if r and (not best or r.gpm > best.gpm) then
			best, merged = r, c
		end
	end
	if merged then
		local inM = {}
		for _, i in ipairs(merged) do inM[i] = true end
		for _, c in ipairs(comps) do
			if c ~= merged then
				local union = {}
				for i in pairs(inM) do tinsert(union, i) end
				for _, i in ipairs(c) do tinsert(union, i) end
				local r = BuildLoop(union, pts, evs, ctx)
				if r and r.gpm > best.gpm then
					best = r
					for _, i in ipairs(c) do inM[i] = true end
				end
			end
		end
	end
	if PerfNow() <= ctx.deadline and #comps > 1 then
		local all = {}
		for _, c in ipairs(comps) do
			for _, i in ipairs(c) do tinsert(all, i) end
		end
		local r = BuildLoop(all, pts, evs, ctx)
		if r and (not best or r.gpm > best.gpm) then best = r end
	end
	if not best then return nil end

	-- translate order indices into node refs — the route keeps
	-- working if more nodes get recorded after the solve
	best.stops = {}
	for _, i in ipairs(best.order) do tinsert(best.stops, pts[i]) end
	best.order = nil
	best.kind = kind
	best.map = map
	best.speed = ctx.speed
	best.respawn = ctx.respawn
	-- contention derates every route the same — ordering unaffected
	best.gpm = best.gpm * G.ContF()
	return best
end

-- ======================== leaderboard model ========================

-- every scoreable row: node loops AND hunt zones, one shape the UI
-- sorts by gpm
-- mob-level producer rows for a target item: every hunt:<mob>
-- yield that ever contained it, with observed chance, cautious EV
-- per kill, and the best-known zone to go farm it. Rows navigate
-- through .map/.zone like area rows.
function G.MobRows(id)
	if not id then return {} end
	local rows = {}
	for key, rec in pairs(db.yields or {}) do
		local mob = key:match("^hunt:(.+)$")
		if mob and rec.items and (rec.items[id] or 0) > 0 then
			local cnt = rec.cnt or 0
			local h = (rec.hits and rec.hits[id])
				or min(rec.items[id], cnt)
			local stack = h > 0 and (rec.items[id] / h) or 0
			local evK = cnt > 0
				and WilsonLow(h, cnt) * stack * (ItemVal(id) or 0)
				or 0
			-- best zone = where this mob has died the most
			local bestMap, bestZn, bestK
			for map, zl in pairs(db.zones or {}) do
				for _, zn in ipairs(zl) do
					local mk = zn.mobs and zn.mobs[mob]
					if mk and (not bestK or mk > bestK) then
						bestMap, bestZn, bestK = map, zn, mk
					end
				end
			end
			tinsert(rows, {
				mob = true, kind = "hunt", mobName = mob,
				map = bestMap, zone = bestZn,
				zoneName = bestZn and bestZn.area
					or (bestMap and G.ZoneName(bestMap) or nil),
				kills = cnt,
				chance = cnt > 0 and (h / cnt) or 0,
				stack = stack,
				evLoop = evK, gpm = evK,
				conf = cnt < 5 and "low" or cnt < 15 and "fair"
					or cnt < 50 and "good" or "high",
				unitSuffix = "/kill",
			})
		end
	end
	table.sort(rows, function(a, b) return a.evLoop > b.evLoop end)
	return rows
end

-- does any mob recorded in this zone drop the item? distinguishes
-- mob-attributed production from unattributed legacy data
function G.ZoneHasMobDrop(zn, id)
	for mob in pairs(zn.mobs or {}) do
		local y = db.yields and db.yields["hunt:" .. mob]
		if y and y.items and (y.items[id] or 0) > 0 then
			return true
		end
	end
	return false
end

-- display rows for a yield record's drop table: observed % per
-- item, market value, sorted by expected value contribution.
-- Node names also fall back to the static loot table when the
-- node was never tapped (pct = the static estimate)
-- shared observed-table builder: yields and zone records carry the
-- same items/hits/cnt shape
local function RecRows(y)
	local rows = {}
	if not y or not y.items then return rows end
	for id, qty in pairs(y.items) do
		local h = (y.hits and y.hits[id])
			or min(qty, y.cnt or 0)
		local v = ItemVal(id)
		local stack = h > 0 and qty / h or qty
		local ev = (y.cnt or 0) > 0
			and (h / y.cnt) * stack * (v or 0) or 0
		tinsert(rows, {
			id = id,
			name = GM.ItemNameOr and GM.ItemNameOr(id)
				or ("item " .. id),
			pct = (y.cnt or 0) > 0 and (h / y.cnt * 100) or nil,
			-- expected units per event — the drop RATE, vs pct's
			-- drop chance (2x-a-30%-drop reads 0.6/k)
			rate = (y.cnt or 0) > 0 and qty / y.cnt or nil,
			value = v,
			sort = ev,
		})
	end
	table.sort(rows, function(a, b) return a.sort > b.sort end)
	return rows
end

-- a zone's own loot table — the expansion's "entire recorded
-- drop list" for a farm camp
function G.ZoneDropRows(zn)
	return RecRows(zn)
end

-- expansion detail for a zone row: top mobs by kill count, each
-- with its observed drop table, then the camp total — the "break
-- down of the mob drops" view
function G.ZoneDetail(zn)
	local sec, mobs = {}, {}
	for name, n in pairs(zn.mobs or {}) do
		mobs[#mobs + 1] = { name, n }
	end
	table.sort(mobs, function(a, b) return a[2] > b[2] end)
	-- skin zones record mob tables under skin:<mob>
	local pfx = zn.kind == "skin" and "skin:" or "hunt:"
	for i = 1, min(3, #mobs) do
		local name = mobs[i][1]
		sec[#sec + 1] = {
			head = name .. " ×" .. mobs[i][2],
			cnt = mobs[i][2],
			rows = G.DropRows(pfx .. name),
		}
	end
	sec[#sec + 1] = {
		head = "camp total — " .. (zn.kills or 0) .. " kills",
		cnt = zn.kills, rows = RecRows(zn), total = true,
	}
	return sec
end

function G.DropRows(key)
	local y = db.yields and db.yields[key]
	local rows = {}
	if y and y.items then
		return RecRows(y)
	elseif GM.Gathering and GM.Gathering.nodes
		and GM.Gathering.nodes[key] then
		for _, d in ipairs(GM.Gathering.nodes[key]) do
			local v = ItemVal(d.id)
			tinsert(rows, {
				id = d.id,
				name = GM.ItemNameOr and GM.ItemNameOr(d.id)
					or ("item " .. d.id),
				pct = d.pct,
				value = v,
				sort = (d.pct or 0) / 100
					* ((d.lo + d.hi) / 2) * (v or 0),
			})
		end
	end
	table.sort(rows, function(a, b) return a.sort > b.sort end)
	return rows
end

-- tooltip drop-table blocks for a mob/node name, built from what
-- we OBSERVED: "drops" (hunt yields), "skinning" (skin yields),
-- or "observed" (node taps). Each block's header carries EV/event
-- and the "EV ≈" marker Gathering.lua's dedupe scans for. No data
-- = empty table — callers keep their own static fallbacks.
function G.DropLines(name)
	if not name or not GM.Widgets then return {} end
	local tid = db.target
	local lines = {}
	for _, b in ipairs({
		{ key = "hunt:" .. name, label = "drops", unit = "kills" },
		{ key = "skin:" .. name, label = "skinning", unit = "skins" },
		{ key = name, label = "observed", unit = "taps" },
	}) do
		local y = db.yields and db.yields[b.key]
		if y and y.items and next(y.items) then
			local rows = G.DropRows(b.key)
			local ev = 0
			for _, r in ipairs(rows) do ev = ev + r.sort end
			lines[#lines + 1] = GM.CC("secondary")
				.. format("%s — %d %s · EV ≈ %s|r",
					b.label, y.cnt or 0, b.unit,
					GM.MoneyShort(ev))
			for _, s in ipairs(GM.Widgets.DropLines(rows,
				{ target = tid })) do
				lines[#lines + 1] = s
			end
		end
	end
	return lines
end

-- a camp's display category = the gather family that dominates
-- its recorded drops by qty — "cloth camp" vs "meat camp" vs a
-- generic hunt. The zone's record kind stays the merge key;
-- this is presentational (row label, disc tint)
-- the camp's dominant ItemCat family — "what this place yields".
-- Kept separate from ZoneCat so filters can ask the produce
-- question without the display kind answering it
local function ZoneFam(zn)
	local IC = GM.Gathering and GM.Gathering.ItemCat
	if not IC then return nil end
	local tot
	for id, q in pairs(zn.items or {}) do
		local c = IC(id)
		if c then
			tot = tot or {}
			tot[c] = (tot[c] or 0) + (tonumber(q) or 0)
		end
	end
	if not tot then return nil end
	local best, bq
	for c, q in pairs(tot) do
		if q > (bq or 0) then best, bq = c, q end
	end
	return best
end
G.ZoneFam = ZoneFam

function G.ZoneCat(zn)
	if zn.kind == "skin" then return "skin" end
	local best = ZoneFam(zn)
	-- corpse families retag a camp — CLOTH/COOK/SKIN read "what it
	-- yields". NODE families (ore/herb) can't: a camp is never a
	-- mine or an herb patch, so an ore-dominated hunt keeps its
	-- HUNT tag. The MINE filter still finds it through ZoneFam
	return best == "flesh" and "cook"
		or best == "leather" and "skin"
		or best == "cloth" and "cloth"
		or best == "fish" and "fish"
		or zn.kind
end

-- zone-merge pass is O(camps²) — run it once per data version,
-- not once per leaderboard rebuild
local coalV
function G.Leaderboard(scope)
	-- scope: optional set of allowed mapIDs — the UI passes the
	-- zone/continent filter so solve enqueues and camp rows only
	-- cost the maps that can display. World callers (map marks)
	-- omit it and get the old everything
	if coalV ~= dataV then
		CoalesceZones()
		coalV = dataV
	end
	local function inScope(map)
		return not scope or scope[map]
	end
	local rows = {}
	-- node kinds from the registry: cached hits render now,
	-- misses stream in via the solve pump (OnRouteSolved)
	local pos = PosNow()
	for map in pairs(db.nodes or {}) do
		if inScope(map) then
		for kind in pairs(G.NODE_KINDS) do
			local r = SolveCached(map, kind)
			if r then
				r.zoneName = G.ZoneName(map)
				-- reach cost to the loop's nearest stop — a richer
				-- but farther circuit now wears its travel honestly
				-- (NearestStop is declared further down; the pick is
				-- three lines, inlined rather than forward-declared)
				if pos and pos.c and r.stops then
					local st, bd
					for _, s in ipairs(r.stops) do
						local d = DistYd(pos, s)
						if d and (not bd or d < bd) then
							bd, st = d, s
						end
					end
					if st and st.c then
						r.travelSec, r.travelVia =
							G.TravelSec(pos, st)
					end
				end
				tinsert(rows, r)
			end
		end
		end
	end
	for map, list in pairs(db.zones or {}) do
		if inScope(map) then
		for _, zn in ipairs(list) do
			local rate = ZoneRate(zn)
			local ev = ZoneEV(zn)
			local sus = G.ZoneSusRate(zn)
			local evSus = G.ZoneSusEV(zn)
			-- targeted: the row answers "what does FARMING THE
			-- TARGET pay" — target qty/kill (misses dilute via
			-- cnt) x price, not the mob's whole loot table
			local tid = db.target
			local evT
			if tid and zn.cnt and zn.cnt > 0
				and (zn.items[tid] or 0) > 0 then
				local h = (zn.hits and zn.hits[tid])
					or min(zn.items[tid], zn.cnt)
				evT = WilsonLow(h, zn.cnt)
					* (zn.items[tid] / h)
					* (ItemVal(tid) or 0)
			end
			local evS, evR = evT or evSus, evT or ev
			-- the time-diff row needs: headline = sustained
			-- projection, "earned" = wall-clock receipt over the
			-- A1..An sequence (falls back to the old projection
			-- until the zone has a two-event log)
			local wall = G.ZoneWall(zn)
			tinsert(rows, {
				area = true, map = map, zone = zn,
				kind = G.ZoneCat(zn),
				zoneName = G.ZonePlace(zn) or G.ZoneName(map),
				gpm = evS * sus,
				gpmRaw = (wall and wall.gpm) or (evR * rate),
				evLoop = evS, evRaw = evR,
				lapSec = G.ZoneCycle(zn)
					or (rate > 0 and (60 / rate) or 0),
				kills = zn.kills,
				spawns = #(zn.pockets or {}),
				-- GoldScout confidence tiers — small samples are
				-- estimates, flagged on the row
				conf = zn.kills < 5 and "low"
					or zn.kills < 15 and "fair"
					or zn.kills < 50 and "good" or "high",
			})
		end
		end
	end
	table.sort(rows, function(a, b) return a.gpm > b.gpm end)
	return rows
end

-- ======================== navigation ========================

-- the client owns one user-waypoint slot. Snapshot before stealing,
-- restore on release only if nothing else touched it — the MapWise
-- etiquette the proposal prescribes.
local nav = {}
local run -- active route instance (declared early: NavDiag reads it)
local tick -- arrival ticker (declared early: StartRoute shows it)
local navErr, routeErr -- last tick errors (NavDiag reports them)

local function NavCVar(name)
	local get = C_CVar and C_CVar.GetCVar or GetCVar
	if type(get) ~= "function" then return end
	local ok, v = pcall(get, name)
	if ok then return v end
end

local function NavCVarSet(name, v)
	local set = C_CVar and C_CVar.SetCVar or SetCVar
	if type(set) ~= "function" then return end
	return pcall(set, name, v)
end

-- normalize the client waypoint slot — Forever's position is a
-- plain {x,y} table, modern clients hand back a GetXY vector.
-- Returns the raw point (for re-setting) + normalized map/x/y.
local function NavWaypoint()
	if not (C_Map and C_Map.GetUserWaypoint) then return end
	local ok, p = pcall(C_Map.GetUserWaypoint)
	if not ok or not p then return nil, ok and "empty" or p end
	local pos = p.position or p
	local x, y
	if pos.GetXY then x, y = pos:GetXY() end
	return p, p.uiMapID or p.map, x or pos.x, y or pos.y
end

-- does the slot still hold OUR point? Release-side ownership
-- check — a hand-placed pin between our set and release isn't
-- ours to clear or restore over
local function NavOwns(raw, map, x, y)
	local t = nav.pt
	return raw and t and map == t.map
		and x and y
		and math.abs(x - t.x) < .001
		and math.abs(y - t.y) < .001
end

-- the waypoint only renders in the 3D world while the client's
-- in-game navigation display is on — MapWise's
-- EnsureNavigationSetting: only flip an explicit '0', own it so a
-- later release restores, never poke an unreadable cvar
local function NavEnsureDisplay()
	if nav.cvarOwned then return end -- already own the flip
	if NavCVar("showInGameNavigation") ~= "0" then return end
	if NavCVarSet("showInGameNavigation", "1")
		and NavCVar("showInGameNavigation") == "1" then
		nav.cvarOwned = "0"
	end
end

-- tracking snapshot: what was super-tracked before we hijack —
-- release puts a tracked quest back instead of leaving nothing
local function NavTracking()
	if not C_SuperTrack then return end
	local qid
	if C_SuperTrack.IsSuperTrackingQuest
		and C_SuperTrack.GetSuperTrackedQuestID then
		local okQ, q = pcall(C_SuperTrack.IsSuperTrackingQuest)
		local okI, id = pcall(C_SuperTrack.GetSuperTrackedQuestID)
		if okQ and q and okI and type(id) == "number"
			and id > 0 then qid = id end
	end
	return qid
end

function G.NavTo(map, x, y)
	if not (C_Map and C_Map.SetUserWaypoint and UiMapPoint) then
		return nil, "no waypoint api"
	end
	if C_Map.CanSetUserWaypointOnMap then
		local ok, can = pcall(C_Map.CanSetUserWaypointOnMap, map)
		if ok and can == false then
			return nil, "waypoints disabled"
		end
	end
	if nav.savedSet then
		-- the player swapped our pin for their own since: that pin
		-- is now what release must put back, not the older one
		local cur, cm, cx, cy = NavWaypoint()
		if cur and not NavOwns(cur, cm, cx, cy) then nav.saved = cur end
	else
		local prev, meta = NavWaypoint()
		if prev or meta == "empty" then
			nav.saved = prev
			nav.savedSet = true
		end
		nav.prevQuest = NavTracking()
	end
	local okP, pt = pcall(UiMapPoint.CreateFromCoordinates, map, x, y)
	if not okP or not pt then return nil, "bad point" end
	local okS, err = pcall(C_Map.SetUserWaypoint, pt)
	if not okS then return nil, tostring(err) end
	if C_SuperTrack and C_SuperTrack.SetSuperTrackedUserWaypoint then
		pcall(C_SuperTrack.SetSuperTrackedUserWaypoint, true)
	end
	NavEnsureDisplay()
	-- remember what we own — the readback if it resolves (the
	-- client may normalize), else the point we asked for; release
	-- only clears a slot that still matches
	local cur, cm, cx, cy = NavWaypoint()
	nav.pt = (cur and cm and cx and cy)
		and { map = cm, x = cx, y = cy }
		or { map = map, x = x, y = y }
	nav.ours = true
	return true
end

-- the client only projects the tracked target — nothing renders
-- it. MapWise's trick, ported: our own UIParent marker anchored
-- at the nav frame's projected screen position each tick. A gold
-- pulse ring + skull + live distance; when the target clamps to
-- the screen edge the native arrow owns the visual and we hide.
local marker

local function NavHideMarker()
	if marker then marker:Hide() end
end

local PULSE_SPEED = 2 * math.pi / 2.4 -- ring period, MapWise's 2.4s

local function NavMarker()
	if marker then return marker end
	local f = CreateFrame("Frame", nil, UIParent)
	f:SetSize(96, 96)
	f:EnableMouse(false)
	f:SetFrameStrata("HIGH")
	local ring = CreateFrame("Frame", nil, f)
	ring:SetPoint("CENTER")
	ring:SetSize(72, 72)
	ring:EnableMouse(false)
	local rad = 30
	for i = 1, 32 do
		local a, b = (i - 1) * 2 * math.pi / 32,
			i * 2 * math.pi / 32
		local ln = ring:CreateLine(nil, "OVERLAY")
		ln:SetThickness(2.5)
		ln:SetColorTexture(1, .82, .25, 1)
		ln:SetStartPoint("CENTER", ring,
			rad * math.cos(a), rad * math.sin(a))
		ln:SetEndPoint("CENTER", ring,
			rad * math.cos(b), rad * math.sin(b))
	end
	f.ring = ring
	local ic = f:CreateTexture(nil, "OVERLAY")
	ic:SetPoint("CENTER")
	ic:SetSize(38, 38)
	ic:SetTexture(
		"Interface\\TargetingFrame\\UI-RaidTargetingIcon_1")
	f.icon = ic
	local d = f:CreateFontString(nil, "OVERLAY",
		"NumberFontNormal")
	if GM.LangWrapFS then GM.LangWrapFS(d) end
	d:SetPoint("TOP", f, "CENTER", 0, -52)
	d:SetTextColor(1, .82, .25)
	d:SetJustifyH("CENTER")
	f.dist = d
	f.age = 0
	f:Hide()
	marker = f
	return f
end

local function NavDrawMarker(elapsed)
	local f = marker
	if not f then return end
	local gone = NavHideMarker
	if not nav.ours then return gone() end
	if WorldMapFrame and WorldMapFrame.IsShown then
		local okW, shown = pcall(WorldMapFrame.IsShown,
			WorldMapFrame)
		if okW and shown then return gone() end
	end
	if not (C_Navigation
		and C_Navigation.HasValidScreenPosition
		and C_Navigation.GetFrame) then return gone() end
	local okS, valid = pcall(C_Navigation.HasValidScreenPosition)
	if not okS or not valid then return gone() end
	if C_Navigation.WasClampedToScreen then
		local okC, cl = pcall(C_Navigation.WasClampedToScreen)
		if okC and cl then return gone() end -- edge arrow owns it
	end
	local okF, nf = pcall(C_Navigation.GetFrame)
	if not okF or not nf or not nf.GetCenter
		then return gone() end
	local okX, x, y = pcall(nf.GetCenter, nf)
	if not okX or not x or not y or x <= 0 or y <= 0
		then return gone() end
	local lvl = 0
	if nf.GetFrameLevel then
		local okL, l = pcall(nf.GetFrameLevel, nf)
		if okL and l then lvl = l end
	end
	f:SetFrameLevel(lvl + 1)
	f:ClearAllPoints()
	f:SetPoint("CENTER", nf, "CENTER")
	f.age = f.age + (elapsed or 0)
	f.ring:SetAlpha(.25 + .65
		* (1 + math.cos(f.age * PULSE_SPEED)) * .5)
	if C_Navigation.GetDistance then
		local okD, dd = pcall(C_Navigation.GetDistance)
		if okD and type(dd) == "number" and dd >= 0 then
			f.dist:SetFormattedText("%d yd", dd)
		else
			f.dist:SetText("")
		end
	end
	f:Show()
end

-- a throwing OnUpdate is an error storm: wrap the draw, print
-- each distinct error once, and park the marker until the next
-- successful pass. navErr clears on success so a transient
-- fault doesn't mute every future report.
local navDriver = CreateFrame("Frame")
navDriver:SetScript("OnUpdate", function(_, elapsed)
	if not (nav.ours or (marker and marker:IsShown()))
		then return end
	if nav.ours and not marker then NavMarker() end
	local ok, err = pcall(NavDrawMarker, elapsed)
	if ok then
		navErr = nil
	elseif err ~= navErr then
		navErr = err
		GM.Print(GM.CC("bad") .. "nav marker: "
			.. tostring(err) .. "|r")
		NavHideMarker()
	end
end)

local function NavRelease()
	if not nav.ours then return end
	nav.ours = nil
	if marker then marker:Hide() end
	local cur, cm, cx, cy = NavWaypoint()
	local restoreSaved = nav.savedSet and nav.saved
		and C_Map.SetUserWaypoint
	if cur and NavOwns(cur, cm, cx, cy) then
		-- still our pin — clear, then put back what we replaced
		if C_Map.ClearUserWaypoint then
			pcall(C_Map.ClearUserWaypoint)
		end
		if restoreSaved then
			pcall(C_Map.SetUserWaypoint, nav.saved)
		end
	elseif not cur and restoreSaved then
		-- slot's already empty — restoring a hand-cleared pin is
		-- still the polite move
		pcall(C_Map.SetUserWaypoint, nav.saved)
	end
	-- foreign pin in the slot: leave it, drop our claim entirely
	nav.saved, nav.savedSet, nav.pt = nil, nil, nil
	if C_SuperTrack and C_SuperTrack.SetSuperTrackedUserWaypoint then
		pcall(C_SuperTrack.SetSuperTrackedUserWaypoint, false)
	end
	if nav.prevQuest and C_SuperTrack
		and C_SuperTrack.SetSuperTrackedQuestID then
		pcall(C_SuperTrack.SetSuperTrackedQuestID, nav.prevQuest)
	end
	nav.prevQuest = nil
	if nav.cvarOwned then
		-- only restore while it's still on — a manual switch-off
		-- is the user's call, we just drop ownership
		local v = NavCVar("showInGameNavigation")
		if v == "1" or v == nil then
			NavCVarSet("showInGameNavigation", nav.cvarOwned)
		end
		nav.cvarOwned = nil
	end
end

-- the point our waypoint currently projects (nil when the slot
-- isn't ours) — view layers highlight the tracked record off it.
-- Re-reads the slot: a pin the player dropped since replaces ours
function G.NavTarget()
	if not (nav.ours and nav.pt) then return nil end
	local cur, cm, cx, cy = NavWaypoint()
	if not NavOwns(cur, cm, cx, cy) then return nil end
	return nav.pt
end

-- drop a waypoint a view placed; a running route owns the slot
-- (its arrival ticker re-points it), so this refuses mid-run
function G.NavClear()
	if run then return nil end
	NavRelease()
	return true
end

-- point the native waypoint at a recorded position (map coords);
-- falls back to a chat hint when the API isn't there
function G.PointAt(p)
	if p.x and p.y and p.map then
		local ok, err = G.NavTo(p.map, p.x, p.y)
		if ok then nav.lastErr = nil return true end
		if err ~= nav.lastErr then
			nav.lastErr = err
			GM.Print(GM.CC("textDim") .. "waypoint: "
				.. tostring(err) .. "|r")
		end
		return nil
	end
	return nil
end

-- ======================== chat nav links ========================
-- |cffffff00|Hworldmap:<map>:<x>:<y>|h — the client's own map-pin
-- link type (the capsule C_Map.GetUserWaypointHyperlink builds;
-- x,y travel 0..1 as 0..10000). Blizzard's handler places the pin
-- for ANY client, our SetItemRef hook layers NavTo on top for
-- GoblinMind's marker — one link, both audiences. A custom
-- |Hgoblin:..|h type can't travel chat at all: SendChatMessage
-- rejects unknown escape codes before it leaves the box
local function LinkLabel(s)
	return (s or "?"):gsub("[|%[%]]", "")
end

function G.NavLink(map, x, y, label)
	label = LinkLabel(label)
	return format("|cffffff00|Hworldmap:%d:%d:%d|h[%s]|h|r",
		map or 0,
		floor((x or 0) * 10000 + .5),
		floor((y or 0) * 10000 + .5), label)
end

-- where a row's link points: stored map coords, else project the
-- record's world yards back onto its own map
function G.LinkPos(map, rec)
	if not (map and rec) then return nil end
	if rec.x and rec.y then return map, rec.x, rec.y end
	if rec.n and rec.w and GM.MapPos then
		local c = GM.MapCont and GM.MapCont(map) or rec.c or 0
		local x, y = GM.MapPos(c, rec.n, rec.w, map)
		if x then return map, x, y end
	end
	return nil
end

-- paste a capsule into the chat box; with no box open, print it
-- so the link is still one click away
function G.ShareLink(caps)
	if ChatEdit_InsertLink and ChatEdit_InsertLink(caps) then
		return true
	end
	if DEFAULT_CHAT_FRAME and DEFAULT_CHAT_FRAME.AddMessage then
		DEFAULT_CHAT_FRAME:AddMessage(caps)
	end
	return nil
end

-- ======================== shared pins ========================
-- every worldmap link click funnels through PinAdd — the ONE
-- add path: inside the merge radius it stamps the existing pin,
-- outside it creates. Personal bookmarks drawn on every surface;
-- never mesh-shared
local PIN_CAP = 60          -- per-map bound; oldest drop first
local PIN_YD = 25           -- same-spot merge radius
G.pinFlash = nil            -- { map, n, w, c, t } — draw pulse

function G.PinAdd(map, x, y, src)
	if not (map and x and y) then return nil end
	db.pins = db.pins or {}
	local list = db.pins[map] or {}
	db.pins[map] = list
	local n, w, c = GM.WorldPos(map, x, y)
	local here = { map = map, n = n, w = w,
		c = c or (GM.MapCont and GM.MapCont(map)) }
	for _, p in ipairs(list) do
		local d = DistYd(p, here)
		if d and d <= PIN_YD then
			p.last = time()
			Bump()
			return p, false
		end
	end
	if #list >= PIN_CAP then tremove(list, 1) end
	local p = { map = map, x = x, y = y, n = n, w = w,
		c = here.c, last = time(), src = src }
	list[#list + 1] = p
	Bump()
	return p, true
end

-- every pin across every map — the surfaces' ctx list
function G.PinList()
	local out = {}
	for _, list in pairs(db.pins or {}) do
		for _, p in ipairs(list) do out[#out + 1] = p end
	end
	return out
end

-- shift/right-click a mark: capsule-link its position into chat —
-- the same gesture the leaderboard rows use
function G.ShareSpot(map, rec, name)
	local m, x, y = G.LinkPos(map, rec)
	if not m then
		GM.Print(GM.CC("textDim") .. "no position to link|r")
		return
	end
	return G.ShareLink(G.NavLink(m, x, y,
		name or (rec and rec.name) or "spot"))
end

-- SetItemRef entry — rides the client's OWN worldmap links:
-- Blizzard places the pin (hooksecurefunc already ran it), we
-- layer NavTo so the marker + super-track land too, then funnel
-- the spot through PinAdd so a linked point you don't have
-- becomes a pulsing mark on your own maps. Payload is
-- "worldmap:<map>:<x*10000>:<y*10000>"
function G.LinkIn(payload)
	local m, x, y
	if payload then
		m, x, y = payload:match(
			"^worldmap:(%d+):(%d+):(%d+)")
	end
	m, x, y = tonumber(m), tonumber(x), tonumber(y)
	if not (m and x and y) then return end
	x, y = x / 10000, y / 10000
	local ok, err = G.NavTo(m, x, y)
	if not ok and err ~= nav.lastErr then
		nav.lastErr = err
		GM.Print(GM.CC("textDim") .. "waypoint: "
			.. tostring(err) .. "|r")
	end
	local pin, isNew = G.PinAdd(m, x, y, "link")
	if pin then
		G.pinFlash = { map = m, n = pin.n, w = pin.w,
			c = pin.c, t = GetTime() }
		if isNew then
			GM.Print(GM.CC("accent") .. "map pin learned|r")
		end
	end
	if GM.GatherMap then GM.GatherMap.Refresh() end
end

-- /goblin navdebug — dump the entire navigation chain: which
-- APIs this client actually has, the cvar, the waypoint slot,
-- tracking state, and our own ownership flags. The 3D marker
-- needs every link; this names the missing one
function G.NavDiag()
	local d = { ours = nav.ours, cvarOwned = nav.cvarOwned,
		run = run ~= nil, navErr = navErr, routeErr = routeErr }
	local function has(t, n)
		return t and type(t[n]) == "function"
	end
	d.api = {
		C_Navigation = C_Navigation ~= nil,
		navGetFrame = has(C_Navigation, "GetFrame"),
		navScreenPos = has(C_Navigation,
			"HasValidScreenPosition"),
		SetUserWaypoint = has(C_Map, "SetUserWaypoint"),
		GetUserWaypoint = has(C_Map, "GetUserWaypoint"),
		CanSetOnMap = has(C_Map, "CanSetUserWaypointOnMap"),
		SuperTrackSet = has(C_SuperTrack,
			"SetSuperTrackedUserWaypoint"),
		SuperTrackIs = has(C_SuperTrack,
			"IsSuperTrackingUserWaypoint"),
		UiMapPoint = UiMapPoint ~= nil
			and type(UiMapPoint.CreateFromCoordinates)
				== "function",
	}
	d.cvar = NavCVar("showInGameNavigation")
	if d.api.GetUserWaypoint then
		local p, m, x, y = NavWaypoint()
		if p then
			d.wp = { map = m, x = x, y = y }
		else
			d.wp = m == "empty" and "nil" or ("err:" .. tostring(m))
		end
	end
	if d.api.SuperTrackIs then
		local ok, v = pcall(
			C_SuperTrack.IsSuperTrackingUserWaypoint)
		d.tracking = ok and v or ("err:" .. tostring(v))
	end
	if C_Navigation and C_Navigation.GetTargetState then
		local ok, v = pcall(C_Navigation.GetTargetState)
		d.navState = ok and v or ("err:" .. tostring(v))
	end
	if C_Navigation
		and C_Navigation.HasValidScreenPosition then
		local ok, v = pcall(
			C_Navigation.HasValidScreenPosition)
		d.navScreen = ok and v or ("err:" .. tostring(v))
	end
	if C_Navigation and C_Navigation.WasClampedToScreen then
		local ok, v = pcall(C_Navigation.WasClampedToScreen)
		d.navClamped = ok and v or ("err:" .. tostring(v))
	end
	if C_Navigation and C_Navigation.GetFrame then
		local okF, nf = pcall(C_Navigation.GetFrame)
		if okF and nf and nf.GetCenter then
			local okX, x, y = pcall(nf.GetCenter, nf)
			d.navFrame = okX and format("%.0f,%.0f",
				x or -1, y or -1) or ("err:" .. tostring(x))
		else
			d.navFrame = "missing"
		end
	end
	if C_Navigation and C_Navigation.GetDistance then
		local ok, v = pcall(C_Navigation.GetDistance)
		d.navDist = ok and v or ("err:" .. tostring(v))
	end
	d.questTracking = NavTracking()
	return d
end

-- waypoint the stop nearest the player — the MapWise
-- checkpoint-chase: you join a loop where it's closest, not at
-- stop 1. Returns the winning index (falls back to 1)
local function NearestStop(stops)
	local p, best, bd = PosNow(), 1, math.huge
	if not p then return best end
	for i, st in ipairs(stops) do
		local d = DistYd(p, st)
		if d and d < bd then bd, best = d, i end
	end
	return best
end

function G.NavRoute(r)
	if not (r and r.stops and r.stops[1]) then return nil end
	return G.PointAt(r.stops[NearestStop(r.stops)])
end

-- ======================== route running ========================

-- active loop: stop refs (survive later solves), index, arrival
-- stamps for lap timing. A full observed lap beats the model —
-- folded into lapObs so the next GPM is measured, not guessed.
function G.StartRoute(r)
	if not r or not r.stops or #r.stops < 2 then return end
	-- join at the nearest stop — it's a loop, any entry is the
	-- head; marching to stop 1 first wasted a whole leg
	run = { route = r, stops = r.stops,
		idx = NearestStop(r.stops) }
	r.running = true
	tick:Show()
	G.PointAt(r.stops[run.idx])
	GM.Print(GM.CC("accent") .. "route started|r — " .. #r.stops
		.. " stops, est " .. G.SecondsText(r.lapSec) .. "/lap")
end

function G.StopRoute()
	if not run then return end
	if run.laps and run.laps > 0 then
		local r = run.route
		local obs = run.lapSum / run.laps
		r.lapObs = r.lapObs and (r.lapObs * 0.7 + obs * 0.3) or obs
		r.lapN = (r.lapN or 0) + run.laps
	end
	run.route.running = nil
	run = nil
	NavRelease()
	if GM.GatherMap then GM.GatherMap.Refresh() end
end

function G.Route()
	return run
end

-- persist a solved loop: stops serialize as plain positions so
-- the saved route survives node-record churn and reloads. The
-- run only needs map/x/y (+name for display).
function G.SaveRoute(r)
	if not (r and r.map and r.stops and #r.stops > 1) then
		return nil, "no route to save"
	end
	db.saved = db.saved or {}
	local stops = {}
	for i, st in ipairs(r.stops) do
		stops[i] = {
			x = st.x, y = st.y, map = st.map or r.map,
			name = st.name or (st.nd and st.nd.name),
		}
	end
	db.saved[r.map .. ":" .. (r.kind or "?")] = {
		map = r.map, kind = r.kind, stops = stops,
		lapSec = r.lapSec, evLoop = r.evLoop, gpm = r.gpm,
	}
	return true
end

local function SavedRouteIsLocal(r)
	if not (r.map and r.stops and #r.stops > 1) then return false end
	for _, st in ipairs(r.stops) do
		if st.map ~= r.map then return false end
	end
	return true
end

-- best saved loop for a map or scope, kind-pinned when given
function G.LoadRoute(map, kind, inScope)
	local best
	for _, r in pairs(db.saved or {}) do
		if SavedRouteIsLocal(r)
			and (r.map == map or (inScope and inScope(r.map)))
			and (not kind or r.kind == kind)
			and (not best or (r.gpm or 0) > (best.gpm or 0)) then
			best = r
		end
	end
	if best and GM.GatherMap then
		GM.GatherMap.NoteRoute(best)
	end
	return best
end

-- drop a map's route: the noted overlay and a running instance.
-- forget=true also deletes the saved record — plain clears used
-- to nuke the save too, which read as "save doesn't work" when
-- the user cleared the display then tried to load it back
function G.ClearRoute(map, forget)
	if not map then return nil end
	local touched
	if forget and db.saved then
		for k in pairs(db.saved) do
			if tonumber(k:match("^(%d+):")) == map then
				db.saved[k] = nil
				touched = true
			end
		end
	end
	if run and run.route and run.route.map == map then
		G.StopRoute()
		touched = true
	end
	if GM.GatherMap and GM.GatherMap.RouteFor(map) then
		GM.GatherMap.ClearRoute(map)
		touched = true
	end
	return touched
end

-- full wipe: nodes/zones/yields/respawns/journal/saved routes
function G.ClearData()
	Bump()
	wipe(db.nodes)
	wipe(db.zones)
	wipe(db.yields)
	wipe(db.resp)
	wipe(db.journal)
	wipe(db.saved or {})
	G.StopRoute()
end

-- arrival check + lap timing, 4x/sec while a route runs. The
-- body is pcall'd like the nav driver — this ticker was dead
-- code until the forward-declare fix, so it earns the same
-- once-per-error reporting instead of a storm
tick = CreateFrame("Frame")
tick:Hide()
tick.acc = 0
tick:SetScript("OnUpdate", function(_, dt)
	tick.acc = tick.acc + dt
	if tick.acc < 0.25 then return end
	tick.acc = 0
	local ok, err = pcall(function()
		if not run then tick:Hide() return end
		local p = PosNow()
		if not p then return end
		local stop = run.stops[run.idx]
		local d = DistYd(p, stop)
		if d and d <= ARRIVE_YD then
			local now = GetTime()
			if run.idx == 1 then
				-- arriving back at stop 1 closes a lap
				if run.lapStart then
					run.lapSum = (run.lapSum or 0)
						+ (now - run.lapStart)
					run.laps = (run.laps or 0) + 1
				end
				run.lapStart = now
			end
			run.idx = run.idx % #run.stops + 1
			G.PointAt(run.stops[run.idx])
		end
	end)
	if ok then
		routeErr = nil
	elseif err ~= routeErr then
		routeErr = err
		GM.Print(GM.CC("bad") .. "route tick: "
			.. tostring(err) .. "|r")
	end
end)

-- ======================== static pool spawns ========================
-- vmangos gameobject type-25 rows, emitted as GoblinMindDB.fishPools
-- — the school/open-water split's known-spawn half. Pool names never
-- surface through any client API (the gatherdebug probe settled it:
-- nothing at cast, channel, loot, or hover), but spawn points are
-- static world truth — imported exactly like recipe/drop sources.
-- Coordinate frame verified against live UnitPosition captures:
-- x->n, y->w, map->c (a recorded Westfall catch zone centered 11yd
-- off an Oily Blackmouth School row).
local poolIdx, poolIdxSrc
-- spawn rows on one continent. Keyed on the source table identity:
-- the brain re-emits GoblinMindDB wholesale, and a reference-stable
-- cache would keep serving the pre-emit rows forever
local function PoolRows(c)
	local rows = GoblinMindDB and GoblinMindDB.fishPools
	-- not-poolIdx guard: with no fishPools in the DB rows is nil and
	-- poolIdxSrc starts nil — nil==nil would skip the build and leave
	-- poolIdx nil forever (the live error at the index below; the sim
	-- never caught it because its fixture DB always carries pools)
	if poolIdxSrc ~= rows or not poolIdx then
		poolIdxSrc = rows
		poolIdx = {}
		for _, r in ipairs(rows or {}) do
			local rc = r.c or 0
			poolIdx[rc] = poolIdx[rc] or {}
			poolIdx[rc][#poolIdx[rc] + 1] = r
		end
	end
	return poolIdx[c or 0] or {}
end

local function PoolNear(pos, yd)
	if not (pos and pos.n and pos.w) then return nil end
	local best, bd
	for _, r in ipairs(PoolRows(pos.c)) do
		local dn = r.n - pos.n
		local dw = r.w - pos.w
		local d = (dn * dn + dw * dw) ^ 0.5
		if d <= yd and (not bd or d < bd) then
			best, bd = r, d
		end
	end
	return best
end

-- ======================== loot capture ========================

local arm -- { kind, pos, until_ }
local Journal -- forward decl: ArmWindow runs before its definition

local function ArmWindow(kind, until_)
	local prev = arm
	arm = {
		kind = kind, pos = PosNow(),
		until_ = until_ or (GetTime() + (G.KindDefs[kind]
			and G.KindDefs[kind].armSec or WINDOW_SEC)),
	}
	-- a second source may arm the same cast (SUCCEEDED's fixed
	-- fallback lands after CHANNEL_START's channel-derived end —
	-- the shorter window must not clobber the longer one
	if prev and prev.kind == kind and prev.until_ > arm.until_ then
		arm = prev
		return
	end
	Journal("arm", { mob = kind,
		items = format("%.1fs", arm.until_ - GetTime()) })
end

-- ===================== pool re-typing from catches =====================
-- spawn points cycle pool TYPES at the same coordinates (Oily
-- Blackmouth School and Floating Debris rows co-locate), so the
-- nearest row a node minted from is a guess. Catch content is the
-- truth — fish species vs trunks discriminate perfectly. An
-- established node re-types only on RETYPE_STREAK consecutive
-- catches contradicting its type: a school's odd trunk can't flip
-- it, a sustained trunk run does. Neutral catches (rum, water,
-- mixed windows) neither advance nor break the streak. The mint
-- catch alone decides between co-located rows — that picks among
-- equally-near guesses, it doesn't overturn evidence.
local RETYPE_STREAK = 3
local RETYPE_YD = 15 -- "same spawn point": co-located rows are exact
local TRUNK_ID = {
	[20708] = true, [21113] = true, [21150] = true, [21228] = true,
}

local function PoolClass(name)
	if type(name) ~= "string" then return nil end
	if name:find("Debris") or name:find("Wreckage") then
		return "debris"
	end
	if name:find("School") or name:find("Swarm")
		or name == "Oil Spill" then
		return "fish"
	end
	return nil
end

local function CatchClass(items)
	local IC = GM.Gathering and GM.Gathering.ItemCat
	local fish, debris
	for id in pairs(items or {}) do
		if TRUNK_ID[id] then
			debris = true
		elseif IC and IC(id) == "fish" then
			fish = true
		end
	end
	if debris and not fish then return "debris" end
	if fish and not debris then return "fish" end
	return nil
end

-- does the pool's registry drop table carry one of the caught ids?
-- Spawn names wrap the species key the registry uses in " School"/
-- " Swarm"/"School of " ("Oily Blackmouth School" -> "Oily Blackmouth").
-- nil = no table for this pool (unknown), false = table, no match
local function PoolYieldsHave(name, items)
	local N = GM.Gathering and GM.Gathering.nodes
	if not N then return nil end
	local key = name:gsub(" School$", "")
	key = key:gsub(" Swarm$", "")
	key = key:gsub("^School of ", "")
	local t = N[name] or N[key]
	if not t then return nil end
	for _, d in ipairs(t) do
		if items[d.id] then return true end
	end
	return false
end

-- the co-located spawn row of class `cls` — a species match on the
-- catch wins over distance (Blackmouth + Firefin schools co-locate).
-- A school whose known table lacks the fish is ruled out: the cast
-- spot isn't the bobber's, so an open-water fish caught beside
-- wreckage must not re-type it to an unrelated school
local function PoolOfClass(nd, cls, items)
	local best, bd, bm
	for _, r in ipairs(PoolRows(nd.c)) do
		if r.name ~= nd.name and PoolClass(r.name) == cls then
			local dn, dw = r.n - nd.n, r.w - nd.w
			local d = (dn * dn + dw * dw) ^ 0.5
			local m = PoolYieldsHave(r.name, items)
			if d <= RETYPE_YD and not (cls == "fish" and m == false) then
				if not best or (m and not bm)
					or (m == bm and d < bd) then
					best, bd, bm = r, d, m
				end
			end
		end
	end
	return best
end

local function RetypePool(nd, items, pool)
	if not (nd and nd.n and nd.w) then return end
	-- the merge just re-stamped the nearest row's name; a node the
	-- catches already typed keeps its decided type — but only while
	-- the catch is at ITS spawn point. A neighbouring spawn inside the
	-- 36yd merge is a different pool: the re-stamp stands, and the
	-- typing (and any streak) belonged to the old point
	if nd.ptype then
		local dn = pool and pool.n and (pool.n - nd.n)
		local dw = pool and pool.w and (pool.w - nd.w)
		if dn and dw and (dn * dn + dw * dw) ^ 0.5 > RETYPE_YD then
			nd.ptype, nd.rtc, nd.rtn = nil, nil, nil
		else
			nd.name = nd.ptype
		end
	end
	local cls = CatchClass(items)
	if not cls then return end
	if cls == PoolClass(nd.name) then
		nd.rtc, nd.rtn = nil, nil
		return
	end
	if nd.rtc == cls then
		nd.rtn = (nd.rtn or 0) + 1
	else
		nd.rtc, nd.rtn = cls, 1
	end
	local need = (nd.hits or 0) <= 1 and 1 or RETYPE_STREAK
	if nd.rtn < need then return end
	-- no such pool at this point: the streak stays armed so a later
	-- emit carrying the row can still flip it
	local r = PoolOfClass(nd, cls, items)
	if not r then return end
	local from = nd.name
	nd.name, nd.ptype = r.name, r.name
	nd.rtc, nd.rtn = nil, nil
	Bump()
	Journal("retype", { kind = "fish", mob = r.name,
		items = tostring(from) })
end

-- ======================== object-name probe ========================
-- THE P2 question: does a fishing pool's name surface anywhere the
-- addon can read? Herb/mine nodes sometimes report through unit
-- APIs; pools aren't units — the candidate channels are the mouse
-- tooltip (classic clients name world objects on hover), the unit
-- belts, and the mouse focus. ProbeSnap captures all of them into
-- a small ring at gather-relevant moments; /goblin gatherdebug
-- prints the ring plus a LIVE probe, so mousing over a school and
-- running the command settles the question in one screenshot.
local dbgRing = {}

local function ProbeSnap(tag)
	local s = { t = GetTime(), tag = tag }
	if GameTooltip and GameTooltip.IsShown
		and pcall(GameTooltip.IsShown, GameTooltip)
		and GameTooltip:IsShown() then
		-- secret strings throw on ANY comparison — the read, the
		-- emptiness test, and the secrecy probe all live inside
		-- pcalls (the Skinnable precedent). A secret tooltip line
		-- is itself probe evidence: names that can't be read
		-- can't drive detection
		local ok, txt = pcall(function()
			local fs = _G["GameTooltipTextLeft1"]
			local t = fs and fs:GetText()
			if not t then return nil end
			if not pcall(function()
				return t ~= "" and t == t
			end) then
				return "(secret)"
			end
			if t == "" then return nil end
			return t
		end)
		if ok and txt then s.tt = txt end
	end
	if UnitName then
		local okM, mo = pcall(UnitName, "mouseover")
		if okM and mo and not (issecretvalue
			and issecretvalue(mo)) then s.mo = mo end
		local okT, tg = pcall(UnitName, "target")
		if okT and tg and not (issecretvalue
			and issecretvalue(tg)) then s.tgt = tg end
	end
	if GetMouseFocus then
		local okF, f = pcall(GetMouseFocus)
		if okF and f then
			local okN, nm = pcall(function()
				return f.GetName and f:GetName()
			end)
			if okN and nm and not (issecretvalue
				and issecretvalue(nm)) then s.focus = nm end
		end
	end
	dbgRing[#dbgRing + 1] = s
	if #dbgRing > 8 then tremove(dbgRing, 1) end
	return s
end
G.DbgProbe = ProbeSnap
function G.DbgRing() return dbgRing end

-- loot window -> itemID->qty. Drops.lua owns THE decode — every
-- loot consumer derives from GM.Drops.ReadWindow so the yield
-- records and the drop-rate store can never disagree on what a
-- window contained
local function LootItems()
	local w = GM.Drops and GM.Drops.ReadWindow
		and GM.Drops.ReadWindow()
	if not w then return nil end
	return w.items, w.firstID
end

local lastLootSig, lastLootT

local function LootReceiptPattern(fmt)
	if not fmt then return end
	return "^" .. fmt:gsub("%%[12]%$", "%%")
		:gsub("([%.%(%)%[%]%+%-%?%^%$%*%%])", "%%%1")
		:gsub("%%%%s", "(.+)"):gsub("%%%%d", "(%%d+)") .. "$"
end

local lootSelf = LootReceiptPattern(LOOT_ITEM_SELF)
local lootSelfMultiple = LootReceiptPattern(LOOT_ITEM_SELF_MULTIPLE)
local QUEST_ITEM_CLASS = 12

local function IsQuestLoot(id)
	local instant = C_Item and C_Item.GetItemInfoInstant or GetItemInfoInstant
	local classID = instant and select(6, instant(id))
	if not classID then
		local info = C_Item and C_Item.GetItemInfo or GetItemInfo
		classID = info and select(12, info(id))
	end
	return classID == QUEST_ITEM_CLASS
end

-- Only the player's loot receipt confirms an item entered bags.
-- Window snapshots still feed the yield model, not the ledger.
local function LootLedger(msg)
	if type(msg) ~= "string" or not (GM.Ledger and GM.Ledger.Record) then return end
	local a, b
	-- the receipt string can arrive secret under taint — :match on
	-- it throws; a secret receipt is a missed ledger row, not an
	-- error storm
	local okM = pcall(function()
		if lootSelfMultiple then a, b = msg:match(lootSelfMultiple) end
		if not a and lootSelf then a = msg:match(lootSelf) end
	end)
	if not okM or not a then return end
	local qty = tonumber(a) or tonumber(b) or 1
	local link = tonumber(a) and b or a
	local id = tonumber(link:match("|Hitem:(%d+)[:|]")
		or link:match("|Hitem:(%d+)h%["))
	if id and qty > 0 and not IsQuestLoot(id) then
		GM.Ledger.Record("loot", { itemID = id, qty = qty })
	end
end

-- ======================== loot journal ========================
-- rolling forensic record of every loot window and what we did
-- with it — the "where did that number come from" surface.
-- Bounded + persisted; /goblin gatherlog prints it.
local JOURNAL_MAX = 60
function Journal(what, e)
	db.journal = db.journal or {}
	local j = db.journal
	e = e or {}
	e.w = what
	e.t = GetTime()
	e.rt = time and time() or nil
	j[#j + 1] = e
	if #j > JOURNAL_MAX then tremove(j, 1) end
end

-- item-derived source verdict: a window whose contents are ALL
-- one gather-material family is a node/skin tap even with no
-- cast arm — Forever gathers instantly (right-click, no
-- UNIT_SPELLCAST_SUCCEEDED), so the arm is usually nil and a
-- vein looted beside a fresh corpse would otherwise read as a
-- kill. Cloth/flesh are corpse loot, not gathers — mixed or
-- corpse-family windows return nil and stay on the kill path.
-- Leather is the ambiguous family: a corpse's own window can
-- carry dropped scales/leather, so it only counts as a skin
-- event when it trails a recent kill on the same mob (the
-- skin-loot pattern) — a leather-bearing first window is corpse
-- loot.
local lastKill -- { t, mob } — anchors the skin-tail check
local SKIN_TAIL_S = 4
local function WindowKind(items, mob, corpse)
	local IC = GM.Gathering and GM.Gathering.ItemCat
	if not (IC and items) then return nil end
	local cat, unknown
	for id in pairs(items) do
		local c = IC(id)
		if c then
			-- registry veto — a family marked corpse cargo (cloth,
			-- flesh, fish) can never classify a window on its own.
			-- Unclassified items ride the verdict instead: a
			-- Mithril+Bauxite window is still a vein even though
			-- Bauxite has no family entry
			local kd = CAT_KIND[c] and G.KindDefs[CAT_KIND[c]]
			if not kd or kd.corpse then return nil end
			-- a confirmed corpse's window is kill loot — only a
			-- tailKill family (leather trailing a fresh kill) may
			-- classify it. Junk mob drops learned as ore/herb must
			-- not mint a node off a body; an elemental corpse that
			-- drops real stone is still a kill
			if corpse and not kd.tailKill then return nil end
			if cat and c ~= cat then return nil end
			cat = c
		else
			unknown = unknown or {}
			unknown[#unknown + 1] = id
		end
	end
	if not cat then return nil end
	local kd = CAT_KIND[cat] and G.KindDefs[CAT_KIND[cat]]
	-- tailKill families (leather): a corpse's own window can carry
	-- dropped scales, so it only counts trailing a recent kill on
	-- the same mob — a leather-bearing first window is corpse loot
	if kd.tailKill
		and not (lastKill and (not mob or mob == lastKill.mob)
			and GetTime() - lastKill.t <= SKIN_TAIL_S) then
		return nil
	end
	-- accepted window: teach the unknowns this family so a later
	-- solo drop of the same custom item classifies on its own
	if unknown and GM.Gathering.LearnCat then
		for _, id in ipairs(unknown) do
			GM.Gathering.LearnCat(id, cat)
		end
	end
	return CAT_KIND[cat]
end

-- name an unarmed gather tap by its contents: a window of Iron
-- Ore + Heavy Stone IS an Iron Deposit — the unit API can't name
-- objects on this client, but the loot identifies the node type
local function NodeNameFor(items)
	local N = GM.Gathering and GM.Gathering.nodes
	if not (N and items) then return nil end
	local best, bs
	for name, drops in pairs(N) do
		local hit, miss = 0, 0
		for id in pairs(items) do
			local has
			for _, d in ipairs(drops) do
				if d.id == id then has = true break end
			end
			if has then hit = hit + 1 else miss = miss + 1 end
		end
		-- unmodeled drops (customs like Bauxite) shouldn't blank
		-- the name: half-weight misses so a vein still names
		-- itself off the items it DOES share with the DB
		local score = hit - miss * 0.5
		if hit > 0 and score > (bs or 0) then
			best, bs = name, score
		end
	end
	return best
end

local function ItemStr(items)
	if not items then return "-" end
	local p = {}
	for id, q in pairs(items) do
		-- per-item attributed value — the phantom-price smoking gun:
		-- whichever id carries the giant number IS the culprit
		p[#p + 1] = id .. (q > 1 and ("x" .. q) or "")
			.. "@" .. tostring(ItemVal(id) or "?")
	end
	table.sort(p)
	return #p > 0 and table.concat(p, "·") or "none"
end

-- bagged-container state hoisted above OnLoot: Waterlogged
-- Footlockers, clams, lockboxes opened FROM BAGS produce a corpse-less
-- cast-less instant window byte-identical to a world-chest tap — the
-- use-path hook below is the only distinguishing signal. The locals
-- must precede OnLoot in source or the catch-all's reference compiles
-- as a nil global (Lua upvalue scope is lexical, not runtime)
local bagOpenT = -10
local function MarkBagOpen() bagOpenT = GetTime() end
local function BagOpenRecent()
	return GetTime() - bagOpenT < 1.5
end

local function OnLoot()
	if not (GetNumLootItems and GetLootSlotInfo) then return end
	local items, first = LootItems()
	if not items then
		-- an open window with zero item slots = money-only or
		-- truly empty — still a kill event for hunt zones
		if GetNumLootItems() ~= 0 then
			Journal("unparsed", { n = GetNumLootItems() })
			return
		end
		items = {}
	end
	local t = GetTime()
	local sig = tostring(first) .. ":" .. tostring(GetNumLootItems())
	if lastLootSig == sig and t - (lastLootT or 0) < 0.5 then
		Journal("dup", { sig = sig })
		return
	end
	lastLootSig, lastLootT = sig, t

	-- the window's own target — node objects can report names on
	-- some clients; the corpse scan below may reassign srcName to
	-- the dead unit's name instead
	local winName
	for _, unit in ipairs({ "target", "mouseover" }) do
		local nm = UnitName and UnitName(unit)
		-- a secret name can store but never convert or compare —
		-- skip it so srcDead/classification see a plain string
		if nm and not (issecretvalue and issecretvalue(nm)) then
			winName = nm break
		end
	end

	-- corpse scan FIRST: it gates both the gather-vs-kill
	-- disambiguation and the hunt attribution. A live NPC's name
	-- or a stale target must not fabricate kills; only a dead
	-- unit or an unresolvable-API name passes. The corpse must
	-- also have been ATTACKABLE — a permanently-dead questgiver
	-- is not a kill. UnitCanAttack doesn't exist on some
	-- 1.12-API clients; UnitIsFriend/UnitReaction are the
	-- classic-era belts for the same check
	local srcName = winName
	local srcFam
	-- "killable" per the client's belts — only an explicit
	-- can't-attack/is-friendly disqualifies; a nil or absent API
	-- can't disprove the corpse was killable. Applied to the
	-- name-match too: a friendly critter's name on the window must
	-- not turn a box tap into a hunt kill
	local function SrcAtk(u)
		if UnitCanAttack then
			local okA, a = pcall(UnitCanAttack, "player", u)
			if okA and a == false then return false end
		end
		if UnitIsFriend then
			local okF, fr = pcall(UnitIsFriend, "player", u)
			if okF and fr then return false end
		end
		if UnitReaction then
			local okR, rx = pcall(UnitReaction, "player", u)
			if okR and rx and rx >= 5 then return false end
		end
		return true
	end
	local deadFn = UnitIsDeadOrGhost or UnitIsDead
	local srcDead = srcName ~= nil
	-- deadFn-CONFIRMED corpse: the WindowKind veto's gate. Without
	-- a dead API every named window falls back to srcDead=true,
	-- which must not veto verdicts or no unarmed gather could
	-- ever classify on that client
	local srcCorpse
	if deadFn then
		srcDead, srcName = false, nil
		for _, u in ipairs({ "target", "mouseover" }) do
			local okD, dead = pcall(deadFn, u)
			if okD and dead and SrcAtk(u) then
				srcDead, srcCorpse = true, true
				if UnitCreatureType then
					local okC, ft = pcall(UnitCreatureType, u)
					-- a pcall'd API still returns secrets fine —
					-- filter the value, not just the throw
					if okC and ft and not (issecretvalue
						and issecretvalue(ft)) then
						srcFam = ft
					end
				end
				local nm = UnitName and UnitName(u)
				if nm and not (issecretvalue
					and issecretvalue(nm)) then
					srcName = nm break
				end
			end
		end
		if not srcName then srcName = winName end
	end
	-- a skinnable corpse doesn't always flag dead — name-match the
	-- still-targeted body so skin kills carry a family too. This
	-- also catches the live-packmate window: looting corpse A
	-- while B stands targeted puts B's name on the window —
	-- srcDead stays false but the source is provably a creature,
	-- which the catch-all treats as a kill, never a node
	if not srcFam and srcName and UnitCreatureType then
		for _, u in ipairs({ "target", "mouseover" }) do
			local okN, nm = pcall(UnitName, u)
			if okN and nm and not (issecretvalue
				and issecretvalue(nm))
				and nm == srcName and SrcAtk(u) then
				local okC, ft = pcall(UnitCreatureType, u)
				if okC and ft and not (issecretvalue
					and issecretvalue(ft)) then
					srcFam = ft
				end
				break
			end
		end
	end

	-- disposition: an armed cast wins; the item verdict overrides
	-- when they disagree (instant gather arrives unarmed on
	-- Forever — a vein beside a corpse is a NODE, not a kill);
	-- an arm with corpse-looking loot + a confirmed corpse means
	-- the corpse window won the race, so the arm is dropped.
	-- skin keeps its arm — a skinnable's own window legitimately
	-- holds flesh/cloth loot
	local wkind = WindowKind(items, srcName, srcCorpse)
	local armValid = arm and t <= arm.until_ and true or false
	local gKind
	if armValid then
		gKind = arm.kind
		-- item verdict overrides the cast (instant gather arrives
		-- unarmed on Forever — a vein beside a corpse is a NODE,
		-- not a kill) — except where the cast names the object:
		-- a chest holding ore-family loot is still a chest
		if wkind and wkind ~= gKind
			and not (G.KindDefs[gKind]
				and G.KindDefs[gKind].armWins) then
			gKind = wkind
		elseif not wkind and srcDead and next(items)
			and not (G.KindDefs[gKind]
				and G.KindDefs[gKind].keepArm) then
			gKind = nil
		end
	else
		gKind = wkind
	end
	if arm and not armValid then
		Journal("expired", { mob = arm.kind,
			items = format("%.1fs", t - arm.until_) })
	end
	local gPos = arm and arm.pos or nil
	arm = nil

	if gKind then
		local pos = gPos or PosNow()
		if not pos then return end
		if G.NODE_KINDS[gKind] then
			-- name the node: contents first (ore+stone IS the
			-- vein type), then the window target — trusted when a
			-- cast armed this loot or no corpse could be
			-- impersonating the node. A creature-typed source
			-- name never names a node — looting corpse A while
			-- live mob B stands targeted would otherwise mint a
			-- "Redridge Basher" herb
			local nm = (gKind == "chest" and "Chest")
				or NodeNameFor(items)
				or ((armValid or not srcDead) and not srcFam
					and winName)
			local nd
			if gKind == "fish" then
				-- school vs open water: a catch near a KNOWN pool
				-- (imported spawn or recorded node) is that pool's
				-- hit — 36yd because the record stores the player's
				-- spot, not the pool's. Anything else is open-water
				-- fishing: a fishable AREA zoned like a hunt camp —
				-- catches are the camp's "kills", pockets are the
				-- spots fished inside it
				-- pool-FIRST: the static spawn is the school's truth.
				-- The merge branch re-stamps pool.name on every hit —
				-- necessary because MergeNode renames on merge and the
				-- hit-test below must pass nil (an early revision passed
				-- the fish's item name and every catch overwrote the
				-- school node's name with "Oily Blackmouth")
				local pool = PoolNear(pos, 30)
				if pool then
					local pp = { map = pos.map,
						n = pool.n, w = pool.w, c = pool.c }
					if GM.MapPos then
						pp.x, pp.y = GM.MapPos(
							pool.c, pool.n, pool.w, pos.map)
					end
					nd = MergeNode(pp, "fish", pool.name,
						{ mergeYd = 36 })
					if nd then
						nd.pool = true
						RetypePool(nd, items, pool)
					end
				else
					-- hit-test only, no name: merging into a recorded
					-- non-pool node (shared/legacy) must not rename it
					nd = MergeNode(pos, gKind, nil,
						{ mergeOnly = true, mergeYd = 36 })
				end
				if not nd then
					local zn, tail = MergeZone(pos, "fish", items)
					UpdateYield(YieldRec("fish"), items, tail)
					Journal(tail and "tail" or "zone",
						{ kind = "fish", mob = zn and zn.area,
							items = ItemStr(items),
							k = zn and zn.kills })
					if GM.GatherMap then
						GM.GatherMap.Refresh()
					end
					return
				end
			else
				nd = MergeNode(pos, gKind, nm)
			end
			UpdateYield(YieldRec(
				nd and nd.name or gKind), items)
			Journal("node", { kind = gKind, mob = nm or winName,
				items = ItemStr(items) })
		else
			-- skinning: a skinned corpse is a kill event — zone it,
			-- and record yields under both the generic key and the
			-- mob name
			-- money cap: no mob corpse legitimately carries 5g+
			-- of loot cash; an over-large return is a broken API
			-- reading the purse, not the window
			local rawM = (GetLootMoney and GetLootMoney()) or 0
			local money = min(rawM, 50000)
			local zn, tail = MergeZone(pos, "skin", items, srcName, money, srcFam)
			UpdateYield(YieldRec("skin"), items, tail)
			if srcName then
				UpdateYield(YieldRec("skin:" .. srcName), items, tail)
			end
			Journal(tail and "tail" or "skin", {
				mob = srcName, items = ItemStr(items),
				money = rawM, v = (LootValue(items) or 0) + money,
				k = zn and zn.kills })
		end
		if GM.GatherMap then GM.GatherMap.Refresh() end
		return
	end

	-- no gather verdict: a kill loot = a hunt kill. Any item at all
	-- seeds the zone — the per-item yield map is what lets target
	-- mode answer "where does raptor flesh drop" for drops we never
	-- modeled. An EMPTY window still counts when the source is a
	-- confirmed corpse: a kill with no drops is a failed farm and
	-- must dilute the mean, or per-kill EV only ever sees winners.
	-- srcFam covers the live-packmate window — the corpse's
	-- packmate standing targeted makes srcDead false, but a
	-- creature-typed source name on an unverdicted window is a
	-- kill, never a chest
	if srcDead or srcFam then
		local pos = PosNow()
		if pos then
			-- coins in the window count too — money is farm value
			-- (LoneBit tracks it per mob); capped like the skin path
			local rawM = (GetLootMoney and GetLootMoney()) or 0
			local money = min(rawM, 50000)
			local zn, tail = MergeZone(pos, "hunt", items, srcName, money, srcFam)
			-- every hunt event re-anchors the skin-tail window:
			-- leather looting this corpse in the next seconds is
			-- its skin, not a second kill
			lastKill = { t = t, mob = srcName }
			UpdateYield(YieldRec("hunt"), items, tail)
			-- per-mob drop table: "hunt:Ravasaur" -> flesh/leather —
			-- the seed of a real mob-drop model
			if srcName then
				UpdateYield(YieldRec("hunt:" .. srcName), items, tail)
			end
			Journal(tail and "tail" or "kill", {
				mob = srcName, items = ItemStr(items),
				money = rawM, v = (LootValue(items) or 0) + money,
				k = zn and zn.kills, map = pos.map })
		else
			Journal("skip", { mob = srcName,
				items = ItemStr(items), why = "no-pos" })
		end
		if GM.GatherMap then GM.GatherMap.Refresh() end
	else
		-- no gather verdict, no corpse: what's left is object loot —
		-- chests, barrels, crates (quest items are filtered
		-- upstream by LootItems). A fish-bearing window is never a
		-- chest: catches whose arm didn't survive stay unclaimed
		-- rather than planting treasure where you stood fishing
		local fishy
		local IC = GM.Gathering and GM.Gathering.ItemCat
		if IC then
			for id in pairs(items) do
				if IC(id) == "fish" then fishy = true break end
			end
		end
		if next(items) and not fishy and not BagOpenRecent() then
			local pos = PosNow()
			if pos then
				MergeNode(pos, "chest", "Chest")
				UpdateYield(YieldRec("chest"), items)
				Journal("chest", { mob = winName,
					items = ItemStr(items) })
				if GM.GatherMap then GM.GatherMap.Refresh() end
			else
				Journal("skip", { mob = winName,
					items = ItemStr(items), why = "no-pos" })
			end
		else
			Journal("skip", { mob = srcName,
				items = ItemStr(items), why = BagOpenRecent()
					and not fishy and "bag-container" or "no-corpse" })
		end
	end
	return
end

-- ======================== bagged-container guard ========================
-- Waterlogged Footlockers, clams, lockboxes: opened FROM BAGS they
-- produce a corpse-less cast-less instant window — byte-identical
-- to a world-chest tap at window time, and the catch-all planted a
-- fake respawning chest node wherever the user stood. The only
-- distinguishing signal is the use path itself: hook it.
if hooksecurefunc then
	if UseContainerItem then
		pcall(hooksecurefunc, "UseContainerItem", MarkBagOpen)
	end
	if C_Container and C_Container.UseContainerItem then
		pcall(hooksecurefunc, C_Container, "UseContainerItem",
			MarkBagOpen)
	end
end

-- ======================== events ========================

local evf = CreateFrame("Frame")
for _, e in ipairs({
	"UNIT_SPELLCAST_SUCCEEDED", "UNIT_SPELLCAST_CHANNEL_START",
	"UNIT_SPELLCAST_FAILED", "UNIT_SPELLCAST_INTERRUPTED",
	"LOOT_OPENED", "LOOT_READY",
	"CHAT_MSG_LOOT",
	"PLAYER_LOGIN", "ZONE_CHANGED_NEW_AREA",
}) do pcall(evf.RegisterEvent, evf, e) end

evf:SetScript("OnEvent", function(_, e, ...)
	if e == "UNIT_SPELLCAST_SUCCEEDED" then
		local unit, _, spellID = ...
		if unit ~= "player" then return end
		local kind = CAST_KIND[spellID]
		if not kind and spellID then
			-- Forever can omit spellID / ship alternates — fall
			-- back to the spell's name before giving up
			local ok, nm = pcall(GetSpellInfo, spellID)
			if ok and type(nm) == "string"
				and not (issecretvalue and issecretvalue(nm)) then
				local l = nm:lower()
				for k, pat in pairs(CAST_NAME) do
					if l:find(pat, 1, true) then kind = k break end
				end
			end
		end
		ProbeSnap("cast:" .. (kind or tostring(spellID or "?")))
		if kind then ArmWindow(kind) end
		return
	end
	if e == "UNIT_SPELLCAST_CHANNEL_START" then
		local unit, _, spellID = ...
		if unit ~= "player" then return end
		-- a channel tells us its own end: arm until endTime +
		-- loot latency rather than a fixed window. endTime comes
		-- back in ms on this API — a value orders of magnitude
		-- past GetTime() can't be seconds
		local kind = spellID and CAST_KIND[spellID]
		local endS
		local cnm
		if UnitChannelInfo then
			local ok, nm, a4, a5, a6, a7, a8, a9, a10 =
				pcall(UnitChannelInfo, "player")
			-- a secret channel name can't lower/find/concat —
			-- drop it entirely rather than a tainted journal row
			if ok and nm and not (issecretvalue
				and issecretvalue(nm)) then
				cnm = nm
				local l = nm:lower()
				for k, pat in pairs(CAST_NAME) do
					if l:find(pat, 1, true) then
						kind = kind or k
						break
					end
				end
				-- endTime is the largest time field — field order
				-- differs across client generations (vanilla puts
				-- it 6th, retail 5th), and units differ too: a
				-- value orders of magnitude past GetTime() is ms
				local et
				for _, v in ipairs({ a4, a5, a6, a7, a8, a9, a10 }) do
					if type(v) == "number"
						and (not et or v > et) then
						et = v
					end
				end
				if et and et > GetTime() * 10 then
					et = et / 1000
				end
				endS = et
			end
		end
		ProbeSnap("chan:" .. (kind or tostring(cnm or spellID or "?")))
		if kind then
			ArmWindow(kind, endS and endS + 1.5)
		else
			Journal("chan", { mob = tostring(spellID or "?"),
				items = tostring(cnm or "no-info") })
		end
		return
	end
	if e == "UNIT_SPELLCAST_FAILED"
		or e == "UNIT_SPELLCAST_INTERRUPTED" then
		local unit = ...
		if unit == "player" then
			if arm then
				Journal("disarm", { mob = arm.kind })
				arm = nil
			end
		end
		return
	end
	if e == "CHAT_MSG_LOOT" then
		LootLedger(...)
		return
	end
	if e == "LOOT_OPENED" or e == "LOOT_READY" then
		-- only the open is interesting — READY is the same window
		-- fractions later; one probe per window keeps the ring readable
		if e == "LOOT_OPENED" then ProbeSnap("loot") end
		local ok, err = pcall(OnLoot)
		if not ok then
			GM.Print(GM.CC("err") .. "gather capture: "
				.. tostring(err):sub(1, 80) .. "|r")
		end
		return
	end
	if e == "PLAYER_LOGIN" or e == "ZONE_CHANGED_NEW_AREA" then
		db = GoblinMindGather
		if GM.GatherMap then GM.GatherMap.Refresh() end
		return
	end
end)

-- ======================== commands ========================
-- self-registered through the shared API (Core.lua loads first).
-- Longest-name match owns ordering now — declaration order can't
-- shadow, so these can live in any order.
GM.Cmd({ "gatherreset", "farmreset" }, function()
	local g = GoblinMindGather
	g.zones, g.yields, g.resp, g.nodes = {}, {}, {}, {}
	g.target = nil
	if GM.GatherMap then GM.GatherMap.Refresh() end
	GM.Print("gather data wiped — IMPORT to reload GatherLite nodes")
end, { prefix = true, help = "wipe gather data" })
GM.Cmd({ "gatherimport", "glimport" }, function()
	local st, err = GM.Gather.ImportGatherLite()
	if st then
		GM.Print("gather import: " .. st.new .. " new, "
			.. st.merged .. " merged" .. (st.skipped > 0
				and (", " .. st.skipped .. " skipped") or ""))
	else
		GM.Print(err or "no GatherLite data found")
	end
end, { prefix = true, help = "import GatherLite nodes" })
-- the forensic dump: every loot window, what we did with it, and
-- the value we attributed — full cycle for phantom-number hunts
GM.Cmd({ "gatherlog", "farmlog" }, function(arg)
	local j = db.journal
	if not j or #j == 0 then
		GM.Print("gather journal: no loot events captured")
		return
	end
	local n = tonumber(arg) or 20
	local lo = max(1, #j - n + 1)
	local prev
	for i = lo, #j do
		local e = j[i]
		local gap = prev and (e.t - prev) or 0
		prev = e.t
		local ts = ""
		if e.rt and date then
			local okD, s = pcall(date, "%H:%M:%S", e.rt)
			if okD then ts = s .. " " end
		end
		GM.Print(("%s+%5.1fs %-8s %-20s it=%s m=%s v=%s%s"):format(
			ts, gap, e.w or "?", tostring(e.mob or "-"),
			e.items or "-", tostring(e.money or "-"),
			tostring(e.v or "-"),
			e.k and (" k=" .. e.k) or ""))
	end
end, true)

-- the P2 probe dump: live object-name state + the capture ring.
-- Mouse over a fishing school, run it — if tt= carries the pool
-- name, pools are one mouseover-memory hook away from first-class
GM.Cmd("gatherdebug", function()
	local function row(s)
		local parts = {}
		for _, k in ipairs({ "tt", "mo", "tgt", "focus" }) do
			if s[k] then
				parts[#parts + 1] = k .. "=" .. tostring(s[k])
			end
		end
		return ("%s: %s"):format(tostring(s.tag),
			parts[1] and table.concat(parts, " ") or "(nothing surfaced)")
	end
	local live = ProbeSnap("live")
	GM.Print("gatherdebug — live probe: " .. row(live))
	if arm then
		GM.Print(format("  arm: %s, %.1fs left", tostring(arm.kind),
			arm.until_ - GetTime()))
	else
		GM.Print("  arm: none")
	end
	if #dbgRing > 1 then
		for i = 1, #dbgRing - 1 do
			local s = dbgRing[i]
			GM.Print(format("  %.1fs ago %s", live.t - s.t, row(s)))
		end
	end
end, { help = "probe what object names a gather surfaces" })

GM.Cmd("navdebug", function()
	local d = G.NavDiag and G.NavDiag()
	if not d then
		GM.Print("navdebug: no diag yet")
		return
	end
	GM.Print("--- nav trace ---")
	local parts = {}
	for k, v in pairs(d.api) do
		parts[#parts + 1] = k .. "="
			.. tostring(v and 1 or 0)
	end
	table.sort(parts)
	GM.Print("api: " .. table.concat(parts, " "))
	GM.Print("cvar showInGameNavigation=" .. tostring(d.cvar)
		.. " tracking=" .. tostring(d.tracking)
		.. " quest=" .. tostring(d.questTracking)
		.. " navState=" .. tostring(d.navState)
		.. " navScreen=" .. tostring(d.navScreen))
	GM.Print("navFrame=" .. tostring(d.navFrame)
		.. " clamped=" .. tostring(d.navClamped)
		.. " navDist=" .. tostring(d.navDist))
	if d.navErr or d.routeErr then
		GM.Print("errors: nav=" .. tostring(d.navErr)
			.. " | route=" .. tostring(d.routeErr))
	end
	local wp = d.wp
	GM.Print("waypoint=" .. (type(wp) == "table"
		and format("%s @ %.4f,%.4f",
			tostring(wp.map), wp.x or -1, wp.y or -1)
		or tostring(wp)))
	GM.Print("ours=" .. tostring(d.ours)
		.. " cvarOwned=" .. tostring(d.cvarOwned)
		.. " running=" .. tostring(d.run))
end, { help = "dump the navigation chain state" })

GM.Cmd({ "gather", "farm" }, function() GM.View.Toggle("gather") end,
	{ prefix = true, help = "gather window" })
