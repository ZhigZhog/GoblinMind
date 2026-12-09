local _, GM = ...

-- Part X.E: the cross-faction scanner — where the two markets
-- disagree. A ranked table of arbitrage spreads: buy at the cheaper
-- house's ask, post at the dearer house's market. Read-only by
-- design — it flags opportunities; it does not emit plan steps.
--
-- Row click = target the item in the plan window.

GM.XScanUI = {}
local XU = GM.XScanUI
local ui

local ROW_H = 26
local VISIBLE = 13

local W = GM.Widgets
local Btn = W.Btn
local format = string.format

-- ============ window ============

local function Build()
	if ui then return end
	ui = { scroll = 0 }
	local f = GM.Widgets.Window({
		name = "GoblinMindXScan", title = "X-SCAN",
		w = 620, h = 430, x = 40, y = -20, tab = "xscan",
	})
	ui.frame = f

	local refresh = Btn(f, 66, "REFRESH", function()
		ui.scroll = 0
		XU.Refresh()
	end)
	ui.summary = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.summary:SetJustifyH("LEFT")
	ui.summary:SetWidth(340)
	ui.summary:SetWordWrap(false)

	-- column header
	local hdr = CreateFrame("Frame", nil, f)
	for _, h in ipairs({
		{ "ITEM", 28 }, { "BUY", 208 }, { "SELL NET", 280 },
		{ "+GAIN", 360 }, { "SPREAD", 440 }, { "VEL", 505 },
		{ "CONF", 560 },
	}) do
		local fs = GM.MakeFontString(hdr, GM.FONT_BOLD, 9, "secondary")
		fs:SetPoint("LEFT", h[2], 0)
		fs:SetText(h[1])
	end
	ui.count = GM.MakeFontString(hdr, GM.FONT, 9, "textDim")
	ui.count:SetPoint("RIGHT", -2, 0)

	-- scroll host
	local host = CreateFrame("Frame", nil, f)
	if host.SetClipsChildren then host:SetClipsChildren(true) end
	host:EnableMouseWheel(true)
	host:SetScript("OnMouseWheel", function(_, d)
		ui.scroll = math.max(0, ui.scroll - d * 3)
		XU.Refresh()
	end)
	ui.host = host

	ui.rows = {}
	for i = 1, VISIBLE do
		local row = W.ColumnRow(host, {
			h = ROW_H - 2, w = 588, icon = 18, nameW = 176,
			cols = {
				{ key = "buy", x = 208, w = 66 },
				{ key = "sell", x = 280, w = 74, color = "accent" },
				{ key = "gain", x = 360, w = 72, color = "pos" },
				{ key = "pct", x = 440, w = 58, color = "textDim" },
				{ key = "vel", x = 505, w = 46, color = "textDim" },
				{ key = "conf", x = 560, w = 30, size = 9,
					color = "textDim" },
			},
		})
		row:SetPoint("TOPLEFT", 0, -((i - 1) * ROW_H))
		row:SetZebra(i)
		ui.rows[i] = row
	end

	ui.empty = GM.MakeFontString(host, GM.FONT, 10, "textDim")
	ui.empty:SetPoint("CENTER")

	ui.foot = GM.MakeFontString(f, GM.FONT, 9, "textDim")
	ui.foot:SetText("bF>sN = buy faction, post neutral · "
		.. "bN>sF = buy neutral, post faction · vel = thinnest market "
		.. "· click row = target item")

	-- layout wiring — same AttachRoot/Row/Adopt contract as the
	-- other flat windows
	local u = GM.ui
	local root = u:AttachRoot(f, {
		direction = "column", gap = "sm",
		pad = { top = 34, right = 12, bottom = 12, left = 12 },
	})
	local bar = u:Row(root, { gap = "sm" })
	root:Add(bar, { height = 20 })
	bar:Add(u:Adopt(refresh, { width = 66, height = 18 }),
		{ width = 66, height = 18, align = "center" })
	bar:Add(u:Adopt(ui.summary, { width = 340, height = 14 }),
		{ width = "fill", height = 14, align = "center" })
	root:Add(u:Adopt(hdr, { width = 596, height = 16 }), { height = 16 })
	root:Add(u:Adopt(host, { width = 596, height = VISIBLE * ROW_H + 4 }),
		{ height = "fill" })
	root:Add(u:Adopt(ui.foot, { width = 596, height = 12 }),
		{ height = 12 })
end

-- ============ data ============

-- view-model: the ranked spread rows plus the summary aggregates —
-- all model reads, no frame writes
local function Data()
	local rows = (GM.Venue and GM.Venue.Spreads) and GM.Venue.Spreads()
		or {}
	local best, nHi = nil, 0
	for _, r in ipairs(rows) do
		if not best or r.gain > best then best = r.gain end
		if r.conf == "high" then nHi = nHi + 1 end
	end
	return { rows = rows, best = best, nHi = nHi }
end

function XU.Refresh(vm)
	if not ui then return end
	vm = vm or Data()
	local rows = vm.rows
	ui.summary:SetText(format(
		"%d spread%s · %d confirmed · best %s/ea%s",
		#rows, #rows == 1 and "" or "s", vm.nHi,
		vm.best and GM.Money(vm.best) or "—",
		#rows == 0 and "" or " · neutral market live"))
	ui.empty:SetText(#rows == 0
		and (GM.XScope and GM.XScope()
			and "no spreads past the 10% floor — the markets agree"
			or "no neutral market data yet — scan or poll a goblin house")
		or "")
	local maxScroll = math.max(0, #rows - VISIBLE)
	ui.scroll = math.min(ui.scroll or 0, maxScroll)
	W.ScrollText(ui.count, ui.scroll, VISIBLE, #rows)
	for i = 1, VISIBLE do
		local row = ui.rows[i]
		local r = rows[i + ui.scroll]
		if r then
			row:Show()
			row:SetItem(r.id)
			row.buy:SetText(GM.Money(r.buy))
			row.sell:SetText(format("%s %s", r.dir, GM.Money(r.sell)))
			row.gain:SetText("+" .. GM.Money(r.gain) .. "/ea")
			row.pct:SetText(format("%d%%", math.floor(r.pct * 100 + 0.5)))
			row.vel:SetText(r.vel > 0
				and format("%.1f/d", r.vel) or "—")
			row.conf:SetText(r.conf)
			row.conf:SetTextColor(GM.RGB(r.conf == "high"
				and "pos" or "warn"))
			local id = r.id
			row:SetAction(function()
				if IsModifiedClick() then return end
				GM.TargetItem(id)
			end)
		else
			row:Hide()
		end
	end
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

-- repaint when item names/icons resolve asynchronously
if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if ui and ui.frame and ui.frame:IsShown() then XU.Refresh() end
	end)
end

GM.View.Register("xscan", { class = "peer",
	Show = XU.Show, Hide = XU.Hide, Toggle = XU.Toggle,
	Refresh = XU.Refresh,
	IsShown = function() return ui and ui.frame:IsShown() end })
