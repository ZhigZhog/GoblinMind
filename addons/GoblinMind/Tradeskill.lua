local _, GM = ...

-- ================================================================
-- Tradeskill.lua — GM.Trade, the single tradeskill registry.
--
-- A skill is one declarative record with facets; subsystems read
-- the facets they consume, never re-declare skill knowledge:
--
--   gather — loot-window kind. The def table IS the kind def
--            Gather.lua's RegisterKind consumes verbatim (fields
--            documented below); def.skill back-references the
--            skill record.
--   craft  — the skill opens a C_TradeSkillUI window with
--            recipes (line = the skillLineID, matching the
--            import DB's skill_id and GetProfessionInfo's last
--            return). Mining has one (smelting); Herbalism,
--            Skinning, Fishing don't.
--   track  — a minimap tracking ability the skill grants.
--            spellId is nil until probed on Forever.
--   skillId — the mangos skill_id / skillLineID. nil on the
--            pseudo-kinds (hunt/cloth/cook/chest) — they gather
--            but aren't skills; keeping them here means "what
--            gathers" and "what skills exist" enumerate one
--            table, skillId marking the real-skill boundary.
--
-- A new Blizzard skill = one T.Register call. A new gather type
-- = a gather facet on that record — Gather.lua never sees it.
--
-- kind def fields (RegisterKind contract — unchanged):
--   id        — kind id ("mine"); distinct from the skill id
--   node      — point-spawn kind (routes); false/nil = zone kind
--   area      — zone-record kind (MergeZone families)
--   cats      — item families (GM.Gathering.ItemCat) that
--               classify a loot window as this kind
--   corpse    — this family is corpse cargo: it can NEVER
--               classify a window on its own (cloth, flesh, and
--               fish — a dead mob legitimately carries raw fish)
--   tailKill  — window only counts trailing a recent kill
--               (skinning: a corpse's own window carries leather)
--   keepArm   — armed cast survives a dead-source window
--               (skin + fish: the gather isn't corpse loot even
--               when a corpse is standing there)
--   armWins   — the cast names the object type; the item verdict
--               can't override it (a chest of ore is still a chest)
--   armSec    — arm window override (fishing channel ~21s)
--   spot      — the farm IS the one spot (fishing): no loop
--               exists to solve; cycleSec is the cast+loot cadence
--   castIds   — UNIT_SPELLCAST_SUCCEEDED spellIDs that arm it
--   castNames — spell-name substrings when spellID is missing
--   glCats    — GatherLite SV categories that import as it
--
-- Bands: skill-up ranges land emitted, not hard — T.Bands(spellID)
-- reads GoblinMindDB.skillBands (import_vmangos_db emits
-- skill_line_ability's req/min/max per recipe spell).
-- ================================================================

local T = GM.Trade or {}
GM.Trade = T
local tinsert = table.insert

T.Skills   = T.Skills   or {}
T.Order    = T.Order    or {}   -- declared order — gather kind
                              -- enumeration rides it
T.BySkillId = T.BySkillId or {}
T.ByLine    = T.ByLine    or {}  -- craft.line -> skill
T.ByName    = T.ByName    or {}  -- label:lower() -> skill — the
                              -- charProfs/Writs normalization
T.ByKind    = T.ByKind    or {}  -- gather def.id -> skill

function T.Register(def)
	local sk = def
	T.Skills[sk.id] = sk
	tinsert(T.Order, sk.id)
	if sk.skillId then T.BySkillId[sk.skillId] = sk end
	if sk.label then T.ByName[tostring(sk.label):lower()] = sk end
	if sk.craft and sk.craft.line then
		T.ByLine[sk.craft.line] = sk
	end
	if sk.gather and sk.gather.def then
		T.ByKind[sk.gather.def.id] = sk
		sk.gather.def.skill = sk.id
	end
	return sk
end

function T.Skill(id) return T.Skills[id] end

function T.SkillForName(name)
	return name and T.ByName[tostring(name):lower()]
end

-- craft-line or skill_id lookup — both index the same number
-- space (skillLineID == skill_id on this client)
function T.SkillForLine(line)
	return line and (T.ByLine[line] or T.BySkillId[line])
end

function T.SkillForKind(kind)
	return kind and T.ByKind[kind]
end

-- ordered walk over skill records — declared order is a contract
-- (KINDS enumeration follows it)
function T.Each(fn)
	for _, id in ipairs(T.Order) do fn(T.Skills[id]) end
end

-- emitted skill-up bands per recipe spell:
-- { skill, req, min, max, auto } — nil when unimported
function T.Bands(spellID)
	local b = GoblinMindDB and GoblinMindDB.skillBands
	return b and b[spellID]
end

-- authoritative learn skill requirement: emitted skillBands.req
-- (trainer reqskillvalue / recipe item required_skill_rank / gossip
-- condition / quest skill req) and recipeSources trainer req beat
-- the scraped tooltip fallback, which on bandages/gadgets captures
-- the item-use requirement ("Requires First Aid (200)" on Runecloth
-- Bandage item vs learn requirement 260).
function T.ReqSkill(spellID, fallback)
	local b = T.Bands(spellID)
	if b and b.req and (b.req > 1 or b.auto) then
		return b.req
	end
	local srcs = GoblinMindDB and GoblinMindDB.recipeSources
		and GoblinMindDB.recipeSources[spellID]
	if srcs then
		local best
		for _, s in ipairs(srcs) do
			if s.req and s.req > 0 and (not best or s.req < best) then
				best = s.req
			end
		end
		if best then return best end
	end
	if fallback and fallback > 0 then return fallback end
	return nil
end

-- specialization gate for a recipe spell: returns (specID, specName, known)
-- when emitted skillBands carries a specialization requirement (e.g. Goblin
-- Engineer 20222 on Goblin Rocket Boots 8895), or nil when none. known is
-- true/false when the client exposes IsSpellKnown/IsPlayerSpell, else nil.
function T.SpecReq(spellID)
	local b = T.Bands(spellID)
	if not (b and b.spec) then return nil end
	local fn = IsSpellKnown or IsPlayerSpell
		or (C_Spell and C_Spell.IsSpellKnown)
		or (C_SpellBook and C_SpellBook.IsSpellKnown)
	local known
	if fn then
		local ok, v = pcall(fn, b.spec)
		if ok then known = v and true or false end
	end
	return b.spec, b.specName or ("specialization " .. tostring(b.spec)), known
end

-- quest prerequisite gate for a recipe spell: returns (questName, done)
-- when every emitted acquisition source requires completing a quest first
-- (e.g. Gloom'rel's Smelt Dark Iron -> "The Spectral Chalice", Artisan
-- First Aid doctors -> "Triage"), or nil when any source is ungated.
-- done is true/false via C_QuestLog.IsQuestFlaggedCompleted /
-- IsQuestFlaggedCompleted (satisfied if any questId in questIds is
-- flagged completed, covering Horde/Alliance faction pairs), else nil.
function T.QuestReq(spellID)
	local srcs = GoblinMindDB and GoblinMindDB.recipeSources
		and GoblinMindDB.recipeSources[spellID]
	if not (srcs and srcs[1]) then return nil end
	local qname
	for _, s in ipairs(srcs) do
		if s.kind ~= "quest" then
			if not (s.quest and s.questIds and s.questIds[1]) then
				return nil
			end
			if not qname then qname = s.quest end
		end
	end
	if not qname then return nil end
	local fn = (C_QuestLog and C_QuestLog.IsQuestFlaggedCompleted)
		or IsQuestFlaggedCompleted
	local done
	if fn then
		local checked = false
		for _, s in ipairs(srcs) do
			if s.questIds then
				for _, qid in ipairs(s.questIds) do
					local ok, v = pcall(fn, qid)
					if ok then
						checked = true
						if v then return qname, true end
					end
				end
			end
		end
		if checked then done = false end
	end
	return qname, done
end

-- ======================== profession state =======================
local function PackSlots(...)
	return { n = select("#", ...), ... }
end

-- THE GetProfessions walk — every caller that asked "what does
-- this char know / at what level" enumerated this itself; they
-- all delegate here now.
--
--   T._known  — RAW-name set ("Blacksmithing" -> true): the view
--               "show all as local" contract (nil semantics =
--               client can't answer)
--   T._levels — RAW-name -> { lvl, max }
--   craft.*   — registry fills on matched skills: known/lvl/max
--               are the CURRENT char's — resynced every call
--   GM.db.charProfs[me] — lower-name set, unchanged write shape:
--               Writs' TrustedStamp matches against it; registry
--               membership is a lookup, never a filter (a skill
--               Blizzard adds before we register still stamps)
function T.SyncProfs()
	if not (GetProfessions and GetProfessionInfo) then return end
	local known, levels = {}, {}
	for _, sk in pairs(T.Skills) do
		if sk.craft then
			sk.craft.known, sk.craft.lvl, sk.craft.max =
				nil, nil, nil
		end
	end
	local slots = PackSlots(GetProfessions())
	for i = 1, slots.n do
		local idx = slots[i]
		local name, _, lvl, max, _, _, line
		if idx ~= nil then
			name, _, lvl, max, _, _, line = GetProfessionInfo(idx)
		end
		if type(name) == "string" and name ~= "" then
			known[name] = true
			levels[name] = { lvl = lvl, max = max }
			local sk = T.ByName[name:lower()]
			if sk then
				if sk.craft then
					sk.craft.known = true
					sk.craft.lvl = lvl or 0
					sk.craft.max = max or 0
					-- the client's line id is authoritative —
					-- adopt it when undeclared on the record
					if line and not sk.craft.line then
						sk.craft.line = line
						T.ByLine[line] = sk
					end
				else
					-- gather-only and unfaceted records note
					-- the client's line report — informational
					sk.lineSeen = sk.lineSeen or line
					sk.lvlSeen = lvl or 0
				end
			end
		end
	end
	local me = GM.OwnName and GM.OwnName()
	local key = me and GM.FirstName and GM.FirstName(me)
	if key and key ~= "" and next(known) and GM.db then
		local set = {}
		for name in pairs(known) do
			set[tostring(name):lower()] = true
		end
		GM.db.charProfs = GM.db.charProfs or {}
		GM.db.charProfs[tostring(key):lower()] = set
	end
	T._known, T._levels = known, levels
	return known
end

-- raw-name known set — nil when the client can't answer (the
-- craft window's "show all as local" contract, unchanged)
function T.MyProfs()
	if not (GetProfessions and GetProfessionInfo) then return nil end
	T.SyncProfs()
	return T._known
end

-- raw-name -> { lvl, max } — nil when the client can't answer
function T.ProfLevels()
	if not (GetProfessions and GetProfessionInfo) then return nil end
	T.SyncProfs()
	return T._levels
end

-- ================================================================
-- skill records — gather-facet skills first, in kind-registry
-- order (herb/mine/fish/skin then the pseudo kinds), craft-only
-- skills after. Registration order defines KINDS order.
-- ================================================================

T.Register{ id = "herbalism", skillId = 182, label = "Herbalism",
	track = { name = "Find Herbs" },
	gather = { def = {
		id = "herb", label = "HERB",
		color = { 0.2, 0.9, 0.3 }, node = true,
		cats = { "herb" }, castIds = { 2383 },
		castNames = { "herb gathering" },
		glCats = { "herbalism" } } } }
T.Register{ id = "mining", skillId = 186, label = "Mining",
	craft = { line = 186 },    -- smelting opens a trade window
	track = { name = "Find Minerals" },
	gather = { def = {
		id = "mine", label = "MINE",
		color = { 0.95, 0.7, 0.2 }, node = true,
		cats = { "ore" }, castIds = { 2580 },
		castNames = { "mining" },
		glCats = { "mining" } } } }
T.Register{ id = "fishing", skillId = 356, label = "Fishing",
	gather = { def = {
		id = "fish", label = "FISH",
		color = { 0.35, 0.65, 0.95 }, node = true,
		cats = { "fish" }, corpse = true, keepArm = true,
		-- fishing is a channel, not a tap: the catch lands
		-- ~21s past cast-succeed — WINDOW_SEC's 3s arm
		-- expired before every splash. armSec covers the
		-- channel as a SUCCEEDED fallback; CHANNEL_START
		-- arms to the channel's own endTime instead
		armSec = 24,
		-- a fishing farm IS the one spot: no loop exists to
		-- solve. cycleSec is the cast+loot cadence — the
		-- ~21s channel plus recast latency — so a lone spot
		-- still gets an honest gpm
		spot = true, cycleSec = 22,
		castIds = { 7620, 7731 }, castNames = { "fishing" },
		glCats = { "fishing" } } } }
T.Register{ id = "skinning", skillId = 393, label = "Skinning",
	gather = { def = {
		id = "skin", label = "SKIN",
		color = { 0.7, 0.45, 0.25 }, area = true,
		cats = { "leather" }, tailKill = true,
		keepArm = true,
		castIds = { 8613 }, castNames = { "skinning" } } } }

-- pseudo kinds — gather facets with no skill behind them
T.Register{ id = "hunt",
	gather = { def = {
		id = "hunt", label = "HUNT",
		color = { 0.9, 0.4, 0.2 }, area = true } } }
T.Register{ id = "cloth",
	gather = { def = {
		id = "cloth", label = "CLOTH",
		color = { 0.85, 0.85, 0.95 }, area = true,
		cats = { "cloth" }, corpse = true } } }
T.Register{ id = "cook",
	gather = { def = {
		id = "cook", label = "COOK",
		color = { 0.95, 0.55, 0.55 },
		cats = { "flesh" }, corpse = true } } }
T.Register{ id = "chest",
	gather = { def = {
		id = "chest", label = "CHEST",
		color = { 0.85, 0.75, 0.45 }, node = true,
		-- object taps: Forever loots most chests instantly
		-- with no SUCCEEDED, so recording rides the
		-- no-corpse catch-all; the cast IDs arm it when the
		-- client reports one. keepArm because the cast IS
		-- the evidence — a dead target standing beside the
		-- chest must not drop it to a hunt kill
		keepArm = true,
		-- the open cast names the object type — a chest
		-- holding ore-family items is still a chest, so the
		-- item verdict can't re-classify the window
		armWins = true,
		castIds = { 3365, 5108, 22810, 22811 },
		castNames = { "opening" } } } }

-- craft-only skills — no loot facet; the window is the surface
T.Register{ id = "alchemy",     skillId = 171,
	label = "Alchemy",        craft = { line = 171 } }
T.Register{ id = "blacksmithing", skillId = 164,
	label = "Blacksmithing",  craft = { line = 164 } }
T.Register{ id = "cooking",     skillId = 185,
	label = "Cooking",        craft = { line = 185 } }
T.Register{ id = "enchanting",  skillId = 333,
	label = "Enchanting",     craft = { line = 333 } }
T.Register{ id = "engineering", skillId = 202,
	label = "Engineering",    craft = { line = 202 } }
T.Register{ id = "firstaid",    skillId = 129,
	label = "First Aid",      craft = { line = 129 } }
T.Register{ id = "leatherworking", skillId = 165,
	label = "Leatherworking", craft = { line = 165 } }
T.Register{ id = "tailoring",   skillId = 197,
	label = "Tailoring",      craft = { line = 197 } }
