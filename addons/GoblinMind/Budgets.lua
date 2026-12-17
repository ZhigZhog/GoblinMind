local _, GM = ...

-- Envelope budgeting: named accounts persisted in GoblinMindSettings.
-- "craft"/"ah" accounts hold a copper allocation that spending draws
-- down; "save" accounts reserve a % of current gold and are never
-- spendable. Free gold = gold − save reserves − unspent allocations.
-- Budget violations never block a step — ExecuteNext warns once per
-- step and a second click confirms the override.

GM.Budget = {}
local B = GM.Budget

B.KINDS = { craft = "CRAFT", ah = "AH", save = "SAVE",
	vendor = "VENDOR" }
B.KIND_ORDER = { "craft", "ah", "save", "vendor" }

local function DB()
	if not GM.db.budgets then GM.db.budgets = {} end
	return GM.db.budgets
end

-- char registry: GM.db.chars[charKey] = { n=name, cls=class token,
-- fac="Horde"/"Alliance", g=copper snapshot, t } — the gold half of
-- what inv[] snapshots do for bags/banks: every char's purse reads
-- back on one screen even though the money itself can't cross chars.
-- Books stay per-char (the AH is per-faction anyway); only the gold
-- side compiles.
local function Chars()
	if not GM.db.chars then GM.db.chars = {} end
	return GM.db.chars
end

local function MergeCharSnapshots(bare, qualified)
	if not bare then return qualified end
	if not qualified then return bare end
	local latest, older = bare, qualified
	if (qualified.t or 0) > (bare.t or 0) then
		latest, older = qualified, bare
	end
	latest.n = latest.n or older.n
	latest.cls = latest.cls or older.cls
	latest.fac = latest.fac or older.fac
	latest.col = latest.col or older.col
	latest.lvl = latest.lvl or older.lvl
	return latest
end

-- Keep a realm observed in this session, not one guessed from a
-- same-name saved character. The API can go blank again after login.
local lastQualifiedKey
local function RegistryKeys()
	local key = GM.CharKey()
	local bare = key:match("^(.-)%-")
	if bare then
		lastQualifiedKey = key
		return key, bare
	end
	if lastQualifiedKey and lastQualifiedKey:match("^(.-)%-") == key then
		return lastQualifiedKey, key
	end
	return key
end

-- same character iff the name parts match and neither key's realm
-- part disproves it — IsSelfCharKey's rule generalized to any pair,
-- since stored keys can be bare-name or Name-Realm
local function SameKey(a, b)
	if a == b then return true end
	if type(a) ~= "string" or type(b) ~= "string" then return false end
	local an, ar = a:match("^(.-)%-(.*)$")
	local bn, br = b:match("^(.-)%-(.*)$")
	if (an or a) ~= (bn or b) then return false end
	return not (ar and ar ~= "" and br and br ~= "") or ar == br
end

-- snapshot the current char into the registry; runs on every Sample
-- plus PLAYER_MONEY so the combined-gold strip stays live
-- class token from whatever the client hands back: stock
-- UnitClass returns (localized name, file token, id) but this
-- one can come back name-only — then reverse Blizzard's
-- localized-name tables ("Hunter" -> "HUNTER")
local function PlayerClassToken()
	if not UnitClass then return nil end
	local cname, cls = UnitClass("player")
	if cls then return cls end
	if not cname then return nil end
	for _, src in ipairs{LOCALIZED_CLASS_NAMES_MALE,
			LOCALIZED_CLASS_NAMES_FEMALE} do
		for tag, nm in pairs(src or {}) do
			if nm == cname then return tag end
		end
	end
	return nil
end

local function StampChar()
	if not GM.db then return end
	local ck, bare = RegistryKeys()
	local name = (GM.OwnName and GM.OwnName())
		or (UnitName and UnitName("player")) or ck
	local cls = PlayerClassToken()
	local fac = UnitFactionGroup and UnitFactionGroup("player")
	local chars = Chars()
	local ch = chars[ck]
	if bare and chars[bare] then
		ch = MergeCharSnapshots(chars[bare], ch)
		chars[bare] = nil
	end
	ch = ch or {}
	chars[ck] = ch
	ch.n = name and name ~= "" and name or ch.n
	ch.cls = cls or ch.cls
	ch.fac = fac or ch.fac
	-- level feeds Venue.Access's mail-alt check — the registry only
	-- learns a level from a char we've logged, so a fresh install
	-- sees UNKNOWN, not "no alt"
	ch.lvl = (UnitLevel and UnitLevel("player")) or ch.lvl
	ch.g = GetMoney and GetMoney() or 0
	ch.t = time()
end

-- the char an account belongs to; legacy rows without a stamp behave
-- as owned by whoever is looking (they get claimed at Init)
local function OwnerKey(a) return a.c or GM.CharKey() end
local function IsSelf(a) return GM.IsSelfCharKey(OwnerKey(a)) end
function B.OwnerKey(a) return OwnerKey(a) end

-- the owner's purse: live for this char, last snapshot for alts
local function OwnerGold(a)
	if IsSelf(a) then
		return GetMoney and GetMoney() or 0
	end
	local k = OwnerKey(a)
	for ck, ch in pairs(Chars()) do
		if SameKey(ck, k) then return ch.g or 0 end
	end
	return 0
end

-- registry entry for any spelling of a char key
function B.CharInfo(ck)
	local chars = Chars()
	local exact = chars[ck]
	if exact then return exact end
	for k, ch in pairs(chars) do
		if SameKey(k, ck) then return ch end
	end
	return nil
end

function B.CharName(ck)
	local n = ck and ck:match("^(.-)%-") or ck
	return n or "?"
end

-- display form: the full "First Last" whenever any source can
-- resolve the surname (Core.lua's FullName); base name otherwise
function B.CharDisp(ck)
	local n = B.CharName(ck)
	return (GM.FullName and GM.FullName(n)) or n
end

-- faction crest as a fontstring texture escape — renders inline in
-- any SetText, no widget needed
function B.Crest(ck)
	local ch = B.CharInfo(ck)
	local fac = ch and ch.fac
	if fac ~= "Alliance" and fac ~= "Horde" then return "" end
	-- 18px, dropped 3 below baseline — the escape default sits the
	-- texture's bottom ON the baseline, which reads low next to
	-- x-height text; negative yofs centers it visually
	return "|TInterface\\TargetingFrame\\UI-PVP-" .. fac
		.. ":18:18:0:-3|t "
end

-- char colors: a per-char override (ch.col = "rrggbb"), else the
-- class color, else a stable palette hash for classless snapshots.
-- Settings exposes the pick; rows just ask CharCC/CharRGB.
local CHAR_PALETTE = {
	"ffd24a", "4ad2ff", "7be382", "c08cff", "ff9a5c",
	"ff7bd0", "4ae3c3", "ff6b6b", "7aa8ff", "c8e34a",
}
local function HexRGB(hex)
	return tonumber("0x" .. hex:sub(1, 2)) / 255,
		tonumber("0x" .. hex:sub(3, 4)) / 255,
		tonumber("0x" .. hex:sub(5, 6)) / 255
end

-- Blizzard's own class colors, carried for clients without
-- RAID_CLASS_COLORS in FrameXML
local CLASS_RGB = {
	WARRIOR = {0.78, 0.61, 0.43}, PALADIN = {0.96, 0.55, 0.73},
	HUNTER = {0.67, 0.83, 0.45}, ROGUE = {1.00, 0.96, 0.41},
	PRIEST = {1.00, 1.00, 1.00}, SHAMAN = {0.00, 0.44, 0.87},
	MAGE = {0.25, 0.78, 0.92}, WARLOCK = {0.53, 0.53, 0.93},
	DRUID = {1.00, 0.49, 0.04},
}

function B.CharRGB(ck)
	local ch = B.CharInfo(ck)
	local col = ch and ch.col
	if type(col) == "string" and col:match("^%x%x%x%x%x%x$") then
		return HexRGB(col)
	end
	-- recorded class wins; a char the ledger never saw in-game
	-- resolves through the social sources instead of palette-hash
	local tok = ch and ch.cls
		or (GM.ClassOf and GM.ClassOf(B.CharName(ck)))
	local cc = tok and (RAID_CLASS_COLORS or CLASS_RGB)[tok]
	if cc then
		return cc.r or cc[1], cc.g or cc[2], cc.b or cc[3]
	end
	local h = 5381
	for i = 1, #ck do h = (h * 33 + ck:byte(i)) % 16777216 end
	return HexRGB(CHAR_PALETTE[h % #CHAR_PALETTE + 1])
end

-- "|cffRRGGBB" for inline fontstring coloring
function B.CharCC(ck)
	local r, g, b = B.CharRGB(ck)
	return format("|cff%02x%02x%02x",
		floor(r * 255 + 0.5), floor(g * 255 + 0.5), floor(b * 255 + 0.5))
end

-- hex "rrggbb" = custom override, nil = back to class color
function B.SetCharColor(ck, hex)
	for k, ch in pairs(Chars()) do
		if SameKey(k, ck) then ch.col = hex end
	end
end

function B.CharColorMode(ck)
	local ch = B.CharInfo(ck)
	return ch and ch.col and "custom" or "class"
end

-- account display order: this char's accounts first, then alts by
-- name; returns indices into B.List() so row ops still hit the real
-- positions
function B.Order()
	local out = {}
	for i in ipairs(DB()) do out[#out + 1] = i end
	local function rank(i)
		local a = DB()[i]
		return IsSelf(a) and 0 or 1,
			B.CharName(OwnerKey(a)):lower(), i
	end
	sort(out, function(x, y)
		local xs, xn, xi = rank(x)
		local ys, yn, yi = rank(y)
		if xs ~= ys then return xs < ys end
		if xn ~= yn then return xn < yn end
		return xi < yi
	end)
	return out
end

-- every char key the registry knows, self first then by name —
-- drives the combined-gold legend
function B.CharsOrdered()
	local out = {}
	for ck in pairs(Chars()) do out[#out + 1] = ck end
	sort(out, function(a, b)
		local as = GM.IsSelfCharKey(a) and 0 or 1
		local bs = GM.IsSelfCharKey(b) and 0 or 1
		if as ~= bs then return as < bs end
		return B.CharName(a):lower() < B.CharName(b):lower()
	end)
	return out
end

-- "12g50s25c" / "12g 50s" / "1.5g" / "5000" (bare number = copper) →
-- copper or nil. Whitespace- and case-tolerant.
function B.ParseMoney(str)
	if not str then return nil end
	local s = str:lower():gsub("%s", "")
	if s == "" then return nil end
	local total, found = 0, false
	for num, unit in s:gmatch("([%d%.]+)([gsc])") do
		local v = tonumber(num)
		if not v then return nil end
		found = true
		total = total + v * (unit == "g" and 10000 or unit == "s" and 100 or 1)
	end
	if not found then
		local v = tonumber(s)
		if not v or v < 0 then return nil end
		return floor(v)
	end
	-- leftover characters that aren't part of a unit token → reject
	if s:gsub("[%d%.]+[gsc]", "") ~= "" then return nil end
	return floor(total)
end

function B.List() return DB() end

local function NameInUse(name, except)
	for i, a in ipairs(DB()) do
		if i ~= except and a.name == name then return true end
	end
	return false
end

function B.Add(name, kind, alloc)
	if not (name and name ~= "" and B.KINDS[kind]) then return nil end
	if NameInUse(name) then return nil, "duplicate" end
	-- c: owning char — envelopes are per-char purses even though the
	-- list is account-wide, so a spend can only draw its own char's
	-- allocation
	local a = { name = name, kind = kind, spent = 0, income = 0,
		c = GM.CharKey() }
	if kind == "save" then
		a.pct = math.max(0, math.min(100, floor(tonumber(alloc) or 0)))
	else
		a.alloc = math.max(0, floor(tonumber(alloc) or 0))
	end
	tinsert(DB(), a)
	B.Sample()
	return a
end

-- the pool is the char's purse itself — unbindable, un-rekindable,
-- and undeletable by its owner: the ledger's spend math has no home
-- without it. An account owned by ANOTHER char is fair game from any
-- session — a deleted char's records are orphans otherwise, and if
-- the char still exists its own login's hasPool check re-creates the
-- purse there, not here. Data-level guards so no caller (row widgets
-- included) can violate the invariants.
function B.Del(i)
	local a = DB()[i]
	if not (a and (not a.pool or not IsSelf(a))) then return end
	local ok = OwnerKey(a)
	tremove(DB(), i)
	-- removed owner's last account → drop its registry snapshots (both
	-- bare + qualified spellings) — no accounts means OwnerGold can
	-- never read ch.g again, and the combined strip + view-char cycle
	-- shouldn't reach for a char the user removed
	if ok and not GM.IsSelfCharKey(ok) then
		for _, r in ipairs(DB()) do
			if SameKey(OwnerKey(r), ok) then return end
		end
		for ck in pairs(Chars()) do
			if SameKey(ck, ok) then Chars()[ck] = nil end
		end
	end
end

-- rename keeps the account record (spent/income/group all survive) —
-- rejects empty names and dupes
function B.Rename(i, name)
	local a = DB()[i]
	name = type(name) == "string" and strtrim(name) or ""
	if not (a and name ~= "") then return nil end
	if NameInUse(name, i) then return nil end
	local old = a.name
	local ledger = GM.Ledger
	if old ~= name and IsSelf(a) and ledger and ledger.Accounts and ledger.Record then
		local x = ledger.Accounts()["acct:" .. old] or 0
		if x > 0 then
			ledger.Record("transfer", { from = old, to = name, amt = x })
		elseif x < 0 then
			ledger.Record("transfer", { from = name, to = old, amt = -x })
		end
	end
	a.name = name
	return a
end
function B.ResetSpent(i)
	local a = DB()[i]
	if not a then return end
	-- zeroing xfer without a journal leg orphans the acct:<name>
	-- memo — the audit's xfer/journal check fails forever after.
	-- Journal the balancing transfer against the "reset" account
	-- so the envelope counter and the bank statement move together
	local x = floor(a.xfer or 0)
	if x ~= 0 and GM.Ledger and GM.Ledger.Record then
		if x > 0 then
			GM.Ledger.Record("transfer",
				{ from = a.name, to = "reset", amt = x })
		else
			GM.Ledger.Record("transfer",
				{ from = "reset", to = a.name, amt = -x })
		end
	end
	a.spent, a.income, a.xfer = 0, 0, 0
	B.Sample()
end

-- one-shot self-heal at init: envelopes whose xfer counter drifted
-- from the journal's acct:<name> replay (a reset that predates the
-- balancing leg above, a renamed envelope) get an opening-equity
-- transfer — from/to "reconcile" — so the two agree again
function B.ReconcileXfer()
	if not (GM.Ledger and GM.Ledger.Record
		and GM.Ledger.Accounts) then return end
	local replay = GM.Ledger.Accounts()
	for _, a in ipairs(DB()) do
		if not a.pool and IsSelf(a) then
			local rep = replay["acct:" .. (a.name or "?")] or 0
			local delta = floor((a.xfer or 0) - rep)
			if math.abs(delta) > 0 then
				if delta > 0 then
					GM.Ledger.Record("transfer", {
						from = "reconcile", to = a.name, amt = delta })
				else
					GM.Ledger.Record("transfer", {
						from = a.name, to = "reconcile", amt = -delta })
				end
			end
		end
	end
end

function B.SetKind(i, kind)
	local a = DB()[i]
	if not (a and B.KINDS[kind]) or a.pool then return end
	a.kind = kind
	-- kind swap reinterprets the allocation field
	if kind == "save" and not a.pct then
		a.pct = 10
		a.alloc = nil
	elseif kind ~= "save" and not a.alloc then
		a.alloc = B.Alloc(a)
		a.pct = nil
	end
	B.Sample()
end

-- binds the account to a group path (reagents, ammo, …): spends and
-- sales of items in that group route here regardless of step kind
function B.SetGroup(i, path)
	local a = DB()[i]
	-- pools apply to every group by definition — no binding
	if a and not a.pool then a.group = (path ~= "" and path) or nil end
end

-- sorted list of assignable group paths for the function picker
function B.GroupPaths()
	local out = {}
	if GM.Groups and GM.Groups.db and GM.Groups.db.groups then
		for path in pairs(GM.Groups.db.groups) do tinsert(out, path) end
	end
	sort(out)
	return out
end

-- bank-model transfer: move copper between two envelopes on the
-- same char. xfer is a signed accumulator that shifts Remaining
-- without touching spent/income — a transfer is a move, not a
-- spend. The pool is the residual purse (gold minus every claimed
-- envelope) so it never carries a counter: the other side's shift
-- moves it automatically. The ledger journals the line — the
-- journal IS the bank statement.
function B.Transfer(fromI, toI, amt)
	local l = DB()
	local a, b = l[fromI], l[toI]
	amt = floor(tonumber(amt) or 0)
	if not (a and b) or a == b or amt <= 0 then return nil end
	-- envelopes are per-char purses — char→char gold moves by
	-- mail, which journals its own way (mailout/mailin)
	if not SameKey(OwnerKey(a), OwnerKey(b)) then return nil end
	if B.Remaining(a) < amt then return nil end  -- insufficient
	if not a.pool then a.xfer = (a.xfer or 0) - amt end
	if not b.pool then b.xfer = (b.xfer or 0) + amt end
	GM.Ledger.Record("transfer",
		{ from = a.name, to = b.name, amt = amt })
	B.Sample()
	return amt
end

-- transfer targets: every other account owned by the same char,
-- the pool included (transfers in/out of it are the deposit and
-- withdraw sides of the bank model)
function B.TransferTargets(i)
	local a = DB()[i]
	local out = {}
	if not a then return out end
	for j, o in ipairs(DB()) do
		if j ~= i and SameKey(OwnerKey(o), OwnerKey(a)) then
			tinsert(out, { i = j, a = o })
		end
	end
	return out
end

local function Gold() return GetMoney and GetMoney() or 0 end

-- effective reserve/allocation in copper right now
function B.Alloc(a)
	-- the base pool is every copper no other envelope claims — it
	-- reads live gold instead of a stored alloc so it never drifts.
	-- Multi-char: only the OWNER's accounts deduct — an alt's
	-- envelopes can't carve pieces out of this char's pool
	if a.pool then
		local g = OwnerGold(a)
		for _, o in ipairs(DB()) do
			if o ~= a and SameKey(OwnerKey(o), OwnerKey(a)) then
				g = g - B.Remaining(o)
			end
		end
		return math.max(0, g)
	end
	if a.pct then return floor(OwnerGold(a) * a.pct / 100) end
	return a.alloc or 0
end

-- signed balance: an overdrawn account goes negative — the deficit
-- is real data (spent exceeded alloc+income), not a display clamp.
function B.Balance(a)
	if a.pool or a.kind == "save" then
		return B.Alloc(a) + (a.xfer or 0)
	end
	return B.Alloc(a) + (a.income or 0)
		- (a.spent or 0) + (a.xfer or 0)
end

function B.Remaining(a)
	-- spendable never goes below zero: the pool residual and Free()
	-- math use the clamp, the row paints the signed Balance — an
	-- overdrawn account is debt already taken from the purse, not
	-- negative claim on it
	return math.max(0, B.Balance(a))
end

-- overdraw notice: a spend that takes a warn-enabled account below
-- zero announces each NEW low-water mark — repeat buys while
-- overdrawn don't spam, only deeper holes do. Session-local mark:
-- it resets on reload (Balance going back ≥0 clears it too).
local warnLow = {}
function B.WarnOverdrawn(a)
	if a.warn == false then return end
	local bal = B.Balance(a)
	if bal >= 0 then warnLow[a] = nil return end
	if warnLow[a] and bal >= warnLow[a] then return end
	warnLow[a] = bal
	GM.Print(GM.CC("warn") .. (a.name or "?") .. " over budget — "
		.. GM.Money(-bal) .. " over|r")
end

-- gold with no claim on it: minus save reserves, minus everything
-- still earmarked in spendable accounts — this char's purse only;
-- an alt's envelopes ride on the alt's snapshot gold
function B.Free()
	local free = Gold()
	for _, a in ipairs(DB()) do
		if IsSelf(a) then free = free - B.Remaining(a) end
	end
	return math.max(0, free)
end

local function StepTag(step)
	if step.btag and B.KINDS[step.btag] then return step.btag end
	if step.kind == "vendbuy" or step.kind == "buy" then return "ah" end
	return nil
end

-- the specific account a step/item draws on: a group-bound account
-- takes precedence over kind matching (an "ammo" envelope pays for
-- ammo whether the buy is at the AH or a vendor). Bound-path match
-- follows op-cascade semantics — an envelope bound to "Engineering"
-- covers "Engineering/Schematics". When several envelopes bind the
-- item's path, kind-matching wins first, then deepest path — so a
-- group can split its flows: an "ah" envelope for sales, a "vendor"
-- one for merchant moves, both bound to the same group.
local function BoundAccount(itemID, kind)
	if not (itemID and GM.Groups and GM.Groups.GroupForItem) then return end
	local path = GM.Groups.GroupForItem(itemID)
	if not path then return end
	local best, bestScore
	for _, a in ipairs(DB()) do
		local g = a.group
		if g and IsSelf(a)
			and (path == g or path:sub(1, #g + 1) == g .. "/") then
			-- kind match is worth more than any depth difference
			local score = ((not kind or a.kind == kind) and 1 or 0)
				* 100000 + #g
			if not bestScore or score > bestScore then
				best, bestScore = a, score
			end
		end
	end
	return best
end

local function StepAccount(step)
	-- kind preference for bound matching: a vendbuy step prefers a
	-- vendor envelope, a buy an AH one (the unbound tag maps both
	-- to "ah" — bound matching wants the flow's real home)
	local pref = (step.btag and B.KINDS[step.btag] and step.btag)
		or (step.kind == "vendbuy" and "vendor")
		or (step.kind == "buy" and "ah")
	return BoundAccount(step.itemID, pref)
end

local function MatchingAccounts(step)
	local bound = StepAccount(step)
	if bound then return { bound }, true end
	local tag = StepTag(step)
	local out = {}
	if tag then
		for _, a in ipairs(DB()) do
			if a.kind == tag and IsSelf(a) then tinsert(out, a) end
		end
	end
	-- nothing kind-matched: the base pool is the catch-all — every
	-- spend draws gold, so every spend may draw the pool down
	if #out == 0 then
		for _, a in ipairs(DB()) do
			if a.pool and IsSelf(a) then tinsert(out, a) end
		end
	end
	return out, false
end

-- over, spendable, deficit — over=false always when no budget accounts
-- exist, so the system stays silent until the player opts in
function B.Check(step, cost)
	if not cost or cost <= 0 then return false end
	if not next(DB()) then return false end
	local tag = StepTag(step)
	if not tag and not StepAccount(step) then return false end
	local matching = MatchingAccounts(step)
	local spendable = B.Free()
	for _, a in ipairs(matching) do
		spendable = spendable + B.Remaining(a)
	end
	if cost > spendable then
		return true, spendable, cost - spendable
	end
	return false, spendable, 0
end

-- the journal is the sole envelope mutator: every purchase kind
-- debits DebitTo, every proceeds kind credits CreditTo — plan buys
-- and hand buys can never diverge because both end as journal
-- entries. B.Check stays the pre-spend warning; there is no other
-- spend writer.

-- proceeds top an envelope back up (trading float): the bound
-- account for the item's group takes it, else the first
-- kind-matched account
function B.CreditTo(itemID, amount, kind)
	if not amount or amount <= 0 then return end
	local target = BoundAccount(itemID, kind)
	if not target then
		for _, a in ipairs(DB()) do
			if a.kind == kind and IsSelf(a) then target = a break end
		end
	end
	if target then
		target.income = (target.income or 0) + amount
		B.Sample()
	end
end

-- reversal twin of CreditTo — a voided record hands its phantom
-- proceeds back through the SAME routing so in/out columns stop
-- counting what never arrived
function B.Discredit(itemID, amount, kind)
	if not amount or amount <= 0 then return end
	local target = BoundAccount(itemID, kind)
	if not target then
		for _, a in ipairs(DB()) do
			if a.kind == kind and IsSelf(a) then target = a break end
		end
	end
	if target then
		target.income = math.max(0, (target.income or 0) - amount)
		B.Sample()
	end
end

-- spends draw an envelope down: a bound account is the designated
-- purse for this item's spends — the hole lands there even when it
-- can't cover (save accounts never pay spends). Unbound flows
-- waterfall over kind-matched accounts; overspend lands on the
-- first so the row shows the hole instead of dropping it
function B.DebitTo(itemID, amount, kind)
	if not amount or amount <= 0 then return end
	local bound = BoundAccount(itemID, kind)
	if bound and bound.kind ~= "save" then
		bound.spent = (bound.spent or 0) + amount
		B.WarnOverdrawn(bound)
		B.Sample()
		return
	end
	local owed = amount
	for _, a in ipairs(DB()) do
		if a.kind == kind and IsSelf(a) and owed > 0 then
			local take = math.min(B.Remaining(a), owed)
			a.spent = (a.spent or 0) + take
			owed = owed - take
		end
	end
	if owed > 0 then
		for _, a in ipairs(DB()) do
			if a.kind == kind and IsSelf(a) then
				a.spent = (a.spent or 0) + owed
				break
			end
		end
	end
	for _, a in ipairs(DB()) do
		if a.kind == kind and IsSelf(a) then B.WarnOverdrawn(a) end
	end
	B.Sample()
end

-- trend sampling: remaining-balance history per account plus a
-- free-gold series — capped rolling buffers in the SV
-- 60s sample buckets bound density at 1440/day regardless of burst
-- rate (a buy-spree writes one mutation-sample per buy without it);
-- the cap then guarantees >7d of coverage at maximum density so the
-- chart's 7D window always has something to zoom into
local MIN_SAMPLE_GAP = 60
local HIST_CAP = 12000
-- armed once the login window is over — see the gate in Sample
local acctHistArmed = false
function B.Sample()
	StampChar()
	-- every budget mutation funnels here — coalesce a repaint of the
	-- account surfaces so rows can't read stale between events (a
	-- buy's debit once painted "spent 0c" for a full minute because
	-- nothing re-ran the paint). Early returns below only gate the
	-- wealth-series append; the mutation already happened.
	if GM.View and GM.View.Coalesced then
		GM.View.Coalesced("accts", function()
			GM.View.Refresh("planner")
			GM.View.Refresh("overview")
		end)
	end
	local t = time()
	-- account hists stay unwritten until the load window settles —
	-- the wealth series learned this first (enum-flap era): a sample
	-- fired while the session's state is still arriving writes a
	-- transient value as a permanent dip. Counters still mutate
	-- during the window; the first armed sample lands whole
	if acctHistArmed then
	for _, a in ipairs(DB()) do
		a.hist = a.hist or {}
		local h = a.hist
		local n = #h
		-- signed Balance, not clamped Remaining — an overdrawn
		-- envelope's hole is real history, not a flat zero. Collapse
		-- same-value adjacent samples so a flat week doesn't push
		-- real movement out of the window
		if n > 0 and t - h[n].t <= MIN_SAMPLE_GAP then
			local last = h[n]
			last.v, last.inc, last.out = B.Balance(a),
				a.income or 0, a.spent or 0
		elseif n == 0 or h[n].v ~= B.Balance(a)
			or t - h[n].t > 3600 then
			h[n + 1] = { t = t, v = B.Balance(a),
				inc = a.income or 0, out = a.spent or 0 }
			if #h > HIST_CAP then tremove(h, 1) end
		end
	end
	end
	local f = GM.db.budgetFree
	if not f then f = {} GM.db.budgetFree = f end
	local free = B.Free()
	if #f > 0 and t - f[#f].t <= MIN_SAMPLE_GAP then
		f[#f].v = free
	elseif #f == 0 or f[#f].v ~= free or t - f[#f].t > 3600 then
		f[#f + 1] = { t = t, v = free }
		if #f > HIST_CAP then tremove(f, 1) end
	end
	-- wealth series for the account chart: real gold on hand + the
	-- posted-buyout snapshot, so the plot shows what you'd be worth
	-- if every listing sold at asking
	local rcbl = 0
	if GM.Ledger and GM.Ledger.RcblLive then
		local withheld
		rcbl, withheld = GM.Ledger.RcblLive()
		if withheld then return end
	end
	local w = GM.db.wealthHist
	if not w then w = {} GM.db.wealthHist = w end
	local gold = GetMoney and GetMoney() or 0
	local posted = GM.Inventory and GM.Inventory.PostedValue
		and GM.Inventory.PostedValue() or 0
	-- h: bought-stock-in-bags at cost — a buy moves gold into held
	-- inventory instead of cratering W (the chart's giant Xs)
	local held = GM.Inventory and GM.Inventory.HeldValue
		and GM.Inventory.HeldValue() or 0
	-- r: uncollected auction proceeds — at sale the posted term drops
	-- but gold hasn't arrived; without the receivable the line dips
	-- for the whole mail window then jumps back
	-- d: listing deposits escrowed until the auction resolves —
	-- posting drains g into dep, so every listing otherwise reads
	-- as a wealth dip sized to its fee
	local acct = GM.Ledger and GM.Ledger.Accounts
		and GM.Ledger.Accounts() or {}
	local dep = acct.dep or 0
	-- an all-zero sample is never information — it's a penniless alt
	-- writing into the shared SV or an init race where money and
	-- inventory haven't populated yet, and either way it draws as a
	-- giant fake dip on every char's wealth chart
	if gold + posted + held + rcbl + dep == 0 then return end
	-- the init sample lands at ADDON_LOADED — before PLAYER_LOGIN's
	-- LoadOwned rehydrates the owned-auction snapshot — so it would
	-- write a=0/h=0 against real gold and dip every reload. "Not
	-- loaded yet" is unknown, not zero: skip until the load ran.
	if GM.Inventory.OwnedLoaded
		and not GM.Inventory.OwnedLoaded() then return end
	-- same rule for mailCache: returned stock counts in h via the
	-- inbox — sampling before the first honest inbox read writes
	-- h=0 and dips every login
	if GM.Inventory.MailLoaded
		and not GM.Inventory.MailLoaded() then return end
	local ck = GM.CharKey()
	local last = w[#w]
	local sameChar = last and (not last.c or GM.IsSelfCharKey(last.c))
	if sameChar and t - last.t <= MIN_SAMPLE_GAP then
		last.g, last.a, last.h, last.r, last.d = gold, posted, held, rcbl, dep
		if not last.c or ck:find("-", 1, true) then last.c = ck end
	elseif not sameChar or last.g ~= gold or last.a ~= posted
		or last.h ~= held or (last.r or 0) ~= rcbl
		or (last.d or 0) ~= dep
		or t - last.t > 3600 then
		-- c: the sampler char — wealth is per-char by nature and
		-- untagged mixing drew alt logins as giant fake dips.
		-- CharKey() not Qualified: the realm stays empty on this
		-- client and a nil tag makes the chart filter toothless —
		-- IsSelfCharKey matches a bare name fine
		w[#w + 1] = { t = t, g = gold, a = posted, h = held,
			r = rcbl, d = dep, c = ck }
		if #w > HIST_CAP then tremove(w, 1) end
	end
end

-- windowed income/spend: cumulative-counter delta since the sample
-- at or before `days` ago (earliest carrying fields when the buffer
-- is younger). A mid-window reset can only under-report; samples
-- that predate the inc/out fields yield nils so the UI shows "—"
-- rather than a padded number
function B.Flow(a, days)
	local h = a.hist
	if not h or #h == 0 then return nil, nil end
	local cutoff = time() - (days or 7) * 86400
	local base, oldest
	for _, p in ipairs(h) do
		if p.inc then
			oldest = oldest or p
			if p.t <= cutoff then base = p end
		end
	end
	base = base or oldest
	if not base then return nil, nil end
	return math.max(0, (a.income or 0) - base.inc),
	       math.max(0, (a.spent or 0) - base.out)
end

-- fold bare-name keys written in the empty-realm window into
-- Name-Realm form once the realm resolves — registry keys via the
-- canonicalizer, a.c owner stamps by the same rule
function B.MigrateKeys()
	if not GM.db then return end
	RegistryKeys() -- migration may be the first event with a resolved realm
	GM.CanonicalizeCharKeys(Chars(), MergeCharSnapshots)
	local realm = GM.RealmName()
	if realm == "" then return end
	for _, a in ipairs(DB()) do
		if a.c and not a.c:find("-", 1, true) then
			a.c = a.c .. "-" .. realm
		end
	end
end

-- one-shot wealth-buffer repair: enum/invoice flaps stamp impossible
-- field values into the persisted series. Two shapes, two rules:
--
--   g/a/h/d single-sample reads — one wrong enum pass writes a value
--   the next sample corrects. Multi-sample deviations are REAL state
--   (the client can't sustain a wrong cache for minutes), so these
--   fields only scrub interior samples whose same-char neighbors
--   re-meet within jitter while the middle one clearly departed.
--
--   r runs — the doubled-receivable phantom (enum sold-row + unjoined
--   invoice counting one sale twice) persists the whole mail-transit
--   window, ~an hour of elevated samples. Scrubbed when the run ends
--   in snap-back, or in a collapse the gold delta can't cover —
--   collected proceeds ALWAYS arrive as g; a receivable that
--   evaporates without conversion was never owed.
--
-- Scrubbed fields are rewritten to the interpolated anchor value —
-- the sample survives so honest co-moving fields (real gold drift
-- inside the window) stay true.
local function RepairWealthHist()
	local w = GM.db.wealthHist
	if not w or #w < 3 then return end
	local function tol(x, y)
		return math.max(5000, 0.05 * math.max(x or 0, y or 0))
	end
	local function near(x, y)
		return math.abs((x or 0) - (y or 0)) <= tol(x, y)
	end
	local function dev(pf, af)
		return math.abs((pf or 0) - (af or 0))
			> math.max(20000, 0.20 * (af or 0))
	end
	-- pass 1: single-sample scrubs for the read-once fields
	for _, f in ipairs({ "g", "a", "h", "d" }) do
		for i = 2, #w - 1 do
			local p, n1, n2 = w[i], w[i - 1], w[i + 1]
			if (p.c or "") == (n1.c or "")
				and (n1.c or "") == (n2.c or "")
				and near(n1[f], n2[f]) and dev(p[f], n1[f]) then
				p[f] = n1[f] or 0
			end
		end
	end
	-- pass 2: receivable-run scrubs (deviation is upward-only — a real
	-- receivable never spikes below its baseline). Baseline is the
	-- low-water mark of the few same-char samples before the run —
	-- the doubled-receivable phantom climbs in under-tol steps, so a
	-- sharp single-step jump can't be the only way a run registers.
	-- The run scans to its TRUE end: phantom runs hold for hours
	-- (hundreds of samples) — a fixed entry/seconds cap truncates
	-- mid-run and the snap-back never comes into view.
	local i = 2
	while i < #w do
		local a = w[i - 1]
		local base = a.r or 0
		for k = i - 1, math.max(1, i - 6), -1 do
			if (w[k].c or "") ~= (w[i].c or "") then break end
			if (w[k].r or 0) < base then base = w[k].r or 0 end
		end
		if (w[i].c or "") == (a.c or "")
			and (w[i].r or 0) - base > tol(base, w[i].r) then
			local j = i + 1
			while j <= #w
				and (w[j].c or "") == (a.c or "")
				and (w[j].r or 0) - base > tol(base, w[j].r)
				do j = j + 1 end
			local b = j <= #w and w[j] or nil
			local scrub = false
			if b and (b.c or "") == (a.c or "") then
				if near(b.r, base) then
					scrub = true -- receivable snapped back
				else
					local peak = base
					for k = i, j - 1 do
						peak = math.max(peak, w[k].r or 0)
					end
					local drop = peak - (b.r or 0)
					scrub = drop > tol(peak, b.r)
						and ((b.g or 0) - (a.g or 0)) < drop * 0.8
				end
			end
			if scrub then
				for k = i, j - 1 do
					local fr = (w[k].t - a.t) / (b.t - a.t)
					w[k].r = math.floor(base
						+ ((b.r or 0) - base) * fr + 0.5)
				end
			end
			i = j
		else
			i = i + 1
		end
	end
end

-- same flap signature on the per-account lines: a login-window
-- sample writes a transiently-wrong v (the envelope fields behind
-- Balance haven't settled) while income/spent stay flat — real
-- budget events always move at least one snapshotted counter, so a
-- v-only excursion whose neighbors agree with each other on every
-- field cannot be a real balance move
local function RepairAcctHist()
	for _, a in ipairs(DB()) do
		local h = a.hist
		if h and #h >= 3 then
			local i = 2
			while i < #h do
				local p, n1, n2 = h[i], h[i - 1], h[i + 1]
				if n1.v == n2.v
					and (n1.inc or 0) == (n2.inc or 0)
					and (n1.out or 0) == (n2.out or 0)
					and (p.v ~= n1.v
						or (p.inc or 0) ~= (n1.inc or 0)
						or (p.out or 0) ~= (n1.out or 0)) then
					tremove(h, i)
				else
					i = i + 1
				end
			end
		end
	end
end

function B.Init()
	DB()
	RepairWealthHist()
	RepairAcctHist()
	GM.db.acctColorMode = nil -- replaced by per-char ch.col
	local me = GM.CharKey()
	local myName = (GM.OwnName and GM.OwnName())
		or (UnitName and UnitName("player")) or me
	-- legacy accounts carry no owner — whoever loads first after the
	-- migration claims them; that char was the de-facto owner anyway
	-- since the envelope math always used the live purse
	for _, a in ipairs(DB()) do
		if not a.c then a.c = me end
	end
	-- "Base Pool" → the owner's name: the pool IS the char's purse,
	-- so the row reads "Zhig" not a feature label
	for _, a in ipairs(DB()) do
		if a.pool and IsSelf(a) and a.name == "Base Pool" then
			a.name = myName
		end
	end
	-- every char gets its own pool on first post-migration login —
	-- a live envelope over all unearmarked gold so the ledger's
	-- spend math has a home before the player creates budgets
	local hasPool = false
	for _, a in ipairs(DB()) do
		if a.pool and IsSelf(a) then hasPool = true break end
	end
	if not hasPool then
		tinsert(DB(), { name = myName, kind = "ah", pool = true,
			spent = 0, income = 0, c = me })
	end
	B.ReconcileXfer()
	B.Sample()
	-- Ledger's single PLAYER_MONEY listener keeps the registry's gold
	-- cell live between samples — the combined strip reads it every repaint
	if GM.Ledger and GM.Ledger.OnMoney then
		GM.Ledger.OnMoney(StampChar)
	end
	-- background sampler keeps the trend lines honest while idle
	local function tick()
		B.Sample()
		GM.Time.After(300, tick)
	end
	GM.Time.After(300, tick)
	-- account hists arm after the load window: anything Sample sees
	-- before this is transient session state, not a balance move
	GM.Time.After(30, function() acctHistArmed = true end)
end

-- display helper: "5g" for budgets, "30%" for saves
function B.AllocText(a)
	if a.pool then return GM.Money(B.Alloc(a)) end
	if a.kind == "save" then return a.pct .. "%" end
	return GM.Money(a.alloc or 0)
end
