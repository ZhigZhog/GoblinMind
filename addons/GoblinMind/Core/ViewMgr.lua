local _, GM = ...

-- ================================================================
-- ViewMgr.lua — GM.View, the singleton view registry and window
-- manager. Every window registers once (at file end, before any
-- use); all showing/hiding/coalescing/event-plumbing routes here.
--
--   Register(key, def) — def:
--     Show(), Hide(), Toggle(), Refresh()   the view's entry points
--     Prepare()                            optional model updates before Data
--     IsShown()                             optional; needed for
--                                           View.IsShown
--     class:
--       "exclusive"  (default) — one-at-a-time set; Switch hides it
--       "peer"       — keeps sibling peers open; hidden only when
--                    Switch targets a non-peer (auctions, crafting,
--                    destroy, vendor)
--       "contextual" — takeover/session windows bound to a native
--                    frame (ah, bank, gbank, mail, sniper, tasks);
--                    Switch never touches them
--       "mode"       — tab keys that flip a window's mode rather
--                    than open a window (dash/plan on the planner);
--                    Switch disturbs nothing for these
--
--   Switch(key)   tab-strip navigation — the exclusivity logic that
--                 used to live as Dashboard.Switch's hardcoded hide
--                 lists
--   Show/Hide/Toggle(key)   routed by registry, nil-safe
--   IsShown(key)
--   Coalesced(key, fn, delay)   one pending refresh per view —
--                 replaces each file's hand-rolled evPending block
--   On(key, event, fn) / Off(key, event)   shared event dispatch —
--                 one frame for all view event plumbing instead of
--                 a hidden frame per window
--
-- Views still own their frames, their Build, and their state table.
-- The registry owns LIFECYCLE: who is open, what a tab switch
-- disturbs, and how event storms collapse into one refresh.
-- ================================================================

GM.View = {}
local V = GM.View

local T = GM.Time

local views = {}

-- forward decl: def.events closures call Paint at event time
local Paint

-- ============ registration ============

function V.Register(key, def)
	assert(type(key) == "string" and type(def) == "table")
	def.key = key
	def.class = def.class or "exclusive"
	views[key] = def
	-- def.events: events that mean "repaint when shown". Any firing
	-- schedules a coalesced Refresh — the pure plumbing case needs
	-- no per-file event frame at all
	if def.events and def.Refresh then
		for _, ev in ipairs(def.events) do
			V.On(key, ev, function()
				if not def.IsShown or def.IsShown() then
					V.Coalesced(key, function()
						if not def.IsShown or def.IsShown() then Paint(def) end
					end, def.evDelay)
				end
			end)
		end
	end
end

function V.Def(key)
	return views[key]
end

function V.Keys()
	local out = {}
	for k in pairs(views) do out[#out + 1] = k end
	return out
end

-- ============ lifecycle ============

function V.Show(key)
	local d = views[key]
	if d and d.Show then d.Show() end
end

function V.Hide(key)
	local d = views[key]
	if d and d.Hide then d.Hide() end
end

function V.Toggle(key)
	local d = views[key]
	if d then
		if d.Toggle then d.Toggle()
		elseif d.Show then d.Show() end
	end
end

function V.IsShown(key)
	local d = views[key]
	return d and d.IsShown and d.IsShown() or false
end

-- compute the view-model once (if the view declares Data) and hand
-- it to the painter — the single point where a view-model cache or
-- diffing could land later
function Paint(d)
	if d.Prepare then d.Prepare() end
	if d.Data then d.Refresh(d.Data())
	else d.Refresh() end
end

-- a refresh only if the window's visible — the guard every event
-- handler wants. Views whose IsShown isn't registered always pass.
function V.Refresh(key)
	local d = views[key]
	if d and d.Refresh and (not d.IsShown or d.IsShown()) then
		Paint(d)
	end
end

-- ============ tab switching ============
-- the semantics that were Dashboard.Switch:
--   mode target   → call its Show, disturb nothing
--   peer target   → hide every non-peer, keep peers open
--   other target  → hide peers AND the exclusive set
-- contextual views and mode defs are never hidden here

function V.Switch(key)
	local target = views[key]
	if not target then return end
	if target.class == "mode" then
		if target.Show then target.Show() end
		return
	end
	-- only exclusive and peer defs participate in switch-hiding —
	-- every other class (mode, contextual, pinned, anything added
	-- later) is left alone
	for k, d in pairs(views) do
		if k ~= key and d.Hide then
			if d.class == "exclusive" then
				d.Hide()
			elseif d.class == "peer" and target.class ~= "peer" then
				d.Hide()
			end
		end
	end
	if target.Show then target.Show() end
end

-- ============ refresh coalescing ============
-- the "if shown and not already pending, repaint on a 0.2s beat"
-- pattern — event storms collapse into one repaint per view

function V.Coalesced(key, fn, delay)
	T.Coalesced("view:" .. key, delay or 0.2, fn)
end

-- ============ shared event dispatch ============
-- one hidden frame for all view event plumbing; handlers keyed
-- per view so Off(key, event) never starves another window

local evFrame, subs
local function EnsureEv()
	if evFrame then return end
	evFrame = CreateFrame("Frame")
	subs = {}
	evFrame:SetScript("OnEvent", function(_, event, ...)
		local handlers = subs and subs[event]
		if not handlers then return end
		for _, fn in pairs(handlers) do
			fn(event, ...)
		end
	end)
end

function V.On(key, event, fn)
	EnsureEv()
	local h = subs[event]
	if not h then h = {} subs[event] = h end
	h[key] = fn
	pcall(evFrame.RegisterEvent, evFrame, event)
end

function V.Off(key, event)
	if subs and subs[event] then subs[event][key] = nil end
end

-- ================================================================
-- GM.Module — module registration contract built on GM.View.
--
-- Packages register views, tabs, slash commands, options, tooltip
-- providers, locale strings, and init hooks through one entry point:
--   GM.Module.Register({
--     apiVersion = 1, -- required for companions; built-ins may omit it
--     id = "ah", label = "AUCTIONS", short = "AUCT", hint = "...",
--     icon = nil, order = 90, tab = nil, -- tab=false suppresses tab
--     class = "exclusive",               -- ViewMgr class
--     view = { Show=..., Hide=..., Toggle=..., Refresh=..., IsShown=... },
--     commands = { { names, fn, opts }, ... },
--     options = { page = "general", fields = { ... } },
--     tooltips = providerFn,             -- fn(builder, itemID, stack)
--     locale = { ["key"] = "text", ... },
--     init = fn,
--   })
--
-- Extension hosts (cmd, options, tooltips, locale, init) attach via
-- GM.Module.AttachHost(kind, handler). Any registration arriving
-- before its host attaches queues per-kind and replays in order.
-- ================================================================

GM.Module = { API_VERSION = 1 }
local M = GM.Module
local L = GM.L or function(s) return s end

M._PublicV1 = {
	functions = {
		"Module.Register", "View.Switch", "Options.TuningValue",
		"L", "Print", "Widgets.Window", "Widgets.FieldLabel",
	},
	values = { "Module.API_VERSION" },
	spec = {
		"apiVersion", "id", "label", "short", "hint", "icon", "order", "tab",
		"class", "view", "commands", "options", "tooltips", "locale", "localeId", "init",
	},
}

local modules = {}
local modOrder = {}
local modSeq = 0
local tabRev = 0
local hosts = {}
local pending = {}
local draining = {}

local function DispatchHost(kind, item)
	local h = hosts[kind]
	local q = pending[kind]
	if h and not draining[kind] and (not q or #q == 0) then
		h(item)
	else
		if not q then
			q = {}
			pending[kind] = q
		end
		q[#q + 1] = item
	end
end

local function StripGoblinPrefix(name)
	if type(name) ~= "string" then return name end
	local stripped = name:gsub("^/?[Gg][Oo][Bb][Ll][Ii][Nn]%s+", "")
	return stripped
end

local function NormalizeCmdNames(names)
	if type(names) == "table" then
		local out = {}
		for i, n in ipairs(names) do
			out[i] = StripGoblinPrefix(n)
		end
		return out
	end
	return StripGoblinPrefix(names)
end

function M.AttachHost(kind, fn)
	assert(type(kind) == "string" and type(fn) == "function",
		"GM.Module.AttachHost needs (kind, fn)")
	hosts[kind] = fn
	if draining[kind] then return end
	local q = pending[kind]
	if not q or #q == 0 then
		pending[kind] = nil
		return
	end
	draining[kind] = true
	while q and #q > 0 do
		local item = table.remove(q, 1)
		local ok, err = pcall(hosts[kind], item)
		if not ok then
			if #q == 0 then pending[kind] = nil end
			draining[kind] = nil
			error(err, 0)
		end
		q = pending[kind]
	end
	pending[kind] = nil
	draining[kind] = nil
end

function M.PendingCount(kind)
	local q = pending[kind]
	return q and #q or 0
end

function M.Register(spec)
	assert(type(spec) == "table" and type(spec.id) == "string" and spec.id ~= "",
		"GM.Module.Register needs { id = string }")
	local id = spec.id
	local version = spec.apiVersion
	if version ~= nil and version ~= M.API_VERSION then
		if GM.Print then
			local msg = string.format(L("Module %s requires API version %s; GoblinMind supports %d. Registration refused."),
				id, tostring(version), M.API_VERSION)
			GM.Print(GM.CC("warn") .. msg .. "|r")
		end
		return nil, "api_version_mismatch"
	end
	local prev = modules[id]
	if not prev then
		modSeq = modSeq + 1
		modOrder[#modOrder + 1] = id
		spec._seq = modSeq
	else
		spec._seq = prev._seq
	end
	modules[id] = spec
	if spec.label and spec.tab ~= false then
		tabRev = tabRev + 1
	end

	if type(spec.view) == "table" then
		local vdef = {}
		for k, v in pairs(spec.view) do vdef[k] = v end
		if spec.class then vdef.class = spec.class end
		V.Register(id, vdef)
	end

	if type(spec.commands) == "table" then
		for _, c in ipairs(spec.commands) do
			if type(c) == "table" and c[1] and type(c[2]) == "function" then
				DispatchHost("cmd", {
					id = id,
					names = NormalizeCmdNames(c[1]),
					fn = c[2],
					opts = c[3],
				})
			end
		end
	end

	if type(spec.options) == "table" then
		local page = spec.options.page or "general"
		local fields = spec.options.fields or spec.options
		for _, f in ipairs(fields) do
			if type(f) == "table" and f.label and f.kind then
				DispatchHost("options", {
					id = id,
					page = f.page or page,
					def = f,
				})
			end
		end
		if type(spec.options.tuning) == "table" then
			for _, def in ipairs(spec.options.tuning) do
				DispatchHost("options", { id = id, kind = "tuning", def = def })
			end
		end
		if type(spec.options.tab) == "table" and spec.options.tab.key then
			DispatchHost("options", {
				id = id,
				kind = "tab",
				key = spec.options.tab.key,
				def = spec.options.tab,
			})
		end
		if type(spec.options.tabs) == "table" then
			for _, t in ipairs(spec.options.tabs) do
				if type(t) == "table" and t.key then
					DispatchHost("options", {
						id = id,
						kind = "tab",
						key = t.key,
						def = t,
					})
				end
			end
		end
	end

	if type(spec.tooltips) == "function" then
		DispatchHost("tooltips", { id = id, fn = spec.tooltips })
	elseif type(spec.tooltips) == "table" then
		for i, fn in ipairs(spec.tooltips) do
			if type(fn) == "function" then
				DispatchHost("tooltips", { id = id, slot = i, fn = fn })
			end
		end
		if type(spec.tooltips.sections) == "table" then
			for _, sec in ipairs(spec.tooltips.sections) do
				if type(sec) == "table" then
					DispatchHost("tooltips", { id = id, kind = "section", def = sec })
				end
			end
		end
		if type(spec.tooltips.entries) == "table" then
			for _, ent in ipairs(spec.tooltips.entries) do
				if type(ent) == "table" then
					DispatchHost("tooltips", { id = id, kind = "entry", def = ent })
				end
			end
		end
		if type(spec.tooltips.providers) == "table" then
			for i, fn in ipairs(spec.tooltips.providers) do
				if type(fn) == "function" then
					DispatchHost("tooltips", { id = id, slot = i, fn = fn })
				end
			end
		end
	end

	if type(spec.locale) == "table" then
		DispatchHost("locale", {
			id = id,
			strings = spec.locale,
			locale = spec.localeId or "enUS",
		})
	end

	if type(spec.init) == "function" then
		DispatchHost("init", { id = id, fn = spec.init })
	end

	return spec
end

function M.Get(id)
	return modules[id]
end

function M.List()
	local out = {}
	for i, id in ipairs(modOrder) do out[i] = id end
	return out
end

function M.TabRev()
	return tabRev
end

function M.Tabs()
	local out = {}
	for _, id in ipairs(modOrder) do
		local s = modules[id]
		if s and s.label and s.tab ~= false then
			out[#out + 1] = {
				key = id,
				id = id,
				label = s.label,
				short = s.short or s.label,
				hint = s.hint,
				icon = s.icon,
				order = s.order or (100 + (s._seq or 0)),
				_seq = s._seq or 0,
			}
		end
	end
	table.sort(out, function(a, b)
		if a.order ~= b.order then return a.order < b.order end
		return a._seq < b._seq
	end)
	return out
end

-- Auto-attach hosts that loaded earlier in the .toc; hosts loading
-- later (Tooltip.lua, Core ADDON_LOADED init) call AttachHost themselves.
if GM.Cmd then
	M.AttachHost("cmd", function(c) GM.Cmd(c.names, c.fn, c.opts) end)
end
if GM.Options and GM.Options.RegisterModuleOption then
	M.AttachHost("options", GM.Options.RegisterModuleOption)
end
if GM.RegisterLocale then
	M.AttachHost("locale", function(l) GM.RegisterLocale(l.strings, l.locale, l.id) end)
end
if GM.Tooltip and GM.Tooltip.RegisterProvider then
	M.AttachHost("tooltips", function(t)
		if t.kind == "section" and GM.Tooltip.RegisterSection then
			GM.Tooltip.RegisterSection(t.def)
		elseif t.kind == "entry" and GM.Tooltip.RegisterEntry then
			GM.Tooltip.RegisterEntry(t.def)
		elseif t.fn then
			GM.Tooltip.RegisterProvider(t.id, t.fn, t.slot)
		end
	end)
end
