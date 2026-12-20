local addonName, GM = ...
local L = GM.L or function(s) return s end
-- expose the namespace for /run and external tooling — without this
-- every file-local GM is invisible to the console
GoblinMind = GM

local DEFAULTS = {
	riskBudget = 0.40,      -- max fraction of gold a plan may commit
	minProfitMargin = 0.10, -- stop buying when (p50*0.95 - ask)/ask < this
	maxDaysToClear = 7,     -- warn past this holding period
	dataMaxAge = 7200,      -- seconds before tooltip flags data stale
	minimapAngle = -0.785,  -- button sits bottom-left of the minimap ring
	minimapHide = false,
	resetStaleDays = 3,     -- reset with no sale this long = stale thesis
	resetDefendPct = 0.02,  -- supply this far under the reset price = defend
}

local function ApplyDefaults(dst, src)
	for k, v in pairs(src) do
		if dst[k] == nil then dst[k] = v end
	end
end

local blockedSeen = {}
GM.frame = CreateFrame("Frame")
pcall(GM.frame.RegisterEvent, GM.frame, "ADDON_LOADED")
pcall(GM.frame.RegisterEvent, GM.frame, "PLAYER_LOGIN")
pcall(GM.frame.RegisterEvent, GM.frame, "ADDON_ACTION_FORBIDDEN")
pcall(GM.frame.RegisterEvent, GM.frame, "ADDON_ACTION_BLOCKED")
GM.frame:SetScript("OnEvent", function(_, event, arg1, arg2)
	if event == "ADDON_LOADED" and arg1 == addonName then
		GoblinMindSettings = GoblinMindSettings or {}
		ApplyDefaults(GoblinMindSettings, DEFAULTS)
		GM.db = GoblinMindSettings
		GoblinMindPrices = GoblinMindPrices or { customSources = {} }
		-- GoblinMindDB freezes at load: its emit age only measures
		-- watcher liveness AT LOGIN — capture it now so the bug
		-- reporter doesn't flag a 2h-old session as "no app running"
		GM.emitAgeAtLogin = GM.EmitAge and GM.EmitAge() or nil
		if GM.Ledger then GM.Ledger.Init() end
		if GM.Groups then GM.Groups.Init() end
		if GM.History then GM.History.Init() end
		if GM.Crafting then GM.Crafting.Init() end
		if GM.Budget then GM.Budget.Init() end
		if GM.Module and GM.Module.AttachHost then
			GM.Module.AttachHost("init", function(m)
				local ok, err = pcall(m.fn)
				if not ok and GM.Print then
					GM.Print(GM.CC("err") .. "module init failed ("
						.. tostring(m.id) .. "): " .. tostring(err) .. "|r")
				end
			end)
		end
		GM.frame:UnregisterEvent("ADDON_LOADED")
	elseif event == "PLAYER_LOGIN" then
		GM.MigrateCharKeys()
		if GM.MinimapInit then pcall(GM.MinimapInit) end
		if GM.TickerInit then pcall(GM.TickerInit) end
		-- pre-build the plan window: its ~100 widgets cost real time,
		-- and paying that at first AH open reads as a multi-second
		-- stall. Build hides the frame — visibility follows the AH.
		if GM.PlanQueue and GM.PlanQueue.Prewarm then pcall(GM.PlanQueue.Prewarm) end
		-- gather window rides the same contract — build + first
		-- paint at login, streaming warm chunked over idle ticks
		if GM.GatherUI and GM.GatherUI.Prewarm then pcall(GM.GatherUI.Prewarm) end
		-- a first-load dead font (FONT_MED blanks until /reload) gets a
		-- second shot after Prewarm once the client is fully up
		if GM.FixupFonts then GM.Time.After(1, GM.FixupFonts) end
		GM.Print("loaded — /goblin for the plan window")
	elseif event == "ADDON_ACTION_FORBIDDEN"
		or event == "ADDON_ACTION_BLOCKED" then
		-- the generic toast hides which addon erred and what it
		-- tried — the event args name both (addon, protected fn).
		-- print-once per offender: a blocked coroutine pump can
		-- fire every tick, and each print also eats a slot in the
		-- bug-report log ring
		local key = event .. "|" .. tostring(arg1)
			.. "|" .. tostring(arg2)
		local n = (blockedSeen[key] or 0) + 1
		blockedSeen[key] = n
		if n == 1 then
			GM.Print(GM.CC("err") .. event .. ": " .. tostring(arg1)
				.. " tried " .. tostring(arg2) .. "|r")
		elseif n == 11 then
			GM.Print(GM.CC("err") .. event .. ": " .. tostring(arg1)
				.. " tried " .. tostring(arg2)
				.. " — still firing, repeats suppressed|r")
		end
	end
end)

GM.log = {}
function GM.Print(...)
	print(GM.CC("accent") .. "GoblinMind|r:", ...)
	-- color-stripped ring buffer — /goblin bug packs the tail into
	-- the report so a stranger sees what the addon just did
	local parts = {}
	for i = 1, select("#", ...) do parts[i] = tostring(select(i, ...)) end
	local line = table.concat(parts, " ")
		:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "")
	GM.log[#GM.log + 1] = line
	if #GM.log > 40 then table.remove(GM.log, 1) end
	-- debug probes opt into a bigger sink — craftdebug/craftprobe
	-- flush it into SV so /reload writes the full output to disk
	if GM.dbgCap then GM.dbgCap[#GM.dbgCap + 1] = line end
end

-- ReloadUI() is hardware-gated on some clients — a blocked call
-- toasts "Interface action failed because of an AddOn". pcall it
-- and fall back to a chat hint instead.
function GM.ReloadUI()
	local ok = pcall(ReloadUI)
	if not ok then
		GM.Print("reload blocked — type " ..
			GM.CC("accent") .. "/reload|r")
	end
	return ok
end

-- Item-arg parse shared by price/inv: accepts real chat links
-- (|cnQ|Hitem:…h[Name]|h|r on Forever), typed [names], i:id, bare ids.
-- Returns (itemID|nil, remainder-of-input).
local function ParseItemRef(sub)
	local pid, xpr
	pid = tonumber(sub:match("^|c[^|]*|Hitem:(%d+)"))
		or tonumber(sub:match("^|Hitem:(%d+)"))
	if pid then
		local _, e = sub:find("%b[]")
		xpr = e and strtrim((sub:sub(e + 1):gsub("^|?h?|?r?", ""))) or ""
	elseif sub:sub(1, 1) == "[" then
		local name, rest = sub:match("^%[(.-)%]%s*(.*)$")
		local info = C_Item and C_Item.GetItemInfo or GetItemInfo
		local link = name and info and select(2, info(name))
		pid = GM.LinkID(link)
		xpr = strtrim(rest or "")
	else
		local arg
		arg, xpr = sub:match("^(%S+)%s*(.*)$")
		if arg then
			pid = GM.LinkID(arg)
				or tonumber(arg:match("i:(%d+)")) or tonumber(arg)
		end
	end
	return pid, strtrim(xpr or "")
end

SLASH_GOBLINMIND1 = "/goblinmind"
SLASH_GOBLINMIND2 = "/goblin"
SLASH_GOBLINMIND3 = "/gm"

-- /goblin command registry — every command is one ordered entry;
-- ============ slash command API ============
-- GM.Cmd(names, fn, opts) registers a command — opts.prefix
-- (positional bool still accepted), opts.help. GM.CmdRun(msg) is
-- the single execution path: slash handlers, UI buttons, anything
-- can route through it. Match = longest registered name wins, so
-- declaration order can NEVER shadow ("gather" can't eat
-- "gatherreset", "ledger" can't eat "ledger "). Handlers receive
-- (arg, msg): arg = trimmed text after the command name.
GM.CMDS = {}
function GM.Cmd(names, fn, opts)
	if type(names) ~= "table" then names = { names } end
	if type(opts) ~= "table" then opts = { prefix = opts and true or false } end
	for _, n in ipairs(names) do
		GM.CMDS[#GM.CMDS + 1] = {
			n = n, fn = fn,
			p = opts.prefix, h = opts.help, o = opts.order,
		}
	end
end
local Cmd = GM.Cmd
if GM.Module and GM.Module.AttachHost then
	GM.Module.AttachHost("cmd", function(c) GM.Cmd(c.names, c.fn, c.opts) end)
end

local function CmdMatch(c, low)
	if low == c.n then return true end
	if not c.p or low:sub(1, #c.n) ~= c.n then return end
	-- word boundary required unless the name itself ends in one —
	-- a prefix can't shadow a longer command's first chars either
	local nx = low:sub(#c.n + 1, #c.n + 1)
	return c.n:sub(-1) == " " or nx == "" or nx == " "
end

function GM.CmdRun(msg)
	msg = strtrim(tostring(msg or ""))
	local low = strlower(msg)
	local best
	for _, c in ipairs(GM.CMDS) do
		if CmdMatch(c, low) and (not best or #c.n > #best.n
			or (#c.n == #best.n and best.p and not c.p)) then
			best = c
		end
	end
	if best then
		return best.fn(strtrim(msg:sub(#best.n + 1)), msg)
	end
	-- fallback: an item link / id targets it, else the queue opens
	local id = GM.LinkID(msg) or tonumber(msg)
	if id then
		return GM.TargetItem(id, msg)
	end
	return GM.PlanQueue.Toggle()
end

-- Canonical /goblin help order (pre-module-migration sequence).
-- Unknown commands append after these in registration order.
local CMD_ORDER_LIST = {
	"plan", "bug", "status", "lkeys", "lstrict", "meshprobe", "backend",
	"onboard", "import", "fontdump", "api", "options", "minimap",
	"groups", "ops", "operations", "crafts", "craftdebug", "craftpurge",
	"craftprobe", "codprobe", "help", "?", "orders", "writs", "writ",
	"board ", "deprobe", "perf", "tsclose", "crafttrace", "owndump",
	"ahfaction", "void", "cancelprobe", "fontcheck", "warehouse",
	"warehouse", "bankdebug", "destroy", "xscan", "arb", "destroydemo",
	"sett", "options", "ledger", "overview", "ah", "auctions",
	"myauctions", "dash", "home", "budget", "vendor", "bank", "gbank",
	"mail", "snip", "intel", "tasks", "uidump", "ahdump", "bags", "inv",
	"ledger ", "price", "autoscan", "autosc", "reset", "ladder",
	"reset dump", "mapdebug", "mmdebug", "hud", "gatherhud",
	"gatherreset", "farmreset", "gatherimport", "glimport", "gatherlog",
	"farmlog", "gatherdebug", "navdebug", "gather", "farm", "audit",
	"ticker", "tape",
}
local CMD_RANKS = {}
for i, name in ipairs(CMD_ORDER_LIST) do
	local r = CMD_RANKS[name]
	if not r then r = {} CMD_RANKS[name] = r end
	r[#r + 1] = i
end

function GM.CmdList()
	local ranked = {}
	local seen = {}
	for i, c in ipairs(GM.CMDS) do
		local k = (seen[c.n] or 0) + 1
		seen[c.n] = k
		local ranks = CMD_RANKS[c.n]
		local ord = c.o or (ranks and ranks[k]) or (10000 + i)
		ranked[i] = { c = c, o = ord, i = i }
	end
	table.sort(ranked, function(a, b)
		if a.o ~= b.o then return a.o < b.o end
		return a.i < b.i
	end)
	local t = {}
	for i, r in ipairs(ranked) do
		local c = r.c
		t[i] = c.n .. (c.h and (" — " .. c.h) or "")
	end
	return t
end

-- dump the raw GetItemInfo fields DisenchantDrops gates on, plus its
-- result — isolates client return-shape quirks vs table bugs
local function PrintDeprobeInfo(id, ...)
	local n, _, q, il, _, _, _, _, eq, _, _, cid = ...
	GM.Print(format("deprobe %d: name=%s q=%s ilvl=%s equipLoc=%s classID=%s (ret=%d)",
		id, tostring(n), tostring(q), tostring(il), tostring(eq), tostring(cid), select("#", ...)))
end

local function CmdDeprobe(arg)
	local id = tonumber(arg:match("(%d+)"))
	if not id then
		if GameTooltip then
			local _, link = GameTooltip:GetItem()
			id = GM.LinkID(link)
		end
		id = id or GM.lastTooltipItemID
	end
	if not id then GM.Print("usage: /goblin deprobe [itemID] (or hover an item)") return end
	local info = C_Item and C_Item.GetItemInfo or GetItemInfo
	if info then PrintDeprobeInfo(id, info(id)) else PrintDeprobeInfo(id) end
	local qfn = C_Item and C_Item.GetItemQualityByID
	local lfn = C_Item and C_Item.GetDetailedItemLevelInfo
	local tfn = C_Item and C_Item.GetItemInventoryTypeByID
	local efn = _G.IsEquippableItem
	GM.Print(format("  alt: qByID=%s dlv=%s invType=%s equippable=%s",
		tostring(qfn and qfn(id)), tostring(lfn and lfn(id)),
		tostring(tfn and tfn(id)), tostring(efn and efn(id))))
	for i = 2, min(6, GameTooltip:NumLines() or 0) do
		local fs = _G["GameTooltipTextLeft" .. i]
		local s = fs and fs:GetText()
		if s and s ~= "" and not s:find("Soldier") then
			GM.Print(format("  tipL%d: %s", i, s:sub(1, 40)))
		end
	end
	local d = GM.Destroying and GM.Destroying.DisenchantDrops
	local drops = d and d(id)
	if drops then
		for _, r in ipairs(drops) do
			GM.Print(format("  %s x%d-%d ~%d%%", GM.ItemNameOr(r.id),
				r.lo, r.hi, r.pct))
		end
	else
		GM.Print("  DisenchantDrops = nil")
	end
end

-- 8s activity sample — every suspect path counters at ~0 means the
-- degradation lives outside our handlers entirely
local function CmdPerf()
	local dur = 8
	local c, iw = GM.Crafting, GM.itemWatch
	local g, inv = GM.Gathering, GM.Inventory
	local t0 = {
		scans = c and c._scans or 0,
		reqs = iw and iw.reqs or 0,
		bursts = iw and iw.bursts or 0,
		ievts = iw and iw.evts or 0,
		ticks = g and g._ticks or 0,
		shown = g and g._shownTicks or 0,
		terrs = g and g._tickErrs or 0,
		cost = g and g._costMs or 0,
		pqr = GM.PlanQueue and GM.PlanQueue._refreshes or 0,
		cur = GM.CraftingUI and GM.CraftingUI._refreshes or 0,
		snaps = inv and inv._snaps or 0,
		inbox = inv and inv._inboxScans or 0,
		gb = inv and inv._gbScans or 0,
		lcalls = c and c._listCalls or 0,
		lms = c and c._listMs or 0,
		after = GM._afterCalls or 0,
		ff = GM._ffRuns or 0,
		ev = c and c._ev and {} or nil,
	}
	if t0.ev then for k, v in pairs(c._ev) do t0.ev[k] = v end end
	GM.Print("perf — sampling " .. dur .. "s…")
	GM.Time.After(dur, function()
		local function rate(n) return format("%.1f/s", (n or 0) / dur) end
		local fps = GetFramerate and GetFramerate() or -1
		local tk = (g._ticks or 0) - t0.ticks
		GM.Print(format(
			"perf fps=%.0f: tt-ticks %s (shown %s · %.1fms/s · errs %s) · scans %s · item-reqs %s · info-bursts %s",
			fps,
			rate(tk),
			rate((g._shownTicks or 0) - t0.shown),
			((g._costMs or 0) - t0.cost) / dur,
			rate((g._tickErrs or 0) - t0.terrs),
			rate((c._scans or 0) - t0.scans),
			rate((iw.reqs or 0) - t0.reqs),
			rate((iw.bursts or 0) - t0.bursts)))
		GM.Print(format(
			"  PQ.refresh %s · CU.refresh %s · snaps %s · inbox %s · gbank %s · after %s · fixup %s · C.List %s (%.0fms/s)",
			rate((GM.PlanQueue._refreshes or 0) - t0.pqr),
			rate((GM.CraftingUI._refreshes or 0) - t0.cur),
			rate((inv._snaps or 0) - t0.snaps),
			rate((inv._inboxScans or 0) - t0.inbox),
			rate((inv._gbScans or 0) - t0.gb),
			rate((GM._afterCalls or 0) - t0.after),
			rate((GM._ffRuns or 0) - t0.ff),
			rate((c._listCalls or 0) - t0.lcalls),
			((c._listMs or 0) - t0.lms) / dur))
		if t0.ev then
			local rows = {}
			for k, v in pairs(c._ev or {}) do
				local d = v - (t0.ev[k] or 0)
				if d > 0 then rows[#rows + 1] = { n = d, k = k } end
			end
			table.sort(rows, function(a, b) return a.n > b.n end)
			for i = 1, math.min(6, #rows) do
				GM.Print(format("  ev %s ×%d (%s)",
					rows[i].k, rows[i].n, rate(rows[i].n)))
			end
		end
		-- frame-tree walk: shown frames carrying an OnUpdate script
		-- are the only per-frame script cost in the game — a stray
		-- shown frame (parked, leaked) shows up by name. Every
		-- per-frame call is pcalled — one oddball frame must not
		-- silence the whole walk
		-- frame-tree walk, breadth-first (no depth cap): count every
		-- live frame, and attribute each SHOWN frame with an OnUpdate
		-- script to its top-level ancestor — anonymous frame leaks
		-- still identify their owner by parent name
		local groups, seen, locked = {}, 0, 0
		local q, qi = { UIParent }, 1
		while qi <= #q and seen < 200000 do
			local fr = q[qi]; qi = qi + 1
			seen = seen + 1
			-- the ENTIRE probe must live inside one pcall: this
			-- client returns SECRET booleans/strings from
			-- IsShown/GetName on protected frames, and testing one
			-- outside the pcall throws in tainted context
			local okP = pcall(function()
				if not fr:IsShown() then return end
				if not fr:GetScript("OnUpdate") then return end
				local top, guard = fr, 0
				while guard < 12 do
					guard = guard + 1
					local p = top:GetParent()
					if not p or p == UIParent then break end
					top = p
				end
				local nm = top:GetName()
				if nm == nil then nm = "?" end
				groups[nm] = (groups[nm] or 0) + 1
			end)
			if not okP then locked = locked + 1 end
			local okK, kids = pcall(function()
				return { fr:GetChildren() } end)
			if okK and kids then
				for _, kid in ipairs(kids) do
					q[#q + 1] = kid
				end
			end
		end
		local rows = {}
		for nm, n in pairs(groups) do
			rows[#rows + 1] = { n = n, k = nm }
		end
		table.sort(rows, function(a, b) return a.n > b.n end)
		local nupd = 0
		for _, r in ipairs(rows) do nupd = nupd + r.n end
		GM.Print(format("  frames=%d  onupdate-shown=%d  locked=%d:",
			seen, nupd, locked))
		for i = 1, math.min(8, #rows) do
			GM.Print(format("    %s ×%d", rows[i].k, rows[i].n))
		end
		-- GameTooltip fontstring pool: each AddLine pools a
		-- GameTooltipTextLeftN fontstring forever — a runaway pool
		-- means the re-inject path has been growing it
		local tln = 0
		while _G["GameTooltipTextLeft" .. (tln + 1)] do
			tln = tln + 1
			if tln > 20000 then break end
		end
		local nl = 0
		pcall(function() nl = GameTooltip:NumLines() end)
		GM.Print(format("  tooltip-lines pooled=%d current=%d",
			tln, nl or -1))
		-- Lua heap + per-addon attribution: GC pressure is the other
		-- silent fps killer, and 727MB doesn't explain itself
		-- without knowing whose it is
		GM.Print(format("  lua-mem %.1fMB",
			(collectgarbage("count") or 0) / 1024))
		if GetNumAddOns and GetAddOnInfo
			and GetAddOnMemoryUsage then
			pcall(function()
				if UpdateAddOnMemoryUsage then
					UpdateAddOnMemoryUsage()
				end
				local am = {}
				for i = 1, GetNumAddOns() do
					local nm, _, _, en = GetAddOnInfo(i)
					if en ~= false then
						local m = GetAddOnMemoryUsage(nm)
							or 0
						if m > 0 then
							am[#am + 1] = { n = m, k = nm }
						end
					end
				end
				table.sort(am, function(a, b)
					return a.n > b.n end)
				for i = 1, math.min(6, #am) do
					GM.Print(format("    mem %s %.1fMB",
						am[i].k, am[i].n / 1024))
				end
			end)
		end
		local pl = GM.FramePark and GM.FramePark.ParkedList
			and GM.FramePark.ParkedList() or {}
		GM.Print("  parked: "
			.. (#pl > 0 and table.concat(pl, ", ") or "none"))
		GM.Print("  tradeskill line: "
			.. tostring(c and c.lastProf or "closed"))
	end)
end

local function CmdUiDump()
	local function FrameFor(v)
		if type(v) == "table" then return v end
		if type(v) ~= "string" then return nil end
		if _G[v] then return _G[v] end
		if GetFrameHandleFrame then
			local ok, r = pcall(GetFrameHandleFrame, v)
			if ok and r then return r end
		end
	end
	local bad = 0
	for i, v in ipairs(UISpecialFrames or {}) do
		local f = FrameFor(v)
		local ok, shown = pcall(function() return f and f:IsShown() end)
		if not (ok and f) then
			bad = bad + 1
			GM.Print(GM.CC("err") .. format("UISpecialFrames[%d] = %s -> %s",
				i, tostring(v), f and "no IsShown" or "NIL") .. "|r")
		end
	end
	for k in pairs(UIPanelWindows or {}) do
		if not FrameFor(k) then
			bad = bad + 1
			GM.Print(GM.CC("err") .. "UIPanelWindows[" .. tostring(k)
				.. "] -> NIL (no frame)" .. "|r")
		end
	end
	GM.Print(format("uidump: %d special, %d panel entries — %d bad",
		#(UISpecialFrames or {}), (function()
			local n = 0 for _ in pairs(UIPanelWindows or {}) do n = n + 1 end
			return n end)(), bad))
	if bad == 0 then GM.Print("no broken entries — GoblinMind's are all resolvable") end
end

-- per-container dump: settles "is there a carried bag past the
-- computed range?" — FOREVER QUIRK: bank containers DO enumerate
-- items while the bank frame is closed (which is exactly why the
-- carried-boundary probe needs equip-slot ids, not item presence).
local function CmdBags()
	if not (C_Container and C_Container.GetContainerNumSlots) then
		GM.Print("C_Container unavailable on this client")
		return
	end
	local max = GM.CarriedBagMax()
	GM.Print(format("carriedMax=%d (learned=%s) bankOpen=%s",
		max, tostring(GoblinMindSettings
			and GoblinMindSettings.carriedMax),
		tostring(BankFrame and BankFrame:IsShown())))
	for bag = -3, max + 8 do
		local n = C_Container.GetContainerNumSlots(bag) or 0
		if n > 0 then
			local items, first = 0
			for slot = 1, n do
				local info = C_Container.GetContainerItemInfo(
					bag, slot)
				if info and info.itemID then
					items = items + 1
					if not first then first = info.itemID end
				end
			end
			local tag = bag <= max and "carried" or "?"
			if bag < 0 or bag > max then tag = "bank?" end
			GM.Print(format("  bag %d: %d slots, %d items%s — %s",
				bag, n, items,
				first and (" first=i:" .. first) or "", tag))
		end
	end
end

Cmd("plan", function()
	if not GM.lastTooltipItemID then
		GM.Print("hover an item first, then /goblin plan")
		return
	end
	GM.PlanQueue.SetItem(GM.lastTooltipItemID, GM.lastTooltipLink)
	GM.PlanQueue.Show()
end)
Cmd("bug", function()
	if GM.BugReport then GM.BugReport.Show() end
end)
Cmd("status", function()
	if GM.Mesh and GM.Mesh.Status then GM.Mesh.Status() end
end)
-- runtime-registered L keys: L() self-registers misses, so this
-- dumps what extract-lkeys couldn't see — merge into enUS.lua
Cmd("lkeys", function()
	if not (GM.ui and GM.ui.AutoKeys) then return end
	local keys = GM.ui:AutoKeys()
	GM.Print(format("lkeys: %d auto-registered", #keys))
	for _, k in ipairs(keys) do GM.Print("  " .. k) end
end)
Cmd("lstrict", function()
	if not GM.ui then return end
	GM.ui.strictL = not GM.ui.strictL
	GM.Print("lstrict " .. (GM.ui.strictL and "on — new keys warn"
		or "off — new keys register silently"))
end)
-- live mesh verification counters — reset opens a clean window so
-- a two-install test reads only its own traffic
Cmd("meshprobe", function(arg)
	if not (GM.Mesh and GM.Mesh.Probe) then return end
	if strlower(arg or "") == "reset" then
		GM.Mesh.ProbeReset()
		GM.Print(L("meshprobe: counters reset"))
		return
	end
	GM.Mesh.Probe()
end, { prefix = true, help = L("mesh traffic counters (reset)") })
-- onboarding popup doubles as the reconfigure path — a newer staged
-- request overwrites feeds.json (newest wins)
Cmd("backend", function()
	if GM.Onboard then GM.Onboard.Show() end
end)
-- replay first-run: wipe only the wizard's display flags so the next
-- login hits the pristine `not onboarded` branch — book/ledger/
-- groups/backend state all untouched
Cmd("onboard", function()
	if GM.db then
		GM.db.onboarded = nil
		GM.db.obDone = nil
		GM.db.obDismissed = nil
		GM.db.obDbg = nil
	end
	if GM.Onboard then GM.Onboard.Show() end
	GM.Print("onboarding reset — pops at every login until DONE")
end)
Cmd("import", function()
	if GM.Import then GM.Import.Show() end
end)
-- /goblin fontdump — which font each creation path actually resolves
-- to. Text nodes (theme ApplyStyle) vs MakeFontString (ApplyFont
-- probe) should both report a Montserrat path; STANDARD_TEXT_FONT or
-- a client font means that path fell back
Cmd("fontdump", function()
	local function probe(tag, fs)
		local path, size, flags = fs:GetFont()
		GM.Print(tag .. " -> " .. tostring(path) .. " "
			.. tostring(size) .. " " .. tostring(flags))
	end
	local f = CreateFrame("Frame", nil, UIParent)
	probe("MakeFontString", GM.MakeFontString(f, GM.FONT, 11, "text"))
	if GM.ui then
		local fs = f:CreateFontString(nil, "OVERLAY")
		GM.ui:ApplyStyle(fs, "cell")
		probe("ui:Text(cell)", fs)
		GM.ui:ApplyStyle(fs, "value")
		probe("ui:Text(value)", fs)
	end
end)
Cmd("api", function()
	if GM.Onboard then GM.Onboard.Show("api") end
end)
Cmd("options", function()
	if GM.Onboard then GM.Onboard.Show("options") end
end)
Cmd("minimap", function()
	GM.db.minimapHide = not GM.db.minimapHide
	if GM.minimapBtn then GM.minimapBtn:SetShown(not GM.db.minimapHide) end
	GM.Print("minimap button " .. (GM.db.minimapHide and "hidden" or "shown"))
end)
Cmd("craftdebug", function(arg)
	GM.Crafting.Debug(arg)
end, true)
Cmd("craftpurge", function(arg)
	local n = GM.Crafting.PurgeProf(arg)
	GM.Print(n > 0 and ("purged " .. n .. " recipes")
		or "nothing purged — no recipes with that profession")
	GM.View.Refresh("crafting")
end, true)
Cmd("craftprobe", function(arg)
	GM.Crafting.CraftProbe(arg)
end, true)
Cmd("codprobe", function() GM.MailUI.CodProbe() end, true)
Cmd({ "help", "?" }, function()
	GM.Print(table.concat(GM.CmdList(), "  ·  "))
end, { prefix = true, help = "command list" })
Cmd("board ", function(arg)
	local name = arg
	if name ~= "" and GM.Orders then
		local rid = GM.Orders.JoinBoard(name, true)
		GM.Print("joining board '" .. name ..
			"' (" .. rid .. ") — applies after next flush")
	else
		GM.Print("usage: /goblin board <name>")
	end
end, true)
Cmd("deprobe", CmdDeprobe, true)
Cmd("perf", CmdPerf)
-- perf probe: force-close the held-open tradeskill session (Crafting
-- keeps the line alive for queue crafting). If fps recovers
-- immediately after this, the engine is burning frames on the open
-- line — not our Lua.
Cmd("tsclose", function()
	if C_TradeSkillUI and C_TradeSkillUI.CloseTradeSkill then
		local ok, err = pcall(C_TradeSkillUI.CloseTradeSkill)
		GM.Print("tsclose: " .. tostring(ok and "closed" or err))
	else
		GM.Print("tsclose: C_TradeSkillUI.CloseTradeSkill missing")
	end
	GM.Print("watch fps now — /goblin perf to re-sample")
end)
Cmd("crafttrace", function()
	GM.Crafting.trace = not GM.Crafting.trace
	GM.Print("craft trace " .. (GM.Crafting.trace and "ON" or "OFF"))
end, true)
Cmd("owndump", function() GM.Inventory.DumpOwned() end, true)
-- teach the house detector about a custom AH: /goblin ahfaction
-- neutral|faction at the open window stamps this subzone's verdict —
-- learned entries outrank the fac/name/subzone heuristics
Cmd("ahfaction", function(arg)
	local sub = GetSubZoneText and GetSubZoneText()
	if not (GM.AH.open and sub and sub ~= "") then
		GM.Print("open the auction house first")
		return
	end
	local want = arg and arg:lower()
	if want ~= "neutral" and want ~= "faction" then
		GM.Print("usage: /goblin ahfaction neutral|faction"
			.. " — teaching the " .. sub .. " house")
		return
	end
	GM.db.ahHouses = GM.db.ahHouses or {}
	GM.db.ahHouses[sub] = want == "neutral"
	GM.AH.neutralHouse = GM.AH.IsNeutralHouse()
	GM.AH.RestoreBook()
	GM.Print(format("%s house learned as %s", sub,
		GM.AH.neutralHouse and "NEUTRAL" or "faction"))
end, true)
-- ledger repair: /goblin void lists the tail of the transaction
-- stream with indices; /goblin void N voids record N — the row
-- stays in the audit trail marked ·VOID but every sum, stat,
-- envelope, and P&L surface recomputes without it
Cmd("void", function(arg)
	local txs = GM.Ledger.db and GM.Ledger.db.transactions or {}
	local n = tonumber(arg)
	if n then
		local e = GM.Ledger.Void(n)
		if e then
			GM.Print(format("voided #%d: %s %s ×%s%s", n, e.ty or "?",
				e.i and (GM.ItemName(e.i) or e.i) or "-",
				tostring(e.q or "-"),
				e.u and e.q and (" · " .. GM.Money(e.u * e.q)) or ""))
		else
			GM.Print("void: no record at #" .. tostring(n)
				.. " (or already void)")
		end
		return
	end
	GM.Print("largest sells — /goblin void N voids a record:")
	-- suspects surface by size: phantom sells read absurdly large
	-- against real volume (the vanished-lot verdict's whole-ask book)
	local idx = {}
	for i, e in ipairs(txs) do
		if e.ty == "sell" then idx[#idx + 1] = i end
	end
	table.sort(idx, function(a, b)
		return (txs[a].u or 0) * (txs[a].q or 0)
			> (txs[b].u or 0) * (txs[b].q or 0)
	end)
	for k = 1, math.min(12, #idx) do
		local i, e = idx[k], txs[idx[k]]
		GM.Print(format("#%d %s %-9s %s ×%s%s%s", i,
			date("%m-%d %H:%M", e.t or 0), e.ty or "?",
			e.i and (GM.ItemName(e.i) or e.i) or "-",
			tostring(e.q or "-"),
			e.u and e.q and (" · " .. GM.Money(e.u * e.q)) or "",
			e.void and " ·VOID" or ""))
	end
end, true)
Cmd("cancelprobe", function() GM.Inventory.CancelProbe() end, true)
-- font health probe: a dead file reports zero glyph width — catches
-- the first-run stall that blanked FONT_MED labels
Cmd("fontcheck", function()
	for _, pair in ipairs({
		{ "FONT", GM.FONT }, { "MED", GM.FONT_MED },
		{ "BOLD", GM.FONT_BOLD },
	}) do
		local fs = UIParent:CreateFontString(nil, "OVERLAY")
		local ok = fs:SetFont(pair[2], 11, "")
		fs:SetText("probe")
		local w = fs.GetStringWidth and fs:GetStringWidth() or -1
		GM.Print(format("%s set=%s width=%s",
			pair[1], tostring(ok), tostring(w)))
	end
end, true)
Cmd("warehouse", function() GM.Banking.WarehousingScan() end, true)
Cmd("warehouse", function() GM.Banking.WarehousingScan() end, true)
Cmd("bankdebug", function()
	GM.Banking.debug = not GM.Banking.debug
	GM.Print("bank debug " .. (GM.Banking.debug and "ON" or "off"))
end, true)
Cmd("destroydemo", function()
	if GM.Destroying.demo then
		GM.Destroying.demo = nil
		GM.Print("destroy demo data cleared")
		GM.View.Refresh("destroy")
	else
		GM.Destroying.SeedDemo()
		GM.Print("destroy demo data seeded — /goblin destroydemo to clear")
		GM.View.Show("destroy")
	end
end)
Cmd("vendor", function(arg)
	local sub = arg
	if sub:sub(1, 9) == "blacklist" then
		local arg = strtrim(sub:sub(10))
		if arg == "" then
			local n = 0
			for id in pairs(GoblinMindSettings
				and GoblinMindSettings.vendorBlacklist or {}) do
				n = n + 1
				GM.Print("  " .. GM.ItemName(id))
			end
			if n == 0 then GM.Print("vendor blacklist is empty") end
		else
			local pid = ParseItemRef(arg)
			if pid then GM.Vendoring.BlacklistToggle(pid)
			else GM.Print("usage: /goblin vendor blacklist [item|i:id|link]") end
		end
		return
	end
	GM.View.Toggle("vendor")
end, true)
Cmd("intel", function() GM.Intel.Dump() end, true)
Cmd("uidump", CmdUiDump, true)
Cmd("ahdump", function(arg)
	local pid = tonumber(arg) or ParseItemRef(arg)
	GM.AH.DumpRows(pid ~= "" and pid or nil)
end, true)
Cmd("bags", CmdBags, true)
Cmd("inv", function(arg)
	local pid = ParseItemRef(arg)
	if not pid then
		GM.Print("usage: /goblin inv <item|i:id|[name]|link>")
		return
	end
	GM.Inventory.QueryOwned()
	local c = GM.Inventory.Count(pid)
	GM.Print(format("inv %d — bags %d · bank %d · mail %d · gbank %d · posted %d · total %d",
		pid, c.bags, c.bank, c.mail, c.guild, c.auction, c.total))
end, true)
-- trailing space makes this "ledger <n>" — bare "ledger" opens the
-- Overview window above (the old flat-prefix version was dead code)
Cmd("ledger ", function(arg)
	local n = tonumber(arg) or 8
	if not GM.Ledger.db then
		GM.Print("ledger not initialized")
		return
	end
	local rows = GM.Ledger.Recent(n)
	if #rows == 0 then
		GM.Print("ledger empty — buy/post/cancel actions get recorded")
		return
	end
	for _, r in ipairs(rows) do
		GM.Print(format("%s %s id=%s q=%d u=%s",
			date("%H:%M", r.t), r.ty, tostring(r.i or "—"), r.q or 0,
			r.u and GM.Money(r.u) or "—"))
	end
end, true)
Cmd("price", function(arg)
	local sub = arg
	local name, expr = sub:match("^set%s+(%S+)%s+(.+)$")
	if name then
		GoblinMindPrices.customSources[strlower(name)] = expr
		GM.Print("custom source '" .. strlower(name) .. "' = " .. expr)
		return
	end
	name = sub:match("^unset%s+(%S+)$")
	if name then
		GoblinMindPrices.customSources[strlower(name)] = nil
		GM.Print("custom source '" .. strlower(name) .. "' removed")
		return
	end
	local pid, xpr = ParseItemRef(sub)
	if not pid or not xpr or xpr == "" then
		GM.Print("usage: /goblin price <item|i:id|[name]|link> <expr>")
		GM.Print("  parsed: id=" .. tostring(pid) .. " expr='" .. tostring(xpr) .. "'")
		GM.Print("  raw: " .. sub:gsub("|", "¦"):sub(1, 80))
		return
	end
	local v, err = GM.Pricing.Eval(xpr, pid)
	if v then
		GM.Print(xpr .. " = " .. GM.Money(v) .. " (" .. floor(v) .. "c)")
	else
		GM.Print(GM.CC("err") .. "no value" .. (err and (" — " .. err) or "") .. "|r")
		GM.Print("  parsed: id=" .. pid .. " expr='" .. xpr .. "'")
		GM.Print("  raw: " .. sub:gsub("|", "¦"):sub(1, 80))
	end
end, true)

SlashCmdList.GOBLINMIND = function(msg) GM.CmdRun(msg) end

-- Debounced inbox re-query after a mail loot — CheckInbox needs a beat
-- for the server to settle the deleted mail. Was an identical pair in
-- Banking/MailUI; the armed flag is shared (same action either way).
local pullArmed
function GM.PullInbox()
	if pullArmed or not CheckInbox then return end
	pullArmed = true
	GM.Time.After(0.7, function()
		pullArmed = nil
		pcall(CheckInbox)
		-- the new-mail flag only re-evaluates on UPDATE_PENDING_MAIL,
		-- which lags minutes behind a bulk clear — once the headers
		-- report an empty inbox, hide the minimap icon ourselves
		-- (harmless if headers lag: it re-arms on the next genuine
		-- pending-mail event)
		GM.Time.After(0.5, function()
			-- the flag follows UNREAD headers, not inbox count — a
			-- text-only mail lingers after looting without relighting
			-- the icon. Resolve the mail frame on either minimap
			-- generation (MiniMapMailFrame is absent on the modern
			-- MinimapCluster layout).
			local unread = HasNewMail and HasNewMail()
			if unread == nil then
				for i = 1, GM.MailCount() do
					local wasRead = select(9, GetInboxHeaderInfo(i))
					if wasRead == false then unread = true break end
				end
			end
			if not unread then
				local mailFrame = MiniMapMailFrame
					or (MinimapCluster and MinimapCluster.IndicatorFrame
						and MinimapCluster.IndicatorFrame.MailFrame)
				if mailFrame then mailFrame:Hide() end
			end
		end)
	end)
end

-- THE inbox-count read — live API state (the contents mirror is
-- Inventory's mailCache; the count itself is cheap truth)
function GM.MailCount()
	return GetInboxNumItems and GetInboxNumItems() or 0
end

-- Realm identity under Forever's flaky APIs — GetRealmName and
-- GetNormalizedRealmName both answer "" mid-session and through
-- PLAYER_LOGOUT teardown, so a session that never resolves can't
-- persist char keys or scopes at all (a multi-week Snapshot freeze
-- is the failure this fixes). Every reader routes here; precedence:
-- live GetRealmName (the spaced spelling persisted char keys use),
-- the last answer we persisted, the realm part of an existing
-- qualified self char key, normalized's squashed spelling last.
-- Scope needs the squashed spelling — :gsub("%s","") on the result.
local realmCache
local function realmFromKeys()
	local want = UnitName and UnitName("player")
	local first
	for _, tbl in ipairs({
		GoblinMindSettings and GoblinMindSettings.inv,
		GoblinMindSettings and GoblinMindSettings.owned,
		GoblinMindLedger and GoblinMindLedger.byChar,
	}) do
		for k in pairs(tbl or {}) do
			local kn, kr = k:match("^(.-)%-(.*)$")
			if kr and kr ~= "" then
				if want and kn == want then return kr end
				first = first or kr
			end
		end
	end
	return first
end

function GM.RealmName()
	local r = (GetRealmName and GetRealmName()) or ""
	if r == "" then
		if not realmCache or realmCache == "" then
			realmCache = (GoblinMindSettings and GoblinMindSettings.realm)
				or realmFromKeys() or ""
		end
		r = realmCache
		if r == "" and GetNormalizedRealmName then
			r = GetNormalizedRealmName() or ""
		end
	end
	if r ~= "" then
		realmCache = r
		if GoblinMindSettings and GoblinMindSettings.realm ~= r then
			GoblinMindSettings.realm = r
		end
	end
	return r
end

-- Character key "Name-Realm" — the SV per-char bucket key. Shared by
-- Inventory (alt tracking) and Ledger (byChar txns); realm can come
-- back empty on early calls, so don't concat unconditionally.
function GM.CharKey()
	local name = UnitName("player") or "?"
	local realm = GM.RealmName()
	return realm ~= "" and (name .. "-" .. realm) or name
end

-- nil while GetRealmName answers "" — on Forever that's not just early
-- login: it stays empty mid-session and through PLAYER_LOGOUT teardown.
-- Anything that PERSISTS a char key must use this and skip when nil:
-- a bare-name write ("Zhig") reads as a DIFFERENT character once the
-- realm resolves ("Zhig-CAMWOW US1 Realm 5 PvE"), which is how a char's
-- own bags ended up counted as an alt in crafting.
function GM.CharKeyQualified()
	local realm = GM.RealmName()
	if realm == "" then return nil end
	-- placeholder names are as unresolvable as an empty realm — a
	-- "Unknown Entity-Realm" key persists and reads as an alt forever
	local name = UnitName and UnitName("player")
	if not name or name == "" or name == "?"
		or name == "Unknown Entity" then return nil end
	return GM.CharKey()
end

-- Self test for persisted keys: same character iff the name part
-- matches and the key's realm part, when it has one, can't be
-- disproved (realm unknown this session, or the key has none). Char
-- names can't contain "-", so the first dash splits name from realm.
function GM.IsSelfCharKey(key)
	if key == GM.CharKey() then return true end
	local name = UnitName and UnitName("player")
	if not name or name == "" or name == "Unknown Entity" then
		return false
	end
	local kname, krealm = key:match("^(.-)%-(.*)$")
	if not kname then return GM.SameChar(key, name) == true end
	if not GM.SameChar(kname, name) then return false end
	local realm = GM.RealmName()
	-- squash-compare: GetRealmName's spaced spelling and
	-- GetNormalizedRealmName's squashed form name the same realm
	return realm == "" or krealm:gsub("%s", "") == realm:gsub("%s", "")
end

-- Player faction "Alliance"/"Horde". UnitFactionGroup can sit beside
-- GetRealmName in the same dark-API window; recover the faction from
-- the suffix of our own book scopes before accepting "?" — a scope
-- built as "Realm-?" writes unkeyable books that nothing can read
-- back (the -Alliance orphan class, one suffix over).
function GM.Faction()
	local f = UnitFactionGroup and UnitFactionGroup("player")
	if f and f ~= "" and f ~= "?" then return f end
	local realm = GM.RealmName()
	if realm ~= "" and GM.db and GM.db.books then
		local want = realm:gsub("%s", ""):lower()
		for sc in pairs(GM.db.books) do
			local r, fac = sc:match("^(.-)%-([A-Za-z]+)$")
			if fac and r:gsub("%s", ""):lower() == want then
				return fac
			end
		end
	end
	return "?"
end

-- The market half of GM.Scope(): the player's faction normally,
-- "Neutral" while standing at a goblin/neutral house. Those are
-- cross-faction markets — their books, emits, and histories must
-- stay their own scope or neutral scans poison the faction book's
-- series (the dark-window -Alliance fold already showed what a
-- mixed market does to the charts).
function GM.MarketFaction()
	if GM.AH and GM.AH.open and GM.AH.neutralHouse then
		return "Neutral"
	end
	return GM.Faction()
end

-- Forever surnames: UnitName returns the base name ("Unstable") but
-- mail delivery needs the full "Unstable Haberdasher". FirstName
-- normalizes any form to the base for identity compares; FullName
-- resolves base -> deliverable through every source that can carry
-- surnames, caching hits in GM.db.fullNames (user-seedable: set
-- GM.db.fullNames["first"] = "First Last" when no source knows it).
function GM.FirstName(n)
	if not n then return nil end
	if Ambiguate then n = Ambiguate(n, "mail") end
	n = (n:match("^([^%-]+)")) or n            -- strip -Realm
	return (n:match("^(%S+)")) or n            -- base before the surname
end

function GM.FullName(n)
	if not n then return nil end
	local base = Ambiguate and Ambiguate(n, "mail") or n
	base = strtrim(base)
	if base == "" or base:find(" ") then return base end
	local low = base:lower()
	-- a surname hit is "<base> <surname…>", not the bare base again
	local function try(cand)
		if type(cand) == "table" then cand = cand.name or cand[1] end
		if type(cand) ~= "string" then return nil end
		if Ambiguate then cand = Ambiguate(cand, "mail") end
		cand = strtrim(cand)
		return cand:lower():sub(1, #low + 1) == low .. " "
			and cand or nil
	end
	local hit = GM.db and GM.db.fullNames and try(GM.db.fullNames[low])
	if not hit then
		for _, r in ipairs(GM.Model and GM.Model.Pref
				and GM.Model.Pref("mailRecent") or {}) do
			hit = try(r)
			if hit then break end
		end
	end
	if not hit and C_FriendList and C_FriendList.GetNumFriends then
		-- counts can be nil/non-number before the friend list loads
		-- (FullName runs inside the ADDON_LOADED window via Init)
		for i = 1, tonumber(C_FriendList.GetNumFriends()) or 0 do
			local info = C_FriendList.GetFriendInfoByIndex(i)
			hit = info and try(info.name)
			if hit then break end
		end
	end
	if not hit and IsInGuild and IsInGuild() and GetNumGuildMembers then
		for i = 1, tonumber(GetNumGuildMembers()) or 0 do
			hit = try((GetGuildRosterInfo(i)))
			if hit then break end
		end
	end
	-- last resort: Blizzard's own mail-completion source — the same
	-- provider its send box's dropdown reads
	if not hit and SendMailNameEditBox
			and type(SendMailNameEditBox.autoCompleteSource)
				== "function" then
		local ok, res = pcall(SendMailNameEditBox.autoCompleteSource,
			base, SendMailNameEditBox)
		if ok and type(res) == "table" then
			for _, cand in ipairs(res) do
				hit = try(cand)
				if hit then break end
			end
		end
	end
	if hit then
		if GM.db then
			GM.db.fullNames = GM.db.fullNames or {}
			GM.db.fullNames[low] = hit
		end
		return hit
	end
	return base
end

-- canonical self-identity — THE way every capture of "me" reads
-- the player name. UnitName alone returns the short form, and on
-- Forever two toons can share a first name (only the pair is
-- unique), so stored/wire identity needs the resolved form.
-- Anything persisting or transmitting the local char's name goes
-- through this; anything comparing names goes through SameChar.
function GM.OwnName()
	local n = UnitName and UnitName("player")
	-- the client's own GUID lookup carries the surname on Forever —
	-- the only source that knows "me" without a mail/friend trail
	if n and UnitGUID and GetPlayerInfoByGUID then
		local ok, full = pcall(function()
			return select(6, GetPlayerInfoByGUID(UnitGUID("player")))
		end)
		if ok and type(full) == "string" and full:find(" ") then
			if GM.db then
				GM.db.fullNames = GM.db.fullNames or {}
				GM.db.fullNames[n:lower()] = full
			end
			return full
		end
	end
	return (n and GM.FullName(n)) or n
end

-- the resolved-name cache itself, for surfaces that enumerate all
-- known full names (mail autocomplete) — the only GM.db.fullNames
-- read path outside this resolver
function GM.FullNames()
	return (GM.db and GM.db.fullNames) or {}
end

-- form-agnostic identity compare: "Zhig", "Zhig-Realm", and
-- "Zhig Zhog" all test equal — first name is the key (Forever's
-- rule: a first OR last name may repeat, never both).
-- SameChar(x) compares x to the local player.
function GM.SameChar(a, b)
	a = GM.FirstName(a)
	b = GM.FirstName(b ~= nil and b
		or (UnitName and UnitName("player")))
	return a ~= nil and b ~= nil and a:lower() == b:lower()
end

-- class-color companion to FullName: resolve a character's class
-- TOKEN ("MAGE", "WARLOCK", ...) through every social source that
-- reports it — own toon, party, guild roster, friends — cached in
-- GM.db.classOf[first-lower]. UnitClass needs a unit token, so
-- names we can't observe return nil (callers fall back to the
-- theme text color). The cache keys off the FIRST name — Forever's
-- rule is two chars can share first or last, never both.
local locToToken
function GM.ClassOf(n)
	local base = GM.FirstName(n)
	if not base or base == "" then return nil end
	local low = base:lower()
	if GM.SameChar(base) then
		local tok = select(2, UnitClass("player"))
		if tok and GM.db then
			GM.db.classOf = GM.db.classOf or {}
			GM.db.classOf[low] = tok
		end
		return tok
	end
	local c = GM.db and GM.db.classOf and GM.db.classOf[low]
	if c then return c end
	local tok
	if UnitName and UnitClass then
		for _, u in ipairs({ "party1", "party2", "party3", "party4" }) do
			local un = UnitName(u)
			if un and GM.FirstName(un):lower() == low then
				tok = select(2, UnitClass(u))
				break
			end
		end
	end
	if not tok and IsInGuild and IsInGuild() and GetGuildRosterInfo then
		local total = tonumber(GetNumGuildMembers
			and GetNumGuildMembers()) or 0
		for i = 1, total do
			-- return 11 = classFileName, the English token
			local nm, _, _, _, _, _, _, _, _, _, cls =
				GetGuildRosterInfo(i)
			if cls and GM.FirstName(nm or ""):lower() == low then
				tok = cls
				break
			end
		end
	end
	if not tok then
		-- friends report a LOCALIZED class name — reverse-map once
		if not locToToken then
			locToToken = {}
			for _, tbl in ipairs({ LOCALIZED_CLASS_NAMES_MALE,
					LOCALIZED_CLASS_NAMES_FEMALE }) do
				for t, loc in pairs(tbl or {}) do
					locToToken[loc:lower()] = t
				end
			end
			if not next(locToToken) and FillLocalizedClassList then
				for _, female in ipairs({ false, true }) do
					local t = {}
					FillLocalizedClassList(t, female)
					for _, c2 in pairs(t) do
						locToToken[(c2.name or ""):lower()] = c2.token
					end
				end
			end
		end
		if C_FriendList and C_FriendList.GetNumFriends
				and C_FriendList.GetFriendInfoByIndex then
			for i = 1, C_FriendList.GetNumFriends() do
				local info = C_FriendList.GetFriendInfoByIndex(i)
				if info and GM.FirstName(info.name or ""):lower()
						== low then
					tok = locToToken[(info.className or ""):lower()]
					break
				end
			end
		end
	end
	if tok and GM.db then
		GM.db.classOf = GM.db.classOf or {}
		GM.db.classOf[low] = tok
	end
	return tok
end

-- "|cffRRGGBB" prefix for the name's class color, nil when unknown
function GM.ClassCC(n)
	local tok = GM.ClassOf(n)
	local c = tok and (CUSTOM_CLASS_COLORS or RAID_CLASS_COLORS or {})[tok]
	return c and string.format("|cff%02x%02x%02x",
		math.floor(c.r * 255 + 0.5), math.floor(c.g * 255 + 0.5),
		math.floor(c.b * 255 + 0.5)) or nil
end

-- resolved full name wrapped in its class color — for fontstring
-- text and concat contexts alike (embeds |cff, so a plain
-- SetText already carries the color)
function GM.NameColored(n)
	local disp = (GM.FullName and GM.FullName(n)) or n or "?"
	local cc = GM.ClassCC(n)
	return cc and (cc .. disp .. "|r") or disp
end

-- Fold bare-name keys (written during the empty-realm window) into
-- "Name-<realm>" form inside a char-keyed SV table. merge(old,
-- existing) picks the value kept under the qualified key. Bare keys
-- are assumed to belong to this client's realm — the empty-realm
-- writer was a session on this client, and stale keys were already
-- miscounted as alts, so re-keying is never a regression. Returns
-- true when anything moved.
function GM.CanonicalizeCharKeys(tbl, merge)
	if not tbl then return false end
	local realm = GM.RealmName()
	if realm == "" then return false end
	local moved, stale = false, {}
	for k in pairs(tbl) do
		if not k:find("-", 1, true) then stale[#stale + 1] = k end
	end
	for _, k in ipairs(stale) do
		local t = k .. "-" .. realm
		tbl[t] = merge(tbl[k], tbl[t])
		tbl[k] = nil
		moved = true
	end
	return moved
end

-- Fold anonymous-realm scope keys ("-Alliance" while the realm API
-- is dark, "Realm-Alliance" from the literal fallback) into their
-- unique same-faction named scope inside a scope-keyed SV table
-- (GoblinMindSettings.books). With no named scope in the faction —
-- or several, which is ambiguous — the orphan stays its own scope.
-- merge(orphan, existing) picks the row kept under the named key.
-- Returns true when anything moved.
function GM.CanonicalizeScopes(tbl, merge)
	if not tbl then return false end
	local named, orphans = {}, {}
	for sc in pairs(tbl) do
		local realm, fac = sc:match("^(.-)%-([A-Za-z]+)$")
		if fac then
			if realm == "" or realm == "Realm" then
				orphans[#orphans + 1] = { sc = sc, fac = fac }
			else
				named[#named + 1] = {
					sc = sc, fac = fac,
					realm = realm:gsub("%s", ""):lower(),
				}
			end
		else
			-- "REALM-?" — faction API dark when the book wrote;
			-- folds by unique same-realm named scope below
			local r2 = sc:match("^(.-)%-%?$")
			if r2 and r2 ~= "" and r2 ~= "Realm" then
				orphans[#orphans + 1] = {
					sc = sc, realm = r2:gsub("%s", ""):lower(),
				}
			end
		end
	end
	local moved = false
	for _, o in ipairs(orphans) do
		local cands = {}
		for _, n in ipairs(named) do
			if (o.fac and n.fac == o.fac)
				or (o.realm and n.realm == o.realm) then
				cands[#cands + 1] = n.sc
			end
		end
		if #cands == 1 then
			local k = cands[1]
			tbl[k] = merge(tbl[o.sc], tbl[k])
			if tbl[k] then tbl[k].scope = k end
			tbl[o.sc] = nil
			moved = true
		end
	end
	return moved
end

-- One-shot canonicalization, first call after the realm resolves.
-- Triggered from PLAYER_LOGIN plus opportunistically inside Snapshot
-- / AltTotal so a late-resolving realm still cleans up mid-session.
local charMigrated = false
function GM.MigrateCharKeys()
	if charMigrated then return end
	local realm = GM.RealmName()
	if realm == "" then return end
	charMigrated = true
	if GM.Ledger and GM.Ledger.MigrateKeys then
		pcall(GM.Ledger.MigrateKeys)
	end
	if GM.Inventory and GM.Inventory.MigrateKeys then
		pcall(GM.Inventory.MigrateKeys)
	end
	if GM.Budget and GM.Budget.MigrateKeys then
		pcall(GM.Budget.MigrateKeys)
	end
end

-- Realm key matching AppData scopes, e.g. "Normal-Alliance"
function GM.Scope()
	-- squashed spelling is the scope contract — a "" answer from
	-- either API once wrote "-Alliance" books for a whole session
	local realm = (GetNormalizedRealmName and GetNormalizedRealmName())
		or ""
	if realm == "" then
		realm = GM.RealmName():gsub("%s", "")
	end
	if realm == "" then realm = "Realm" end
	return realm .. "-" .. GM.MarketFaction()
end

-- Seconds since the newest upstream data the generated file used; nil if none.
function GM.DataAge()
	local db = GoblinMindDB
	if not db then return nil end
	local r = db.realms and db.realms[GM.Scope()]
	local t = (r and r.dataAge) or db.dataAge
	if t then return time() - t end
end

-- Three separate clocks (matches TSM's desktop-status tooltip):
-- SyncAge = when our pipeline last emitted (≈ TSM "App Synced"),
-- RealmAge/RegionAge = upstream feed snapshots (TSM's "Realm/Region Data").
function GM.SyncAge()
	if GoblinMindDB and GoblinMindDB.generated then
		return time() - GoblinMindDB.generated
	end
end

function GM.RealmAge()
	if GoblinMindDB and GoblinMindDB.realmAge then
		return time() - GoblinMindDB.realmAge
	end
	return GM.DataAge() -- pre-split generated files: dataAge already is it
end

function GM.RegionAge()
	if GoblinMindDB and GoblinMindDB.regionAge then
		return time() - GoblinMindDB.regionAge
	end
end

function GM.ScopeDataAges()
	local realms = GoblinMindDB and GoblinMindDB.realms
	local scoped = realms and realms[GM.Scope()]
	if realms and not scoped then return nil, nil, GM.RegionAge(), true end
	local age
	if scoped then
		age = scoped.dataAge and GM.Time.Age(scoped.dataAge)
	else
		age = GM.RealmAge()
	end
	return GM.SyncAge(), age, GM.RegionAge(), false
end

-- realm-scoped items win; flat `items` is the single-realm/legacy
-- fallback the brain also fills with the primary scope.
function GM.EmittedItems()
	local db = GoblinMindDB
	if not db then return nil end
	local r = db.realms and db.realms[GM.Scope()]
	return (r and r.items) or db.items
end

-- "<realm>-<fac>" scope key for an arbitrary faction on this realm —
-- the same realm resolution as GM.Scope with the faction substituted.
function GM.ScopeFor(fac)
	local realm = (GetNormalizedRealmName and GetNormalizedRealmName())
		or ""
	if realm == "" then
		realm = GM.RealmName():gsub("%s", "")
	end
	if realm == "" then realm = "Realm" end
	return realm .. "-" .. fac
end

-- Canonical emitted/SV scope key for a faction on this realm: the
-- named spelling when it exists in the emit or stored books, else any
-- same-faction key on a matching-or-anonymous realm half ("-Neutral",
-- "Realm-Neutral" orphans from dark-API windows). nil = this faction
-- has no market data at all — callers must not fall back to faction.
function GM.ScopeFac(fac)
	local want = GM.ScopeFor(fac)
	local db = GoblinMindDB
	if db and db.realms and db.realms[want] then return want end
	if GM.db and GM.db.books and GM.db.books[want] then return want end
	local realm = (want:match("^(.-)%-") or ""):gsub("%s", ""):lower()
	local function scan(tbl)
		if not tbl then return nil end
		for sc in pairs(tbl) do
			local r, f = sc:match("^(.-)%-([A-Za-z]+)$")
			if f == fac then
				local rl = r:gsub("%s", ""):lower()
				if rl == realm or rl == "" or rl == "realm" then
					return sc
				end
			end
		end
	end
	return scan(db and db.realms) or scan(GM.db and GM.db.books)
end

-- The second-opinion market. Neutral is the only venue both factions
-- can post to; the opposite faction's scope stays read-only intel.
function GM.XFaction()
	return "Neutral"
end

-- The OTHER market's scope — position-aware: the neutral scope
-- normally, the FACTION scope while standing at a goblin house (the
-- active scope IS -Neutral there — comparing the market to itself
-- manufactured phantom verdicts/spreads until X.D caught it). nil
-- when no sibling market exists — never the own scope.
function GM.XScope()
	local s = GM.ScopeFac(GM.MarketFaction() == "Neutral"
		and GM.Faction() or "Neutral")
	if s and s ~= GM.Scope() then return s end
end

-- The sibling venue's house name for labels — "neutral" normally,
-- "faction" standing at a goblin house. One semantic, one accessor.
function GM.XHouse()
	return GM.MarketFaction() == "Neutral" and "faction" or "neutral"
end

-- Emitted items for an arbitrary scope. The active scope keeps the
-- flat-`items` fallback; a foreign scope gets NO fallback — db.items
-- is the primary scope's mirror and silently serving it as "neutral"
-- data is the exact conflation this layer exists to prevent.
function GM.EmittedItemsFor(scope)
	local db = GoblinMindDB
	if not db or not scope then return nil end
	if scope == GM.Scope() then return GM.EmittedItems() end
	local r = db.realms and db.realms[scope]
	return r and r.items
end

-- dataAge clock for an arbitrary scope (the emit's `dataAge` is
-- per-realm entry); nil when that scope isn't in the emit
function GM.DataAgeFor(scope)
	local db = GoblinMindDB
	if not db or not scope then return nil end
	if scope == GM.Scope() then return GM.DataAge() end
	local r = db.realms and db.realms[scope]
	local t = r and r.dataAge
	if t then return time() - t end
end

-- Emit-shipped scope coverage: {i, o, e, k, s, w} = items emitted,
-- observed on the wall now, est-filled, history-known, shrink vs the
-- last emit, warn bitmask (1 = thin coverage, 2 = emit shrank).
-- nil on old emits (the field postdates the ship boundary).
function GM.ScopeHealth(scope)
	local db = GoblinMindDB
	local r = db and db.realms and db.realms[scope or GM.Scope()]
	return r and r.health
end

-- Universal source pipeline: the emitted row is the base, but
-- OBSERVATION fields (mb/mbx/sup/n — things the AH reported, not
-- model outputs) get overlaid from fresher local sources: the live
-- book when its snapshot is newer than the emit, then mesh beacons
-- newer than both. Model fields (p/mkt/hist/vel/region stats) stay
-- emitted — pricing is the brain's job. `_src`/`_srcT` tag which
-- observation source won, for honest tooltips.
-- Shared memoization shims — the client enforces a hard per-script
-- CPU budget, so render paths can never scan per call. Both bucket
-- on 250ms of GetTime; cached return values are READ-ONLY shared
-- tables by contract (every caller in a bucket gets the same one).
function GM.BucketCache(buildFn)
	local t, v = nil, nil
	return function()
		local b = math.floor(GetTime() * 4)
		if b ~= t then t, v = b, buildFn() end
		return v
	end
end

function GM.BucketMemo(computeFn)
	local t, cache = nil, nil
	return function(key)
		local b = math.floor(GetTime() * 4)
		if b ~= t then t, cache = b, {} end
		local v = cache[key]
		if v == nil then
			v = computeFn(key) or false
			cache[key] = v
		end
		return v or nil
	end
end

-- render paths ask for the same entry hundreds of times (List
-- economics, tooltip sections, queue rows) — the merge is bucket-
-- memoized like the inventory maps. Book/mesh freshness tolerance
-- is a quarter second; entries are read-only by contract.
local itemEntry = GM.BucketMemo(function(key)
	-- key = "<scope>|<itemID>|<bookKey>" — the bookKey is itemID for
	-- base items, "v<id>:<sfx>:<lvl>" for variants. Model fields come
	-- from the base item's emitted row (a suffix doesn't change the
	-- fundamental market) with any emitted variant row on top; the
	-- observation overlay reads the VARIANT book row so a variant's
	-- mb/mbx never conflates into the base item's. The scope selects
	-- WHICH market: the active scope reads the live book + loose mesh
	-- beacons; a foreign scope reads its stored book + strictly-tagged
	-- beacons, and gets the `_xscope` provenance tag.
	local scope, itemID, bk = strsplit("|", key, 3)
	itemID = tonumber(itemID)
	if not itemID or not scope or scope == "" then return nil end
	bk = bk ~= "" and bk or nil
	-- strsplit hands bookKey back as a string but book rows are keyed
	-- by BookKey's return — a NUMBER for base items. Normalize or the
	-- overlay misses every numeric-keyed row (latent pre-X.A bug: the
	-- old key shape had the same string-vs-number miss).
	local bkNum = bk and tonumber(bk) or nil
	local bkKey = bkNum or bk
	local db = GoblinMindDB
	if not db then return nil end
	local active = scope == GM.Scope()
	local t = GM.EmittedItemsFor(scope)
	local e = t and t[itemID]
	local ev = bk and t and t[bk]
	local book, bookT
	if active then
		book = GM.AH and GM.AH.book
			and (GM.AH.book[bkKey or itemID]
				or (bk and GM.AH.book[bk]))
		bookT = GM.AH and GM.AH.bookT
	else
		-- foreign scope: the STORED book, decoded like RestoreBook —
		-- string keys tolerate the SV round-trip, mbx -1 is +inf
		local s = GM.db and GM.db.books and GM.db.books[scope]
		local be = s and s.items
			and (s.items[bkKey or itemID]
				or s.items[tostring(bkKey or itemID)])
		if be then
			book = { mb = be.mb,
				mbx = be.mbx == -1 and math.huge or be.mbx,
				sup = be.sup, n = be.n }
		end
		bookT = s and s.t
	end
	local bookLive = book and (
		(active and GM.AH.BookLive and GM.AH.BookLive())
		or (not active and GM.BookLiveFor and GM.BookLiveFor(scope)))
	local useBook = book and (bookLive or (not e and not ev))
	local variantObserved = bk and bk:sub(1, 1) == "v"
		and (useBook or (ev and (ev.mb or ev.mbx or ev.sup or ev.n)))
	-- beacons: untagged rows are legacy own-scope traffic — a foreign
	-- scope only accepts beacons explicitly tagged to it
	local beacon = not variantObserved
		and GM.Mesh and GM.Mesh.LatestMBFor
		and GM.Mesh.LatestMBFor(scope, itemID, not active)
	if not e and not ev and not book and not beacon then return nil end
	local out = {}
	if e then for k, v in pairs(e) do out[k] = v end end
	if ev then for k, v in pairs(ev) do out[k] = v end end
	-- book obs overlay: wins when it's the freshest source (BookLive),
	-- and is still the fallback when the emit has no row for the item
	-- at all (stale data with a provenance tag beats a blank)
	if useBook then
		out.mb, out.mbx, out.sup, out.n =
			book.mb, book.mbx, book.sup, book.n
		out._src, out._srcT = "book", bookT
	end
	-- Mesh beacons describe the base item only. Without an explicit
	-- variant observation, a newer beacon supplies mb, mbx and supply.
	if beacon and beacon.t > (out._srcT or db.generated or 0) then
		out.mb = beacon.m
		out.mbx = beacon.m
		if beacon.sup and beacon.sup > 0 then out.sup = beacon.sup end
		out._src, out._srcT = "mesh", beacon.t
	end
	if not active then out._xscope = scope end
	return out
end)

local function itemEntryKey(itemID, keyOrBk)
	-- keyOrBk: an itemKey table, a variant "v…" bookKey string, a
	-- numeric bookKey (base items — ctx.bookKey arrives this way),
	-- or nil. Numbers pass through as-is; tables go through BookKey.
	local bk
	if type(keyOrBk) == "number" or type(keyOrBk) == "string" then
		bk = keyOrBk
	else
		bk = GM.AH and GM.AH.BookKey
			and GM.AH.BookKey(itemID, keyOrBk) or itemID
	end
	return tostring(itemID) .. "|" .. tostring(bk)
end

-- the public signature gains an optional itemKey — callers holding
-- a suffixed link/owned row pass its key so variant market data
-- resolves instead of the base item's
GM.ItemEntry = function(itemID, keyOrBk)
	return itemEntry(GM.Scope() .. "|" .. itemEntryKey(itemID, keyOrBk))
end

-- The same pipeline re-rooted at an arbitrary scope — the emitted
-- row comes from that scope's realm entry, the obs overlay from its
-- STORED book, mesh only when beacons are tagged to it. nil scope
-- or a scope absent from both emit and books returns nil — never a
-- faction answer dressed as another market's.
GM.ItemEntryFor = function(scope, itemID, keyOrBk)
	if not scope or not itemID then return nil end
	return itemEntry(scope .. "|" .. itemEntryKey(itemID, keyOrBk))
end

-- Second-opinion read: the cross-faction (neutral) market's row for
-- the same item. nil when no neutral scope exists in this emit —
-- surfaces render "no neutral data", never an inherited faction
-- number. nil too when the neutral side is switched off — "no
-- sibling read" IS the projection's truth then.
GM.XEntry = function(itemID, keyOrBk)
	if GM.Venue and GM.Venue.Enabled and not GM.Venue.Enabled() then
		return nil
	end
	local sc = GM.XScope and GM.XScope()
	return sc and GM.ItemEntryFor(sc, itemID, keyOrBk)
end

-- TSM fallback price (copper) — the shim's honest baseline before the model lands.
function GM.TSMMarket(itemID)
	if not TSMAPI_FOUR or not TSMAPI_FOUR.CustomPrice then return end
	local ok, value = pcall(TSMAPI_FOUR.CustomPrice.GetValue, "dbmarket", "i:" .. itemID)
	if ok and type(value) == "number" and value > 0 then
		return value
	end
end

-- carried-bag container range: 0 .. NUM_BAG_SLOTS + reagent slots.
-- Bank bags live PAST it — a hardcoded 0..5 scanned the first bank
-- bag into "bags" whenever the bank was open (mats looked already
-- carried → the planner skipped fetches it should have emitted).
local NUM_CARRIED = (NUM_BAG_SLOTS or 4)
	+ ((Constants and Constants.InventoryConstants
		and Constants.InventoryConstants.NumReagentBagSlots) or 0)

-- ...but Constants can under-report: a client with a reagent or
-- profession bag may carry a container the constants don't know
-- (NumReagentBagSlots absent → bag index 5 sits past the computed
-- range → every item in it invisible to BagCount). FOREVER QUIRK:
-- bank bag contents enumerate while the bank is CLOSED, so "items
-- past NUM_CARRIED while closed" does NOT prove carried — it taught
-- the probe bank bags 5/6 as carried and BagCount read the bank
-- (bug 2026-11-17). The discriminator that can't lie is the bag's
-- own EQUIP slot: carried bags occupy inventory ids 20+ (reagent
-- 24), bank bags 67+. ContainerIDToInventoryID gives it directly;
-- GetInventoryItemLink over the equipped-bag slots is the fallback.
local function ProbeCarried()
	if BankFrame and BankFrame:IsShown() then return end
	local CID2Inv = (C_Container and C_Container.ContainerIDToInventoryID)
		or ContainerIDToInventoryID
	local hi = 0
	if CID2Inv then
		for bag = NUM_CARRIED + 1, NUM_CARRIED + 8 do
			local inv = CID2Inv(bag)
			if not inv then break end
			if inv >= 20 and inv < 60 then hi = bag end
		end
	elseif GetInventoryItemLink then
		-- equipped bag slots: 20..23 bags, 24 reagent — slot s ↔
		-- container s-19
		for slot = NUM_CARRIED + 20, 27 do
			if not GetInventoryItemLink("player", slot) then break end
			hi = slot - 19
		end
	end
	if GoblinMindSettings
		and (hi > NUM_CARRIED and hi or nil)
			~= GoblinMindSettings.carriedMax then
		GoblinMindSettings.carriedMax = hi > NUM_CARRIED and hi or nil
		GM.Print(GM.CC("textDim")
			.. format("[bags] carried range: containers 0..%d|r",
				GM.CarriedBagMax()))
	end
end

function GM.CarriedBagMax()
	return math.max(NUM_CARRIED,
		(GoblinMindSettings and GoblinMindSettings.carriedMax) or 0)
end

-- bank containers: -1 bank frame, -3 reagent bank, then bank bags
-- starting right after the carried range. One list — BankMap,
-- Inventory snapshots, and Banking slots all share it so a learned
-- carried extra shifts the bank range consistently everywhere.
function GM.BankContainerList()
	local first = GM.CarriedBagMax() + 1
	local n = (Constants and Constants.InventoryConstants
		and Constants.InventoryConstants.NumCharacterBankSlots)
		or NUM_BANKBAGSLOTS or 7
	local out = { -1 }
	for b = first, first + n - 1 do out[#out + 1] = b end
	if C_Container and C_Container.GetContainerNumSlots
		and (C_Container.GetContainerNumSlots(-3) or 0) > 0 then
		out[#out + 1] = -3
	end
	return out
end

-- carried containers as a list (0..CarriedBagMax()) — pairs with
-- GM.BankContainerList for the iterator below.
function GM.CarriedContainerList()
	local out = {}
	for b = 0, GM.CarriedBagMax() do out[#out + 1] = b end
	return out
end

-- Normalized slot enumeration over a bag list — the ONE place that
-- owns the dual API shape (C_Container table vs legacy tuple).
-- fn(bag, slot, itemID, stackCount, isLocked, isBound, link);
-- a truthy return from fn stops iteration early.
-- Action paths that need raw per-slot detail (FindInBags,
-- Auctioning.BagItems) iterate this LIVE — counts go through
-- BagMap/BankMap instead.
function GM.EachBagSlot(bags, fn)
	local info = C_Container and C_Container.GetContainerItemInfo
	local num = C_Container and C_Container.GetContainerNumSlots
		or GetContainerNumSlots
	if not (num and bags) then return end
	for _, bag in ipairs(bags) do
		for slot = 1, num(bag) or 0 do
			local id, n, locked, bound, link
			if info then
				local i = info(bag, slot)
				if i then
					id, n = i.itemID, i.stackCount or 1
					locked, bound = i.isLocked, i.isBound
					link = i.hyperlink
				end
			elseif GetContainerItemInfo then
				local _, c, l, _, _, _, lk, _, _, _, b =
					GetContainerItemInfo(bag, slot)
				id = GM.LinkID(lk)
				n, locked, bound, link = c or 1, l, b, lk
			end
			if id and fn(bag, slot, id, n, locked, bound, link) then
				return
			end
		end
	end
end

-- bags gained since a plan step emitted (bagBase is baked at emit) —
-- a manual bank pull or mail collect satisfies a step the same as an
-- executor move, and a covered buy shouldn't spend again.
function GM.BagDelta(step)
	if not (step and step.bagBase and step.itemID) then return 0 end
	return math.max(0, (GM.BagCount(step.itemID) or 0) - step.bagBase)
end

-- Bag contents as a per-bucket map: callers once iterated every
-- slot per query (~120 API calls × recipes × mats on a render = the
-- "insecure scripts exceeded execution limit" kills). One 250ms
-- bucket rebuild serves every itemID lookup.
local probeAt = 0
local lastBagMap
local BagMap = GM.BucketCache(function()
	local now = GetTime()
	if now - probeAt > 3 then
		probeAt = now
		ProbeCarried()
	end
	local m = {}
	GM.EachBagSlot(GM.CarriedContainerList(),
		function(_, _, id, n)
			m[id] = (m[id] or 0) + n
		end)
	-- the movement detector: every bag-map rebuild diffs against the
	-- last and reports arrivals/departures to the ledger's
	-- expectation register — one diff point verifies every Ops verb
	-- (buy lands, post departs, mailout departs, cancel returns)
	if lastBagMap and GM.Ledger then
		for id, n in pairs(m) do
			local d = n - (lastBagMap[id] or 0)
			if d > 0 and GM.Ledger.Arrived then
				GM.Ledger.Arrived(id, d) end
		end
		for id, n in pairs(lastBagMap) do
			local d = n - (m[id] or 0)
			if d > 0 and GM.Ledger.Departed then
				GM.Ledger.Departed(id, d) end
		end
	end
	lastBagMap = m
	return m
end)

function GM.BagCount(itemID)
	if not itemID then return 0 end
	return (BagMap())[itemID] or 0
end

-- Set of itemIDs in carried bags — keys of the shared BagMap.
function GM.BagItems()
	local set = {}
	for id in pairs(BagMap()) do set[id] = true end
	return set
end

-- Bank contents are only readable while the bank is open. The
-- BANKFRAME_* event flag is authoritative on this client — the
-- native frame isn't what opens (same rule BankUI/Banking use).
local BankMap = GM.BucketCache(function()
	local m = {}
	if GM.bankOpen or (BankFrame and BankFrame:IsShown()) then
		GM.EachBagSlot(GM.BankContainerList(),
			function(_, _, id, n)
				m[id] = (m[id] or 0) + n
			end)
	end
	return m
end)

function GM.BankCount(itemID)
	if not itemID then return 0 end
	return (BankMap())[itemID] or 0
end

-- how much of an extended-cost component we carry — the merchant
-- checks bags for item costs and the currency ledger for currency
-- costs, so "have" means the spendable count, not all tracked stock.
-- link: item: / currency: link or nil; cname: currency name fallback.
function GM.CostOwned(link, cname)
	local id = GM.LinkID(link)
	if id then
		local c = GM.Inventory and GM.Inventory.Count(id)
		return (c and c.bags) or 0
	end
	local cid = link and tonumber(link:match("currency:(%d+)"))
	if cid and C_CurrencyInfo and C_CurrencyInfo.GetCurrencyInfo then
		local ci = C_CurrencyInfo.GetCurrencyInfo(cid)
		if ci and ci.quantity then return ci.quantity end
	end
	-- name-only currency (no parsable link): scan the currency list
	if cname and C_CurrencyInfo
		and C_CurrencyInfo.GetCurrencyListSize then
		for i = 1, C_CurrencyInfo.GetCurrencyListSize() do
			local e = C_CurrencyInfo.GetCurrencyListInfo(i)
			if e and e.name == cname and not e.isHeader then
				return e.quantity or 0
			end
		end
	end
end

-- merchant slot's extended (alt-currency) cost, decoded:
-- { {icon, qty, link, name, own}, ... } or nil for plain gold items.
-- item links resolve `own` through bags; currency links/names
-- through the currency ledger — the count the merchant checks.
function GM.MerchantAltCost(index)
	if not (GetMerchantItemCostInfo and GetMerchantItemCostItem) then
		return
	end
	local alt
	for j = 1, GetMerchantItemCostInfo(index) or 0 do
		local tex, val, clink, cname =
			GetMerchantItemCostItem(index, j)
		if tex or cname then
			alt = alt or {}
			alt[#alt + 1] = { icon = tex, qty = val or 1,
				link = clink, name = cname,
				own = GM.CostOwned(clink, cname) }
		end
	end
	return alt
end

-- Item name/icon resolution: GetItemInfo returns nil for uncached
-- items — request the load and re-run listeners when the data lands.
-- Listeners register via GM.OnItemInfoLoaded(fn); each event burst
-- coalesces into one refresh pass.
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo
local GetIcon = C_Item and C_Item.GetItemIconByID or GetItemIcon
local ReqLoad = C_Item and C_Item.RequestLoadItemDataByID

GM.itemWatch = { cbs = {} }

-- request each id at most once per TTL — repeat renders of an id the
-- client can't load must not re-request: every request produces a
-- GET_ITEM_INFO_RECEIVED burst, bursts repaint subscribers, repaints
-- re-render the same unresolved ids → a self-sustaining
-- request/render loop that degrades the client until /reload
local reqSent = {}
local function ReqOnce(id)
	if not ReqLoad then return end
	local t = reqSent[id]
	if t and GetTime() - t < 60 then return end
	reqSent[id] = GetTime()
	GM.itemWatch.reqs = (GM.itemWatch.reqs or 0) + 1
	pcall(ReqLoad, id)
end

-- ============ shared item-identity cache ============
-- ONE resolved-name/icon table for every view — a name resolved in
-- one window is free in all of them, and misses pin false so a
-- repeated pass doesn't re-pay the API call. Two read tiers:
--   NameCached/NameOr   — bulk scans, sorts, filters: cache-only,
--                         NEVER requests a load (a request-per-miss
--                         inside an n-wide pass loops forever)
--   ItemName/ItemIcon   — visible rows: requests once per 60s via
--                         ReqOnce; the itemWatch burst repaints
--                         subscribers when the data lands
GM.names = {}
GM.icons = {}

local function cachedName(id)
	local k = GM.ItemKey(id)
	local n = GM.names[k]
	if n == nil or n == false then
		-- unresolvable ids can THROW on Forever, not just return nil;
		-- "" (truthy, poisons `or` chains) and tables/numbers (SetText
		-- fodder — custom ids return whatever shape they like) fail
		local ok, v = pcall(function()
			return GetInfo and GetInfo(id) end)
		v = (ok and type(v) == "string" and v ~= "") and v or nil
		GM.names[k] = v or false
		n = v
	end
	return n or nil
end
GM.NameCached = cachedName

local function cachedIcon(id)
	local k = GM.ItemKey(id)
	local v = GM.icons[k]
	if v == nil or v == false then
		local ok, ic = pcall(function()
			return GetIcon and GetIcon(id) end)
		ic = ok and ic or nil
		if (type(ic) ~= "number" and type(ic) ~= "string")
			or ic == "" or ic == 0 then ic = nil end
		GM.icons[k] = ic or false
		v = ic
	end
	return v or nil
end
GM.IconCached = cachedIcon

function GM.ItemName(id)
	if not id then return end
	local n = cachedName(id)
	if not n then ReqOnce(id) end
	return n
end

function GM.ItemIcon(id)
	if not id then return end
	local ic = cachedIcon(id)
	if not ic then ReqOnce(id) end
	return ic
end

-- bulk-read fallbacks — same answer, no load request
function GM.NameOr(id) return cachedName(id) or ("item " .. id) end

function GM.ItemNameOr(id)
	return GM.ItemName(id) or ("item " .. id)
end

-- ============ variant-aware display resolution ============
-- ONE resolver for every surface: suffixed items ("…of Defense")
-- resolve their own name/link/color — never the base item's.
-- Order: the link's own bracket text → GetItemKeyInfo(key) → a
-- rebuilt suffixed itemString → the base item name. Callers that
-- pass neither link nor key get the base item's answer.
function GM.ItemDisplayName(id, link, key)
	-- a suffixed key is authoritative — the link's bracket text can
	-- be a bare-name stub even when its itemString carries nothing
	if key and (key.itemSuffix or 0) ~= 0 then
		if C_AuctionHouse and C_AuctionHouse.GetItemKeyInfo then
			local ok, ki = pcall(C_AuctionHouse.GetItemKeyInfo,
				key, true)
			local n = ok and ki and ki.itemName
			if type(n) == "string" and n ~= "" then return n end
		end
		-- a rebuilt itemString carries the suffix alone — GetInfo
		-- resolves the variant's own name when the item is cached
		local ok, n = pcall(function()
			return GetInfo and select(1, GetInfo(format(
				"item:%d:0:0:0:0:0:%d",
				(id or key.itemID) or 0, key.itemSuffix)))
		end)
		n = ok and n or nil
		if type(n) == "string" and n ~= "" then return n end
	end
	if link then
		local n = link:match("%[(.-)%]")
		if n then return n end
	end
	return GM.ItemName(id)
end

-- the display/paste-grade link: base link + itemKey splice (fixes
-- bare API itemStrings), bracket corrected by the variant name
function GM.ItemDisplayLink(id, link, key, name)
	link = link or (id and GM.ItemLink(id))
	if GM.AH and GM.AH.LinkWithKey then
		link = GM.AH.LinkWithKey(link, key, name)
	end
	return link
end

-- name text color: the link embeds its own quality hex (survives
-- items ItemQuality can't resolve); item quality color otherwise
function GM.ItemDisplayColor(id, link)
	local hex = link and link:match("|cff(%x%x%x%x%x%x)")
	if hex then
		return tonumber(hex:sub(1, 2), 16) / 255,
			tonumber(hex:sub(3, 4), 16) / 255,
			tonumber(hex:sub(5, 6), 16) / 255
	end
	return GM.NameColor(id)
end

-- ============ identity context — the spine ============
-- ONE factory normalizes the (id, link, key) triple into a ctx.
-- Any of the three may be missing; the ctx fills them in. Views
-- read ctx fields only — never compose/link/key plumbing — so no
-- surface can produce a bare itemString or a base-name paste.
-- Identity fields (link/name/bookKey/rgb) memoize — immutable.
-- Live fields (counts, asks, ledger, prices) read through on every
-- access — the BucketCache layers underneath keep repeat reads
-- cheap; a ctx held across an action must never serve a stale
-- count. A 200-row list still pays only for what it paints.
local ctxMT = {}
ctxMT.__index = function(c, k)
	if k == "link" then
		local v = GM.ItemDisplayLink(c.id, c._link, c.key, c.name)
		c.link = v return v
	elseif k == "name" then
		local v = GM.ItemDisplayName(c.id, c._link, c.key)
		c.name = v return v
	elseif k == "bookKey" then
		local v = GM.AH and GM.AH.BookKey
			and GM.AH.BookKey(c.id, c.key) or c.id
		c.bookKey = v return v
	elseif k == "rgb" then
		-- __index truncates to one value — a field can't hand r,g,b
		-- to SetTextColor, so the triple rides in a table
		local r, g, b = GM.ItemDisplayColor(c.id, c.link)
		local v = { r, g, b }
		c.rgb = v return v
	elseif k == "entry" then
		local v = GM.ItemEntry(c.id, c.bookKey)
		return v
	elseif k == "asks" then
		local v = GM.AH and GM.AH.BookAsks
			and GM.AH.BookAsks(c.bookKey)
		return v
	elseif k == "bags" then
		local v = GM.BagCount and GM.BagCount(c.id) or 0
		return v
	elseif k == "mail" then
		-- inbox contents mirror (Inventory.Count owns the caches) —
		-- goods bought, canceled, or mailed sit HERE between the
		-- transaction and the bags; owned-but-not-carried
		local v = (c.stock and c.stock.mail) or 0
		return v
	elseif k == "bank" or k == "gbank" or k == "alts"
		or k == "owned" then
		-- per-location counts off the same Inventory.Count row —
		-- bank is live-or-snapshot, alts is every other character
		local s = c.stock or {}
		local v = k == "bank" and s.bank or k == "gbank" and s.guild
			or k == "alts" and s.alts or s.total or 0
		return v
	elseif k == "mine" or k == "bids" then
		-- our posted lots / open bids whose bookKey matches — the
		-- same-variant rule: a suffixed ctx only sees its own rows
		local src = k == "mine" and "MineRows" or "BidRows"
		local v = {}
		local rs = GM.Inventory and GM.Inventory[src]
			and GM.Inventory[src]() or {}
		local BK = GM.AH and GM.AH.BookKey
		for _, r in ipairs(rs) do
			if r.id == c.id
				and (not BK or BK(r.id, r.key) == c.bookKey) then
				v[#v + 1] = r
			end
		end
		return v
	elseif k == "stock" then
		-- every-location inventory row {bags bank mail guild auction
		-- alts total allTotal} — Inventory.Count owns the caches,
		-- views ask the ctx
		local v = (GM.Inventory and GM.Inventory.Count
			and GM.Inventory.Count(c.id))
			or { bags = 0, bank = 0, mail = 0, guild = 0,
				auction = 0, alts = 0, total = 0, allTotal = 0 }
		return v
	elseif k == "lstats" then
		-- ledger per-item counters (buyQ/mailOutQ/paidQ…) — the raw
		-- itemStats row; renamed off "stock" which is the inventory
		-- row. Ledger.Stats() is the filtered display aggregate
		local v = GM.Ledger and GM.Ledger.db
			and GM.Ledger.db.itemStats
			and GM.Ledger.db.itemStats[c.id]
		return v
	elseif k == "points" then
		-- price-history series for charts — History owns the db
		local v = (GM.History and GM.History.Points
			and GM.History.Points(c.bookKey, nil)) or {}
		return v
	elseif k == "value" then
		-- farm-value composition: lowest corroborated market quote
		-- floored at vendor sell — the zone-value/pricing answer
		local v = GM.FarmValue and GM.FarmValue(c.id)
		return v
	elseif k == "vsell" then
		local v = GM.VendorSellPrice and GM.VendorSellPrice(c.id)
		return v
	elseif k == "quality" then
		local v = GM.ItemQuality and GM.ItemQuality(c.id)
		return v
	elseif k == "basis" then
		local v = GM.Ledger and GM.Ledger.Basis
			and GM.Ledger.Basis(c.id) or 0
		return v
	end
end

-- accepts (id, link, key) OR a row table ({id,link,key} or
-- {itemID,itemLink,itemKey} — both shapes normalize)
function GM.Ctx(id, link, key)
	if type(id) == "table" then
		local r = id
		id, link, key = r.id or r.itemID,
			r.link or r.itemLink, r.key or r.itemKey
	end
	key = key or (GM.AH and GM.AH.ItemKeyFromLink
		and GM.AH.ItemKeyFromLink(link)) or nil
	id = id or (key and key.itemID)
		or (link and GM.LinkID and GM.LinkID(link)) or nil
	if not id then return nil end
	return setmetatable({ id = id, key = key, _link = link }, ctxMT)
end

function GM.ItemQuality(id)
	if not id then return end
	local ok, q = pcall(function()
		return GetInfo and select(3, GetInfo(id)) end)
	q = ok and q or nil
	if type(q) ~= "number" then q = nil end
	if not q then ReqOnce(id) end
	return q
end

-- field-4 itemLevel — Forever itemStrings can lack it, nil is real
function GM.ItemILevel(id)
	if not id then return end
	local ok, l = pcall(function()
		return GetInfo and select(4, GetInfo(id)) end)
	l = ok and l or nil
	return type(l) == "number" and l or nil
end

-- field-8 max stack — 0/unsellable stack means nil
function GM.ItemMaxStack(id)
	if not id then return end
	local ok, ms = pcall(function()
		return GetInfo and select(8, GetInfo(id)) end)
	ms = ok and ms or nil
	return (type(ms) == "number" and ms > 0) and ms or nil
end

-- field-14 bindType: 0 none · 1 BoP · 2 BoE · 3 BoU · 4 quest —
-- callers name their own meaning (soulbound = 1 or 4)
function GM.ItemBind(id)
	if not id then return end
	local ok, b = pcall(function()
		return GetInfo and select(14, GetInfo(id)) end)
	b = ok and b or nil
	return type(b) == "number" and b or nil
end

-- BuyMerchantItem fails the whole call when the count crosses the
-- item's stack cap ("Internal Bag Error" — issue #21). Chunk the
-- purchase into stack-sized calls; the cap comes from the merchant's
-- own GetMerchantItemMaxStack (sold-in-stacks items can cap lower
-- than the item's normal max), the item itself (field 8), the
-- merchant's sale stack as fallback, and a single call as last resort
function GM.MerchantBuy(idx, n)
	if not (idx and n and n > 0 and BuyMerchantItem) then return end
	local max
	if GetMerchantItemMaxStack then
		local ok, ms = pcall(GetMerchantItemMaxStack, idx)
		if ok and type(ms) == "number" and ms > 0 then max = ms end
	end
	if not max then
		local link = GetMerchantItemLink and GetMerchantItemLink(idx)
		local id = link and GM.LinkID(link)
		max = id and GM.ItemMaxStack(id) or nil
	end
	if not max then
		local info = C_MerchantFrame and C_MerchantFrame.GetItemInfo
			and C_MerchantFrame.GetItemInfo(idx)
		max = info and info.stackCount
			and info.stackCount > 0 and info.stackCount or n
	end
	local want = n
	if GM.Ledger and GM.Ledger.SeedMoney then GM.Ledger.SeedMoney() end
	-- the BuyMerchantItem hook journals manual purchases — flag ours
	-- so the journal block below stays the single write for this buy
	if GM.Vendoring then GM.Vendoring._hookSkip = true end
	while n > 0 do
		local c = math.min(n, max)
		if not pcall(BuyMerchantItem, idx, c) then break end
		n = n - c
	end
	if GM.Vendoring then GM.Vendoring._hookSkip = nil end
	-- journal what actually bought — the money outflow is the real
	-- cost basis via ExpectBuy; the merchant slot price is only the
	-- fallback when no delta ever reads
	local bought = want - n
	if bought > 0 and GM.Ledger and GM.Ledger.ExpectBuy then
		local link = GetMerchantItemLink and GetMerchantItemLink(idx)
		local id = link and GM.LinkID(link)
		if id then
			GM.Ledger.ExpectBuy(id, bought,
				GM.Vendoring and GM.Vendoring.Price
				and GM.Vendoring.Price.buy(idx))
		end
	end
end

-- quality straight off a link's |cnIQN: prefix — item links carry
-- their own display data, which is all we have for items the
-- client's DB can't resolve (Forever customs like 249425)
function GM.LinkQuality(link)
	local q = link and link:match("|cnIQ(%d+):")
	return q and tonumber(q) or nil
end

-- display name straight off a link — [Name] inside the |h|h brackets
function GM.LinkName(link)
	return link and link:match("%[(.-)%]") or nil
end

-- rarity rgb for a FontString; nil -> caller's fallback
local GetQColor = C_Item and C_Item.GetItemQualityColor
function GM.QualityColor(q)
	if q and GetQColor then
		local ok, r, g, b = pcall(GetQColor, q)
		if ok and r then return r, g, b end
	end
	local c = q and ITEM_QUALITY_COLORS and ITEM_QUALITY_COLORS[q]
	if c then return c.r, c.g, c.b end
end

-- name-column color: rarity when known, theme key otherwise.
-- One call returns the full r,g,b triple for SetTextColor.
function GM.NameColor(id, fallbackKey)
	local r, g, b = GM.QualityColor(id and GM.ItemQuality(id))
	if r then return r, g, b end
	return GM.RGB(fallbackKey or "text")
end

-- "|cffrrggbb" embed for quality-colored names inside strings;
-- nil when quality unknown so callers can fall back to GM.CC
function GM.QHex(id)
	local r, g, b = GM.QualityColor(id and GM.ItemQuality(id))
	if not r then return end
	return format("|cff%02x%02x%02x",
		floor(r * 255 + 0.5), floor(g * 255 + 0.5), floor(b * 255 + 0.5))
end

-- Blizzard's default modified-click chain for an item: whatever
-- binding resolves first (CHATLINK/dressup/compare/questwatch)
-- via HandleModifiedItemClick, then the context transfer — bank
-- deposit, vendor sell, mail attach, gbank deposit — when the
-- matching frame is open and the item is in bags. The context
-- path is gated on a frame being open because bare
-- UseContainerItem would otherwise USE the item. Returns true
-- when something fired.
-- rawHMIC is captured at load, BEFORE AHUI wraps the global for
-- its shop-search hook: this function wants Blizzard's default
-- chain, not every installed hook — calling the wrapped global
-- can recurse (C stack overflow on a mat-row click, 2026-11-19).
local rawHMIC = HandleModifiedItemClick
-- callers holding a variant link/key pass it — rebuilding from the
-- id loses itemString field 7 (the suffix) and the pasted link
-- reads as the base item ("Hillborne Axe", never "…of Defense")
function GM.ModifiedItemClick(id, variantLink, itemKey, name)
	local link = GM.ItemDisplayLink(id, variantLink, itemKey, name)
	local h = rawHMIC or HandleModifiedItemClick
	if link and h and h(link) then
		return true
	end
	local open = (BankFrame and BankFrame:IsShown())
		or (MerchantFrame and MerchantFrame:IsShown())
		or (MailFrame and MailFrame:IsShown())
		or (GuildBankFrame and GuildBankFrame:IsShown())
	if not open then return end
	local loc = GM.AH and GM.AH.FindInBags and GM.AH.FindInBags(id)
	if loc and loc.GetBagAndSlot then
		local Use = C_Container and C_Container.UseContainerItem
			or UseContainerItem
		if Use then Use(loc:GetBagAndSlot()) return true end
	end
end

-- item:/currency: link (or hyperlink fragment) -> numeric itemID.
-- The "item:(%d+)" pattern in one place — every call site used to
-- re-inline it.
function GM.LinkID(link)
	return link and tonumber(link:match("item:(%d+)"))
end

function GM.ItemLink(id)
	if not id then return end
	return select(2, GetInfo(id)) or nil
end

function GM.OnItemInfoLoaded(fn) tinsert(GM.itemWatch.cbs, fn) end

local iw = CreateFrame("Frame")
pcall(iw.RegisterEvent, iw, "GET_ITEM_INFO_RECEIVED")
iw:SetScript("OnEvent", function(_, e)
	GM.itemWatch.evts = (GM.itemWatch.evts or 0) + 1
	if GM.itemWatch.sched then return end
	GM.itemWatch.sched = true
	GM.itemWatch.bursts = (GM.itemWatch.bursts or 0) + 1
	GM.Time.After(0.25, function()
		GM.itemWatch.sched = nil
		for _, fn in ipairs(GM.itemWatch.cbs) do pcall(fn) end
	end)
end)

-- ===================== map projection =====================
-- C_Map.GetWorldPosFromMapPos AND C_Map.GetMapPosFromWorldPos
-- both return (uiMapID, position) — the position is the SECOND
-- value. Binding the first and indexing it (v.x on a worldID
-- number) throws; a gather-UI centroid did exactly that and
-- froze the map pane on the previous map's tiles. Coords can
-- also come back protected on some builds, so the field reads
-- stay inside a pcall too. Both helpers return nil on any
-- failure — callers treat nil as "can't project", never as
-- zero, and apply their own bounds checks when needed.

-- world yards (north,west on world `worldID`) -> map coords on
-- mapID. Returns x,y in 0..1 space or nil.
--
-- Two projection paths, affine first: the map->world transform
-- is affine on every WoW map, so two corner reads through
-- GetWorldPosFromMapPos pin the inverse exactly — and the answer
-- is frame-exact by construction because it inverts the SAME
-- function our records' n,w were projected through. Forever's
-- GetMapPosFromWorldPos is unreliable (returns nil for in-map
-- positions), which used to leave world->map dead: records fell
-- back to stored x,y and stale-frame coords drew on the wrong
-- zone. Only successes are cached — map data can be unloaded at
-- early login and the next call should retry.
local mapRectCache = {}
function GM.MapPos(worldID, n, w, mapID)
	if not (C_Map and CreateVector2D and n and w and mapID)
		then return end
	local r = mapRectCache[mapID]
	if r == nil then
		if C_Map.GetWorldPosFromMapPos then
			-- three corners pin the full 2x2 affine — axis
			-- conventions differ by client (sim maps n->x, w->y;
			-- retail maps n->y, w->x) so the transform is solved,
			-- not assumed
			local n00, w00, c0 = GM.WorldPos(mapID, 0, 0)
			local n10, w10 = GM.WorldPos(mapID, 1, 0)
			local n01, w01, c1 = GM.WorldPos(mapID, 0, 1)
			if n00 and n10 and n01 and c0 == c1 then
				local a, b = n10 - n00, n01 - n00
				local c, d = w10 - w00, w01 - w00
				local det = a * d - b * c
				if det ~= 0 then
					r = { c = c0, n0 = n00, w0 = w00,
						a = a, b = b, cc = c, d = d,
						det = det }
					mapRectCache[mapID] = r
				end
			end
		end
	end
	if r and (worldID or 0) == r.c then
		local dn, dw = n - r.n0, w - r.w0
		return (dn * r.d - r.b * dw) / r.det,
			(r.a * dw - r.cc * dn) / r.det
	end
	if not C_Map.GetMapPosFromWorldPos then return end
	local ok, _, p = pcall(C_Map.GetMapPosFromWorldPos,
		worldID or 0, CreateVector2D(n, w), mapID)
	local okV, x, y = pcall(function()
		if p and p.x and p.y then return p.x, p.y end
	end)
	if ok and okV and x then return x, y end
end

-- the canonical continent id of a map's world space: what
-- GetWorldPosFromMapPos reports for the pinned transform. This is
-- THE meaning of a record's c — records captured via UnitPosition
-- carry its 4th return instead, which is Forever's INSTANCE id
-- (always 1 on the main world), not the continent. Half the DB
-- mislabels Eastern Kingdoms records as continent 1 that way and
-- every c-gate then drops them as foreign
function GM.MapCont(mapID)
	if not mapID then return end
	if mapRectCache[mapID] == nil then
		GM.MapPos(0, 0, 0, mapID) -- pin the transform; we want its c
	end
	local r = mapRectCache[mapID]
	return r and r.c
end

-- heal a record's c to the canonical continent of its own map
-- frame. Cheap no-op once healed: a weak set remembers the map a
-- record was healed under so the pairwise proximity scans
-- (CoalesceZones' ZonesNear -> DistYd) don't re-resolve MapCont
-- per pair — only per record. Records without a map keep whatever
-- they carried
local healedCont = setmetatable({}, { __mode = 'k' })
function GM.HealCont(rec)
	local m = rec and rec.map
	if not m or healedCont[rec] == m then return end
	local hc = GM.MapCont(m)
	if hc ~= nil then
		rec.c = hc
		healedCont[rec] = m
	end
end

-- map coords on mapID -> world yards (north,west). Returns
-- n,w,worldID or nil (the id is third so n,w callers are
-- unaffected — world-marks need it to re-project cross-map)
function GM.WorldPos(mapID, x, y)
	if not (C_Map and C_Map.GetWorldPosFromMapPos
		and CreateVector2D and x and y and mapID) then return end
	local ok, wid, p = pcall(C_Map.GetWorldPosFromMapPos,
		mapID, CreateVector2D(x, y))
	local okV, n, w = pcall(function()
		if p and p.x and p.y then return p.x, p.y end
	end)
	if ok and okV and n then return n, w, wid end
end
