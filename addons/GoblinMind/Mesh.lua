local _, GM = ...
local L = GM.L or function(s) return s end

-- Mesh feed (mesh-feed-proposal): diffs over addon comms, never
-- books. Every install joins a hidden custom channel; after a book
-- scan it broadcasts sale events (S) and changed-min-buyout beacons
-- (M). Received records are staged into GM.db.mesh for the brain —
-- beacons become remote books in the emit merge, events become
-- remote sale records. The seq/ack handshake mirrors bugReports:
-- the brain emits the max seq it consumed and we purge locally.

GM.Mesh = {}
local M = GM.Mesh

local PREFIX = "GoblinMind"
local CH_A, CH_B = "goblinmindx", "goblinwritx"
-- v2 channel split: market diffs (S/M) and writ traffic ride
-- separate buses. Writ records are rare but heavy — a 50-message
-- snapshot stream must never starve a sale hint, and vice versa.
local WRIT_KINDS = { T=1, D=1, Q=1, F=1, P=1, N=1, W=1, w=1, Z=1,
                     I=1, i=1, O=1, V=1, y=1 }
local function ChanFor(kind)
	return WRIT_KINDS[kind] and CH_B or CH_A
end
local MAX_MSG = 240          -- wire cap is 255; leave header room
local SEND_GAP = 0.35        -- pace sends — addon comms are throttled
local STAGE_CAP = 400        -- staged records kept per list
local MAX_BCAST = 120        -- records per book broadcast (per kind)

-- raw tl bucket -> lower bound on seconds remaining (mirrors the
-- brain's TL_LOWER): gone while elapsed < bound = confident sale
local TL_LOWER = { 0, 1800, 7200, 43200, 172800 }

local Send = C_ChatInfo and C_ChatInfo.SendAddonMessage
	or SendAddonMessage
local RegPrefix = C_ChatInfo and C_ChatInfo.RegisterAddonMessagePrefix
local chanID, sendQ, pumping = {}, {}, false
M.stats = { sent = 0, heard = 0, lastSend = nil, lastHear = nil }

-- ============ probe counters (/goblin meshprobe) ============
-- live equivalents of what test_mesh_sim reads off its wire log:
-- per-kind message/record tallies (channel and whisper kept apart —
-- W/w/Z/Q ride both transports) plus round-trip marks for the relay
-- tunnel. Session-only; ProbeReset() opens a clean window.
local TRIP_CAP = 64           -- open marks kept per trip kind

local function NewProbe()
	return { t0 = time(), tx = {}, rx = {}, wtx = {}, wrx = {},
		drop = 0, cut = 0, advSkip = 0, trips = {},
		nodeBase = GM.Gather and GM.Gather.sharedRx or 0,
		presBase = GM.Gather and GM.Gather.presRx or 0 }
end
M.probe = NewProbe()

function M.ProbeReset()
	M.probe = NewProbe()
end

-- one wire message -> kind tally; records = comma-joined body rows
local function Tally(tab, msg)
	local kind, body = tostring(msg):match("^%d+|(%a+)|[^|]*|?(.*)$")
	if not kind then return end
	local e = tab[kind]
	if not e then e = { m = 0, r = 0 } tab[kind] = e end
	e.m = e.m + 1
	local _, commas = (body or ""):gsub(",", "")
	e.r = e.r + commas + 1
end

local function Trip(name)
	local tr = M.probe.trips[name]
	if not tr then
		tr = { open = {}, nOpen = 0, sent = 0, ok = 0, fail = 0,
			lost = 0, quiet = 0, rtt = 0, rttMax = 0 }
		M.probe.trips[name] = tr
	end
	return tr
end

-- request left: start a round-trip clock under (name, key). A
-- re-open of a live key restarts it (a retried register is one trip)
function M.TripOpen(name, key)
	if key == nil then return end
	local tr = Trip(name)
	if not tr.open[key] then
		if tr.nOpen >= TRIP_CAP then return end
		tr.nOpen = tr.nOpen + 1
	end
	tr.sent = tr.sent + 1
	tr.open[key] = GetTime()
end

-- answer arrived: outcome nil = ok (rtt recorded), "fail" = the
-- far side rejected it, "lost" = gave up waiting, "quiet" = no
-- reply where silence is the protocol's answer (nothing newer to
-- stream / no error by TTL). Unknown keys
-- no-op, so close sites can fire on every answer
function M.TripClose(name, key, outcome)
	local tr = key ~= nil and M.probe.trips[name]
	local t0 = tr and tr.open[key]
	if not t0 then return end
	tr.open[key] = nil
	tr.nOpen = tr.nOpen - 1
	if outcome == "fail" then tr.fail = tr.fail + 1
	elseif outcome == "lost" then tr.lost = tr.lost + 1
	elseif outcome == "quiet" then tr.quiet = tr.quiet + 1
	else
		local dt = math.max(0, GetTime() - t0)
		tr.ok = tr.ok + 1
		tr.rtt = tr.rtt + dt
		if dt > tr.rttMax then tr.rttMax = dt end
	end
end

-- ============ channel lifecycle ============

local function FindChannel(name)
	-- first return is the channel number; return 3 is the
	-- INSTANCE id (0 in the world) — reading it as the channel
	-- id left the join state at "not joined" forever
	local id = GetChannelName(name)
	return tonumber(id) or 0
end

local function ChanID(name)
	local id = chanID[name]
	if not id or id == 0 then
		id = FindChannel(name)
		chanID[name] = id
	end
	return id or 0
end

local function TryJoin(tries)
	local missing = false
	for _, ch in ipairs({ CH_A, CH_B }) do
		if ChanID(ch) == 0 then
			JoinChannelByName(ch)
			if ChanID(ch) == 0 then missing = true end
		end
	end
	if missing and tries < 5 then
		GM.Time.After(5, function() TryJoin(tries + 1) end)
	end
end

-- ============ send path ============

local function Pump()
	if not pumping then return end
	local msg = tremove(sendQ, 1)
	if not msg then pumping = false return end
	if type(msg) == "table" and msg.target then
		-- whisper transport — the relay tunnel rides directed
		-- comms to a specific peer, not the shared channel
		local ok, sent = pcall(Send, PREFIX, msg.msg, "WHISPER",
			msg.target)
		if ok and sent ~= false then
			M.stats.sent = M.stats.sent + 1
			M.stats.lastSend = time()
			Tally(M.probe.wtx, msg.msg)
		end
	elseif type(msg) == "table" then
		-- channel send — msg.pred is a dequeue-time suppression
		-- check (cancellation must reach QUEUED records, not just
		-- flag intent: a 50-row stream already in sendQ can't be
		-- un-sent once Pump takes it)
		local dead = msg.pred and msg.pred()
		if dead then
			M.probe.cut = M.probe.cut + 1
			GM.Time.After(SEND_GAP, Pump)
			return
		end
		local ch = ChanID(msg.ch)
		if ch > 0 then
			local ok, sent = pcall(Send, PREFIX, msg.msg,
				"CHANNEL", ch)
			if ok and sent ~= false then
				M.stats.sent = M.stats.sent + 1
				M.stats.lastSend = time()
				Tally(M.probe.tx, msg.msg)
			end
		else
			-- channel lost: bounded retry, then drop. Spinning on
			-- the head message wedges the whole queue — with two
			-- buses a dead writ channel must not starve market
			-- sends and whispers queued behind it (WoW caps
			-- custom channels, so a failed join is a real state)
			msg.tries = (msg.tries or 0) + 1
			if msg.tries <= 80 then
				tinsert(sendQ, 1, msg)
			else
				M.probe.drop = M.probe.drop + 1
			end
		end
	else
		-- legacy bare-string entry — market channel
		local ch = ChanID(CH_A)
		if ch > 0 then
			local ok, sent = pcall(Send, PREFIX, msg, "CHANNEL", ch)
			if ok and sent ~= false then
				M.stats.sent = M.stats.sent + 1
				M.stats.lastSend = time()
				Tally(M.probe.tx, msg)
			end
		else
			tinsert(sendQ, 1, msg)
		end
	end
	GM.Time.After(SEND_GAP, Pump)
end

-- walk the queue and drop entries whose suppress key matches —
-- this is how overheard answers silence queued duplicates BEFORE
-- they transmit (mDNS known-answer / Meshtastic overhear-cancel)
function M.Cancel(pred)
	for i = #sendQ, 1, -1 do
		local m = sendQ[i]
		if type(m) == "table" and m.key and pred(m) then
			tremove(sendQ, i)
		end
	end
end

local function Broadcast(recs, kind, key, pred)
	-- header: proto | kind | scope — scope lets receivers fold into
	-- the right books_by_scope bucket on their side
	local scope = GM.Scope()
	local head = "1|" .. kind .. "|" .. scope .. "|"
	local ch = ChanFor(kind)
	local buf = head
	for _, r in ipairs(recs) do
		if #buf + #r + 1 > MAX_MSG then
			sendQ[#sendQ + 1] = { msg = buf, ch = ch, key = key,
				pred = pred }
			buf = head
		end
		buf = buf .. (#buf > #head and "," or "") .. r
	end
	if #buf > #head then
		sendQ[#sendQ + 1] = { msg = buf, ch = ch, key = key,
			pred = pred }
	end
	if not pumping then pumping = true Pump() end
end

-- generic send for other modules — writ board uses kind "O"; the
-- M/S kinds stay owned by OnBook's book-diff machinery. Volatile
-- realtime records drop when the channel is down rather than queue
-- — a writ event that arrives late is worse than one that doesn't.
function M.Send(kind, recs, key, pred)
	if ChanID(ChanFor(kind)) == 0 then return end
	Broadcast(recs, kind, key, pred)
end

-- whisper transport: the writ relay tunnel — op envelopes and
-- board snapshots ride directed WHISPER comms between a tunneled
-- peer and its relay. Same 1|kind|scope|rec envelope, same pump
-- pacing; sends don't need the channel joined.
function M.Whisper(target, kind, rec)
	if not target or target == "" then return end
	sendQ[#sendQ + 1] = {
		msg = "1|" .. kind .. "|" .. (GM.Scope() or "")
			.. "|" .. rec,
		target = target,
	}
	if not pumping then pumping = true Pump() end
end

-- relay capability beacon: the boards THIS install can serve —
-- the ones its own backend pulls. A tunneled peer picks a serving
-- advertiser and whispers its envelopes there.
function M.Advertise()
	local bs = GoblinMindDB and GoblinMindDB.boards
	-- board:tag — the tag is our tracker's url hash; peers use it to
	-- serve snapshots only for boards on the SAME tracker (a foreign
	-- same-named board is a different swarm, never a refresh source)
	local tag = GM.Orders and GM.Orders.TrackerTag
		and GM.Orders.TrackerTag() or "-"
	local names = {}
	for b in pairs(bs or {}) do
		names[#names + 1] = b .. ":" .. tag
	end
	if #names == 0 then return end
	M._advT = GetTime()
	-- our own beacon is coverage we can't hear — Orders counts it
	-- explicitly so the Trickle-lite bound actually converges
	if GM.Orders and GM.Orders.relay then
		GM.Orders.relay.selfAdv = time()
	end
	M.Send("T", { table.concat(names, ",") })
end

-- ============ broadcast source: book diffs ============

-- fp = <key>:qty:unit[:tlb] — the key is a plain id or a variant
-- "v<id>:<sfx>:<lvl>", so fields 2+ parse from the right side
local TL_FP = "^(.-):(%d+):(%d+):?(%w*)$"
local function LotPrefix(fp)
	local a, b, c, t
	if fp:sub(1, 1) == "v" then
		a, b, c, t = fp:match("^(v%d+:%-?%d+:%d+):(%d+):(%d+):(%w*)$")
	else
		a, b, c, t = fp:match("^(%d+):(%d+):(%d+):(%w*)$")
	end
	if not a then a, b, c, t = fp:match(TL_FP) end
	return a and (a .. ":" .. b .. ":" .. c) or fp, t
end

-- called by AH.Finish after bookLots/book are swapped in. Computes
-- the same prefix-diff the brain does on the server side — S events
-- for disappeared lots, M beacons for mb changes.
local function ByWeight(a, b) return a.w > b.w end

local function SaleFields(prefix)
	local key, qty, unit = prefix:match("^(%d+):(%d+):(%d+)$")
	if key then return tonumber(key), qty, unit end
	key, qty, unit = prefix:match("^(v%d+:%-?%d+):(%d+):(%d+):%d+$")
	if key then return key, qty, unit end
	return prefix:match(TL_FP)
end

function M.OnBook(book, lots, prevBook, prevLots, prevT, checkpoint, scanT, keys)
	if ChanID(CH_A) == 0 then return end
	local now = scanT or time()
	local elapsed = math.max(0, now - (prevT or now))
	local sales, changes = {}, {}

	-- sale events — replicate scans only (browse carries no lots)
	if lots and prevLots then
		local newPrefix, oldPrefix, oldLower = {}, {}, {}
		for fp, n in pairs(lots) do
			local p = LotPrefix(fp)
			newPrefix[p] = (newPrefix[p] or 0) + n
			if checkpoint then checkpoint() end
		end
		for fp, n in pairs(prevLots) do
			local p, t = LotPrefix(fp)
			oldPrefix[p] = (oldPrefix[p] or 0) + n
			local b = tonumber(t)
			local lower = b and TL_LOWER[b + 1]
			if lower and (not oldLower[p] or lower < oldLower[p]) then
				oldLower[p] = lower
			end
			if checkpoint then checkpoint() end
		end
		local ev = {}
		for p, on in pairs(oldPrefix) do
			local gone = on - (newPrefix[p] or 0)
			if gone > 0 then
				local key, qty, unit = SaleFields(p)
				-- the wire anchors %d+ — a variant key carries colons
				-- and can't ride field 1. Emit its base itemID: a
				-- variant sale still counts toward the item's market
				-- vel, and the local lots keep full variant identity
				local iid = type(key) == "number" and key or key and (
					GM.AH.BookID and GM.AH.BookID(key) or tonumber(key))
				qty, unit = tonumber(qty), tonumber(unit)
				local cls = "u"
				local minL = oldLower[p]
				if minL then cls = elapsed < minL and "s" or "i" end
				if iid and qty and unit then
					ev[#ev + 1] = { i = iid, u = qty * gone, p = unit,
						l = gone, c = cls,
						w = qty * gone * unit }
				end
			end
			if checkpoint then checkpoint() end
		end
		if checkpoint then GM.AH.SortBookRows(ev, ByWeight, checkpoint, MAX_BCAST)
		else table.sort(ev, ByWeight) end
		for i = 1, math.min(#ev, MAX_BCAST) do
			local e = ev[i]
			sales[i] = e.i .. ":" .. e.u .. ":" .. e.p
				.. ":" .. e.c .. ":" .. e.l
		end
	end

	-- mb beacons — items whose min-buyout moved since the last book
	if book and prevBook then
		local ch = {}
		local function Add(id, e)
			-- variant keys stay out: the wire's field-1 %d+ anchor
			-- can't carry them and N variants beaconed under one
			-- base iid would fight each other's mb
			local o = prevBook[id]
			if type(id) == "number" and e.mb
				and (not o or o.mb ~= e.mb) then
				ch[#ch + 1] = { i = id, m = e.mb, s = e.sup or 0,
					w = math.abs(e.mb - (o and o.mb or 0)) }
			end
		end
		if keys then
			for _, id in ipairs(keys) do
				Add(id, book[id])
				checkpoint()
			end
		else
			for id, e in pairs(book) do Add(id, e) end
		end
		if checkpoint then GM.AH.SortBookRows(ch, ByWeight, checkpoint, MAX_BCAST)
		else table.sort(ch, ByWeight) end
		for i = 1, math.min(#ch, MAX_BCAST) do
			local c = ch[i]
			changes[i] = c.i .. ":" .. c.m .. ":" .. c.s
		end
	end
	if #sales > 0 then Broadcast(sales, "S") end
	if #changes > 0 then Broadcast(changes, "M") end
end

-- ============ receive path ============

-- newest staged mb beacon for itemID on a scope — the read side of
-- the mesh for ItemEntry's observation overlay: a beacon fresher than
-- the local book AND the emit is the freshest min-buyout we know.
-- `strict` (foreign-scope reads) requires the beacon be tagged to the
-- scope — untagged rows are legacy own-scope traffic.
function M.LatestMBFor(scope, itemID, strict)
	local st = GM.db and GM.db.mesh and GM.db.mesh.mb
	if not st or not scope then return end
	for i = #st, 1, -1 do
		local r = st[i]
		if r.i == itemID
			and (r.s == scope or (not strict and not r.s)) then
			return r
		end
	end
end

function M.LatestMB(itemID)
	return M.LatestMBFor(GM.Scope(), itemID, false)
end

local me
local function Stage(list, cap, rec)
	local st = GM.db.mesh[list]
	st[#st + 1] = rec
	GM.db.mesh.seq = (GM.db.mesh.seq or 0) + 1
	rec.q = GM.db.mesh.seq
	while #st > cap do tremove(st, 1) end
end

-- record-kind registry — one dispatch instead of a per-kind if-chain.
-- Handlers get (kind, scope, body, sender, t); adding a record kind is
-- one entry. Orders.lua owns all writ grammars — mesh just delivers.
local KINDS = {
	-- market bus (goblinmindx)
	S = function(_, scope, body, sender, t)
		for rec in body:gmatch("[^,]+") do
			local i, u, p, c, l = rec:match(
				"^(%d+):(%d+):(%d+):(%a):(%d+)$")
			if i and u and p and tonumber(p) > 0
				and tonumber(p) < 1e12 then
				Stage("ev", STAGE_CAP, { t = t, s = scope,
					i = tonumber(i), u = tonumber(u),
					p = tonumber(p), l = tonumber(l) or 1,
					c = c })
			end
		end
	end,
	M = function(_, scope, body, sender, t)
		for rec in body:gmatch("[^,]+") do
			local i, m, s = rec:match("^(%d+):(%d+):(%d+)$")
			if i and m and tonumber(m) > 0
				and tonumber(m) < 1e12 then
				-- supply rides as sup — Stage stamps q with the seq
				Stage("mb", STAGE_CAP, { t = t, s = scope,
					i = tonumber(i), m = tonumber(m),
					sup = tonumber(s) or 0 })
			end
		end
	end,
	-- writ bus (goblinwritx)
	T = function(_, _, body, sender) -- relay capability -> peer map
		if GM.Orders and GM.Orders.RelayPeer then
			GM.Orders.RelayPeer(body, sender)
		end
	end,
	-- discovery probe — v2: Orders decides whether WE are needed
	-- (coverage suppression) and answers on jitter. The v1 "every
	-- client re-beacons" rule was an N-squared storm at scale
	D = function(_, _, body, sender)
		if GM.Orders and GM.Orders.MeshProbe then
			GM.Orders.MeshProbe(body, sender)
		end
	end,
	-- board query — v2: servers answer with small offers (F); the
	-- asker picks one source (P) which alone streams
	Q = function(_, _, body, sender)
		if GM.Orders and GM.Orders.MeshQuery then
			GM.Orders.MeshQuery(body, sender)
		end
	end,
	F = function(_, _, body, sender)
		if GM.Orders and GM.Orders.MeshOffer then
			GM.Orders.MeshOffer(body, sender)
		end
	end,
	P = function(_, _, body, sender)
		if GM.Orders and GM.Orders.MeshPull then
			GM.Orders.MeshPull(body, sender)
		end
	end,
	-- stream announcement — binds (board,gen) to a sender + tracker
	-- tag; ingest only admits pinned streams. Kind is "N" not "S":
	-- the S entry above owns price-scan records
	N = function(_, _, body, sender)
		if GM.Orders and GM.Orders.StreamStart then
			GM.Orders.StreamStart(body, sender)
		end
	end,
	-- distributed item search — servers answer with 'i' rows
	I = function(_, _, body, sender)
		if GM.Orders and GM.Orders.MeshItemQuery then
			GM.Orders.MeshItemQuery(body, sender)
		end
	end,
	-- item-search responses — rows batch comma-joined
	i = function(_, _, body, sender)
		for rec in (body or ""):gmatch("[^,]+") do
			local f = {}
			for s in (rec .. ";"):gmatch("(.-);") do f[#f + 1] = s end
			if GM.Orders and GM.Orders.ItemIngest then
				GM.Orders.ItemIngest(f, sender)
			end
		end
	end,
	-- writ overlay events — volatile; Orders owns confirmation/drop
	O = function(_, _, body)
		if GM.Orders and GM.Orders.MeshEvent then
			for rec in body:gmatch("[^,]+") do
				GM.Orders.MeshEvent(rec)
			end
		end
	end,
	-- crafting-writ v2 overlay events — Writs owns its grammar
	V = function(_, _, body)
		if GM.Writs and GM.Writs.MeshEvent then
			for rec in body:gmatch("[^,]+") do
				GM.Writs.MeshEvent(rec)
			end
		end
	end,
	-- gather-node trickle share — spawn points observed by peers;
	-- Gather owns merge + the one-hop rule
	G = function(_, _, body, sender)
		if GM.Gather and GM.Gather.MeshNodeIn then
			for rec in (body or ""):gmatch("[^,]+") do
				local f = {}
				for s in (rec .. ";"):gmatch("(.-);") do f[#f + 1] = s end
				GM.Gather.MeshNodeIn(f, sender)
			end
		end
	end,
	-- presence heartbeats — who farms where; Gather owns the peer
	-- table + the crowd reads off it
	L = function(_, _, body, sender)
		if GM.Gather and GM.Gather.MeshPresenceIn then
			for rec in (body or ""):gmatch("[^,]+") do
				local f = {}
				for s in (rec .. ";"):gmatch("(.-);") do f[#f + 1] = s end
				GM.Gather.MeshPresenceIn(f, sender)
			end
		end
	end,
}

-- snapshot stream rows (W/w/Z) — batched comma-joined; ingest only
-- admits streams its N pinned. Three letters, one handler.
local function StreamRows(kind, _, body, sender)
	for rec in (body or ""):gmatch("[^,]+") do
		local f = {}
		for s in (rec .. ";"):gmatch("(.-);") do f[#f + 1] = s end
		if GM.Orders and GM.Orders.RelayIngest then
			GM.Orders.RelayIngest(kind, f, sender)
		end
	end
end
KINDS.W, KINDS.w, KINDS.Z = StreamRows, StreamRows, StreamRows
KINDS.y = StreamRows   -- roster rows land in the same gen-pinned ingest

local function OnAddon(_, prefix, msg, ctype, sender)
	if prefix ~= PREFIX then return end
	-- UnitName is "Unknown Entity" before PLAYER_LOGIN — never cache
	-- that, or the echo filter stays broken for the whole session
	if not me then
		local n = UnitName("player")
		if n and n ~= "Unknown Entity" then me = n end
	end
	if me and sender and GM.SameChar
		and GM.SameChar(sender) then
		return -- own echo
	end
	if not GM.db then return end
	local proto, kind, scope, body = msg:match(
		"^(%d+)|([%a]+)|([^|]*)|?(.*)$")
	if proto ~= "1" or not body then return end
	if ctype == "WHISPER" then
		-- relay tunnel records (R/Q/W/w/Z/Y) — Orders.lua owns the
		-- grammar; mesh just delivers
		M.stats.heard = M.stats.heard + 1
		M.stats.lastHear = time()
		Tally(M.probe.wrx, msg)
		if GM.Orders and GM.Orders.MeshWhisper then
			GM.Orders.MeshWhisper(kind, body, sender)
		end
		return
	end
	if ctype ~= "CHANNEL" then return end
	GM.db.mesh = GM.db.mesh or { ev = {}, mb = {}, seq = 0 }
	local t = time()
	M.stats.heard = M.stats.heard + 1
	M.stats.lastHear = t
	Tally(M.probe.rx, msg)
	local h = KINDS[kind]
	if h then h(kind, scope, body, sender, t) end
end

-- test injector — stages a fake wire sale event + beacon without
-- comms, so the staging->brain-consume->emit path can be verified
-- solo (/run GoblinMind.Mesh.Test()). Own echoes are dropped by
-- design, so a real second sender is needed for CHAT_MSG_ADDON.
function M.Test()
	GM.db.mesh = GM.db.mesh or { ev = {}, mb = {}, seq = 0 }
	Stage("ev", STAGE_CAP, { t = time(), s = GM.Scope(),
		i = 2318, u = 40, p = 420, l = 2, c = "s" })
	Stage("mb", STAGE_CAP, { t = time(), s = GM.Scope(),
		i = 2589, m = 2500, sup = 500 })
	GM.Print("mesh: staged test event + beacon — reload to flush SV")
end

-- ============ status ============

local function Ago(t)
	if not t then return "never" end
	local s = time() - t
	if s < 90 then return s .. "s ago" end
	if s < 5400 then return format("%dm ago", floor(s / 60)) end
	if s < 129600 then return format("%dh ago", floor(s / 3600)) end
	return ">36h ago"
end

function M.Status()
	local db = GoblinMindDB or {}
	local st = GM.db and GM.db.mesh or {}
	local nScopes = 0
	for _ in pairs(db.realms or {}) do nScopes = nScopes + 1 end
	GM.Print(format("feed: %s · DB %s · %d scopes",
		db.feed or "?", Ago(db.generated), nScopes))
	GM.Print(format("mesh: %s · sent %d (%s) · heard %d (%s) · staged %d ev / %d mb · seq %d · ack %s",
		(ChanID(CH_A) > 0 and CH_A or "-") .. "/"
			.. (ChanID(CH_B) > 0 and CH_B or "-"),
		M.stats.sent, Ago(M.stats.lastSend),
		M.stats.heard, Ago(M.stats.lastHear),
		st.ev and #st.ev or 0, st.mb and #st.mb or 0,
		st.seq or 0, tostring(db.meshAck or "—")))
	local be = db.backend or {}
	GM.Print(format("backend: %s%supload %s%s · pull %s%s · %d install%s",
		be.url and (be.url .. " · ") or "",
		(not be.url and not be.pull and not be.up and not be.peers)
			and "not configured (/goblin backend) — " or "",
		Ago(be.up and be.up.t),
		be.up and (be.up.ok and "" or " (failed)") or "",
		Ago(be.pull and be.pull.t),
		be.pull and (be.pull.ok and "" or " (failed)") or "",
		be.peers or 0, be.peers == 1 and "" or "s"))
	-- writ boards: local pulls are served by our tracker; remote
	-- boards are T-beacon discovered and ride the whisper tunnel
	if GM.Orders then
		local OR = GM.Orders
		local loc, rem = {}, {}
		for _, b in ipairs(OR.Boards and OR.Boards() or {}) do
			local bd = OR.Board(b)
			local open = 0
			for _, o in ipairs(bd and bd.orders or {}) do
				if (o.state or "open") == "open" then open = open + 1 end
			end
			local s = b .. " (" .. open .. " open)"
			if OR.IsRemote(b) then
				local np = 0
				for _ in pairs(OR.relay
						and OR.relay.peers[b] or {}) do
					np = np + 1
				end
				s = s .. " via " .. (OR.RelayServing(b) or "?")
					.. " (" .. np .. " peer" .. (np == 1 and "" or "s")
					.. ")"
					.. (OR.RelayCreds(b) and ""
						or " — registering")
				rem[#rem + 1] = s
			else
				loc[#loc + 1] = s
			end
		end
		if #loc > 0 or #rem > 0 then
			GM.Print("boards: "
				.. (#loc > 0 and table.concat(loc, ", ") or "")
				.. (#loc > 0 and #rem > 0 and " · " or "")
				.. (#rem > 0 and ("mesh " .. table.concat(rem, ", "))
					or ""))
		end
		-- v2 mesh state: is our beacon suppressed (covered) or
		-- carrying discovery, how dense the swarm looks, and any
		-- offer-window asks / pinned streams in flight
		if OR.relay and OR.MeshDensity then
			local nboards, npeers = 0, 0
			for _, m in pairs(OR.relay.peers or {}) do
				nboards = nboards + 1
				for _ in pairs(m) do npeers = npeers + 1 end
			end
			local nasks, npins = 0, 0
			for _ in pairs(OR.relay.asks or {}) do nasks = nasks + 1 end
			for _ in pairs(OR.relay.src or {}) do npins = npins + 1 end
			local srvN = 0
			for _ in pairs(GoblinMindDB
					and GoblinMindDB.boards or {}) do
				srvN = srvN + 1
			end
			local state = "quiet (covered)"
			if srvN == 0 then state = "serving nothing"
			elseif OR.BeaconNeeded and OR.BeaconNeeded() then
				state = "advertising"
			end
			GM.Print(format("mesh v2: %s · %d senders/10m · "
				.. "%d peer%s on %d board%s%s",
				state, OR.MeshDensity(), npeers,
				npeers == 1 and "" or "s", nboards,
				nboards == 1 and "" or "s",
				(nasks + npins) > 0 and format(
					" · %d ask + %d stream%s in flight",
					nasks, npins, npins == 1 and "" or "s")
					or ""))
		end
		-- relay health: ops deferred behind register, our outbound
		-- forwarding queue (host side), and unacked staged ops
		local regq, out = 0, GM.db and GM.db.relayOut
		for _, q in pairs(GM.db and GM.db.relayPend or {}) do
			regq = regq + #q
		end
		local pendN = OR.Pending and #OR.Pending() or 0
		if regq > 0 or (out and #out > 0) or pendN > 0 then
			GM.Print(format("relay: %d op%s pending%s%s",
				pendN, pendN == 1 and "" or "s",
				regq > 0 and format(" · %d waiting for creds", regq)
					or "",
				out and #out > 0
					and format(" · forwarding %d for peers", #out)
					or ""))
		end
		local u, iid = OR.MyUUID and OR.MyUUID(),
			OR.MyInstallID and OR.MyInstallID()
		if u then
			GM.Print("install: " .. tostring(u)
				.. (iid and (" · tracker id " .. iid)
					or " · mesh-only (no tracker id)"))
		end
	end
	-- staged work waiting on the companion app — reports, connect
	-- and api requests queue in the SV until the watcher consumes them
	local q = 0
	for _, k in ipairs({ "bugReports", "backendReqs", "apiReqs" }) do
		local l = GM.db and GM.db[k]
		if l then q = q + #l end
	end
	if q > 0 then
		local age = GM.EmitAge and GM.EmitAge()
		GM.Print(format("queued: %d request%s/report%s — %s",
			q, q == 1 and "" or "s", q == 1 and "" or "s",
			(age and age <= 900)
				and "the companion app picks them up next cycle"
				or GM.CC("warn") .. "no companion app seen — start "
					.. "it from the app page (/goblin backend)|r"))
	end
end

-- ============ meshprobe report ============

local function Dur(s)
	s = math.max(0, s or 0)
	if s < 90 then return format(L("%ds"), floor(s)) end
	if s < 5400 then return format(L("%dm"), floor(s / 60)) end
	return format(L("%.1fh"), s / 3600)
end

local function MR(tab, kind)
	local e = tab[kind]
	return e and e.m or 0, e and e.r or 0
end

-- "tx 3 (45) · rx 2 (30)" — messages, records in parens when
-- batching makes them differ
local function TxRx(kind, recs)
	local p = M.probe
	local tm, tr = MR(p.tx, kind)
	local rm, rr = MR(p.rx, kind)
	if recs then
		return format(L("tx %d (%d) · rx %d (%d)"), tm, tr, rm, rr)
	end
	return format(L("tx %d · rx %d"), tm, rm)
end

local function TripLine(name, label, quiet)
	local tr = M.probe.trips[name]
	if not tr or tr.sent == 0 then return format(L("%s 0"), label) end
	local s = format(L("%s %d/%d"), label, tr.ok, tr.sent)
	if tr.ok > 0 then
		s = s .. format(L(" (avg %.1fs, max %.1fs)"), tr.rtt / tr.ok,
			tr.rttMax)
	end
	if tr.fail > 0 then s = s .. format(L(" · %d failed"), tr.fail) end
	if tr.lost > 0 then s = s .. format(L(" · %d lost"), tr.lost) end
	if tr.quiet > 0 then
		s = s .. format(L(" · %d %s"), tr.quiet, quiet or L("quiet"))
	end
	if tr.nOpen > 0 then s = s .. format(L(" · %d open"), tr.nOpen) end
	return s
end

local function KindSums(tab)
	local m = 0
	for _, e in pairs(tab) do m = m + e.m end
	return m
end

local function KindList(tx, rx, skip)
	local ks, seen = {}, {}
	for _, t in ipairs({ tx, rx }) do
		for k in pairs(t) do
			if not seen[k] and not (skip and skip[k]) then
				seen[k] = true
				ks[#ks + 1] = k
			end
		end
	end
	table.sort(ks)
	local out = {}
	for _, k in ipairs(ks) do
		out[#out + 1] = format("%s %d/%d", k, MR(tx, k), (MR(rx, k)))
	end
	return #out > 0 and table.concat(out, " ") or "-"
end

-- the report as lines — model read only; the slash command prints
function M.ProbeLines()
	local p, G, OR = M.probe, GM.Gather, GM.Orders
	local lines = {}
	local chA, chB = ChanID(CH_A) > 0, ChanID(CH_B) > 0
	local tx = KindSums(p.tx) + KindSums(p.wtx)
	local rx = KindSums(p.rx) + KindSums(p.wrx)
	lines[#lines + 1] = format(L("meshprobe · %s window · %s/%s · tx %d · rx %d · queue %d%s%s"),
		Dur(time() - (p.t0 or time())),
		chA and CH_A or (GM.CC("warn") .. format(L("%s down"), CH_A) .. "|r"),
		chB and CH_B or (GM.CC("warn") .. format(L("%s down"), CH_B) .. "|r"),
		tx, rx, #sendQ,
		p.drop > 0 and format(L(" · %d dropped"), p.drop) or "",
		p.cut > 0 and format(L(" · %d suppressed"), p.cut) or "")
	if rx == 0 then
		lines[#lines + 1] = GM.CC("warn")
			.. L("nothing heard yet — is a second install on this realm and both channels?") .. "|r"
	end
	-- beacons: M = min-buyout diffs (market bus), T = relay
	-- capability (writ bus); S sales ride alongside M
	local nb, np = 0, 0
	for _, m in pairs(OR and OR.relay and OR.relay.peers or {}) do
		nb = nb + 1
		for _ in pairs(m) do np = np + 1 end
	end
	lines[#lines + 1] = format(L("beacons: M %s · S %s · T %s%s · peers %d · boards %d"),
		TxRx("M", true), TxRx("S", true), TxRx("T"),
		p.advSkip > 0 and format(L(" (%d suppressed)"), p.advSkip) or "",
		np, nb)
	local merged = G and (G.sharedRx or 0) - (p.nodeBase or 0) or 0
	local _, grr = MR(p.rx, "G")
	lines[#lines + 1] = format(L("node trickle: G %s · %d merged%s"),
		TxRx("G", true), merged,
		grr > merged and format(L(" · %d deduped/rejected"), grr - merged)
			or "")
	local seen = G and (G.presRx or 0) - (p.presBase or 0) or 0
	lines[#lines + 1] = format(L("presence: L %s · heartbeats accepted %d · live peers %d"),
		TxRx("L"), seen, G and G.PeerCount and G.PeerCount() or 0)
	-- writ relay: tunneled side round trips (register -> Y creds,
	-- op -> confirmed/X, ask -> snapshot stream end) and host side
	-- forwarding (R in -> Y/X out)
	lines[#lines + 1] = format(L("relay trips: %s · %s · %s · %s (no success reply on the relay)"),
		TripLine("reg", L("creds")),
		TripLine("snap", L("snapshots"), L("already current")),
		TripLine("op", L("order ops")),
		TripLine("wop", L("writ ops"), L("no error by TTL")))
	local rin = MR(p.wrx, "R")
	local yo, xo = MR(p.wtx, "Y"), MR(p.wtx, "X")
	local out = GM.db and GM.db.relayOut
	lines[#lines + 1] = format(L("relay host: R in %d · Y out %d · X out %d · %d staged for watcher"),
		rin, yo, xo, out and #out or 0)
	lines[#lines + 1] = format(L("kinds tx/rx: channel %s · whisper %s"),
		KindList(p.tx, p.rx, { M = 1, S = 1, T = 1, G = 1, L = 1 }),
		KindList(p.wtx, p.wrx))
	return lines
end

function M.Probe()
	for _, l in ipairs(M.ProbeLines()) do GM.Print(l) end
end

-- ============ consume handshake + boot ============

-- the brain emits meshAck = max consumed seq; purge staged records
-- it has already folded into sales/books
function M.Purge()
	local st = GM.db and GM.db.mesh
	local ack = GoblinMindDB and GoblinMindDB.meshAck
	if not (st and ack) then return end
	for _, key in ipairs({ "ev", "mb" }) do
		local l = st[key]
		for i = #l, 1, -1 do
			if (l[i].q or 0) <= ack then tremove(l, i) end
		end
	end
end

local f = CreateFrame("Frame")
pcall(f.RegisterEvent, f, "CHAT_MSG_ADDON")
pcall(f.RegisterEvent, f, "PLAYER_LOGIN")
f:SetScript("OnEvent", function(_, ev, ...)
	if ev == "CHAT_MSG_ADDON" then
		OnAddon(nil, ...)
	elseif ev == "PLAYER_LOGIN" then
		if RegPrefix then pcall(RegPrefix, PREFIX) end
		GM.Time.After(4, function() TryJoin(0) end)
		GM.Time.After(8, M.Purge)
		if GM.Orders and GM.Orders.RelayStart then
			GM.Orders.RelayStart()
		end
		-- relay capability beacons — cadence low enough to be
		-- noise-free, frequent enough for peers to find us.
		-- v2: BeaconNeeded() suppresses the beacon when every
		-- board we serve is already covered by enough fresh
		-- beaconers (Trickle-lite — small swarms keep total
		-- coverage, big swarms stay quiet)
		local function advertise()
			if GM.Orders and GM.Orders.BeaconNeeded
				and not GM.Orders.BeaconNeeded() then
				M.probe.advSkip = M.probe.advSkip + 1
			else
				M.Advertise()
			end
		end
		GM.Time.After(30, function()
			advertise()
			local function advTick()
				advertise()
				GM.Time.After(280, advTick)
			end
			GM.Time.After(280, advTick)
		end)
		-- discovery probe: if no peer advertised a board we care
		-- about by the time we've settled, ask the channel. v2:
		-- DiscoveryNeeded() — covered boards don't probe, and a
		-- probe that got answered in the last 30s coalesces with
		-- the next asker's instead of stacking
		GM.Time.After(40, function()
			if not (GM.Orders and GM.Orders.DiscoveryNeeded
				and not GM.Orders.DiscoveryNeeded()) then
				M.Send("D", { "x" })
			end
		end)
	end
end)
