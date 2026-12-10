local _, GM = ...

-- Crafting writs v2 — open shops and point-to-point work requests
-- (craft-orders-proposal revision, 2026-11-26). The buy-order board
-- model flips: the CRAFTER publishes a roster ("open shop") on a
-- board; the customer browses rosters and addresses a writ — "make
-- this for me" — to that crafter's install uuid. Requests can also
-- ride real mail as GMW1-tagged letters for non-addon players.
--
-- Same staged-op transport as Orders.lua: the addon never talks to
-- the server. Ops stage into GoblinMindSettings.writQueue as
-- "wrt-<ts>-<n>|hex"; the watcher POSTs them; results return in
-- GoblinMindDB.writResults[rid]; roster pulls land in
-- GoblinMindDB.rosters[board]; the private inbox lands in
-- GoblinMindDB.writs = {in={...}, out={...}}. Everything is
-- flush-timescale — /reload refreshes the shop.

GM.Writs = {}
local W = GM.Writs

-- tiny flat-map JSON writer + hex staging — local copies per the
-- codebase convention (Settings.lua keeps its own HexEnc too)
local function hexenc(s)
	return (s:gsub(".", function(c)
		return string.format("%02x", c:byte())
	end))
end
local function unhex(h)
	return (h:gsub("..", function(p)
		return string.char(tonumber(p, 16))
	end))
end
local function jesc(s)
	return (tostring(s):gsub('[%z\1-\31\\"]', function(c)
		return string.format("\\u%04x", c:byte())
	end))
end
-- recursive JSON writer — offers carry nested rows so the flat
-- OpJSON can't pack them; the server json.loads() this string field
local function JEnc(v)
	local t = type(v)
	if t == "number" then return tostring(v) end
	if t == "boolean" then return v and "true" or "false" end
	if t == "string" then return '"' .. jesc(v) .. '"' end
	if t ~= "table" then return "null" end
	local n, isArr = 0, true
	for k in pairs(v) do
		n = n + 1
		if type(k) ~= "number" then isArr = false end
	end
	local parts = {}
	if isArr then
		for _, x in ipairs(v) do parts[#parts + 1] = JEnc(x) end
		return "[" .. table.concat(parts, ",") .. "]"
	end
	for k, x in pairs(v) do
		parts[#parts + 1] = '"' .. jesc(k) .. '":' .. JEnc(x)
	end
	return "{" .. table.concat(parts, ",") .. "}"
end
local function OpJSON(f)
	local parts = {}
	for k, v in pairs(f) do
		if type(v) == "number" then
			parts[#parts + 1] = '"' .. k .. '":' .. tostring(v)
		elseif type(v) == "boolean" then
			parts[#parts + 1] = '"' .. k .. '":' .. (v and "true" or "false")
		else
			parts[#parts + 1] = '"' .. k .. '":"' .. jesc(v) .. '"'
		end
	end
	return "{" .. table.concat(parts, ",") .. "}"
end

local function CharName()
	return (GM.OwnName and GM.OwnName())
		or (UnitName and UnitName("player")) or "?"
end

-- ============ identity (delegated to Orders when present) ============

function W.MyUUID()
	if GM.Orders and GM.Orders.MyUUID then return GM.Orders.MyUUID() end
	return GoblinMindDB and GoblinMindDB.backend
		and GoblinMindDB.backend.install or nil
end

function W.MyBoards()
	local out, seen = {}, {}
	local be = GoblinMindDB and GoblinMindDB.backend
	for _, b in ipairs(be and be.boards or {}) do
		if not seen[b] then seen[b] = true; out[#out + 1] = b end
	end
	for b in pairs(GoblinMindDB and GoblinMindDB.rosters or {}) do
		if not seen[b] then seen[b] = true; out[#out + 1] = b end
	end
	table.sort(out)
	return out
end

-- ============ roster: what my shop sells ============
-- Sources: the crafting scan's learned recipes (craft) + services
-- (enchant/lock work — no output item), plus hand-entered services in
-- GM.db.shopOffers. Per-offer terms (price, who supplies mats, note)
-- persist in GM.db.shopTerms[ref] so republishing keeps the shop's
-- pricing across sessions.

local function TermsFor(ref)
	local t = GM.db and GM.db.shopTerms and GM.db.shopTerms[ref]
	return (type(t) == "table") and t or {}
end

-- MY SHOP writes these: on/off, price, mats policy, note — all
-- persist so republishing keeps the shop's pricing across sessions
function W.SetTerms(ref, key, val)
	if not (GM.db and ref) then return end
	GM.db.shopTerms = GM.db.shopTerms or {}
	local t = GM.db.shopTerms[ref] or {}
	t[key] = val
	GM.db.shopTerms[ref] = t
end

function W.Terms(ref)
	return TermsFor(ref)
end

-- one intent per item (D2): the term row's intent field is the
-- standing side — craft (work-for-hire roster offer) and sell
-- (goods listing, ad only). buy/prepaid are NOT stored — they
-- are live board orders; the row's effective intent derives from
-- the open order, not a flag. SET stamps the initiating toon
-- (replaces the recipe-stamp attribution layer).
local INTENTS = { craft = true, sell = true }

function W.SetIntent(ref, intent, opts)
	if not (GM.db and ref) then return nil end
	if intent ~= nil and not INTENTS[intent] then return nil end
	GM.db.shopTerms = GM.db.shopTerms or {}
	local t = GM.db.shopTerms[ref] or {}
	t.intent = intent
	t.on = nil
	t.toon = CharName()
	if opts then
		for k, v in pairs(opts) do t[k] = v end
	end
	GM.db.shopTerms[ref] = t
	GM.db.shopDirty = true
	return t
end

-- effective standing intent for a ref: "craft" | "sell" | nil
function W.Intent(ref)
	local t = TermsFor(ref)
	return INTENTS[t.intent] and t.intent or nil
end

-- unpublished-drift flag for the PUBLISH badge
function W.ShopDirty()
	return GM.db and GM.db.shopDirty and true or false
end

-- profession → owning toon, inferred from stamped rows: a recipe
-- scanned before toon-stamps existed has no owner — guess its
-- profession's known owner rather than crediting whoever happens
-- to be publishing (the "alt owns my Engineer's offers" bug).
-- Two stamped owners for one prof → ambiguous → don't guess.
-- a stamp is a claim that char knows the recipe — a char whose
-- recorded prof list lacks the profession provably can't (foreign-
-- session scans stamped lies). nil recorded list = unknown →
-- benefit of the doubt.
local function TrustedStamp(toon, prof)
	if not toon then return nil end
	local known = GM.db and GM.db.charProfs
	local tk = (GM.FirstName and GM.FirstName(toon)) or toon
	local cp = known and known[tostring(tk):lower()]
	if cp and not cp[tostring(prof or ""):lower()] then return nil end
	return toon
end

local function ProfOwners()
	local own = {}
	for _, tbl in ipairs({ GoblinMindCrafting
			and GoblinMindCrafting.recipes,
			GoblinMindCrafting and GoblinMindCrafting.services }) do
		for _, r in pairs(tbl or {}) do
			if type(r) == "table" and r.toon and r.prof then
				local stamp = TrustedStamp(r.toon, r.prof)
				if stamp then
					local k = tostring(r.prof):lower()
					if own[k] == nil then own[k] = stamp
					elseif own[k] ~= stamp then own[k] = false end
				end
			end
		end
	end
	return own
end

function W.RosterOffers()
	-- the offer set is the TERMS STORE, not the recipe scan: an
	-- item/service ships on the roster iff its ref carries a
	-- standing intent (D2). Item refs i:<id> resolve name/icon
	-- from the item pipeline; s:<id> + custom refs keep their
	-- scanned/hand-entered records. on is always true — an
	-- intent being stored IS the listing.
	local out = {}
	for ref, t in pairs(GM.db and GM.db.shopTerms or {}) do
		local kind, id = tostring(ref):match("^(%l+):(%d+)$")
		id = tonumber(id)
		local intent = t.intent
		if intent == "craft" or intent == "sell" then
			if kind == "i" and id then
				local name = GM.ItemNameOr
					and GM.ItemNameOr(id) or ("item " .. id)
				-- opportunistic recipe join — a craftable item's
				-- prof/numMade enrich the offer; absent is fine
				local prof, numMade
				for _, r in pairs(GoblinMindCrafting
						and GoblinMindCrafting.recipes or {}) do
					if r.itemID == id then
						prof, numMade = r.prof, r.numMade
						break
					end
				end
				out[#out + 1] = {
					ref = ref, name = tostring(name):gsub(";", " "),
					prof = prof and prof:gsub(";", " ") or nil,
					itemID = id,
					kind = intent == "sell" and "goods" or "craft",
					numMade = numMade or 1, on = true,
					toon = t.toon or CharName(),
					price = t.price, mats = t.mats, qty = t.qty,
					note = t.note
						and tostring(t.note):gsub(";", " ") or nil,
				}
			elseif kind == "s" and id then
				local r = GoblinMindCrafting
					and GoblinMindCrafting.services
					and GoblinMindCrafting.services[id]
				if r and r.name then
					out[#out + 1] = {
						ref = ref,
						name = r.name:gsub(";", " "),
						prof = r.prof
							and r.prof:gsub(";", " ") or nil,
						kind = "service", on = true,
						toon = t.toon or r.toon or CharName(),
						price = t.price, mats = t.mats,
						note = t.note
							and t.note:gsub(";", " ") or nil,
					}
				end
			else
				-- hand-entered shopOffers refs (arbitrary strings,
				-- including prefix:num forms like k:1)
				local s
				for _, e in ipairs(GM.db.shopOffers or {}) do
					if e.ref == ref then s = e break end
				end
				if s and s.name and not ref:find(";") then
					out[#out + 1] = {
						ref = ref,
						name = tostring(s.name):gsub(";", " "),
						prof = s.prof
							and tostring(s.prof):gsub(";", " ") or nil,
						kind = s.kind == "service" and "service"
							or "craft",
						itemID = s.itemID, on = true,
						toon = t.toon or s.toon
							and tostring(s.toon):gsub(";", " ")
							or CharName(),
						price = t.price or s.price,
						mats = t.mats or s.mats,
						note = (t.note or s.note)
							and tostring(t.note or s.note)
								:gsub(";", " "),
					}
				end
			end
		end
	end
	table.sort(out, function(a, b)
		return tostring(a.name) < tostring(b.name)
	end)
	return out
end

-- resolve an offer ref back to scan data (mats, icon item)
function W.Resolve(ref)
	local kind, id = tostring(ref or ""):match("^(%l+):(%d+)$")
	id = tonumber(id)
	if kind == "i" then
		-- item offer: opportunistic recipe join feeds Suggest's
		-- mats floor; the record stands without one
		local rec = { itemID = id,
			name = GM.ItemNameOr and GM.ItemNameOr(id) }
		for _, r in pairs(GoblinMindCrafting
				and GoblinMindCrafting.recipes or {}) do
			if r.itemID == id and r.mats then
				rec.mats = r.mats
				break
			end
		end
		return rec
	end
	if not id then return nil end
	if kind == "r" then
		return GoblinMindCrafting
			and GoblinMindCrafting.recipes
			and GoblinMindCrafting.recipes[id]
	elseif kind == "s" then
		return GoblinMindCrafting
			and GoblinMindCrafting.services
			and GoblinMindCrafting.services[id]
	end
end

-- ============ price suggestion ============
-- "Suggested price" is data we already have: mat cost from the book's
-- per-item values, market anchor from the model price of the crafted
-- item. Returns the numbers and ONE suggestion — mats + 15% service
-- margin for recipes, mat-free services fall back to any scan-mat
-- cost (enchant dusts do exist) with a flat skill fee.

function W.Suggest(ref, qty)
	qty = math.max(1, math.floor(tonumber(qty) or 1))
	local r = W.Resolve(ref)
	if not r then return nil end
	local mats = 0
	for _, m in ipairs(r.mats or {}) do
		local v = m.id and (GM.Price("dbmarket", m.id)
			or (GM.ItemEntry(m.id) or {}).mb) or 0
		mats = mats + v * (m.qty or 1)
	end
	mats = mats * qty
	local market = r.itemID
		and (GM.Price("dbmarket", r.itemID)
			or (GM.ItemEntry(r.itemID) or {}).mb) or nil
	if market then market = market * qty end
	local price
	if market and market > 0 then
		-- crafted goods: never under the finished-item market
		price = math.floor(math.max(market * 0.97, mats * 1.15) + 0.5)
	elseif mats > 0 then
		price = math.floor(mats * 1.25 + 0.5)
	else
		price = nil
	end
	return { mats = mats > 0 and mats or nil, market = market,
		price = price }
end

-- ============ staged ops ============

local opSeq = 0
function W.Stage(fields)
	opSeq = opSeq + 1
	local rid = string.format("wrt-%d-%d-%d", time(),
		math.random(100, 999), opSeq)
	GM.db.writQueue = GM.db.writQueue or {}
	GM.db.writQueue[#GM.db.writQueue + 1] =
		rid .. "|" .. hexenc(OpJSON(fields))
	return rid
end

-- publish the whole roster (replace semantics) on a joined board
function W.Publish(board)
	if not board or board == "" then return nil end
	local chars, seenC = {}, {}
	-- every char key the ledger knows = a toon the shop can be
	-- reached through; the mail channel needs real names
	for k in pairs(GoblinMindLedger and GoblinMindLedger.byChar or {}) do
		local c = tostring(k):match("^(.-)%-") or tostring(k)
		-- mail needs the surname on Forever — publish the
		-- deliverable form when any source can resolve it
		c = (GM.FullName and GM.FullName(c)) or c
		-- bare + realm-qualified + resolved forms of one toon
		-- collapse — dedup AFTER resolution
		local key = c:lower()
		if not seenC[key] then
			seenC[key] = true
			chars[#chars + 1] = c
		end
	end
	if #chars == 0 then chars[1] = CharName() end
	table.sort(chars)
	local enabled = {}
	for _, o in ipairs(W.RosterOffers()) do
		if o.on then
			o.on = nil
			o.toon = (GM.FullName and GM.FullName(o.toon))
				or o.toon
			enabled[#enabled + 1] = o
		end
	end
	if GM.db then GM.db.shopDirty = false end
	-- our own roster is known NOW — the pulled copy lags by
	-- watcher-flush cadence (staged op → POST → pull → emit →
	-- reload). Cache it so W.Rosters can overlay instantly; a
	-- pulled row for our uuid wins once it proves newer.
	if GM.db then
		GM.db.localRosters = GM.db.localRosters or {}
		GM.db.localRosters[board] = { t = time(), uuid = W.MyUUID(),
			chars = chars, offers = enabled }
	end
	return W.Op("roster", board, {
		chars = table.concat(chars, ","),
		offers = JEnc(enabled),
	})
end

-- address a work request to a roster owner's install uuid
function W.Request(board, toUUID, toChar, f)
	if not (board and toUUID) then return nil end
	f = f or {}
	return W.Op("wpost", board, {
		to = toUUID,
		toChar = (GM.FullName and GM.FullName(toChar))
			or toChar or "?", fromChar = CharName(),
		ref = f.ref or "", name = f.name or "Work request",
		itemID = f.itemID, qty = f.qty or 1,
		offer = f.offer or 0,
		mats = f.mats or "buyer",
		deliver = f.deliver or "cod",
		note = f.note or "",
	})
end

-- lifecycle verbs on an existing writ — pass the writ row (or bare
-- id); the board resolves off the row/inbox when not given
function W.Act(verb, w, fields)
	local wid, board
	if type(w) == "table" then
		wid, board = w.id, w.board
	else
		wid = w
	end
	if not wid then return nil end
	fields = fields or {}
	fields.wid = wid
	return W.Op(verb, board or fields.b or W.BoardOf(wid), fields)
end

-- ============ reads ============

-- a locally-published roster rides over the pulled copy for this
-- long — beyond boards-pull cadence + slack; after it the server
-- view (however old) is honest again
local LOCAL_ROSTER_TTL = 1800

function W.Rosters(board)
	-- remote board = the relay stream's roster rows (y records)
	local rows
	if GM.Orders and GM.Orders.IsRemote
			and GM.Orders.IsRemote(board) then
		local rb = GM.Orders.RBoard and GM.Orders.RBoard(board)
		rows = (rb and rb.rosters) or {}
	else
		local b = GoblinMindDB and GoblinMindDB.rosters
			and GoblinMindDB.rosters[board]
		rows = (b and b.rosters) or {}
	end
	-- overlay our own publish while the pull lags behind it
	local lr = GM.db and GM.db.localRosters
		and GM.db.localRosters[board]
	local me = W.MyUUID()
	if lr and me and lr.uuid == me
			and time() - (lr.t or 0) < LOCAL_ROSTER_TTL then
		local mine
		for _, r in ipairs(rows) do
			if r.uuid == me then mine = r break end
		end
		if not mine or (mine.t or 0) < lr.t then
			local out = {}
			for _, r in ipairs(rows) do
				if r.uuid ~= me then out[#out + 1] = r end
			end
			out[#out + 1] = { uuid = me, chars = lr.chars,
				offers = lr.offers, t = lr.t,
				stats = mine and mine.stats }
			return out
		end
	end
	-- the published payload's toon is whatever the stamp chain said
	-- at publish time — an old publish can mis-attribute (or drop
	-- the field outright: older servers whitelisted it away). Our
	-- own row re-resolves against the live recipe DB so a stale
	-- publish can't outlive current truth.
	if me then
		for _, r in ipairs(rows) do
			if r.uuid == me and type(r.offers) == "table" then
				local live
				for _, o in ipairs(r.offers) do
					if o.ref then
						if not live then
							live = {}
							for _, ro in ipairs(W.RosterOffers()) do
								live[ro.ref] = ro.toon
							end
						end
						if live[o.ref] then o.toon = live[o.ref] end
					end
				end
			end
		end
	end
	return rows
end

function W.RosterStamp(board)
	local t
	if GM.Orders and GM.Orders.IsRemote
			and GM.Orders.IsRemote(board) then
		local rb = GM.Orders.RBoard and GM.Orders.RBoard(board)
		t = (rb and rb.t) or 0
	else
		local b = GoblinMindDB and GoblinMindDB.rosters
			and GoblinMindDB.rosters[board]
		t = (b and b.t) or 0
	end
	local lr = GM.db and GM.db.localRosters
		and GM.db.localRosters[board]
	if lr and lr.uuid == W.MyUUID()
			and time() - (lr.t or 0) < LOCAL_ROSTER_TTL
			and (lr.t or 0) > t then
		t = lr.t
	end
	return t
end

function W.Pending()
	local res = W.Results()
	local out = {}
	for _, s in ipairs(GM.db.writQueue or {}) do
		local rid = s:match("^(wrt%-[^|]+)")
		if rid and not res[rid] then out[#out + 1] = rid end
	end
	return out
end

function W.ClearAcked()
	local res = W.Results()
	local q = GM.db.writQueue
	if not q then return end
	for i = #q, 1, -1 do
		local rid = q[i]:match("^(wrt%-[^|]+)")
		if rid and res[rid] then table.remove(q, i) end
	end
end

-- ============ live overlay (mesh 'V' events) ============
-- Same hint-vs-truth contract as Orders' 'O' records: writ events
-- ride the writ bus so an online crafter's MY WRITS sees a request
-- in seconds; the /v1/writs pull stays authoritative — a pull that
-- already shows the ev's effect CONFIRMS it out, a failed rid or a
-- 10-min orphan TTL drops it.

W.live = {}            -- [board] = {ev, ...}, session-only
local LIVE_TTL = 600
local _evSeq = 0

-- writs I'm a party to — learned at wpost record (to==me → inb,
-- actor==me → out) so later state verbs know they concern me even
-- before a Writs() view build ever ran
local myWids = {}

-- writ transitions announce once per ev — the same ev reapplies
-- on every view build, so gate on rid (or wid|verb when a mesh
-- packet carried none). Own staged ops never announce — you
-- watched yourself click — and neither do writs that aren't mine
local announcedEv = {}
local function announce(ev, w, from, to)
	if not (w and ev and to and from ~= to) then return end
	local key = ev.rid
		or ((ev.wid or "?") .. "|" .. (ev.v or "?"))
	if announcedEv[key] then return end
	local me = W.MyUUID()
	if ev.actor == me then return end
	if not (ev.to == me or myWids[ev.wid]) then return end
	announcedEv[key] = true
	GM.Print(GM.CC("accent") .. "writ update — "
		.. (w.name or w.ref or "?") .. ": "
		.. (from and (tostring(from) .. " → ") or "")
		.. tostring(to) .. "|r")
end

-- live-hint writs are session-only — a remote wpost that never
-- landed in pull evaporates on /reload and the party's follow-up
-- verbs have no byId to land on. The wpost's own fields are the
-- whole writ record, so shadow it into SV at record time; the pull
-- or the expiry takes it back over once either catches up
local function shadowDB()
	GM.db.writShadow = GM.db.writShadow or {}
	return GM.db.writShadow
end

local SHADOW_KEYS = { "id", "board", "state", "_side", "fromUUID",
	"fromChar", "toUUID", "toChar", "ref", "name", "itemID",
	"qty", "offer", "mats", "deliver", "price", "quote", "meet",
	"cod", "mailFrom", "matsFp", "matsGot", "expires", "created",
	"updated" }

-- attention chime when the other party moves a writ — the whisper
-- sound if the client exposes it; pcall'd so a missing kit/file
-- fails silent, not loud
function W.Ping()
	if PlaySoundFile then
		pcall(PlaySoundFile,
			"Sound\\Interface\\iTellMessage.wav", "Master")
		pcall(PlaySoundFile,
			"Sound\\Interface\\TellMessage.wav", "Master")
	end
	if PlaySound then pcall(PlaySound, 3081) end
end

-- verbs that mean "the other party moved" — a new order landed, a
-- quote came back, a confirm, a ship, a decline, a delivery
local PING_VERBS = { wpost = true, wquote = true, waccept = true,
	wship = true, wdecline = true, wrecv = true, wcancel = true,
	wmats = true }

function W.LiveEvent(board, ev)
	if not board or board == "" then return end
	ev.t = math.min(ev.t or time(), time())
	_evSeq = _evSeq + 1
	ev.seq = _evSeq
	local me = W.MyUUID and W.MyUUID()
	if me and ev.wid then
		if ev.to == me then myWids[ev.wid] = "inb"
		elseif ev.actor == me then myWids[ev.wid] = "out" end
	end
	if me and ev.v == "wpost" and ev.to == me then
		-- durably shadow an inbound order the moment it lands —
		-- session-only live evs evaporate on /reload, the order
		-- shouldn't
		shadowDB()[ev.wid] = {
			id = ev.wid, board = board, state = "open",
			_side = "inb", fromUUID = ev.actor or ev.fromUUID,
			fromChar = ev.fromChar, toUUID = ev.to,
			toChar = ev.toChar, ref = ev.ref, name = ev.name,
			itemID = ev.itemID, qty = ev.qty, offer = ev.offer,
			mats = ev.mats, deliver = ev.deliver, price = ev.offer,
			created = ev.t, updated = ev.t,
			expires = (ev.t or time()) + 72 * 3600 }
	end
	if me and PING_VERBS[ev.v] and ev.actor ~= me
			and (ev.to == me or myWids[ev.wid]) then
		W.Ping()
	end
	local L = W.live[board]
	if not L then L = {} W.live[board] = L end
	L[#L + 1] = ev
	while #L > 200 do table.remove(L, 1) end
	GM.View.Refresh("orders")
end

-- ';' is the record-field delimiter and ',' the batch delimiter —
-- every free-text field scrubs both before touching either wire
local function clean(s)
	return (tostring(s or ""):gsub("[;,\r\n]", " "))
end

-- one-letter wire: V;<board>;<verb>;<rid>;<inst>;<actor>;<t>;<tail>
-- ':' inside ids ('install:op') is safe — only ';' splits fields
local WVERBS = {}

local function widApply(ev, view, byId)
	local w = byId[ev.wid]
	if not w then return end
	w.updated = ev.t
	w._pendOp = ev.v
	return w
end

-- a verb that just moves state — most verbs are this
local function stateApply(state)
	return function(ev, view, byId)
		local w = widApply(ev, view, byId)
		if w then
			announce(ev, w, w.state, state)
			w.state = state
		end
	end
end
-- a pull state AT or PAST the ev's state confirms it out — 'done'
-- can only be reached through 'shipped', so a terminal pull also
-- clears the earlier shadows (a fast pull cycle would otherwise
-- leave 'shipped' painted over 'done' for the full hint TTL)
local WRIT_RANK = { open = 1, quoted = 2, agreed = 3, shipped = 4,
	done = 5 }
local WRIT_TERMINAL = { done = true, declined = true,
	cancelled = true, expired = true }
local function stateConfirm(state)
	return function(ev, byId)
		local w = byId[ev.wid]
		if not w then return false end
		if w.state == state or WRIT_TERMINAL[w.state] then
			return true
		end
		-- rank compare is for PROGRESSIVE states only — declined/
		-- cancelled/expired aren't ranked, so (rank or 0) made any
		-- past-open writ 'confirm' the terminal ev and evDrop ate
		-- it before apply could ever run (dead DECLINE/CANCEL)
		local rank = WRIT_RANK[state]
		return rank ~= nil and (WRIT_RANK[w.state] or 0) > rank
	end
end
-- fields = verb-tail keys the ev needs; apply writes them onto w
local function fieldApply(state, ...)
	local keys = { ... }
	return function(ev, view, byId)
		local w = widApply(ev, view, byId)
		if not w then return end
		if state then
			announce(ev, w, w.state, state)
			w.state = state
		end
		for _, k in ipairs(keys) do
			if ev[k] ~= nil then w[k] = ev[k] end
		end
		if ev.price then w.price = ev.price end
		if ev.meet ~= nil then
			announce(ev, w, nil, "meet: " .. tostring(ev.meet))
		end
	end
end

WVERBS.wpost = {
	-- the new-writ hint: only paints for a party (privacy — the
	-- broadcast channel hears every writ but only from/to see it)
	ev = function(f, rid)
		local inst = GM.Orders and GM.Orders.MyInstallID
			and GM.Orders.MyInstallID()
		return {
			wid = (inst or "?") .. ":" .. rid,
			to = f.to, toChar = f.toChar, fromChar = f.fromChar,
			ref = f.ref, name = f.name, itemID = f.itemID,
			qty = f.qty, offer = f.offer, mats = f.mats,
			deliver = f.deliver,
			actor = W.MyUUID(), fromUUID = W.MyUUID(),
		}
	end,
	wire = function(ev, rid, board)
		return table.concat({ "V", board, "wpost", rid,
			GM.Orders and GM.Orders.MyInstallID() or "?",
			ev.actor or "?", ev.t or time(),
			ev.to or "-", clean(ev.toChar), clean(ev.fromChar),
			ev.ref or "-", clean(ev.name), ev.itemID or 0,
			ev.qty or 1, ev.offer or 0, ev.mats or "buyer",
			ev.deliver or "cod" }, ";")
	end,
	parse = function(f)
		local ev = {
			wid = (f[5] or "?") .. ":" .. (f[4] or "?"),
			to = f[8] ~= "-" and f[8] or nil, toChar = f[9],
			fromChar = f[10], ref = f[11] ~= "-" and f[11] or nil,
			name = f[12], itemID = tonumber(f[13]),
			qty = tonumber(f[14]), offer = tonumber(f[15]),
			mats = f[16] ~= "-" and f[16] or nil,
			deliver = f[17] ~= "-" and f[17] or nil,
			fromUUID = f[6] ~= "-" and f[6] or nil,
		}
		return ev
	end,
	apply = function(ev, view, byId, me)
		-- not my writ, not my pane
		if ev.to ~= me and ev.actor ~= me then return end
		if not ev.wid then return end
		local w = byId[ev.wid]
		if w then
			-- a shadow pre-merged this same wpost — the live ev is
			-- still authoritative for markers; upgrade in place
			if w._shadow then
				w._live, w._shadow = true, nil
				w._pendOp, w._rid, w.updated =
					"wpost", ev.rid, ev.t
			end
			return
		end
		local w = {
			id = ev.wid, board = ev.board, state = "open",
			_rid = ev.rid,
			fromUUID = ev.actor, fromChar = ev.fromChar,
			toUUID = ev.to, toChar = ev.toChar,
			ref = ev.ref, name = ev.name, itemID = ev.itemID,
			qty = ev.qty, offer = ev.offer, mats = ev.mats,
			deliver = ev.deliver, price = ev.offer,
			created = ev.t, updated = ev.t,
			expires = (ev.t or time()) + 72 * 3600,
			_live = true, _pendOp = "wpost",
		}
		byId[w.id] = w
		w._side = (ev.to == me) and "inb" or "out"
		view[w._side][#view[w._side] + 1] = w
		announce(ev, w, nil,
			"new request from " .. (ev.fromChar or "?"))
	end,
	confirm = function(ev, byId)
		-- a shadowed row is a copy of THIS ev, not independent
		-- confirmation — letting it confirm drops the ev before
		-- apply can stamp the live markers (_pendOp/_rid)
		local w = ev.wid and byId[ev.wid]
		return w ~= nil and not w._shadow
	end,
	replay = function(f, ctx)
		return {
			wid = (ctx.inst or "?") .. ":" .. (ctx.rid or "?"),
			to = f.to, toChar = f.toChar, fromChar = f.fromChar,
			ref = f.ref, name = f.name, itemID = f.itemID,
			qty = f.qty, offer = f.offer, mats = f.mats,
			deliver = f.deliver, actor = ctx.uuid,
		}
	end,
}

local function widEv(f)
	return { wid = f.wid }
end
local function widWire(verb, ...)
	local keys = { ... }
	return function(ev, rid, board)
		local p = { "V", board, verb, rid or "-",
			ev.inst or "?", ev.actor or "?", ev.t or time() }
		p[#p + 1] = ev.wid or "-"
		for _, k in ipairs(keys) do
			p[#p + 1] = clean(ev[k]) ~= "" and clean(ev[k]) or "-"
		end
		return table.concat(p, ";")
	end
end
local function widParse(...)
	local keys = { ... }
	return function(f)
		local ev = { wid = f[8] ~= "-" and f[8] or nil }
		if not ev.wid then return nil end
		for i, k in ipairs(keys) do
			local v = f[8 + i]
			if v and v ~= "-" then
				ev[k] = tonumber(v) or v
			end
		end
		return ev
	end
end
-- staged-queue replay for the simple verbs — everything needed is
-- already on the op fields
local function widReplay(...)
	local keys = { ... }
	return function(f, ctx)
		local ev = { wid = f.wid, actor = ctx.uuid }
		for _, k in ipairs(keys) do ev[k] = f[k] end
		return ev
	end
end

WVERBS.wquote = {
	ev = function(f) return { wid = f.wid, price = f.price } end,
	wire = widWire("wquote", "price"),
	parse = widParse("price"),
	apply = function(ev, view, byId)
		local w = widApply(ev, view, byId)
		if w then
			w.state = "quoted"
			w.quote = ev.price or w.quote
			w.price = ev.price or w.price
		end
	end,
	confirm = stateConfirm("quoted"),
	replay = widReplay("price"),
}
WVERBS.waccept = {
	ev = function(f) return { wid = f.wid, meet = f.meet,
		matsFp = f.matsFp } end,
	wire = widWire("waccept", "meet", "matsFp"),
	parse = widParse("meet", "matsFp"),
	apply = fieldApply("agreed", "meet", "matsFp"),
	confirm = stateConfirm("agreed"),
	replay = widReplay("meet", "matsFp"),
}
WVERBS.wdecline = {
	ev = widEv, wire = widWire("wdecline"), parse = widParse(),
	apply = stateApply("declined"),
	confirm = stateConfirm("declined"), replay = widReplay(),
}
WVERBS.wship = {
	ev = function(f) return { wid = f.wid, cod = f.cod,
		mailFrom = f.mailFrom } end,
	wire = widWire("wship", "cod", "mailFrom"),
	parse = widParse("cod", "mailFrom"),
	apply = fieldApply("shipped", "cod", "mailFrom"),
	confirm = stateConfirm("shipped"),
	replay = widReplay("cod", "mailFrom"),
}
WVERBS.wrecv = {
	ev = widEv, wire = widWire("wrecv"), parse = widParse(),
	apply = stateApply("done"),
	confirm = stateConfirm("done"), replay = widReplay(),
}
WVERBS.wcancel = {
	ev = widEv, wire = widWire("wcancel"), parse = widParse(),
	apply = stateApply("cancelled"),
	confirm = stateConfirm("cancelled"), replay = widReplay(),
}
WVERBS.wmats = {
	ev = function(f) return { wid = f.wid, matsGot = true } end,
	wire = widWire("wmats"), parse = widParse(),
	apply = function(ev, view, byId)
		local w = widApply(ev, view, byId)
		if w then w.matsGot = true end
	end,
	confirm = function(ev, byId)
		local w = ev.wid and byId[ev.wid]
		return w and w.matsGot and true or false
	end,
	replay = widReplay(),
}
WVERBS.wmeet = {
	ev = function(f) return { wid = f.wid, meet = f.meet,
		matsFp = f.matsFp } end,
	wire = widWire("wmeet", "meet", "matsFp"),
	parse = widParse("meet", "matsFp"),
	apply = fieldApply(nil, "meet", "matsFp"),
	confirm = function(ev, byId)
		local w = byId[ev.wid]
		if not w then return false end
		return (ev.meet and w.meet == ev.meet)
			or (ev.matsFp and w.matsFp == ev.matsFp) or false
	end,
	replay = widReplay("meet", "matsFp"),
}
-- roster publish hints nothing — the offer payload can't ride a
-- mesh record; stage-only verb (the pull carries the shop)
WVERBS.roster = {}

function W.MeshSend(rec)
	if GM.Mesh and GM.Mesh.Send then
		GM.Mesh.Send("V", { rec })
	end
end

function W.MeshEvent(rec)
	local f = {}
	for x in (rec .. ";"):gmatch("(.-);") do f[#f + 1] = x end
	if f[1] ~= "V" then return end
	local def = WVERBS[f[3]]
	local ev = def and def.parse and def.parse(f)
	if ev then
		ev.v = f[3]
		ev.rid = f[4] ~= "-" and f[4] or nil
		ev.inst = f[5] ~= "-" and f[5] or nil
		ev.actor = f[6] ~= "-" and f[6] or nil
		ev.t = tonumber(f[7])
		W.LiveEvent(f[2], ev)
	end
end

local function evConfirmed(ev, byId, liveIds)
	local def = WVERBS[ev.v]
	return (def and def.confirm)
		and (def.confirm(ev, byId, liveIds) and true or false)
		or false
end

local function evDrop(ev, byId, res, pullT, liveIds)
	if ev.rid then
		local r = res[ev.rid]
		if r and not r.ok then
			-- a rejected request means the order itself was bogus —
			-- don't let its shadow resurrect it
			if ev.v == "wpost" then shadowDB()[ev.wid] = nil end
			return true
		end
		if r and r.ok and (pullT or 0) >= (r.t or 0)
				and not evConfirmed(ev, byId, liveIds) then
			return true
		end
	end
	if evConfirmed(ev, byId, liveIds) then return true end
	return (ev.t or 0) < time() - LIVE_TTL
end

-- relayed writ op left the overlay — close its meshprobe round
-- trip. The host whispers only failures (X) back and the tunneled
-- inbox never pulls our writ, so TTL with no X = "quiet"
local function tripDrop(ev, byId, res)
	if not (ev.rid and GM.Mesh and GM.Mesh.TripClose) then return end
	local r = res and res[ev.rid]
	local out
	if r and not r.ok then out = "fail"
	elseif not evConfirmed(ev, byId)
		and (ev.t or 0) < time() - LIVE_TTL then
		out = "quiet"
	end
	GM.Mesh.TripClose("wop", ev.rid, out)
end

local function shallow(o)
	local c = {}
	for k, v in pairs(o) do c[k] = v end
	return c
end

-- drop a staged op that never landed (remote rejects unwind the
-- queue entry so a /reload can't re-pend it)
function W.Unstage(rid)
	if not rid then return end
	local q = GM.db and GM.db.writQueue
	if not q then return end
	for i = #q, 1, -1 do
		if q[i]:match("^wrt%-[^|]+") == rid then
			table.remove(q, i)
		end
	end
end

-- inverse of OpJSON — flat {"k":scalar} only; jesc maps every
-- embedded quote/backslash to \uXXXX so bare " never appears
-- inside string values (the two-pass match below stays safe)
local function unjson(s)
	local out = {}
	for k, v in s:gmatch('"([^"]-)":"(.-)"[,}]') do
		out[k] = v:gsub("\\u(%x%x%x%x)", function(x)
			return string.char(tonumber(x, 16) % 256)
		end)
	end
	for k, v in s:gmatch('"([^"]-)":([^",}]+)') do
		if v == "true" then out[k] = true
		elseif v == "false" then out[k] = false
		else out[k] = tonumber(v) end
	end
	return out
end

-- staged-but-unconsumed ops survive in the SV queue — replay them
-- into the live overlay on first read, same contract as Orders:
-- ClearAcked drops answered rids, so what's left is unconfirmed
local _replayed = false
function W.ReplayPending()
	if _replayed then return end
	_replayed = true
	local ctx = {}
	for _, rec in ipairs(GM.db and GM.db.writQueue or {}) do
		local rid, h = rec:match("^(wrt%-[^|]+)|(%x+)$")
		local f = h and unjson(unhex(h)) or nil
		local b = f and f.b or nil
		ctx.inst = (f and f.rly and GM.Orders
			and GM.Orders.RelayCreds(b)
			and GM.Orders.RelayCreds(b).i)
			or (GM.Orders and GM.Orders.MyInstallID
				and GM.Orders.MyInstallID()) or "?"
		ctx.uuid = W.MyUUID()
		ctx.rid = rid
		local def = f and WVERBS[f.v]
		local ev = def and def.replay and def.replay(f, ctx)
		if ev and b then
			ev.v, ev.rid, ev.board = f.v, rid, b
			ev.rly = f.rly and true or nil
			ev.t = tonumber(rid:match("^wrt%-(%d+)"))
			local dup = false
			for _, e in ipairs(W.live[b] or {}) do
				if e.rid == rid then dup = true break end
			end
			if not dup then W.LiveEvent(b, ev) end
		end
	end
end

-- ============ THE op path ============
-- Mirror of OR.Op: stage -> overlay ev -> mesh hint, with the same
-- relay detour for boards our own tracker doesn't serve. Every verb
-- wrapper funnels here so an op can never partially fire.
function W.Op(verb, board, fields, evFields)
	local def = WVERBS[verb]
	if not def then return nil end
	fields = fields or {}
	fields.v = verb
	fields.b = fields.b or board
	board = fields.b
	if not board then return nil end
	local remote = board and GM.Orders and GM.Orders.IsRemote
		and GM.Orders.IsRemote(board)
	local creds
	if remote then
		creds = GM.Orders.RelayCreds(board)
		if not creds then
			GM.Orders.RelayRegister(board)
			GM.Orders.RelayQueueOp(board, verb, fields)
			return nil
		end
		fields.rly = 1
	end
	local rid = W.Stage(fields)
	local ev = evFields or (def.ev and def.ev(fields, rid))
	if ev then
		ev.v = verb
		ev.rid = rid
		ev.board = board
		if remote then
			ev.rly = true
			-- server-side ids resolve under OUR relay install —
			-- creds.i is the install the Y reply issued us
			if creds.i and verb == "wpost" then
				ev.wid = creds.i .. ":" .. rid
			end
		end
		W.LiveEvent(board, ev)
		if remote and GM.Mesh and GM.Mesh.TripOpen then
			GM.Mesh.TripOpen("wop", rid)
		end
		-- remote ops skip the channel record — a same-named board
		-- on a peer's tracker is a different swarm's data
		if def.wire and not remote then
			W.MeshSend(def.wire(ev, rid, board))
		end
	end
	if remote then
		GM.Orders.RelaySend(board, verb, fields, rid, creds)
	end
	return rid
end

-- ============ composed view (pull truth + live hints) ============

-- results feed folds relayed-op failures (X records) the way
-- OR.Results does — remote rejects must drop evs like local ones
function W.Results()
	local r = GoblinMindDB and GoblinMindDB.writResults or {}
	local re = GM.db and GM.db.relayErr
	if not re then return r end
	local merged = {}
	for k, v in pairs(r) do merged[k] = v end
	for rid, code in pairs(re) do
		if not merged[rid] then
			merged[rid] = { ok = false, code = code }
		end
	end
	return merged
end

-- {inb = [...], out = [...], t = pull ts} — pulled truth plus live
-- 'V' hints; _live/_pendOp mark unconfirmed rows for the UI
function W.Writs()
	W.ReplayPending()
	local me = W.MyUUID()
	local w = GoblinMindDB and GoblinMindDB.writs
	local pullT = (w and w.t) or 0
	local view = { inb = {}, out = {}, t = pullT }
	local byId = {}
	for _, o in ipairs((w and w["in"]) or {}) do
		local c = shallow(o)
		c._side = "inb"
		byId[c.id] = c
		view.inb[#view.inb + 1] = c
	end
	for _, o in ipairs((w and w.out) or {}) do
		local c = shallow(o)
		c._side = "out"
		byId[c.id] = c
		view.out[#view.out + 1] = c
	end
	-- remerge shadowed orders ahead of the ev replay — replayed
	-- verbs (our staged queue) need their wid's row to exist or the
	-- apply is a silent no-op, which is exactly how the accepted
	-- writ vanished on /reload
	local sh = shadowDB()
	for wid, s in pairs(sh) do
		if byId[wid] then
			sh[wid] = nil  -- pull covers it — server truth resumes
		elseif (s.expires or math.huge) > time() then
			local c = shallow(s)
			c._live, c._shadow = true, true
			byId[wid] = c
			view[c._side or "inb"][#view[c._side or "inb"] + 1] = c
			myWids[wid] = c._side or "inb"
		else
			sh[wid] = nil  -- order expired while offline
		end
	end
	-- tunneled board inbox: staged relay ops are all the customer
	-- sees until their crafter's server-side verbs hint back over
	-- the channel — the composed overlay below is what paints them
	local res = W.Results()
	-- drop pass first (tail-first per list), then apply in global
	-- event order so reordered packets land right
	for _, L in pairs(W.live) do
		for i = #L, 1, -1 do
			if evDrop(L[i], byId, res, pullT) then
				if L[i].rly then
					W.Unstage(L[i].rid)
					tripDrop(L[i], byId, res)
				end
				table.remove(L, i)
			end
		end
	end
	local ord = {}
	for _, L in pairs(W.live) do
		for _, ev in ipairs(L) do ord[#ord + 1] = ev end
	end
	table.sort(ord, function(a, b)
		if (a.t or 0) ~= (b.t or 0) then
			return (a.t or 0) < (b.t or 0)
		end
		return (a.seq or 0) < (b.seq or 0)
	end)
	for _, ev in ipairs(ord) do
		local def = WVERBS[ev.v]
		if def and def.apply then def.apply(ev, view, byId, me) end
	end
	-- cleared writs (writHide) vanish from every consumer at once —
	-- pane, codWants, deliver list — and, being filtered before
	-- write-back, stop re-shadowing themselves
	local hid = GM.db.writHide
	if hid and next(hid) then
		for _, side in ipairs({ "inb", "out" }) do
			local L = view[side]
			for i = #L, 1, -1 do
				if hid[L[i].id] then
					byId[L[i].id] = nil
					table.remove(L, i)
				end
			end
		end
	end
	-- write-back: every live-backed row re-shadows with its current
	-- state so transitions made this session survive a reload
	for _, side in ipairs({ "inb", "out" }) do
		for _, c in ipairs(view[side]) do
			if c._live then
				local s = sh[c.id] or {}
				for _, k in ipairs(SHADOW_KEYS) do s[k] = c[k] end
				sh[c.id] = s
			end
		end
	end
	-- local mail channel — never reaches the server: my mailed
	-- requests ride out, parsed GMW1 letters ride in. MY WRITS
	-- labels them unmistakably (mail, not wire). The channel/side
	-- stamps are view-model facts — consumers (W.UnitPrice's
	-- per-channel price pick among them) must not depend on a
	-- pane having stamped them first
	view.mailOut = W.MailWrits()
	for _, r in ipairs(view.mailOut) do
		r._mail, r._side = true, "out"
	end
	local mi = {}
	for _, r in pairs(GM.db.writIn or {}) do
		r._mail, r._side = true, "inb"
		mi[#mi + 1] = r
	end
	view.mailIn = mi
	return view
end

-- CLEAR on MY WRITS: mail recs are local-only records — deleting
-- them IS the clear. Mesh writs are server truth — they hide via
-- writHide until pull expiry, and any shadow copies go with them.
function W.ClearDone()
	local n = 0
	for _, db in ipairs({ GM.db.writIn, GM.db.writMail }) do
		if db then
			for k, r in pairs(db) do
				if WRIT_TERMINAL[r.state] then
					db[k], n = nil, n + 1
				end
			end
		end
	end
	local hid = GM.db.writHide
	if not hid then
		hid = {}
		GM.db.writHide = hid
	end
	local sh = GM.db.writShadow
	local view = W.Writs()
	for _, side in ipairs({ view.inb, view.out }) do
		for _, w in ipairs(side) do
			if WRIT_TERMINAL[w.state] then
				hid[w.id], n = true, n + 1
				if sh then sh[w.id] = nil end
			end
		end
	end
	return n
end

-- THE terminal-state predicate — every "is this writ closed" check
-- routes here; open-coded sets drift (views already built one)
function W.Terminal(st) return WRIT_TERMINAL[st] == true end

-- THE unit price the deal currently stands at — per-channel:
-- inbound letter recs bank the AGREED figure in .price (the
-- seller's counter stays .quote); writMail + mesh rows carry the
-- freshest commitment in .quote. Totals are unit × qty computed
-- at the money edges, never stored
function W.UnitPrice(w)
	if not w then return 0 end
	if w._mail and w._side == "inb" then
		return w.price or w.quote or w.offer or 0
	end
	return w.quote or w.price or w.offer or 0
end

-- find a writ's board when the caller only has the id — pulls
-- carry board on every row; live evs keep theirs
function W.BoardOf(wid)
	local w = GoblinMindDB and GoblinMindDB.writs
	for _, side in ipairs({ (w and w["in"]) or {},
		(w and w.out) or {} }) do
		for _, o in ipairs(side) do
			if o.id == wid then return o.board end
		end
	end
	for b, L in pairs(W.live) do
		for _, ev in ipairs(L) do
			if ev.wid == wid or ev.id == wid then return b end
		end
	end
end

-- ============ mail channel (non-addon crafters) ============
-- A writ can leave as a REAL letter: the subject advertises the job,
-- the body carries a machine-readable GMW1 line under the text so a
-- GoblinMind-equipped recipient parses it back into a live request.

W.MAIL_TAG = "GMW1"

function W.MailBody(fields)
	local subject = string.format("[GM Writ] %s x%d",
		fields.name or "Work request", fields.qty or 1)
	local wire = table.concat({
		W.MAIL_TAG, fields.wid or "-", fields.ref or "-",
		tostring(fields.qty or 1), tostring(fields.offer or 0),
		fields.mats or "buyer", fields.deliver or "cod",
		CharName() }, ";")
	local body = string.format(
		"Hello %s,\n\nI need %d x %s made. I can pay %s each (%s total)%s.\n\n— %s\n%s",
		fields.toChar or "crafter", fields.qty or 1,
		fields.name or "work",
		(GM.MoneyShort and GM.MoneyShort(fields.offer or 0))
			or tostring(fields.offer or 0),
		(GM.MoneyShort and GM.MoneyShort(
			(fields.offer or 0) * (fields.qty or 1)))
			or tostring((fields.offer or 0) * (fields.qty or 1)),
		fields.note and fields.note ~= ""
			and ("\n" .. fields.note) or "",
		CharName(), wire)
	return subject, body
end

-- inverse of MailBody — MailUI feeds subject+body of suspicious mail
function W.MailParse(subject, body)
	if type(subject) == "string"
		and not subject:match("^%[GM Writ%]") then
		-- tagged replies can keep the subject bare; body decides
		if not (body and body:match(W.MAIL_TAG)) then return nil end
	end
	if type(body) ~= "string" then return nil end
	local line = body:match("(" .. W.MAIL_TAG .. ";[^\n]+)")
	if not line then return nil end
	local f = {}
	for x in (line .. ";"):gmatch("(.-);") do f[#f + 1] = x end
	if #f < 7 then return nil end
	return {
		wid = f[2] ~= "-" and f[2] or nil,
		ref = f[3] ~= "-" and f[3] or nil,
		qty = tonumber(f[4]), offer = tonumber(f[5]),
		mats = f[6], deliver = f[7],
		fromChar = f[8] ~= "-" and f[8] or nil,
		subject = subject,
	}
end

-- reply-class wires — the eStore handshake rides "Re: [GM Writ]"
-- and "[GM Ship]" letters. GMW1R = seller counter-quote · GMW1A =
-- confirm (seller accepting the ask, or buyer confirming a quote)
-- · GMW1D = decline · GMW1S = ship notice on the COD letter.
-- wid;price;char layout on every one.
function W.MailParseReply(body)
	if type(body) ~= "string" then return nil end
	local verb, rest = body:match("GMW1([RADSCM]);([^\n]+)")
	if not verb then return nil end
	local f = {}
	for x in (rest .. ";"):gmatch("(.-);") do f[#f + 1] = x end
	return { verb = verb, wid = f[1] ~= "-" and f[1] or nil,
		price = tonumber(f[2]),
		fromChar = f[3] ~= "-" and f[3] or nil }
end

W.MAIL_TAGLINE = "— sent via GoblinMind (CurseForge)"
local MAIL_TTL = 7 * 86400

local function mailDB(key)
	GM.db[key] = GM.db[key] or {}
	return GM.db[key]
end

-- ============ 2a: mail-channeled writs ============
-- a writ to a non-GM crafter leaves as a REAL letter. Local-only:
-- the server never sees it — MY WRITS shows state 'mailed' until
-- the TTL ages it out. An intentional fork in the lifecycle.

function W.MailRequest(toChar, fields)
	toChar = (GM.FullName and GM.FullName(toChar)) or toChar
	if not (toChar and toChar ~= "") then return nil end
	fields = fields or {}
	fields.wid = fields.wid
		or string.format("ml-%d-%d", time(), math.random(100, 999))
	fields.toChar = toChar
	local subject, body = W.MailBody(fields)
	local ok = GM.Ops.SendMail({ to = toChar, subject = subject,
		body = body .. "\n" .. W.MAIL_TAGLINE })
	if ok then
		mailDB("writMail")[fields.wid] = {
			toChar = toChar, t = time(), state = "mailed",
			name = fields.name, qty = fields.qty,
			offer = fields.offer, mats = fields.mats,
			deliver = fields.deliver, via = "mail",
		}
	end
	return ok and fields.wid or nil
end

-- the local mailed writs, TTL-pruned on read
function W.MailWrits()
	local m, out, cut = mailDB("writMail"), {}, time() - MAIL_TTL
	for wid, r in pairs(m) do
		if (r.t or 0) < cut then m[wid] = nil
		else r.id = wid; out[#out + 1] = r end
	end
	return out
end

-- WITHDRAW a mailed request — the rec is local-only truth, so the
-- clear IS the delete (mesh writs hide instead — W.ClearDone)
function W.MailWithdraw(w)
	if w and w.id then mailDB("writMail")[w.id] = nil end
end

-- ============ 2b: inbound GMW1 (crafter side) ============
-- mail↔mesh bridging is v2.1 — the loop here is parse → notify →
-- reply-letter. A mail writ to a GM recipient becomes a local
-- 'received' record the reply flow quotes against.

function W.FromMail(parsed, sender)
	if not parsed then return nil end
	local key = (sender or "?"):lower() .. "|" .. (parsed.subject or "")
	local box = mailDB("writIn")
	if box[key] then return box[key] end
	local rec = { id = key, via = "mail", state = "received",
		sender = sender, t = time(), subject = parsed.subject,
		name = parsed.subject
			and parsed.subject:match("%[GM Writ%] (.+) x%d"),
		wid = parsed.wid, ref = parsed.ref, qty = parsed.qty,
		offer = parsed.offer, mats = parsed.mats,
		deliver = parsed.deliver,
		fromChar = parsed.fromChar or sender }
	box[key] = rec
	GM.Print(GM.CC("accent") .. "writ mail from " .. (sender or "?")
		.. (parsed.qty and (" — x" .. parsed.qty) or "") .. "|r")
	if W.Ping then W.Ping() end
	return rec
end

-- quote reply to a mail-channel writ — plain letter + GMW1R wire so
-- a GM customer can read the quote back mechanically too
function W.MailReply(rec, price, note)
	local to = rec and (rec.fromChar or rec.sender)
	if not to then return nil end
	local body = string.format("%s\n%s\n%s",
		(note and note ~= "") and note or string.format(
			"I can do that for %s each (%s total).",
			(GM.MoneyShort and GM.MoneyShort(price or 0))
				or tostring(price or 0),
			(GM.MoneyShort and GM.MoneyShort(
				(price or 0) * (rec.qty or 1)))
				or tostring((price or 0) * (rec.qty or 1))),
		table.concat({ "GMW1R", rec.wid or "-",
			tostring(price or 0), CharName() }, ";"),
		W.MAIL_TAGLINE)
	local ok = GM.Ops.SendMail({ to = to,
		subject = "Re: " .. (rec.subject or "[GM Writ]"),
		body = body })
	if ok then
		rec.state, rec.quote, rec.updated = "quoted", price, time()
	end
	return ok
end

-- every handshake letter is a human line + a machine wire + the
-- tagline — one send path so accept/decline/confirm stay identical
local function mailWire(to, subject, human, verb, wid, price)
	local wire = table.concat({ "GMW1" .. verb, wid or "-",
		tostring(price or 0), CharName() }, ";")
	return GM.Ops.SendMail({ to = to, subject = subject,
		body = string.format("%s\n\n— %s\n%s\n%s",
			human, CharName(), wire, W.MAIL_TAGLINE) })
end

-- crafter accepts the order at the asking offer — seller-side
-- confirmation, the counterpart of the buyer's request commit
function W.MailAccept(rec)
	local to = rec and (rec.fromChar or rec.sender)
	if not to then return nil end
	local ok = mailWire(to, "Re: " .. (rec.subject or "[GM Writ]"),
		string.format("I can take that on for %s each (%s total).",
			(GM.MoneyShort and GM.MoneyShort(rec.offer or 0))
				or tostring(rec.offer or 0),
			(GM.MoneyShort and GM.MoneyShort(
				(rec.offer or 0) * (rec.qty or 1)))
				or tostring((rec.offer or 0) * (rec.qty or 1))),
		"A", rec.wid, rec.offer)
	if ok then
		rec.state, rec.price, rec.updated = "agreed", rec.offer,
			time()
	end
	return ok
end

function W.MailDecline(rec)
	local to = rec and (rec.fromChar or rec.sender)
	if not to then return nil end
	local ok = mailWire(to, "Re: " .. (rec.subject or "[GM Writ]"),
		"I have to pass on this one.", "D", rec.wid)
	if ok then rec.state, rec.updated = "declined", time() end
	return ok
end

-- buyer confirms the seller's quote — the second signature that
-- moves a negotiated order into 'agreed'
function W.MailConfirmOut(w)
	if not (w and w.toChar) then return nil end
	local price = W.UnitPrice(w)
	local ok = mailWire(w.toChar, string.format(
		"Re: [GM Writ] %s x%d", w.name or "Work request",
		w.qty or 1),
		string.format("Deal — %s each it is (%s total).",
			(GM.MoneyShort and GM.MoneyShort(price))
				or tostring(price),
			(GM.MoneyShort and GM.MoneyShort(price * (w.qty or 1)))
				or tostring(price * (w.qty or 1))),
		"A", w.id, price)
	if ok then w.state, w.updated = "agreed", time() end
	return ok
end

function W.MailDeclineOut(w)
	if not (w and w.toChar) then return nil end
	local ok = mailWire(w.toChar, string.format(
		"Re: [GM Writ] %s x%d", w.name or "Work request",
		w.qty or 1),
		"Pass for now, thanks.", "D", w.id)
	if ok then w.state, w.updated = "declined", time() end
	return ok
end

-- crafter ships: the COD letter IS the delivery — item rides the
-- send slots, price rides COD, GMW1S lets a GM buyer mark the writ
-- shipped the moment the letter lands
function W.MailShip(rec)
	local to = rec and (rec.fromChar or rec.sender)
	local unit = W.UnitPrice(rec)
	local total = unit * (rec and rec.qty or 1)
	if not to then return nil end
	local ok = GM.Ops.SendMail({ to = to,
		subject = "[GM Ship] "
			.. (rec.name or rec.subject or "order"),
		body = string.format(
			"Your order ships COD — %s due on pickup (%s each).\n\n— %s\n%s\n%s",
			(GM.MoneyShort and GM.MoneyShort(total))
				or tostring(total),
			(GM.MoneyShort and GM.MoneyShort(unit))
				or tostring(unit),
			CharName(),
			table.concat({ "GMW1S", rec.wid or "-",
				tostring(unit), CharName() }, ";"),
			W.MAIL_TAGLINE),
		cod = total })
	if ok then rec.state, rec.updated = "shipped", time() end
	return ok
end

-- mesh writ shipping — same COD-letter receipt the mail channel
-- uses: item rides the send slots, price rides COD, GMW1S marks
-- the letter for a GM buyer. wship only stages AFTER the send
-- lands so 'shipped' always means a real letter is in transit —
-- the buyer's take then fires wrecv and the writ closes
function W.MeshShip(w, unitOverride, mailFrom)
	local to = w and (w.fromChar or w.from)
	local unit = tonumber(unitOverride) or W.UnitPrice(w)
	local total = unit * (w and w.qty or 1)
	if not to then return nil end
	local ok = GM.Ops.SendMail({ to = to,
		subject = "[GM Ship] " .. (w.name or "order"),
		body = string.format(
			"Your order ships COD — %s due on pickup (%s each).\n\n— %s\n%s\n%s",
			(GM.MoneyShort and GM.MoneyShort(total)) or tostring(total),
			(GM.MoneyShort and GM.MoneyShort(unit)) or tostring(unit),
			CharName(),
			table.concat({ "GMW1S", w.id or "-",
				tostring(unit), CharName() }, ";"),
			W.MAIL_TAGLINE),
		cod = total })
	if ok then
		W.Act("wship", w, { cod = total,
			mailFrom = mailFrom or CharName() })
	end
	return ok
end

-- ============ inbox wiring (2b/2c/2d) ============
-- one scan feeds three matches: inbound GMW1 letters, mats
-- shipments whose fingerprint rides the writ's matsFp, and COD
-- deliveries on shipped writs. GetInboxText is the costly read —
-- subject-gated and capped per pass.

local inIdx, inScanAt = {}, 0

-- sorted "name:qty" across attachments — the mats fingerprint's
-- item half, computable identically on send and receive sides
local function mailItemCSV(index)
	if not GetInboxItemLink then return "" end
	local parts = {}
	for slot = 1, 20 do
		local link = GetInboxItemLink(index, slot)
		if link then
			local a, b, _, d = GetInboxItem(index, slot)
			local qty = (type(a) == "number" and b)
				or (type(b) == "number" and d) or 1
			parts[#parts + 1] = (link:match("%[(.-)%]") or "?")
				.. ":" .. qty
		end
	end
	table.sort(parts)
	return table.concat(parts, ",")
end

local function sendItemCSV()
	local parts = {}
	if GetSendMailItem then
		for i = 1, 12 do
			local ret = { GetSendMailItem(i) }
			if ret[1] then
				parts[#parts + 1] = tostring(ret[1]) .. ":"
					.. (tonumber(ret[#ret]) or 1)
			end
		end
	end
	table.sort(parts)
	return table.concat(parts, ",")
end
W.MailItemCSV = mailItemCSV

local function matsFp(sender, subject, csv)
	-- sender rides the fingerprint — normalize to the base name so a
	-- surname-carrying inbox header still matches the staged fp
	local s = (GM.FirstName and GM.FirstName(sender)) or sender
	return (s or "?"):lower() .. "|" .. (subject or "")
		.. "|" .. (csv or "")
end
W.MatsFp = matsFp
W.SendItemCSV = sendItemCSV

local function mailCounterparty(sender, expected)
	if not (sender and sender ~= "" and expected and expected ~= "") then
		return false
	end
	local function full(name)
		if Ambiguate then name = Ambiguate(name, "mail") end
		return strtrim(name:match("^([^%-]+)") or name)
	end
	local actualName, expectedName = full(sender), full(expected)
	if actualName:find("%s") and expectedName:find("%s") then
		return actualName:lower() == expectedName:lower()
	end
	return GM.SameChar(sender, expected)
end

-- a parsed reply wire lands on whichever store owns the wid:
-- seller-side writIn (buyer confirmed my quote / declined it) or
-- buyer-side writMail (seller quoted / accepted / declined / the
-- ship notice). Price rides the wire so 'agreed' knows the deal
local function routeReply(rep, sender)
	if not (rep and rep.wid) then return end
	-- letters persist until collected — the same reply re-routes on
	-- every scan; prints fire on the transition only
	local matched, dirty
	for _, rec in pairs(mailDB("writIn")) do
		if rec.wid == rep.wid and mailCounterparty(sender, rec.sender) then
			matched = true
			if rep.verb == "A" and rec.state ~= "agreed" then
				rec.state, rec.price = "agreed",
					rep.price or rec.offer
				GM.Print(GM.CC("accent")
					.. "buyer confirmed — ship when ready|r")
				dirty = true
			elseif rep.verb == "D" and rec.state ~= "declined" then
				rec.state = "declined"
				dirty = true
			elseif rep.verb == "M" and not rec.matsTransit then
				rec.matsTransit = time()
				GM.Print(GM.CC("accent")
					.. "writ mats on the way — " .. (rec.name
						or rec.subject or "?") .. "|r")
				dirty = true
			end
			rec.updated = time()
			break
		end
	end
	local m = mailDB("writMail")[rep.wid]
	if m and mailCounterparty(sender, m.toChar) then
		matched = true
		if rep.verb == "R" and (m.state ~= "quoted"
				or m.quote ~= rep.price) then
			m.state, m.quote = "quoted", rep.price
			GM.Print(GM.CC("accent") .. "quote back on your writ — "
				.. ((GM.MoneyShort and GM.MoneyShort(rep.price))
					or tostring(rep.price)) .. "|r")
			dirty = true
		elseif rep.verb == "A" and m.state ~= "agreed" then
			m.state, m.quote = "agreed", rep.price or m.offer
			GM.Print(GM.CC("accent")
				.. "order accepted — expect a COD shipment|r")
			dirty = true
		elseif rep.verb == "D" and m.state ~= "declined" then
			m.state = "declined"
			dirty = true
		elseif rep.verb == "S" and m.state ~= "shipped"
				and m.state ~= "done" then
			m.state = "shipped"
			dirty = true
		elseif rep.verb == "C" and not m.matsGot then
			m.matsGot = time()
			GM.Print(GM.CC("accent")
				.. "crafter confirmed your mats — " .. (m.name
					or "?") .. "|r")
			dirty = true
		end
		m.updated = time()
	end
	if dirty then
		if W.Ping then W.Ping() end
		if GM.View and GM.View.Refresh then
			GM.View.Refresh("orders")
		end
	end
	return matched
end

function W.ScanInbox(force)
	if not (GetInboxNumItems and GetInboxHeaderInfo) then
		return inIdx
	end
	local now = GetTime()
	if not force and now - inScanAt < 1.5 then return inIdx end
	inScanAt = now
	for k in pairs(inIdx) do inIdx[k] = nil end
	-- toChar stores the deliverable "First Last" on Forever but
	-- inbox senders may come back either form — compare identities
	-- by first name only
	local function FN(s)
		return ((GM.FirstName and GM.FirstName(s)) or s or ""):lower()
	end
	local me, myName = W.MyUUID(), FN(CharName())
	-- customer side: my shipped writs → the crafter's COD lands here.
	-- 'agreed' with cod delivery counts too — the letter can beat
	-- the mesh wship ev and the take must still close the writ
	local codWants, matsWants = {}, nil
	for _, w in ipairs(W.Writs().out) do
		if w.toChar and (w.state == "shipped"
				or (w.state == "agreed" and w.deliver == "cod")) then
			codWants[FN(w.toChar)] = w
		end
	end
	-- mail-channeled orders join the same expectation — a confirmed
	-- letter-order waits on the seller's COD exactly like a mesh
	-- 'shipped' writ
	for _, m in pairs(mailDB("writMail")) do
		if m.toChar
				and (m.state == "agreed" or m.state == "shipped") then
			codWants[FN(m.toChar)] = m
		end
	end
	-- crafter side: agreed writs with a mats fingerprint staged
	for _, w in ipairs(W.Writs().inb) do
		if w.matsFp and w.toUUID == me then
			matsWants = matsWants or {}
			matsWants[w.matsFp] = w
		end
	end
	-- board orders: my active commits carrying the poster's
	-- staged fp expect a "[GM Order] mats <name>" letter
	local ordMatsWants
	if GM.Orders and GM.Orders.Boards and GM.Orders.MyCommits then
		for _, b in ipairs(GM.Orders.Boards()) do
			for _, mc in ipairs(GM.Orders.MyCommits(b)) do
				local c = mc.commit
				if c.matsFp and c.state == "active" then
					ordMatsWants = ordMatsWants or {}
					ordMatsWants[c.matsFp] =
						{ ord = mc.order, com = c }
				end
			end
		end
	end
	local box, bodyReads = mailDB("writIn"), 0
	-- letter-channeled orders expecting prepaid mats join the
	-- match — sender|expected-subject keyed (no staged fp lives
	-- on a local rec); the GMW1M wire wid is the body-read
	-- fallback when the subject guess misses
	local matsWantsMail
	for _, rec in pairs(box) do
		if rec.sender and rec.sender ~= ""
				and rec.mats == "prepaid" and not rec.matsGot
				and rec.state ~= "declined"
				and rec.state ~= "done" then
			matsWantsMail = matsWantsMail or {}
			matsWantsMail[FN(rec.sender)
				.. "|[GM Writ] mats " .. (rec.name or "?")] = rec
		end
	end
	for i = 1, GM.MailCount() do
		local _, _, sender, subject, _, cod, _, items =
			GetInboxHeaderInfo(i)
		subject = subject or ""
		local sLow = (sender or ""):lower()
		if subject:match("^%[GM Writ%]") and FN(sender) ~= myName then
			if subject:match(" mats ") and (items or 0) > 0 then
				-- mats shipment BEFORE the request gate — "[GM
				-- Writ] mats x" matches the order prefix too and
				-- would mint a phantom order. Match order:
				-- staged mesh fp — mail-rec sender|subject
				-- — GMW1M wire wid via body read
				local w = matsWants and matsWants[
					matsFp(sender, subject, mailItemCSV(i))]
				if not w and matsWantsMail then
					w = matsWantsMail[FN(sender) .. "|" .. subject]
				end
				if not w and bodyReads < 2 and GetInboxText then
					bodyReads = bodyReads + 1
					local ok, body = pcall(GetInboxText, i)
					local rep = ok and W.MailParseReply(body)
					if rep and rep.verb == "M" and rep.wid then
						for _, rec in pairs(box) do
							if rec.wid == rep.wid
									and mailCounterparty(sender, rec.sender) then
								w = rec break
							end
						end
					end
				end
				if w then
					if w.via == "mail" and not w.matsTransit then
						w.matsTransit, w.updated = time(), time()
					end
					inIdx[i] = { kind = "mats", w = w,
						sender = sender, subject = subject }
				end
			else
				inIdx[i] = { kind = "gmw1", sender = sender,
					subject = subject }
				local key = sLow .. "|" .. subject
				if box[key] then
					inIdx[i].rec = box[key]
				elseif bodyReads < 2 and GetInboxText then
					bodyReads = bodyReads + 1
					local ok, body = pcall(GetInboxText, i)
					local parsed = ok and W.MailParse(subject, body)
					if parsed then
						inIdx[i].rec = W.FromMail(parsed, sender)
					end
				end
			end
		elseif subject:match("^%[GM Order%]")
				and FN(sender) ~= myName then
			-- order-channel prepaid mats — fingerprint first
			-- (items identify the letter), the GMO1M wire's
			-- oid;cid is the fallback when the fp misses
			local hit = (items or 0) > 0 and ordMatsWants
				and ordMatsWants[matsFp(sender, subject,
					mailItemCSV(i))]
			if not hit and bodyReads < 2 and GetInboxText then
				bodyReads = bodyReads + 1
				local ok, body = pcall(GetInboxText, i)
				local wire = ok and body
					and body:match("GMO1M;([^\n]+)")
				if wire then
					local f = {}
					for x in (wire .. ";"):gmatch("(.-);") do
						f[#f + 1] = x
					end
					local oid, cid =
						(f[1] ~= "-" and f[1]) or nil,
						(f[2] ~= "-" and f[2]) or nil
					if GM.Orders and GM.Orders.Boards then
						for _, b in ipairs(GM.Orders.Boards()) do
							if hit then break end
							local bd = GM.Orders.Board(b)
							for _, o in ipairs(
									bd and bd.orders or {}) do
								if hit or (oid and o.id ~= oid)
										then break end
								for _, c in ipairs(
										o.commits or {}) do
									if c.id == cid then
										hit = { ord = o, com = c }
										break
									end
								end
							end
						end
					end
				end
			end
			if hit then
				inIdx[i] = { kind = "mats", ord = hit.ord,
					com = hit.com, sender = sender,
					subject = subject }
			end
		elseif (cod or 0) > 0 then
			local w = codWants[FN(sender)]
			if w then
				-- expected COD is the total due — the sent wship
				-- cod when known, else price-per-unit × qty
				local price = w.cod
					or (W.UnitPrice(w) * (w.qty or 1))
				if price <= 0 or math.abs(cod - price)
						<= math.max(1, price * 0.02) then
					inIdx[i] = { kind = "cod", w = w, cod = cod,
						sender = sender, subject = subject }
				end
			end
		elseif subject:find("%[GM %a+%]") and FN(sender) ~= myName then
			-- reply-class letters — "Re: [GM Writ] x" quotes,
			-- confirms, declines; "[GM Ship] x" notices without
			-- COD. The wire lives in the body, subject only gates
			if bodyReads < 2 and GetInboxText then
				bodyReads = bodyReads + 1
				local ok, body = pcall(GetInboxText, i)
				local rep = ok and W.MailParseReply(body)
				if rep and routeReply(rep, sender) then
					inIdx[i] = { kind = "gmr", sender = sender,
						subject = subject, rep = rep }
				end
			end
		elseif (items or 0) > 0 and matsWants then
			local w = matsWants[matsFp(sender, subject, mailItemCSV(i))]
			if w then
				inIdx[i] = { kind = "mats", w = w, sender = sender,
					subject = subject }
			end
		end
	end
	return inIdx
end

-- MailUI's per-row hook — "WRIT" | "RECV" | "MATS" | nil
function W.RowFlag(index)
	local m = W.ScanInbox()[index]
	return m and ({ gmw1 = "WRIT", cod = "RECV", mats = "MATS",
		gmr = "REPLY" })[m.kind] or nil
end

function W.MailHit(index)
	return W.ScanInbox()[index]
end

-- ============ 2c: prepaid mats — attach-then-track ============
-- MAIL MATS (customer, mats="prepaid"): whatever sits in the send
-- slots ships to the crafter under a fixed subject; the send's
-- fingerprint stages onto the writ so the crafter's inbox
-- recognizes the shipment. quoted/open → waccept carries it;
-- already-agreed → wmeet updates it.

function W.MailMats(w)
	local wid = type(w) == "table" and w.id or w
	if not wid then return nil end
	w = type(w) == "table" and w or nil
	local to = w and w.toChar
	if not (to and to ~= "" and to ~= "?") then
		GM.Print(GM.CC("warn")
			.. "no crafter char on that writ — can't mail mats|r")
		return nil
	end
	local csv = sendItemCSV()
	if csv == "" then
		GM.Print(GM.CC("warn")
			.. "attach the mats in the send slots first|r")
		return nil
	end
	local subject = "[GM Writ] mats " .. (w.name or wid)
	local fp = matsFp(CharName(), subject, csv)
	-- the wire: GMW1M = mats-shipped leg of the handshake —
	-- a GM crafter client maps the letter to the writ by wid
	-- even when the header fingerprint misses
	local wire = table.concat({ "GMW1M",
		(w and w.wid) or wid, "0", CharName() }, ";")
	local ok = GM.Ops.SendMail({ to = to, subject = subject,
		body = "mats for your writ — " .. (w.name or wid)
			.. "\n\n— " .. CharName() .. "\n" .. wire
			.. "\n" .. W.MAIL_TAGLINE })
	if ok then
		mailDB("writMatsFp")[wid] = fp
		if w and (w.via == "mail" or w._mail) then
			-- letter-channeled writs have no server row — the
			-- GMW1M wire IS their mats leg of the handshake
			w.matsSent, w.updated = time(), time()
		else
			W.Act((w and w.state == "agreed") and "wmeet"
				or "waccept", w or wid, { matsFp = fp })
		end
	end
	return ok and fp or nil
end

-- mats status: sent | transit | arrived — whichever leg is
-- furthest along wins (a local mark beats a stale pull)
function W.MatsStatus(w)
	if not w then return nil end
	if w.matsGot or w.matsGot == 1
			or mailDB("writMatsGot")[w.id or "?"]
			or mailDB("writMatsGot")[w.wid or "?"] then
		return "arrived"
	end
	if w.matsTransit then return "transit" end
	for _, m in pairs(W.ScanInbox()) do
		if m.kind == "mats" and (m.w == w or m.rec == w)
				then return "transit" end
	end
	return (w.matsFp or w.matsSent) and "sent" or nil
end

-- ============ 2d: COD-loot → wrecv ============
-- the protected take IS the pay decision — same one-click semantics
-- OR.AcceptCOD documents. Return = refused shipment → wdecline.

function W.InboxWrits()
	local out = {}
	for i, m in pairs(W.ScanInbox()) do
		if m.kind == "cod" then
			out[#out + 1] = { index = i, sender = m.sender,
				cod = m.cod, w = m.w }
		end
	end
	table.sort(out, function(a, b) return a.index < b.index end)
	return out
end

function W.AcceptMail(hit)
	if not (hit and TakeInboxItem) then return false end
	TakeInboxItem(hit.index)   -- the loot hook stages wrecv
	return true
end

function W.RejectMail(hit)
	if not (hit and ReturnInboxItem) then return false end
	ReturnInboxItem(hit.index) -- the return hook stages wdecline
	return true
end

-- indexes shift as collected mails delete — re-verify the mail at
-- this index is still the one we matched before staging a verb
local function stillMatch(index, m)
	if not (m and not m.done) then return false end
	local _, _, sender, subject = GetInboxHeaderInfo(index)
	return (sender or "") == (m.sender or "")
		and (subject or "") == (m.subject or "")
end

local function hookTake(index)
	W.ScanInbox()  -- Blizzard's own mail UI can loot without us
	local m = inIdx[index]
	if not stillMatch(index, m) then return end
	if m.kind == "cod" and m.w then
		m.done = true  -- AutoLoot may route through TakeInboxItem too
		if m.w.via == "mail" then
			-- letter-channeled order — no server verb; taking the
			-- COD IS the buyer's delivery confirmation, and the
			-- payment letter is the seller's
			m.w.state, m.w.updated = "done", time()
			GM.Print(GM.CC("accent") .. "writ order delivered — "
				.. (m.w.name or m.w.id or "?") .. "|r")
		else
			W.Act("wrecv", m.w)
		end
	elseif m.kind == "mats" and m.w then
		m.done = true
		mailDB("writMatsGot")[m.w.id] = time()
		if m.w.wid then
			mailDB("writMatsGot")[m.w.wid] = time()
		end
		if m.w.via == "mail" then
			-- letter-channeled order: taking the mats IS the
			-- crafter's confirm — GMW1C rides back so a
			-- GM buyer's client marks the mats arrived
			m.w.matsGot, m.w.updated = time(), time()
			local to = m.w.fromChar or m.w.sender
			if to then
				mailWire(to, "Re: " .. (m.w.subject or "[GM Writ]"),
					"Materials arrived — starting your order.",
					"C", m.w.wid or m.w.id)
			end
		else
			W.Act("wmats", m.w)
		end
		GM.Print(GM.CC("accent") .. "writ mats arrived — "
			.. (m.w.name or m.w.id or "?") .. "|r")
	elseif m.kind == "mats" and m.com then
		m.done = true
		mailDB("ordMatsGot")[m.com.id] = time()
		local OR = GM.Orders
		if OR and OR.MatsRecv then
			OR.MatsRecv(m.ord.board, m.com.id, m.ord.id)
		end
		GM.Print(GM.CC("accent") .. "order mats arrived — "
			.. ((GM.ItemName and GM.ItemName(m.ord.itemID))
				or "order") .. "|r")
	end
end

local function hookReturn(index)
	local m = inIdx[index]
	if stillMatch(index, m) and m.kind == "cod" and m.w then
		m.done = true
		if m.w.via == "mail" then
			-- refusing the COD declines the letter-order — the
			-- bounced shipment tells the seller without a wire
			m.w.state, m.w.updated = "declined", time()
		else
			W.Act("wdecline", m.w, { reason = "shipment-returned" })
		end
	end
end

if hooksecurefunc then
	if AutoLootMailItem then
		hooksecurefunc("AutoLootMailItem", hookTake)
	end
	if TakeInboxItem then
		hooksecurefunc("TakeInboxItem", hookTake)
	end
	if ReturnInboxItem then
		hooksecurefunc("ReturnInboxItem", hookReturn)
	end
end

-- ============ P4: yell listener ============
-- Trade-channel + yell scan turns Stormwind barkers into session
-- pseudo-offers on the SHOPS market view — no account needed, no
-- backend. Deliberately loose keyword match; GM.db.yellTerms adds
-- user terms. Session-only ring, deduped per sender.
local yellRing, yellSeen = {}, {}
local YELL_MAX, YELL_TTL = 100, 10
local YELL_WORDS = { "enchant", "lockpick", "lock pick", "lfw",
	"will craft", "crafting", "portal", "summon", "wts", "wtb",
	"selling", "buying" }
local YELL_PROF = { enchant = "Enchanting", lockpick = "Lockpicking",
	["lock pick"] = "Lockpicking", portal = "Mage",
	summon = "Warlock" }
-- pseudo-profs that are really classes — they display on the row
-- but must not mint a prof filter chip
local YELL_CLASS = { Mage = true, Warlock = true }

-- user-configurable lifetime (Settings → GENERAL), minutes
local function yellTTL()
	local v = tonumber(GM.Model and GM.Model.Pref("yellTTL"))
	return v and math.max(1, math.floor(v)) or YELL_TTL
end
W.YellTTL = yellTTL

local function yellHit(msg)
	local l = msg:lower()
	for _, kw in ipairs(YELL_WORDS) do
		if l:find(kw, 1, true) then return kw, YELL_PROF[kw] end
	end
	for _, kw in ipairs(GM.db and GM.db.yellTerms or {}) do
		if l:find(kw:lower(), 1, true) then return kw, nil end
	end
end

-- bark intent: WTB/lf/want = they're buying; WTS/selling/lfw =
-- they're selling. lf = "looking for" (a crafter — buying the
-- service); lfw = "looking for work" (selling it). Word-padded
-- matching so "sell" can't fire inside "seller's". Both or
-- neither → untagged.
local YELL_BUY = { " wtb ", " lf ", " buying ", " buy ", " want ",
	" need ", " looking for " }
local YELL_SELL = { " wts ", " selling ", " sell ", " lfw ",
	" for sale " }
-- padded word haystack: ALL punctuation counts as a boundary —
-- barks glue keywords to capsules ("wtb[Alchemy", "sell/")
-- and a bare space-pad misses them
local function yellWords(msg)
	return " " .. msg:lower():gsub("%p", " ") .. " "
end
local function yellIntent(msg)
	local l = yellWords(msg)
	local function hit(t)
		for _, kw in ipairs(t) do
			if l:find(kw, 1, true) then return true end
		end
	end
	local buy, sell = hit(YELL_BUY), hit(YELL_SELL)
	if buy == sell then return nil end
	return buy and "buy" or "sell"
end
-- unambiguous trade-speak — qualifies a message on ANY numbered
-- channel (custom world/market channels carry real barks; the
-- channel-name gate would drop them otherwise)
local YELL_STRONG = { " wtb ", " wts ", " lfw " }
local function yellStrong(msg)
	if msg:find("|H", 1, true) then return true end
	local l = yellWords(msg)
	for _, kw in ipairs(YELL_STRONG) do
		if l:find(kw, 1, true) then return true end
	end
end

-- passive link harvest: every [|H..|h[..]|h] capsule in a bark is
-- an offer the yeller advertises — items, enchant/spell services,
-- |Htrade: profession links. Each becomes a sub-line under the
-- yeller's row; the raw link is kept for hover tooltips. The first
-- link still fills the legacy itemID/linkName/ref fields.
local function yellLinks(msg)
	local links, itemID, lname, ref = {}
	for link, kind, payload, name in
			msg:gmatch("(|?c?%x*|H(%a+):([^|]*)|h%[(.-)%]|h)") do
		local l = { kind = kind, name = name, link = link }
		-- the row prints the capsule's DISPLAY string only — the raw
		-- |c|H..|h..|h payload is invisible text that pushes the cell
		-- over its render budget and truncates mid-name on longer
		-- capsules. Keep color + brackets; trade links drop the
		-- "Enchanting: " prefix (the prof column already says it)
		local dname = name
		if kind == "trade" then
			dname = name:match("^.-: (.+)$") or name
		end
		local color = link:match("(|c%x+)") or link:match("(|C%x+)")
		if not color then
			-- no escape in the bark — derive it: items take their
			-- own quality color, professions gold, spells/enchants
			-- the standard link blue
			if kind == "item" and l.id and GetItemInfo
					and GetItemQualityColor then
				local ok, _, _, q = pcall(GetItemInfo, l.id)
				if ok and q then
					color = "|cff"
						.. select(4, GetItemQualityColor(q))
				end
			end
			if not color then
				color = kind == "trade" and "|cffffd000"
					or kind ~= "item" and "|cff71d5ff" or ""
			end
		end
		l.disp = color .. "[" .. dname .. "]|r"
		if kind == "item" then
			-- payload is "id:enchant:gem:..." — first field only
			l.id = tonumber(payload:match("^(%d+)"))
			if not itemID then
				itemID, lname = l.id, name
			end
		elseif kind == "enchant" or kind == "spell" then
			l.id = tonumber(payload:match("(%d+)"))
			if not ref then ref, lname =
				l.id and ("s:" .. l.id) or nil, name end
		elseif kind == "trade" then
			-- |Htrade:<who>:<spell>:... — no item ref, but the prof
			-- capsule is still an offer line. The bracket text is
			-- "Blacksmithing: Lionheart Helm" — the prof is the
			-- first colon segment, which the filter chips match
			l.prof = name:match("^(.-):")
			if not ref then lname = lname or name end
		end
		links[#links + 1] = l
	end
	return links, itemID, lname, ref
end

-- foreign-capsule pricing: our DB only knows OUR recipes, so an
-- advertised enchant's mats come from the link's own tooltip —
-- the Reagents: section lists "Name (n)" chunks until a line
-- starts with non-item text. Once a reagent line starts, any
-- missing item or price kills the suggestion — a partial sum understates.
-- Same 25% service margin as W.Suggest's mat-only fallback.
local reagTT
local function ReagentCost(link)
	local info = C_Item and C_Item.GetItemInfo or GetItemInfo
	if reagTT == nil then
		local ok, tt = pcall(CreateFrame, "GameTooltip",
			"GMReagProbe", UIParent, "GameTooltipTemplate")
		reagTT = (ok and tt) or false
	end
	if not reagTT then return nil end
	reagTT:SetOwner(UIParent, "ANCHOR_NONE")
	if not pcall(reagTT.SetHyperlink, reagTT, link) then
		return nil
	end
	local cost, on = 0
	for i = 1, reagTT:NumLines() or 0 do
		local fs = _G["GMReagProbeTextLeft" .. i]
		local s = fs and fs:GetText()
		if s then
			if s:find("^Reagents:") then
				on = i
			elseif on then
				local started, stop
				for chunk in s:gmatch("[^,]+") do
					local nm, cnt = chunk:match(
						"^%s*(.-)%s*%(%s*(%d+)%s*%)%s*$")
					nm = nm or chunk:match("^%s*(.-)%s*$")
					local lk = info and select(2, info(nm))
					local id = lk and GM.LinkID(lk)
					if not id then
						if started then return nil end
						stop = true
						break
					end
					started = true
					local price = GM.Price("dbmarket", id)
						or (GM.ItemEntry(id) or {}).mb
					if not price then return nil end
					cost = cost + (tonumber(cnt) or 1) * price
				end
				if stop then break end
			end
		end
	end
	return cost > 0 and cost or nil
end

-- what a capsule line advertises at market: item links price
-- direct; service links try our own recipe first, then the
-- link tooltip's reagent list with the service margin
function W.CapsulePrice(l)
	if not l then return nil end
	if l.kind == "item" and l.id then
		return GM.Price("dbmarket", l.id)
			or (GM.ItemEntry(l.id) or {}).mb
	end
	if not l.id then return nil end
	local s = W.Suggest and W.Suggest("s:" .. l.id)
	if s and s.price then return s.price end
	local m = ReagentCost(l.link)
	return m and math.floor(m * 1.25 + 0.5) or nil
end

-- SHOPS market folds these in alongside roster offers; expired
-- entries prune on read so a quiet session drains naturally
function W.YellOffers()
	local cut = time() - yellTTL() * 60
	local kept = {}
	for i = #yellRing, 1, -1 do
		local y = yellRing[i]
		local drop = (y.t or 0) < cut
		-- newest row per yeller survives; older dupes fold their
		-- count in and go (rows from before stacking existed)
		if not drop and kept[y.char] then
			kept[y.char].n = (kept[y.char].n or 1) + (y.n or 1)
			drop = true
		end
		if drop then
			table.remove(yellRing, i)
			if yellSeen[y.char] == y then yellSeen[y.char] = nil end
		else
			kept[y.char] = y
		end
	end
	return yellRing
end

-- the shops pane repaints on every bark mutation — same poke the
-- rest of the writs store uses (Orders.lua); Coalesced collapses
-- an advertising burst into one paint, Refresh self-gates on shown
local sweepArmed
local pokeShops
local function armSweep()
	-- barks die on a TTL — without a timed poke an aged-out row
	-- lingers on the board until some unrelated repaint. Re-arms
	-- while any row lives, disarms when the ring drains
	if sweepArmed or not GM.After then return end
	sweepArmed = true
	GM.After(math.min(yellTTL() * 60, 60), function()
		sweepArmed = false
		pokeShops()
		if (W.YellOffers() or {})[1] then armSweep() end
	end)
end
function pokeShops()
	if GM.View and GM.View.Coalesced then
		GM.View.Coalesced("orders",
			function() GM.View.Refresh("orders") end)
	end
	armSweep()
end

local yells = CreateFrame("Frame")
yells:RegisterEvent("CHAT_MSG_CHANNEL")
yells:RegisterEvent("CHAT_MSG_YELL")
yells:SetScript("OnEvent", function(_, ev, msg, sender, ...)
	if GM.Model and GM.Model.Pref("yellListen") == false then
		return
	end
	if ev == "CHAT_MSG_CHANNEL" then
		-- Trade-ish channels only; yells fire anywhere. Channel
		-- identity can't ride a fixed slot — Forever's payload
		-- inserts fields (surnames shift everything) and Trade's
		-- number varies per char. Haystack every string field plus
		-- GetChannelName on any numeric one — a hit anywhere means
		-- the message came from a trade-ish channel.
		local ch
		for i = 1, select("#", ...) do
			local v = select(i, ...)
			if type(v) == "string" then
				ch = (ch or "") .. " " .. v
			elseif type(v) == "number" and GetChannelName then
				local ok, n = pcall(GetChannelName, v)
				if ok and type(n) == "string" then
					ch = (ch or "") .. " " .. n
				end
			end
		end
		ch = (ch or ""):lower()
		if not (ch:find("trade", 1, true)
				or ch:find("lookingfor", 1, true)
				or ch:find("lfg", 1, true)
				or yellStrong(msg)) then return end
	end
	if not (msg and sender) then return end
	if GM.SameChar and GM.SameChar(sender) then return end
	local hit, prof = yellHit(msg)
	local links, itemID, lname, ref = yellLinks(msg)
	if not hit then
		-- a bare capsule IS the bark — nobody links their
		-- profession in Trade conversationally, and item/enchant
		-- links there are sellers by context. Link-free and
		-- keyword-free is the only "not a bark" left.
		if #links == 0 then return end
		hit = "link"
		for _, l in ipairs(links) do
			if not prof then
				prof = l.kind == "trade" and l.prof
					or l.kind == "enchant" and "Enchanting" or nil
			end
		end
	end
	local seen = yellSeen[sender]
	if seen then
		-- one row per yeller: a re-yell updates it in place and
		-- counts (loot-line stacking, same idea) — a serial
		-- advertiser can't flood the list every dedup window
		seen.t, seen.text = time(), msg:sub(1, 120)
		seen.n = (seen.n or 1) + 1
		seen.itemID, seen.ref, seen.linkName = itemID, ref, lname
		seen.links = links
		seen.intent = yellIntent(msg)
		if prof then seen.prof, seen.clsProf =
			prof, YELL_CLASS[prof] or nil end
		pokeShops()
		return
	end
	local y = { source = "yell", char = sender,
		text = msg:sub(1, 120), t = time(), prof = prof, n = 1,
		clsProf = prof and YELL_CLASS[prof] or nil,
		itemID = itemID, ref = ref, linkName = lname,
		intent = yellIntent(msg), links = links }
	yellSeen[sender] = y
	yellRing[#yellRing + 1] = y
	if #yellRing > YELL_MAX then
		local old = table.remove(yellRing, 1)
		if yellSeen[old.char] == old then yellSeen[old.char] = nil end
	end
	pokeShops()
end)

-- drop ops the watcher already consumed once the player is in-world —
-- the view's Data() pass will reconcile again when a writs pane opens
local wrinit = CreateFrame("Frame")
wrinit:RegisterEvent("PLAYER_LOGIN")
wrinit:SetScript("OnEvent", function()
	W.ClearAcked()
	W.MigrateShopTerms()
end)

-- one-shot v2 migration (D12): r:<recipe> terms become i:<itemID>
-- craft intents when the recipe resolves; s:<service> and custom
-- shopOffers terms keep their ref with intent=craft (on=true -> craft).
-- The legacy t.on sweep runs even when shopTermsV2 is already set so
-- custom prefix:num refs skipped by an earlier migration still convert.
function W.MigrateShopTerms()
	local st = GM.db and GM.db.shopTerms
	if not st then return end
	if not GM.db.shopTermsV2 then
		GM.db.shopTermsV2 = true
		for ref, t in pairs(st) do
			local kind, id = tostring(ref):match("^(%l+):(%d+)$")
			if kind == "r" then
				local r = GoblinMindCrafting
					and GoblinMindCrafting.recipes
					and GoblinMindCrafting.recipes[tonumber(id)]
				if r and r.itemID and t.on then
					local nref = "i:" .. r.itemID
					local nt = st[nref] or {}
					nt.intent = nt.intent or "craft"
					nt.price = nt.price or t.price
					nt.mats = nt.mats or t.mats
					nt.note = nt.note or t.note
					nt.toon = nt.toon or t.toon or r.toon
					st[nref] = nt
					GM.db.shopDirty = true
				end
				st[ref] = nil
			end
		end
	end
	for _, t in pairs(st) do
		if type(t) == "table" and t.on ~= nil then
			if t.intent == nil and t.on then
				t.intent = "craft"
				GM.db.shopDirty = true
			end
			t.on = nil
		end
	end
end

-- ============ options ============
GM.Options.Register("general", {
	label = "Yell memory (min)", kind = "num", order = 5,
	get = function()
		return GM.Model.Pref("yellTTL")
			or (GM.Writs and GM.Writs.YellTTL and GM.Writs.YellTTL())
			or 10
	end,
	set = function(v) GM.Model.SetPref("yellTTL", max(1, floor(v))) end,
})
GM.Options.Register("general", {
	label = "Trade-yell listener", kind = "bool", col = 2, order = 5,
	-- default ON; off stores explicit false, on clears the key —
	-- can't be "v and nil or false": that idiom always yields false
	get = function() return GM.Model.Pref("yellListen") ~= false end,
	set = function(v)
		if v then GM.Model.SetPref("yellListen", nil)
		else GM.Model.SetPref("yellListen", false) end
	end,
})
