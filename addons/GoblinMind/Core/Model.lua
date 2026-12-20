local _, GM = ...

-- ================================================================
-- Model.lua — GM.Model, the single data front door. The view layer
-- reads and writes through this facade, never GM.db,
-- GoblinMindSettings/GoblinMindLedger, or a model's raw cache
-- directly: one place to audit what views depend on, one place to
-- change where a fact lives.
--
-- Every export is a thin delegate to the canonical model — the
-- models (AH/Inventory/Ledger/Budget/…) remain the real owners.
--
--   Item(id)        universal item row (mb/mkt/vel/… provenance-tagged)
--   Price(src, id)  pricing model value
--   ItemName(id)    display name
--   Gold()          current char's copper
--   Posted()        posted-auction value (cost basis)
--   Receivable()    unsettled sale proceeds
--   Mine()          owned-auction rows for the MINE view
--   Bids()          bid rows, outbid first
--   Wealth()        latest wealth sample {g, a, h, r, t}
--   WealthHist()    the wealth sample buffer
--   Chars()         registered alts {key → {name, class, faction, gold}}
--   CharKey()       this char's ledger key
--   Accounts(ck)    journal balances for a char
--   TxFor(ck)       transactions for a char
--   Pref(key)       view-facing settings read (GM.db[key])
--   SetPref(k, v)   view-facing settings write
--
--   Gate(name)      a commit-guard for snapshot writers — the
--                   complete-before-commit / sustain-before-empty /
--                   unknown≠zero contract as a reusable mechanism.
--                   See AGENTS.md for the contract text.
-- ================================================================

GM.Model = {}
local M = GM.Model

local T = GM.Time

-- ============ item / price ============

function M.Item(id)
	return GM.ItemEntry and GM.ItemEntry(id) or nil
end

function M.Price(src, id)
	return GM.Price and GM.Price(src, id) or nil
end

function M.ItemName(id)
	return GM.ItemName and GM.ItemName(id) or nil
end

-- ============ gold / wealth ============

function M.Gold()
	return GetMoney and GetMoney() or 0
end

function M.Posted()
	return GM.Inventory and GM.Inventory.PostedValue
		and GM.Inventory.PostedValue() or 0
end

function M.Receivable()
	return GM.Ledger and GM.Ledger.RcblLive
		and GM.Ledger.RcblLive() or 0
end

function M.Wealth()
	local w = GM.db and GM.db.wealthHist
	return w and w[#w] or nil
end

function M.WealthHist()
	return (GM.db and GM.db.wealthHist) or {}
end

-- ============ owned auctions ============

function M.Mine()
	return GM.Inventory and GM.Inventory.MineRows
		and GM.Inventory.MineRows() or {}
end

function M.OwnedAt()
	return GM.Inventory and GM.Inventory.OwnedAt and GM.Inventory.OwnedAt()
end

function M.Bids()
	return GM.Inventory and GM.Inventory.BidRows
		and GM.Inventory.BidRows() or {}
end

-- ============ chars / ledger ============

function M.Chars()
	return (GM.db and GM.db.chars) or {}
end

function M.CharKey()
	return GM.Ledger and GM.Ledger.CharKey and GM.Ledger.CharKey()
		or (GM.CharKeyQualified and GM.CharKeyQualified()) or nil
end

function M.Accounts(ck)
	return GM.Ledger and GM.Ledger.Accounts
		and GM.Ledger.Accounts(ck) or {}
end

function M.TxFor(ck)
	return GM.Ledger and GM.Ledger.TxFor
		and GM.Ledger.TxFor(ck) or {}
end

-- reset planner view model: opportunities + tracked positions
function M.Resets()
	return GM.Reset and GM.Reset.Data()
		or { opps = {}, positions = {}, headroom = 0, exposure = 0 }
end

-- ============ view prefs ============
-- the door for view-owned settings (search history, filters,
-- autoscan flags, tooltip options). Pref returns the LIVE table
-- for list-valued keys so callers can tinsert/tremove in place;
-- scalar writes go through SetPref. Views must not name GM.db —
-- if a view needs a setting it doesn't have, that's a facade gap:
-- extend Model, don't reach around it.

-- Pref(key) reads; Pref(key, default) creates-and-stores the
-- default when the key is absent — the GM.db.x = GM.db.x or {}
-- idiom in one call. Table defaults are stored by reference, so
-- list-valued prefs mutate in place as before.
function M.Pref(key, default)
	if not GM.db then return default end
	if GM.db[key] == nil and default ~= nil then
		GM.db[key] = default
	end
	return GM.db[key]
end

function M.SetPref(key, value)
	if not GM.db then return end
	GM.db[key] = value
end

-- ============ snapshot commit-gate ============
-- One gate per snapshot writer. Commit() implements the contract
-- the owned-enum work established:
--   1. complete-before-commit — opts.complete == false refuses to
--      publish (partial delivery isn't state; retry next beat)
--   2. sustain-before-empty   — a nonempty→empty transition must
--      hold for opts.sustain seconds before it may publish
--   3. unknown≠zero           — callers pass complete=false while
--      the source hasn't delivered, rather than committing an
--      empty candidate
-- Returns the value to store: cand on publish, prev while held.

local gates = {}

function M.Gate(name)
	local g = gates[name]
	if not g then g = {} gates[name] = g end
	return g
end

local function IsEmpty(c)
	return c == nil or (type(c) == "table" and next(c) == nil)
end

function M.GateCommit(g, prev, cand, opts)
	opts = opts or {}
	if opts.complete == false then return prev end
	if not IsEmpty(prev) and IsEmpty(cand) then
		g.since = g.since or T.Now()
		if T.Since(g.since) < (opts.sustain or 15) then
			return prev
		end
	end
	g.since = nil
	return cand
end

-- ============ options registry ============
-- Settings renders; owners register. Each feature window owns its
-- own options-page controls — the get/set logic (and whatever
-- repaint side-effects a toggle needs) lives with the feature, not
-- hard-coded in Settings.lua. Registration order doesn't matter;
-- `order` and `col` place rows deterministically.
--
-- def = {
--   label    — row label (plain text, no L-key needed)
--   kind     — "bool" | "cycle" | "num" | "action"
--   col      — 1 = left column, 2 = right (default 1)
--   order    — row order within the column (default 99)
--   get/set  — bool+cycle+num: current value / commit handler
--              (num's get returns the DISPLAY number — the owner
--              owns unit conversion and clamping in set)
--   domain/display — cycle: value list + per-value display map
--   text/run — action: button label + click handler
--   w        — control width override
-- }
local O = { pages = {}, tabs = {}, tabOrder = {} }
GM.Options = O
local tuning = {}

local function Finite(n)
	return type(n) == "number" and n > -math.huge and n < math.huge
end

function O.RegisterTuning(ownerId, def)
	assert(type(def.key) == "string" and def.key ~= ""
		and type(def.label) == "string" and def.label ~= ""
		and type(def.group) == "string" and def.group ~= ""
		and Finite(def.min) and Finite(def.default) and Finite(def.max)
		and def.min <= def.default and def.default <= def.max,
		"invalid tuning option")
	local prev = tuning[def.key]
	assert(not prev or prev.ownerId == ownerId, "duplicate tuning key: " .. def.key)
	local page = O.pages.tuning
	if not page then page = {} O.pages.tuning = page end
	local index = prev and prev.index or #page + 1
	page[index] = def
	tuning[def.key] = { ownerId = ownerId, index = index, def = def }
end

function O.TuningValue(key)
	local def = assert(tuning[key], "unknown tuning key: " .. key).def
	local value = M.Pref("tuning." .. key)
	if Finite(value) and value >= def.min and value <= def.max then return value end
	return def.default
end

function O.SetTuningValue(key, value)
	local def = assert(tuning[key], "unknown tuning key: " .. key).def
	if Finite(value) then
		M.SetPref("tuning." .. key, math.max(def.min, math.min(def.max, value)))
	end
end

function O.Register(page, def)
	assert(def and def.label and def.kind,
		"GM.Options.Register needs { label, kind }")
	local p = GM.Options.pages[page]
	if not p then p = {} GM.Options.pages[page] = p end
	def._seq = #p + 1
	p[#p + 1] = def
end
function GM.Options.For(page)
	return GM.Options.pages[page] or {}
end
function GM.Options.RegisterTab(key, def)
	assert(type(key) == "string" and key ~= "" and type(def) == "table",
		"GM.Options.RegisterTab needs (key, def)")
	local prev = GM.Options.tabs[key]
	if not prev then
		GM.Options.tabOrder[#GM.Options.tabOrder + 1] = key
		def._seq = #GM.Options.tabOrder
	else
		def._seq = prev._seq
	end
	def.key = key
	GM.Options.tabs[key] = def
end
function GM.Options.Tabs()
	local out = {}
	for _, key in ipairs(GM.Options.tabOrder) do
		out[#out + 1] = GM.Options.tabs[key]
	end
	sort(out, function(a, b)
		local oa, ob = a.order or 99, b.order or 99
		if oa ~= ob then return oa < ob end
		return (a._seq or 0) < (b._seq or 0)
	end)
	return out
end
function O.RegisterModuleOption(o)
	if o.kind == "tab" then
		O.RegisterTab(o.key, o.def)
	elseif o.kind == "tuning" then
		O.RegisterTuning(o.id, o.def)
	else
		O.Register(o.page, o.def)
	end
end
if GM.Module and GM.Module.AttachHost then
	GM.Module.AttachHost("options", O.RegisterModuleOption)
end
