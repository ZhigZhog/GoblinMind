local _, GM = ...

-- ================================================================
-- MarketUI.lua — MARKET page inside the AH session window. The
-- item drill-down terminal: price series + supply bars, market
-- depth, full ask book with intel flags, the numbers dump, and the
-- merged planner (PQ engine). AH-context plans route here from
-- PQ.Show; the standalone plan window keeps everything else.
--
-- FIRST GoblinUI-converted page (the pilot): the whole pane is a
-- Column/Row tree — containers own child geometry, no pane can
-- overlap another. Charts draw inside Canvas nodes; dense panes
-- carry List/Scroll children.
-- ================================================================

local AU = GM.AHUI
local MU = {}
GM.MarketUI = MU

local W = GM.Widgets
local tinsert, sort = tinsert, table.sort
local floor = math.floor
local format = format
local GetInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

local ui, mp -- AHUI's ui table + our page container (set by Build)
local M = {} -- market state: itemID, link, asks, askT
MU.M = M

local ASK_ROW_H = 20

-- ============ art pool (canvas primitives — absolute coords are
-- legal inside a Canvas node's content frame only) ============

local art = {}
local function FreeArt()
	for _, a in ipairs(art) do a:Hide() end
	wipe(art)
end
local function Dot(parent, x, y, size, key, layer)
	local t = parent:CreateTexture(nil, layer or "OVERLAY")
	tinsert(art, t)
	local r, g, b = GM.RGB(key or "text")
	t:SetColorTexture(r, g, b, 1)
	t:SetSize(size, size)
	t:SetPoint("CENTER", parent, "BOTTOMLEFT", x, y)
	return t
end
local function Segment(parent, x1, y1, x2, y2, key, layer)
	local dx, dy = x2 - x1, y2 - y1
	local steps = math.max(1, floor(sqrt(dx * dx + dy * dy) / 2))
	for i = 0, steps do
		Dot(parent, x1 + dx * i / steps, y1 + dy * i / steps, 2, key or "accent", layer)
	end
end
local function Bar(parent, x, y, w, h, key, alpha, layer)
	local t = parent:CreateTexture(nil, layer or "BACKGROUND")
	tinsert(art, t)
	local r, g, b = GM.RGB(key)
	t:SetColorTexture(r, g, b, alpha or 0.5)
	t:SetSize(math.max(1, w), math.max(1, h))
	t:SetPoint("BOTTOMLEFT", parent, "BOTTOMLEFT", x, y)
	return t
end

-- ============ asks + intel flags ============

-- per-lot flags are computed at scan time by GM.Intel.AnalyzeItem —
-- the same ladder analysis the book pass runs, so targeted scans
-- feed marks, wall history, and the suspect table too

-- which book flag is holding the query — visible in the busy text
-- so a permanently stuck latch reports itself instead of a dead pane
local function BusyText()
	local f = GM.AH.wantBook and "replicate"
		or GM.AH.collecting and "collect"
		or GM.AH.browse and "browse"
	return f and ("book " .. f .. " in flight…") or "scan busy…"
end

local function ScanAsks()
	if not M.itemID then return end
	local bookKey = M.ctx.bookKey
	-- askWait is a TIMESTAMP, not a bool: past 90s the busy flags
	-- themselves are suspect (a dead collect chain leaves
	-- 'collecting' set forever) — try the query anyway; a refused
	-- SendSearchQuery costs nothing vs a permanently dead pane
	local stale = M.askWait and GetTime() - M.askWait > 90
	if GM.AH.Busy and GM.AH.Busy() and not stale then
		if not M.askWait then
			M.askWait = GetTime()
			local function retry()
				if not M.askWait or M.ctx.bookKey ~= bookKey or not GM.AH.open then
					return
				end
				if GM.AH.Busy and GM.AH.Busy()
					and GetTime() - M.askWait < 90 then
					GM.Time.After(2, retry)
				else ScanAsks() end
			end
			GM.Time.After(2, retry)
		end
		return
	end
	M.askWait = nil
	local id, name = M.itemID,
		(M.ctx and M.ctx.name) or GM.ItemName(M.itemID)
	-- throttle-dropped searches answer nothing — retry once before
	-- declaring the book empty so a lost query doesn't read as "no asks"
	M.askTries = (M.askTries or 0) + 1
	GM.Time.After(6, function()
		-- a dropped query never calls back (M.asks stays nil); an
		-- empty callback while the book insists lots exist is a lost
		-- race — both deserve the retry, a truly unlisted item doesn't
		if M.ctx.bookKey ~= bookKey or (M.askTries or 0) >= 3 then return end
		local n = (M.ctx and M.ctx.entry and M.ctx.entry.n) or 0
		if not M.asks or (#M.asks == 0 and n > 0) then
			ScanAsks()
		end
	end)
	GM.AH.ScanItem(id, name, function(asks)
		if M.ctx.bookKey ~= bookKey then return end -- retargeted mid-scan
		M.asks = asks or {}
		M.askT = GetTime()
		-- live scan says empty but a just-built book says lots — the
		-- targeted query got throttled/refused more often than a whole
		-- book cleared in seconds. Rebuild the ladder from the book's
		-- own lot fingerprints (tagged · book) until the next scan
		if #M.asks == 0 then
			local fb = M.ctx and M.ctx.asks
			if fb then
				M.asks, M.asksBook = fb, true
				M.askTries = 0 -- the book row already answered —
				-- don't burn retries on a pane that isn't empty
			end
		else
			M.asksBook = nil
		end
		-- the retry budget covers CONSECUTIVE lost scans, not the
		-- item's lifetime — a real delivery refills it, otherwise the
		-- auto-refresh burns all 3 tries on good scans and a later
		-- throttled empty never retries ("scanner died")
		if #M.asks > 0 then M.askTries = 0 end
		-- collect already ran Intel.AnalyzeItem on these rows before
		-- delivery (suffix-0 scans only — a variant ladder would mint
		-- item-level marks off a subset). Re-running here would
		-- double-count suspect scores in the same bucket
		-- …and freshen the book row: the page-scoped ladder re-derives
		-- the same obs fields a full scan would (mb/mbx/mbx2/sup/n) so
		-- the chips + NUMBERS stay live — keyed per variant, so a
		-- suffixed scan writes its own bookKey row instead of lying
		-- about the itemID-wide market
		GM.AH.FreshenBook(bookKey, asks)
		MU.Refresh()
	end, M.itemKey)
end

local function LeaveAskBook()
	local pc = M.quote
	M.quote = nil
	GM.AH.CancelMarketQuote(pc)
end

function MU.SetItem(id, link, key)
	local ctx = GM.Ctx(id, link, key)
	if not ctx then return end
	-- the cached ladder belongs to the old variant's book key
	local changed = not M.ctx or M.ctx.bookKey ~= ctx.bookKey
	-- ctx owns normalization — suffix spliced, bracket corrected;
	-- stored link/key/name/color all read the same resolved shape
	M.itemID, M.itemKey, M.ctx = ctx.id, ctx.key, ctx
	M.itemLink = ctx.link
	if changed then
		M.asks, M.askT, M.askTries, M.askWait, M.asksBook =
			nil, nil, nil, nil, nil
		ScanAsks()
	end
	-- the planner target follows the market slot — a change to one
	-- is a change to the other (itemKey passes too: suffixed variants
	-- scan nothing under the suffix-0 base key; same id + different
	-- suffix is still a retarget)
	local pk = GM.PlanQueue.itemKey
	if GM.PlanQueue.itemID ~= id
		or (pk and pk.itemSuffix or 0) ~= (key and key.itemSuffix or 0) then
		GM.PlanQueue.SetItem(id, link, key)
	end
	if changed then LeaveAskBook() end
	if MU.Refresh then MU.Refresh() end
end

-- ============ price chart ============

local WEEK = 7 * 86400
local function DrawPrice(vm)
	local entry = vm.entry
	local ch = mp.priceContent
	ch.msg:SetText("")
	local pts, seriesMode, window = {}, false, WEEK
	if M.itemID and vm.hist then
		local s = vm.hist
		if #s >= 2 then
			seriesMode = true
			local span = s[#s].t - s[1].t
			if span < 0.85 * WEEK then window = math.max(span * 1.25, 3600) end
			local t0 = time() - window
			for _, p in ipairs(s) do
				local x = (p.t - t0) / window
				x = x < 0 and 0 or x > 1 and 1 or x
				tinsert(pts, { x = x, v = p.p, s = p.s })
			end
			if entry and entry.p then
				tinsert(pts, { x = 1.0, v = entry.p, hot = true })
			end
		end
	end
	if not seriesMode and entry then
		if entry.hist then tinsert(pts, { x = 0.05, v = entry.hist }) end
		if entry.recent and entry.recent ~= (entry.hist or 0) then
			tinsert(pts, { x = 0.5, v = entry.recent })
		end
		if entry.p then tinsert(pts, { x = 0.95, v = entry.p, hot = true }) end
	end
	mp.pricePanel:SetTitle(seriesMode and "Price · Supply — 7d"
		or "Price References")
	if #pts < 2 then
		ch.msg:SetText(M.itemID
			and "trend chart — building a 7-day series"
			or "target an item — drop one in the slot above")
		return
	end
	local lo, hi = math.huge, 0
	for _, p in ipairs(pts) do
		lo = math.min(lo, p.v) hi = math.max(hi, p.v)
	end
	-- the live min ask belongs in the scale — below the series floor
	-- it rendered off-chart (no mb line, its label hanging under the
	-- axis) instead of marking the bottom of the book
	if entry and entry.mb then
		lo = math.min(lo, entry.mb) hi = math.max(hi, entry.mb)
	end
	if hi == lo then hi = lo + 1 end
	local pad = (hi - lo) * 0.08
	lo = lo - pad hi = hi + pad
	local padX, gutter = 8, 60
	local cw = ch:GetWidth() - padX - gutter
	local top, base = ch:GetHeight() - 14, 22
	local volTop = 18 -- supply bars live under the line
	local function px(x) return padX + x * cw end
	local function py(v) return base + (v - lo) / (hi - lo) * (top - base) end
	-- right-gutter labels all justify to the same edge — mb/mkt/
	-- hi/lo/last pile up when prices are close, so collect them and
	-- push colliding entries apart instead of overdrawing
	local axis = {}
	local function axisLabel(y, str, key, size)
		-- same-price labels stack as dupes (hi pinned to the chart
		-- top, last at its own y) — first-added wins so the brighter
		-- "text" labels survive over dim hi/lo tags
		for _, a in ipairs(axis) do
			if a.str == str then return end
		end
		axis[#axis + 1] = { y = y, str = str, key = key, size = size or 9 }
	end
	-- mkt / mb horizontals (under the candles)
	if entry and entry.p and entry.p >= lo and entry.p <= hi then
		local y = py(entry.p)
		Bar(ch, padX, y, cw, 1, "secondary", 0.6)
		axisLabel(y + 2, "mkt", "secondary", 8)
	end
	if entry and entry.mb and entry.mb >= lo and entry.mb <= hi then
		local y = py(entry.mb)
		Bar(ch, padX, y, cw, 1, "warn", 0.5)
		axisLabel(y + 2, "mb", "warn", 8)
	end
	if seriesMode then
		-- OHLC candles — the real tape: each time bucket's open/close
		-- are its first/last samples, the I-beam stem+caps carry the
		-- bucket's extremes; green when the period closed up, red down
		local NB = math.max(8, math.min(30, floor(cw / 26)))
		local cs, occ = {}, {}
		for _, p in ipairs(pts) do
			local b = math.min(NB, math.max(1, floor(p.x * NB) + 1))
			local c = cs[b]
			if not c then
				c = { o = p.v, h = p.v, l = p.v, c = p.v, s = 0, sn = 0 }
				cs[b] = c
				occ[#occ + 1] = b
			end
			c.h = math.max(c.h, p.v) c.l = math.min(c.l, p.v) c.c = p.v
			if p.s then c.s = c.s + p.s c.sn = c.sn + 1 end
		end
		local step = cw / NB
		local bw = math.max(3, math.min(14, step * 0.55))
		local smax = 0
		for _, b in ipairs(occ) do
			local c = cs[b]
			if c.sn > 0 then smax = math.max(smax, c.s / c.sn) end
		end
		for _, b in ipairs(occ) do
			local c = cs[b]
			local cx = padX + (b - 0.5) * step
			if c.sn > 0 and smax > 0 then
				Bar(ch, cx - bw / 2, 4, bw, c.s / c.sn / smax * volTop,
					"contHigh", 0.9, "BACKGROUND")
			end
			local key = c.c >= c.o and "pos" or "err"
			-- I-beam candle: thin stem spanning high→low with caps
			-- straddling both extremes — no body block, or the caps
			-- hide inside its silhouette and the I never reads.
			-- Direction lives in the color; a 5px minimum glyph
			-- height keeps a zero-range candle visible
			local sl, sh = py(c.l), py(c.h)
			if sh - sl < 5 then
				local grow = (5 - (sh - sl)) / 2
				sl, sh = sl - grow, sh + grow
			end
			Bar(ch, cx - 0.5, sl, 1, math.max(1, sh - sl), key, 0.9, "ARTWORK")
			Bar(ch, cx - bw / 2, sh - 0.5, bw, 2, key, 0.9, "ARTWORK")
			Bar(ch, cx - bw / 2, sl - 0.5, bw, 2, key, 0.9, "ARTWORK")
		end
		-- moving average over candle closes — the overlay real
		-- terminals carry instead of a raw regression line
		local PER, prev = 5, nil
		for i, b in ipairs(occ) do
			local s, n = 0, 0
			for j = math.max(1, i - PER + 1), i do
				s = s + cs[occ[j]].c n = n + 1
			end
			local ma, x = s / n, (b - 0.5) / NB
			if prev then
				Segment(ch, px(prev[1]), py(prev[2]), px(x), py(ma), "textDim")
			end
			prev = { x, ma }
		end
		local lastB = occ[#occ]
		Dot(ch, px((lastB - 0.5) / NB), py(cs[lastB].c), 5, "accent")
		-- the -5 baseline can sink below the floor-pinned lo label —
		-- clamp so the current price never sorts under the scale low
		axisLabel(math.max(py(cs[lastB].c) - 5, base + 12),
			GM.Money(cs[lastB].c), "text", 10)
	else
		for i = 2, #pts do
			Segment(ch, px(pts[i - 1].x), py(pts[i - 1].v),
				px(pts[i].x), py(pts[i].v))
		end
		local last = pts[#pts]
		Dot(ch, px(last.x), py(last.v), 5, "accent")
		axisLabel(math.max(py(last.v) - 5, base + 12),
			GM.Money(last.v), "text", 10)
	end
	axisLabel(top + 1, GM.Money(hi), "textDim", 9)
	axisLabel(base + 2, GM.Money(lo), "textDim", 9)
	-- de-collide: sort by ideal y, then walk down enforcing a 10px
	-- minimum gap so close prices get stacked labels, not a blob
	sort(axis, function(a, b) return a.y > b.y end) -- y is bottom-up
	for i = 2, #axis do
		if axis[i].y > axis[i - 1].y - 10 then
			axis[i].y = axis[i - 1].y - 10
		end
	end
	for _, a in ipairs(axis) do
		W.ChartLabel(ch, art, ch:GetWidth() - 4, a.y, a.str, a.key, a.size, "RIGHT")
	end
	if seriesMode then
		W.ChartLabel(ch, art, padX, 4, window >= WEEK and "7d ago"
			or GM.FmtAge(window) .. " ago", "textDim", 8, "LEFT")
		W.ChartLabel(ch, art, padX + cw, 4, "now", "textDim", 8, "RIGHT")
	end
end

-- ============ depth chart ============

local function DrawDepth(vm)
	local ch = mp.depthContent
	ch.msg:SetText("")
	local asks = M.asks
	if not (asks and #asks > 0) then
		mp.depthPanel:SetTitle("Depth")
		ch.msg:SetText(M.itemID and (M.askWait and BusyText()
			or M.asks and "no asks listed" or "scanning asks…")
			or "no item targeted")
		return
	end
	mp.depthPanel:SetTitle("Depth — Cumulative")
	local pmin, pmax = asks[1].unit, asks[#asks].unit
	if pmax <= pmin then pmax = pmin + 1 end
	local span = pmax - pmin
	pmin = pmin - span * 0.04 pmax = pmax + span * 0.04
	local padX, gutter = 8, 34
	local cw = ch:GetWidth() - padX - gutter
	local top, base = ch:GetHeight() - 14, 14
	local function px(v) return padX + (v - pmin) / (pmax - pmin) * cw end
	local cum, cmax = {}, 0
	for i, a in ipairs(asks) do
		cmax = cmax + a.qty
		cum[i] = cmax
	end
	if cmax == 0 then return end
	-- step fills: each rung paints from its price to the next rung's
	for i, a in ipairs(asks) do
		local x1, x2 = px(a.unit), px(asks[i + 1] and asks[i + 1].unit or pmax)
		local h = cum[i] / cmax * (top - base)
		local key = a.own and "accent" or a.bait and "err"
			or a.wall and "warn" or "contHigh"
		Bar(ch, x1, base, x2 - x1, h, key, a.own and 0.85 or a.bait and 0.7
			or a.wall and 0.65 or 0.5)
		Bar(ch, x1, base + h, x2 - x1, 1,
			a.own and "accent" or a.bait and "err" or a.wall and "warn"
				or "textDim", 0.9, "ARTWORK")
	end
	-- mkt vertical
	local entry = vm.entry
	if entry and entry.p and entry.p > pmin and entry.p < pmax then
		local x = px(entry.p)
		Bar(ch, x, base, 1, top - base, "secondary", 0.8, "ARTWORK")
		W.ChartLabel(ch, art, x, top + 1, "mkt", "secondary", 8)
	end
	W.ChartLabel(ch, art, padX, 2, GM.Money(pmin), "textDim", 8, "LEFT")
	W.ChartLabel(ch, art, padX + cw, 2, GM.Money(pmax), "textDim", 8, "RIGHT")
	W.ChartLabel(ch, art, padX + cw + 30, base + (top - base) / 2 - 4,
		format("%du", cmax), "textDim", 8, "RIGHT")
end

-- ============ pane repaints ============

local function RefreshHeader(vm)
	local id = M.itemID
	mp.icon:SetTexture(id and GM.ItemIcon(id) or 134400)
	-- the stored ctx resolves name + rarity color once — every
	-- repaint reads the same shape, never re-derives
	mp.name:SetText(id and (M.ctx and M.ctx.name or "item " .. id)
		or "no item targeted")
	if M.ctx and M.ctx.rgb then
		mp.name.fontString:SetTextColor(unpack(M.ctx.rgb))
	else
		mp.name.fontString:SetTextColor(GM.ItemDisplayColor(id, M.itemLink))
	end
	local entry = vm.entry
	local chips = {}
	if entry then
		if entry.mb then tinsert(chips, "mb " .. GM.Money(entry.mb)) end
		local mkt = entry.p or entry.mkt
		if mkt then tinsert(chips, "mkt " .. GM.Money(mkt)) end
		if entry.mb and mkt and mkt > 0 then
			local d = (entry.mb - mkt) / mkt * 100
			tinsert(chips, format("%s%.0f%%|r",
				GM.CC(d <= -5 and "pos" or d >= 5 and "warn" or "textDim"), d))
		end
		if entry.sup then tinsert(chips, "sup " .. entry.sup) end
		if entry.n then tinsert(chips, entry.n .. " lots") end
		if entry.vel then tinsert(chips, "vel "
			.. (GM.VelRate and GM.VelRate(entry.vel) or entry.vel) .. "/d") end
	end
	-- X.C second opinion — the neutral market's read rides the chip
	-- row dimmed, own provenance, never styled like the faction chips
	local x = vm.xentry
	local xm = x and (x.mkt or x.mb)
	if xm then
		tinsert(chips, GM.CC("textDim")
			.. (GM.XHouse and GM.XHouse() or "neutral") .. " "
			.. GM.Money(xm)
			.. (x.vel and x.vel > 0
				and " · " .. (GM.VelRate and GM.VelRate(x.vel)
					or x.vel) .. "/d"
				or "") .. "|r")
	end
	if #chips == 0 then chips[1] = GM.CC("textDim")
		.. "drop an item in the slot · shift-click one · /goblin [link]|r" end
	mp.chips:SetText(table.concat(chips, GM.CC("textDim") .. "  ·  |r"))
	-- the slot mirrors the current target so retargeting reads as a
	-- filled field, not an empty input
	mp.slot:SetItem(id, M.itemLink)
end

-- ask-book row paint, called by the List's bindRow on every
-- (re)bind — row frames carry their cells, the scroll pool reuses
-- them; flags re-derive here so suspect state is never stale
local function BindAskRow(row, a, idx)
	-- a.solver is recomputed on bind: a book scan can land between
	-- list updates and flip IsSuspect under a painted row
	a.solver = a.seller and GM.Intel
		and GM.Intel.IsSuspect(a.seller) or nil
	W.Zebra(row, idx)
	row.c1:SetText((a.bait and GM.CC("err") or a.wall and GM.CC("warn")
		or GM.CC("text")) .. GM.Money(a.unit) .. "|r")
	row.c2:SetText("×" .. a.qty)
	local flags = {}
	if a.own then tinsert(flags, GM.CC("accent") .. "MINE|r") end
	if a.wall then tinsert(flags, GM.CC("warn") .. "WALL|r") end
	if a.bait then tinsert(flags, GM.CC("err") .. "BAIT|r") end
	if a.step then tinsert(flags, GM.CC("warn") .. "STEP|r") end
	if a.solver then tinsert(flags, GM.CC("err") .. "⚠|r") end
	-- no seller name (commodity API returns none) — the owner count
	-- is the honest fallback display
	local seller = a.seller
		or (a.nOwners and a.nOwners > 0
			and (a.nOwners .. (a.nOwners == 1 and " seller" or " sellers")))
		or "?"
	row.c3:SetText(seller .. (#flags > 0 and "  " .. table.concat(flags, " ") or ""))
	row.c4:SetText(a.tl and GM.FmtAge(a.tl) or "")
	-- book-rebuilt rows have no auctionID — nothing to click-buy
	if a.own or a.fromBook then row.act:Hide()
	else
		row.act:Show()
		local pc = GM.AH.pendingConfirm
		local active = pc and pc.marketAsk == a
		local blocked = pc and (pc.marketAsk or not a.id)
		row.act.text:SetText(active and "…" or "BUY")
		row.act:SetControlEnabled(GM.AH.open and not blocked)
		row.act:SetAction(function()
			if not mp:IsVisible() or a ~= row.a then return end
			-- shift: buy out every lot from the cheapest up to this one
			if IsShiftKeyDown() then
				local ok, err = GM.Ladder.Emit(M.itemID, M.asks,
					{ maxUnit = a.unit, key = M.itemKey })
				if not ok then GM.Print(GM.CC("warn") .. err .. "|r") end
				MU.Refresh()
				return
			end
			if a.id then
				GM.Ops.Buy(M.ctx or M.itemID, a)
			else
				local _, pc = GM.Ops.Buy(M.ctx or M.itemID,
					{ commodity = true, qty = a.qty, unit = a.unit, marketAsk = a })
				if pc then
					M.quote = pc
					GM.View.Refresh("planner")
				end
			end
			MU.Refresh()
		end)
	end
	row.a = a
end

local PaintAskRows

local function AskWheel(_, d)
	local items = mp.askItems or {}
	local h = mp.askHost:GetHeight() or 0
	local want = h > 0 and math.ceil(h / ASK_ROW_H) + 1 or 6
	local maxOff = math.max(0, #items - want)
	mp.askOff = math.max(0, math.min(maxOff,
		(mp.askOff or 0) - d * 3))
	PaintAskRows()
end

PaintAskRows = function()
	if not mp or not mp.askHost then return end
	local items = mp.askItems or {}
	local h = mp.askHost:GetHeight() or 0
	local want = h > 0 and math.ceil(h / ASK_ROW_H) + 1 or 6
	while #mp.askRows < want do
		local i = #mp.askRows + 1
		local row = W.TextRow(mp.askHost, { interactive = true,
			h = ASK_ROW_H, clicks = { "LeftButtonUp" },
			wheel = AskWheel,
			act = { w = 44, h = 14, size = 8, x = -2,
				onEnter = function(self)
					GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
					GameTooltip:SetText(GM.L("Buy this lot"))
					GameTooltip:AddLine(GM.L("Shift-click: buy out every lot up to this price"), 1, 1, 1)
					GameTooltip:Show()
				end,
				onLeave = function() GameTooltip:Hide() end },
			cols = {
				{ key = "c1", left = 6, w = 62, align = "LEFT" },
				{ key = "c2", left = 72, w = 34, align = "LEFT", color = "accent" },
				{ key = "c3", left = 108, w = 190, align = "LEFT" },
				{ key = "c4", left = 300, w = 46, align = "LEFT", size = 9, color = "textDim" },
			} })
		row:SetPoint("TOPLEFT", 0, -(i - 1) * ASK_ROW_H)
		row:SetPoint("TOPRIGHT", 0, -(i - 1) * ASK_ROW_H)
		GM.ui:HoverTint(row, { a = 0.07 })
		mp.askRows[i] = row
	end
	local maxOff = math.max(0, #items - want)
	mp.askOff = math.max(0, math.min(mp.askOff or 0, maxOff))
	for i, row in ipairs(mp.askRows) do
		local a = items[mp.askOff + i]
		if a and i <= want then
			row:Show()
			BindAskRow(row, a, mp.askOff + i)
		else
			row.a = nil
			row:Hide()
		end
	end
end

local function SetAskItems(asks)
	if not mp then return end
	mp.askItems = asks or {}
	PaintAskRows()
end

local function RefreshAskBook(vm)
	local asks = M.asks or {}
	local pc = M.quote
	local active = pc and vm.pendingConfirm == pc
	mp.quoteBar:SetVisible(pc ~= nil)
	mp.quoteConfirm:SetVisible(active and pc.quote ~= nil and not pc.sent)
	mp.quoteCancel:SetVisible(active and not pc.sent)
	mp.quoteText:SetText(pc and (pc.status
		or pc.sent and "Confirming purchase…"
		or pc.quote and format("×%d for %s", pc.qty, GM.Money(pc.quote))
		or format("Requesting quote… ×%d", pc.qty)) or "")
	mp.askPanel:SetTitle("Ask Book")
	-- scan age rides the count — AUTO's cycle becomes visible: the
	-- seconds climb to ~60 then reset when the ladder rescans
	local cnt = #asks > 0 and format("%d lots", #asks) or ""
	if #asks > 0 and M.askT then
		cnt = cnt .. "  ·  " .. floor(GetTime() - M.askT) .. "s"
	end
	-- book-derived rows: show the BOOK's age, not the scan's — the
	-- tag's whole job is "this is how stale the fallback is"
	if M.asksBook and vm.bookLotsT then
		local age = time() - vm.bookLotsT
		cnt = cnt .. "  ·  book "
			.. (age >= 60 and format("%dm", age / 60)
				or format("%ds", age))
	end
	mp.askPanel:SetCount(cnt)
	mp.abEmpty:SetText(M.itemID and (M.askWait and BusyText()
		or (not M.asks and "scanning…") or "no asks")
		or "")
	mp.abEmpty:SetShown(#asks == 0)
	SetAskItems(asks)
end

local NUM_FIELDS = {
	{ "mb", "Min buyout", function(e) return e.mb and GM.Money(e.mb) end },
	{ "mbx", "Min excl. mine", function(e)
		return e.mbx and e.mbx ~= math.huge
			and GM.Money(e.mbx) or "—" end },
	{ "mkt", "Market value", function(e)
		return e.p and GM.Money(e.p)
			or e.mkt and GM.Money(e.mkt) end },
	{ "sup", "Supply", function(e) return e.sup end },
	{ "lots", "Lots", function(e) return e.n end },
	{ "vel", "Sales/day", function(e) return e.vel and
		(GM.VelRate and GM.VelRate(e.vel) or e.vel) .. "/d" end },
	{ "hist", "Historic", function(e) return e.hist and GM.Money(e.hist) end },
	{ "recent", "Recent", function(e) return e.recent and GM.Money(e.recent) end },
	{ "rmkt", "Region market", function(e) return e.rmkt and GM.Money(e.rmkt) end },
	{ "src", "Source", function(e) return e._src or "emit" end },
	-- the second market's block — rows answer from the neutral entry
	-- (vm.xentry), blank when that market has no read on the item
	{ "xmb", "Cross-market buyout", function(e, x)
		return x and x.mb and GM.Money(x.mb) end },
	{ "xvel", "Cross-market sales", function(e, x)
		return x and x.vel and
			(GM.VelRate and GM.VelRate(x.vel) or x.vel) .. "/d" end },
	{ "xdiff", "Cross vs mkt", function(e, x)
		local m = e and (e.p or e.mkt)
		local xm = x and (x.p or x.mkt)
		return m and xm and m > 0
			and format("%+.0f%%", (xm - m) / m * 100) end },
}
local function RefreshNumbers(vm)
	local entry = vm.entry
	for i, f in ipairs(NUM_FIELDS) do
		local r = mp.numRows[i]
		r.val:SetText(entry and tostring(f[3](entry, vm.xentry) or "—") or "—")
	end
	if entry then
		local bAge = vm.bookAge
		mp.numFoot:SetText(bAge and bAge < math.huge
			and ("book " .. (bAge >= 60 and format("%dm", bAge / 60)
				or format("%ds", bAge)) .. " old")
			or "no book")
	else
		mp.numFoot:SetText("")
	end
end

-- the page's AUTO cadence is item-scoped: while lit and the page is
-- showing, the ask ladder re-scans once it goes stale. The book-wide
-- cadence stays on /goblin autoscan — it feeds sniper/mesh/book
-- marks, not this page
local function AutoItemOn()
	return GM.Model.Pref("mktAutoscan") and true or false
end

local function PaintAuto()
	if not mp then return end
	mp.autoBtn:SetSelected(AutoItemOn())
end

-- enable = scan NOW, don't wait out the first minute — the visible
-- "scanning… → ladder" cycle is the feedback that the toggle works
local function ToggleAuto()
	if not GM.db then return end
	GM.Model.SetPref("mktAutoscan", not GM.Model.Pref("mktAutoscan") or nil)
	PaintAuto()
	if GM.Model.Pref("mktAutoscan") and M.itemID then
		M.asks = nil
		ScanAsks()
	end
end

local autoAcc = 0
local autoF = CreateFrame("Frame")
autoF:SetScript("OnUpdate", function(_, dt)
	if not AutoItemOn() or not (mp and mp:IsVisible())
		or not (M.itemID and GM.AH.open) then
		autoAcc = 0
		return
	end
	autoAcc = autoAcc + dt
	if autoAcc < 10 then return end -- 10s check cadence, cheap
	autoAcc = 0
	if (not M.asks or (M.askT and GetTime() - M.askT > 60))
		and not M.askWait then
		ScanAsks()
	else
		MU.Refresh() -- tick the visible ask age between rescans
	end
end)

local function RefreshIntel(vm)
	local lines = {}
	local id = M.itemID
	local marks = vm.marks
	-- marks are book-derived — a stale book can't claim a bait lot
	-- is "live" (a dead drag stays flagged long after it's bought)
	local live = vm.bookLive
	if marks and not live then
		tinsert(lines, GM.CC("textDim")
			.. "book stale — marks may be outdated|r")
	end
	if vm.xSuspect then
		tinsert(lines, GM.CC("warn")
			.. (GM.XHouse and GM.XHouse() or "neutral")
			.. " price looks manufactured — suspected laundering|r")
	end
	if live and marks and marks.bait then
		tinsert(lines, GM.CC("err") .. "bait lot live — cheapest ask is a drag|r")
	end
	if live and marks and marks.steps and marks.steps > 0 then
		tinsert(lines, GM.CC("warn") .. format("%d step-chain asks — "
			.. "algorithmic repricing|r", marks.steps))
	end
	-- bait + chain together aren't two signals — they're one play:
	-- the drag pulls posters under the wall, so the honest read is
	-- "undercut the wall, never the bait"
	if live and marks and marks.bait and (marks.steps or 0) > 0 then
		tinsert(lines, GM.CC("err") .. "drag + ladder — undercut the "
			.. "wall, never the bait lot|r")
	end
	if live and marks and marks.walls then
		for s, n in pairs(marks.walls) do
			local sc = GM.Intel.Score(s)
			local wh = marks.wallHist and marks.wallHist[s]
			local tag = ""
			if wh then
				tag = format(" · %d obs", wh.scans or 1)
				if wh.replenished then tag = tag .. " · repost" end
			end
			tinsert(lines, GM.CC("warn") .. format(
				"wall — %s ×%d%s%s|r", s, n, tag,
				sc >= 4 and (" · suspect " .. sc) or ""))
		end
	end
	-- suspects selling this item right now (from the live asks)
	local seen = {}
	for _, a in ipairs(M.asks or {}) do
		if a.solver and a.seller and not seen[a.seller] then
			seen[a.seller] = true
			tinsert(lines, GM.CC("err") .. format("⚠ %s — suspect score %d|r",
				a.seller, GM.Intel.Score(a.seller)))
		end
	end
	if #lines == 0 then
		lines[1] = GM.CC("textDim") .. (id and "no manipulation signals"
			or "—") .. "|r"
	end
	-- one pooled Text node per signal — the same row pattern the
	-- numbers pane runs; a single wrapped fontstring's lines were
	-- colliding inside the scroll content
	local pool = mp.intelLines
	for i = 1, math.max(#pool, #lines) do
		if not pool[i] then
			pool[i] = GM.ui:Text(mp.intelScroll,
				{ style = "cell", spacing = 3 })
			mp.intelScroll.content:Add(pool[i], { height = "auto" })
		end
		local t = pool[i]
		if lines[i] then
			t:SetText(lines[i])
			t:SetVisible(true)
		else
			t:SetVisible(false)
		end
	end
	PaintAuto()
end

local function StepLabel(s, unit)
	if not s then return "" end
	unit = unit or s.unit
	local nm = s.name or (s.itemID and GM.ItemName(s.itemID)) or "?"
	local tail = (s.qty and s.qty > 0 and (" ×" .. s.qty) or "")
		.. (unit and (" @" .. GM.Money(unit)) or "")
	return (s.verb or s.kind or "?") .. " " .. nm .. tail
		.. (s.desc and GM.CC("textDim") .. " — " .. s.desc .. "|r" or "")
end

local function RefreshPlan(vm)
	local plan = vm.plan
	local steps = plan and plan.steps
	local total = steps and #steps or 0
	local idx = plan and vm.stepIndex or 0
	local armed = steps and idx <= total and steps[idx]
	local showBtns = false
	if plan and plan.mode and plan.mode ~= "postscan"
		and plan.mode ~= "cancelscan" and plan.mode ~= "shopscan"
		and plan.mode ~= "reset" and plan.mode ~= "ladder" then
		mp.planPanel:SetTitle("Plan — " .. plan.mode)
		mp.pArmed:SetText(GM.CC("textDim")
			.. "runs in the standalone plan window|r")
		mp.pNext:SetText("")
	elseif not plan or total == 0 or not armed then
		mp.planPanel:SetTitle("Plan")
		mp.pArmed:SetText(GM.CC("textDim") ..
			"no plan — POST/CANCEL/SHOP scans and targeted items route here|r")
		mp.pNext:SetText("")
	else
		showBtns = true
		mp.planPanel:SetTitle(format("Plan — Step %d/%d%s", idx, total,
			plan.mode and (" · " .. plan.mode) or ""))
		-- a staged commodity quote outranks the emitted estimate: while
		-- Confirm is armed the line shows what the click will pay
		local pc = vm.pendingConfirm
		local unit = pc and not pc.marketAsk and pc.quote and pc.itemID == armed.itemID
			and pc.qty == armed.qty and pc.quote / (armed.qty or 1) or nil
		mp.pArmed:SetText(GM.CC("accent") .. "▶ " .. StepLabel(armed, unit) .. "|r")
		mp.pNext:SetText(idx + 1 <= total and GM.CC("textDim")
			.. "  " .. StepLabel(steps[idx + 1])
			.. (idx + 2 <= total
				and format("  …+%d more", total - idx - 1) or "")
			.. "|r" or "")
		-- same precedence as the standalone planner: the quote, then
		-- the budget envelope's one-click override, then the loss gate
		mp.exec:SetText(pc and pc.marketAsk and "Quote in Ask Book"
			or pc and "Confirm"
			or vm.budgetWarn and ("Over budget −" .. GM.Money(vm.budgetWarn) .. " · Confirm")
			or GM.PlanQueue.lossConfirm and "Confirm" or "Execute")
		mp.exec:SetEnabled(not (pc and (pc.marketAsk or not pc.quote or pc.sent)))
		mp.prog:SetValue(total > 0 and (idx - 1) / total or 0)
	end
	mp.exec:SetVisible(showBtns)
	mp.skip:SetVisible(showBtns)
	mp.rescan:SetVisible(showBtns)
	mp.prog:SetVisible(showBtns)
end

-- view-model — not registry-driven (this page is embedded in the
-- AH window), same contract: the shared model reads computed once
-- and handed to every painter. Fixed a live bug it exposed:
-- DrawPrice was called with no entry — its fair-price marker,
-- fallback dot series, and mb bounds were dead code
local function Data()
	local id = M.itemID
	local xentry = id and GM.XEntry and GM.XEntry(id)
	local entry = id and (M.ctx and M.ctx.entry or GM.ItemEntry(id))
	return {
		entry = entry,
		xentry = xentry,
		-- laundering flag: the sibling market's price vs THIS
		-- market's truth — a manufactured sell price isn't data
		xSuspect = xentry and id and GM.Venue and GM.Venue.SuspectSell
			and GM.Venue.SuspectSell(id,
				xentry.p or xentry.mkt or xentry.mb,
				entry and (entry.mkt or entry.p)),
		hist = id and GM.History and GM.History.Points(id, WEEK),
		marks = id and GM.Intel and GM.Intel.Mark
			and GM.Intel.Mark(M.ctx and M.ctx.bookKey or id),
		bookLive = GM.AH.BookLive and GM.AH.BookLive(),
		bookAge = GM.AH.BookAge and GM.AH.BookAge(),
		bookLotsT = GM.AH.bookLotsT,
		plan = GM.PlanQueue.plan,
		stepIndex = GM.PlanQueue.stepIndex,
		pendingConfirm = GM.AH.pendingConfirm,
		budgetWarn = GM.PlanQueue.budgetWarn,
	}
end

function MU.Refresh()
	if not (mp and mp:IsVisible()) then return end
	-- planner retargets follow into the page too (plan window /
	-- /goblin [link] / scan-plan step items) — one direction check,
	-- no loop: SetItem only re-syncs PQ when the ids differ
	local tid = GM.PlanQueue.itemID
	if tid and tid ~= M.itemID then
		MU.SetItem(tid, GM.PlanQueue.item, GM.PlanQueue.itemKey)
		return
	end
	-- asks older than a minute while the page is live deserve a
	-- quiet refresh — the ladder is only useful while it's true
	if M.itemID and M.asks and M.askT
		and GetTime() - M.askT > 60 and not M.askWait then
		M.asks = nil
		ScanAsks()
	end
	-- recovery: a latched askWait whose retry died (AH closed mid-
	-- wait, retarget race) leaves both panes stuck — re-kick when
	-- nothing is actually scanning anymore
	if M.itemID and not M.asks and GM.AH.open
		and not (M.askWait and GM.AH.Busy and GM.AH.Busy()) then
		M.askWait = nil
		ScanAsks()
	end
	local vm = Data()
	FreeArt()
	RefreshHeader(vm)
	DrawPrice(vm)
	DrawDepth(vm)
	RefreshAskBook(vm)
	RefreshNumbers(vm)
	RefreshIntel(vm)
	RefreshPlan(vm)
end

-- ============ build ============

function MU.Build(f, ahui)
	if mp then return mp end
	ui = ahui
	mp = CreateFrame("Frame", nil, f)
	-- no self-anchoring: AHUI adopts mp into the page-fill slot and
	-- the layout owns its bounds
	mp:Hide()
	mp:SetScript("OnHide", LeaveAskBook)

	local u = GM.ui
	local L = GM.L

	-- the whole page is one Column: header / price / mid / bottom.
	-- sibling slots can't overlap — gutters are tokens, not pixels
	local root = u:AttachRoot(mp, { direction = "column", gap = "sm" })

	-- ===== header =====
	local header = u:Row(root, { gap = "sm" })
	root:Add(header, { height = 40 })

	-- item icon — square leaf sized to the name+chips text pair
	-- (value line 20 + cellDim line 14 + hair gap)
	local iconN = u:Leaf(header, { measure = function() return 36, 36 end })
	mp.icon = iconN.frame:CreateTexture(nil, "ARTWORK")
	mp.icon:SetAllPoints()
	header:Add(iconN, { width = 36, height = 36, align = "center" })

	-- name + chips column (fill)
	local nc = u:Column(header, { gap = "hair" })
	header:Add(nc, { width = "fill" })
	mp.name = u:Text(nc, { style = "value", wrap = false })
	nc:Add(mp.name)
	mp.chips = u:Text(nc, { style = "cellDim", wrap = false })
	nc:Add(mp.chips)

	-- AUTO toggle — item-scoped ask cadence, lit when on
	mp.autoBtn = u:Button(header, {
		text = L("Auto"),
		variant = "quiet",
		height = 26,
		tooltip = "re-scan this item's asks about once a minute",
		onClick = function() ToggleAuto() end,
	})
	header:Add(mp.autoBtn, { width = "auto", align = "center" })

	-- item slot — a host widget wrapped as a leaf; its internals
	-- stay host-side during the sweep (spec §4.1 host widgets)
	mp.slot = W.ItemSlot(mp, {
		icon = 18, w = 300, h = 26, nameSize = 10, subSize = 8,
		hint = "target — drop · shift-click · [link]",
		onItem = function(id, link) MU.SetItem(id, link) end,
	})
	local slotN = u:Leaf(header, {
		frame = mp.slot,
		measure = function() return 300, 26 end,
	})
	header:Add(slotN, { width = 300, align = "center" })

	-- ===== price pane =====
	mp.pricePanel = u:Panel(root, { title = L("Price"), slim = true, pad = "xs" })
	root:Add(mp.pricePanel, { height = 96 })
	local pc = u:Canvas(mp.pricePanel, {
		onResize = function()
			if mp:IsShown() then MU.Refresh() end
		end,
	})
	mp.pricePanel.body:Add(pc, { width = "fill", height = "fill" })
	mp.priceContent = pc.content
	mp.priceContent.msg = GM.MakeFontString(pc.content, GM.FONT, 10, "textDim")
	mp.priceContent.msg:SetPoint("CENTER", 0, 0)

	-- ===== middle row: depth | ask book =====
	local mid = u:Row(root, { gap = "sm" })
	root:Add(mid, { height = 118 })

	mp.depthPanel = u:Panel(mid, { title = L("Depth"), slim = true, pad = "xs" })
	mid:Add(mp.depthPanel, { width = 366, height = "fill" })
	local dc = u:Canvas(mp.depthPanel, {
		onResize = function()
			if mp:IsShown() then MU.Refresh() end
		end,
	})
	mp.depthPanel.body:Add(dc, { width = "fill", height = "fill" })
	mp.depthContent = dc.content
	mp.depthContent.msg = GM.MakeFontString(dc.content, GM.FONT, 10, "textDim")
	mp.depthContent.msg:SetPoint("CENTER", 0, 0)

	-- ask book: a real List — pooled rows, scroll owned by the lib
	mp.askPanel = u:Panel(mid, { title = L("Ask Book"), slim = true, pad = "xs" })
	mid:Add(mp.askPanel, { width = "fill", height = "fill" })
	mp.quoteBar = u:Row(mp.askPanel, { gap = "xs" })
	mp.askPanel.body:Add(mp.quoteBar, { height = 20 })
	mp.quoteText = u:Text(mp.quoteBar, { style = "cell", wrap = false })
	mp.quoteBar:Add(mp.quoteText, { width = "fill", align = "center" })
	mp.quoteCancel = u:Button(mp.quoteBar, {
		text = "Cancel", variant = "quiet", height = 18,
		onClick = function() GM.AH.CancelMarketQuote(M.quote) end,
	})
	mp.quoteBar:Add(mp.quoteCancel, { width = "auto", align = "center" })
	mp.quoteConfirm = u:Button(mp.quoteBar, {
		text = "Confirm", variant = "accent", height = 18,
		onClick = function()
			if not mp:IsVisible() or not M.quote then return end
			if GM.AH.Execute({ kind = "confirm", quote = M.quote }) then
				GM.View.Refresh("planner")
				MU.Refresh()
			end
		end,
	})
	mp.quoteBar:Add(mp.quoteConfirm, { width = "auto", align = "center" })
	mp.quoteBar:SetVisible(false)
	mp.askRows, mp.askItems, mp.askOff = {}, {}, 0
	local askList = u:Canvas(mp.askPanel, {
		onResize = function() PaintAskRows() end,
	})
	mp.askPanel.body:Add(askList, { width = "fill", height = "fill" })
	mp.askHost = askList.content
	mp.askHost:EnableMouseWheel(true)
	mp.askHost:SetScript("OnMouseWheel", AskWheel)
	mp.abEmpty = GM.MakeFontString(mp.askPanel.frame, GM.FONT, 10, "textDim")
	mp.abEmpty:SetPoint("CENTER", 0, -8)

	-- ===== bottom row: plan | numbers | intel =====
	local bot = u:Row(root, { gap = "sm" })
	root:Add(bot, { height = "fill" })

	mp.planPanel = u:Panel(bot, { title = L("Plan"), slim = true,
		pad = "xs", gap = "xs" })
	bot:Add(mp.planPanel, { width = 366, height = "fill" })
	-- armed step + action buttons share one 24px row — stacking
	-- them vertically pushed the buttons past the pane's bottom
	local pTop = u:Row(mp.planPanel, { gap = "xs" })
	mp.planPanel.body:Add(pTop, { height = 24 })
	mp.pArmed = u:Text(pTop, { style = "cell", wrap = false })
	pTop:Add(mp.pArmed, { width = "fill", align = "center" })
	mp.rescan = u:Button(pTop, {
		text = L("Rescan"), variant = "ghost", height = 24,
		onClick = function() GM.PlanQueue.Rescan() end,
	})
	pTop:Add(mp.rescan, { width = "auto", align = "center" })
	mp.skip = u:Button(pTop, {
		text = L("Skip"), variant = "ghost", height = 24,
		onClick = function() GM.PlanQueue.SkipStep() end,
	})
	pTop:Add(mp.skip, { width = "auto", align = "center" })
	mp.exec = u:Button(pTop, {
		text = L("Execute"), variant = "accent", height = 24,
		onClick = function() GM.PlanQueue.ExecuteNext() end,
	})
	pTop:Add(mp.exec, { width = "auto", align = "center" })
	-- next/more folds into one line — three stacked hint rows was
	-- what overflowed the pane
	mp.pNext = u:Text(mp.planPanel, { style = "cellDim", wrap = false })
	mp.planPanel.body:Add(mp.pNext)
	mp.prog = u:Progress(mp.planPanel, { height = 3 })
	mp.planPanel.body:Add(mp.prog, { width = "fill", height = "auto" })

	-- numbers: ten fields scroll inside the pane — the body column
	-- holds a Scroll whose content lists label/value rows
	mp.numPanel = u:Panel(bot, { title = L("Numbers"), slim = true, pad = "xs" })
	bot:Add(mp.numPanel, { width = 197, height = "fill" })
	local nsc = u:Scroll(mp.numPanel, { gap = "none" })
	mp.numPanel.body:Add(nsc, { width = "fill", height = "fill" })
	mp.numRows = {}
	for i, fdef in ipairs(NUM_FIELDS) do
		local r = u:Row(nsc, { gap = "xs" })
		nsc.content:Add(r, { height = "auto" })
		r.lab = u:Text(r, { style = "cellDim", wrap = false })
		r.lab:SetText(fdef[2])
		r:Add(r.lab, { width = "fill" })
		r.val = u:Text(r, { style = "cell", wrap = false, align = "RIGHT" })
		r:Add(r.val, { width = "auto" })
		mp.numRows[i] = r
	end
	mp.numFoot = u:Text(nsc, { style = "cellDim", wrap = false })
	nsc.content:Add(mp.numFoot)

	-- intel: wrapped text in a Scroll — signals stack past the pane
	mp.intelPanel = u:Panel(bot, { title = L("Intel"), slim = true, pad = "xs" })
	bot:Add(mp.intelPanel, { width = "fill", height = "fill" })
	local isc = u:Scroll(mp.intelPanel, { gap = "none" })
	mp.intelPanel.body:Add(isc, { width = "fill", height = "fill" })
	mp.intelScroll = isc
	mp.intelLines = {} -- pooled per-signal Text nodes (RefreshIntel)

	PaintAuto()
	return mp
end

-- ============ routing API ============

-- open the market page on an item (or as-is); used by PQ.Show's
-- routing and GM.TargetItem when the AH window is up
function GM.AHUI.OpenMarket(id, link, key)
	AU.Show() -- ensures Build + frame shown
	if ui and ui.page ~= "market" then
		ui.page = "market"
		ui.scroll = 0
		ui.bidScroll = 0
	end
	if id then MU.SetItem(id, link, key) end
	AU.Refresh()
end

-- market-page live refresh when the shared book/intel changes
GM.AH.bookSubs[#GM.AH.bookSubs + 1] = function()
	MU.Refresh()
end

-- plan state changes paint the market plan pane too (same pattern
-- AHUI uses for ScanStatus — wrap, don't edit, the engine file)
local pqRefresh = GM.PlanQueue.Refresh
function GM.PlanQueue.Refresh(...)
	pqRefresh(...)
	if MU.Refresh then MU.Refresh() end
end

if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if mp and mp:IsShown() then MU.Refresh() end
	end)
end

-- ============ options ============
GM.Options.Register("general", {
	label = "Market item autoscan", kind = "bool", order = 7,
	get = function()
		return GM.Model.Pref("mktAutoscan") and true or false
	end,
	set = function(v)
		GM.Model.SetPref("mktAutoscan", v and true or nil)
	end,
})
