local _, GM = ...

-- Part X.E: the cargo-mule scanner — where the two markets disagree
-- enough to be worth the trip. A ranked table of cross-house routes:
-- buy at the cheaper house's ask, haul, post at the dearer house's
-- market. ×N sizes the run like a real mule — capped by the player's
-- gold, the buy book's supply, and what the sell side moves a day;
-- ranked by realizable total profit like the reset planner.
-- Read-only by design — it flags routes; it does not emit plan steps.
--
-- Rows use the shared TextRow/pooled-list convention — visible rows
-- rebind, never churn; scroll state lives beside the view model.
-- Row click = target the item in the plan window.

GM.XScanUI = {}
local XU = GM.XScanUI
local ui

local ROW_H = 26

local W = GM.Widgets
local Btn = W.Btn
local format = string.format

-- column geometry shared by the header and the row cells
local COLS = {
	{ "buy", "BUY", 196, 60 },
	{ "sell", "SELL NET", 262, 70 },
	{ "qty", "×N", 336, 32 },
	{ "gain", "+/EA", 372, 64 },
	{ "tot", "TOTAL", 442, 76 },
	{ "vel", "VEL", 524, 32 },
	{ "conf", "CONF", 560, 30 },
}

local ROW_COLS = {
	{ key = "name", left = 28, w = 160, align = "LEFT" },
}
for _, c in ipairs(COLS) do
	ROW_COLS[#ROW_COLS + 1] = { key = c[1], left = c[3], w = c[4],
		align = "LEFT", size = c[1] == "conf" and 9 or 10 }
end

local PaintRows

local function ListWheel(_, d)
	local items = ui.items or {}
	local h = ui.listHost:GetHeight() or 0
	local want = h > 0 and math.ceil(h / ROW_H) + 1 or 6
	local maxOff = math.max(0, #items - want)
	ui.off = math.max(0, math.min(maxOff, (ui.off or 0) - d * 3))
	PaintRows()
end

local function BindRow(row, r, idx)
	row.id = r.id
	row.route = r
	row.icon:SetTexture(GM.ItemIcon and GM.ItemIcon(r.id)
		or "Interface\\Icons\\INV_Misc_QuestionMark")
	row.name:SetText(GM.ItemNameOr(r.id) or "")
	row.name:SetTextColor(GM.NameColor(r.id))
	W.Zebra(row, idx)
	row.buy:SetText(GM.Money(r.buy))
	row.sell:SetTextColor(GM.RGB("accent"))
	row.sell:SetText(format("%s %s%s", r.dir, GM.Money(r.sell),
		r.mailTo and " ·alt" or ""))
	row.qty:SetTextColor(GM.RGB("textDim"))
	row.qty:SetText("×" .. r.qty)
	row.gain:SetTextColor(GM.RGB("textDim"))
	row.gain:SetText(format("+%s · %d%%", GM.Money(r.gain),
		math.floor(r.pct * 100 + 0.5)))
	row.tot:SetTextColor(GM.RGB("pos"))
	row.tot:SetText(GM.Money(r.tot))
	row.vel:SetTextColor(GM.RGB("textDim"))
	row.vel:SetText(r.vel > 0
		and format("%.1f", r.vel) or "—")
	row.conf:SetText(r.conf)
	row.conf:SetTextColor(GM.RGB(r.conf == "high"
		and "pos" or "warn"))
end

PaintRows = function()
	if not ui or not ui.listHost then return end
	local items = ui.items or {}
	local h = ui.listHost:GetHeight() or 0
	local want = h > 0 and math.ceil(h / ROW_H) + 1 or 6
	while #ui.rows < want do
		local i = #ui.rows + 1
		local row = W.TextRow(ui.listHost, { interactive = true,
			h = ROW_H, clicks = { "LeftButtonUp" }, wheel = ListWheel,
			icon = { size = 18 }, cols = ROW_COLS })
		row:SetPoint("TOPLEFT", 0, -(i - 1) * ROW_H)
		row:SetPoint("TOPRIGHT", 0, -(i - 1) * ROW_H)
		row:SetAction(function(self)
			if IsModifiedClick() or not self.route then return end
			-- the route is a plan: buy at the cheaper house, post the
			-- advertised price at the other — house tags ride the steps
			GM.TargetItem(self.route.id, nil, nil, {
				buyHouse = self.route.buyHouse,
				house = self.route.sellHouse,
				postUnit = self.route.postUnit,
				mailTo = self.route.mailTo,
			})
		end)
		W.ItemTooltip(row, function(self) return self.id end)
		GM.ui:HoverTint(row, { a = 0.07 })
		ui.rows[i] = row
	end
	local maxOff = math.max(0, #items - want)
	ui.off = math.max(0, math.min(ui.off or 0, maxOff))
	for i, row in ipairs(ui.rows) do
		local r = items[ui.off + i]
		if r and i <= want then
			row:Show()
			BindRow(row, r, ui.off + i)
		else
			row.id, row.route = nil, nil
			row:Hide()
		end
	end
end

local function SetItems(rows)
	ui.items = rows or {}
	PaintRows()
end

-- ============ window ============

local function Build()
	if ui then return end
	ui = {}
	local u = GM.ui
	local f = GM.Widgets.Window({
		name = "GoblinMindXScan", title = "X-SCAN",
		w = 620, h = 430, x = 40, y = -20, tab = "xscan",
	})
	ui.frame = f

	-- layout root first — the List node parents into it
	local root = u:AttachRoot(f, {
		direction = "column", gap = "sm",
		pad = { top = 34, right = 12, bottom = 12, left = 12 },
	})

	local refresh = Btn(f, 66, "REFRESH", function()
		XU.Refresh()
	end)
	ui.summary = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.summary:SetJustifyH("LEFT")
	ui.summary:SetWidth(340)
	ui.summary:SetWordWrap(false)

	-- column header — plain fontstrings over the list's fixed cells
	local hdr = CreateFrame("Frame", nil, f)
	for _, c in ipairs(COLS) do
		local fs = GM.MakeFontString(hdr, GM.FONT_BOLD, 9, "secondary")
		fs:SetPoint("LEFT", c[3], 0)
		fs:SetText(c[2])
	end

	-- same pooled-row architecture as the other fixed-height lists;
	-- Canvas supplies the clipped/layout-managed viewport only
	ui.rows, ui.items, ui.off = {}, {}, 0
	ui.listNode = u:Canvas(root, {
		onResize = function() PaintRows() end,
	})
	ui.listHost = ui.listNode.content
	ui.listHost:EnableMouseWheel(true)
	ui.listHost:SetScript("OnMouseWheel", ListWheel)

	ui.empty = GM.MakeFontString(ui.listHost, GM.FONT, 10, "textDim")
	ui.empty:SetPoint("CENTER")

	ui.foot = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.foot:SetText("bF>sN = buy faction, post neutral · "
		.. "bN>sF = buy neutral, post faction · ×N = load a mule can "
		.. "carry (gold, supply, daily vel) · click row = target item")

	-- layout wiring — same Adopt-for-frames / Add-for-nodes contract
	-- as the other windows; the List fills the scroll region itself
	local bar = u:Row(root, { gap = "sm" })
	root:Add(bar, { height = 20 })
	bar:Add(u:Adopt(refresh, { width = 66, height = 18 }),
		{ width = 66, height = 18, align = "center" })
	bar:Add(u:Adopt(ui.summary, { width = 340, height = 14 }),
		{ width = "fill", height = 14, align = "center" })
	root:Add(u:Adopt(hdr, { width = 596, height = 16 }), { height = 16 })
	root:Add(ui.listNode, { width = "fill", height = "fill" })
	root:Add(u:Adopt(ui.foot, { width = 596, height = 12 }),
		{ height = 12 })
end

-- ============ data ============

-- view-model: the ranked mule routes plus the summary aggregates —
-- all model reads, no frame writes
local function Data()
	-- rows starts nil, not 0 — 0 is truthy in Lua, so "rows or {}"
	-- below would keep a 0 and ipairs would error on a missing Venue
	local rows, nSus = nil, 0
	if GM.Venue and GM.Venue.Spreads then
		rows, nSus = GM.Venue.Spreads()
	end
	rows = rows or {}
	local best, nHi = nil, 0
	for _, r in ipairs(rows) do
		if not best or r.tot > best then best = r.tot end
		if r.conf == "high" then nHi = nHi + 1 end
	end
	return { rows = rows, best = best, nHi = nHi, nSus = nSus }
end

function XU.Refresh(vm)
	if not ui then return end
	vm = vm or Data()
	local rows = vm.rows
	ui.summary:SetText(format(
		"%d route%s · %d confirmed · best %s total%s%s",
		#rows, #rows == 1 and "" or "s", vm.nHi,
		vm.best and GM.Money(vm.best) or "—",
		#rows == 0 and "" or " · "
			.. (GM.XHouse and GM.XHouse() or "neutral")
			.. " market live",
		(vm.nSus or 0) > 0
			and format(" · %d laundering suspect%s hidden", vm.nSus,
				vm.nSus == 1 and "" or "s") or ""))
	local xOn = not (GM.Venue and GM.Venue.Enabled)
		or GM.Venue.Enabled()
	local access = xOn and GM.Venue and GM.Venue.Access
		and GM.Venue.Access()
	ui.empty:SetText(#rows == 0
		and (not xOn and "neutral AH disabled in settings"
			or xOn and not access and "no route to the goblin AH — "
				.. "level 40, or a 40+ alt to mail through"
			or GM.XScope and GM.XScope()
				and "no mule runs past the margin + trip floors — "
					.. "the markets agree"
			or "no second-market data yet — scan or poll the other AH")
		or "")
	SetItems(rows)
end

function XU.Show()
	Build()
	ui.frame:Show()
	XU.Refresh()
end

function XU.Hide()
	if ui then ui.frame:Hide() end
end

function XU.Toggle()
	Build()
	if ui.frame:IsShown() then ui.frame:Hide() else XU.Show() end
end

-- repaint when item names/icons resolve asynchronously — the scan
-- touches hundreds of items, so resolution storms in per-item
-- bursts; coalesce to one repaint instead of a refresh per resolve
if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if ui and ui.frame and ui.frame:IsShown() then
			GM.Time.Coalesced("xscan-ii", 0.3, XU.Refresh)
		end
	end)
end

-- ×N sizes against player gold — repaint via Ledger's single money feed
if GM.Ledger and GM.Ledger.OnMoney then
	GM.Ledger.OnMoney(function()
		if ui and ui.frame and ui.frame:IsShown() then
			GM.View.Coalesced("xscan", XU.Refresh)
		end
	end)
end

GM.Module.Register({
	id = "xscan", class = "peer",
	view = {
		Show = XU.Show, Hide = XU.Hide, Toggle = XU.Toggle,
		Refresh = XU.Refresh,
		IsShown = function() return ui and ui.frame:IsShown() end,
	},
	commands = {
		{ { "xscan", "arb" }, function() GM.View.Toggle("xscan") end, true },
	},
	options = {
		page = "general",
		fields = {
			{
				label = "Neutral AH (Blackwater)", kind = "bool", order = 10,
				-- default ON; off stores explicit false, on clears the key —
				-- can't be "v and nil or false": that idiom always yields false
				get = function() return GM.Model.Pref("neutralAH") ~= false end,
				set = function(v)
					if v then GM.Model.SetPref("neutralAH", nil)
					else GM.Model.SetPref("neutralAH", false) end
					-- the whole second-market side repaints — spread rows,
					-- sibling reads, verdicts all hang off it
					if GM.XScanUI and GM.XScanUI.Refresh then
						GM.XScanUI.Refresh()
					end
					if GM.PlanQueue and GM.PlanQueue.Refresh then
						GM.PlanQueue.Refresh()
					end
				end,
			},
		},
	},
})
