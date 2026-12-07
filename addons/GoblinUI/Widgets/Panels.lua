-- ================================================================
-- GoblinUI/Widgets/Panels.lua — Panel, Window, and PageTabs plus
-- the shared paint helpers (Fill/Border/Stroke) the widget set
-- builds on. Panels are structured: header = title + actions;
-- body = one managed Column.
-- ================================================================

local lib = LibStub("GoblinUI-1.0")
local internal = lib._internal
local ctxMT = internal.ctxMT.__index
local Space = internal.Space
local SP = internal.SP

-- ============ paint helpers ============
-- solid fill: key = palette role, alpha optional
function ctxMT:Fill(frame, key, alpha)
	if not frame._guiuFill then
		local t = frame:CreateTexture(nil, "BACKGROUND")
		t:SetAllPoints()
		frame._guiuFill = t
	end
	local r, g, b = self:Color(key)
	frame._guiuFill:SetColorTexture(r, g, b, alpha or 1)
	return frame._guiuFill
end

-- 1px stroke, inset to the frame edges
function ctxMT:Border(frame, key, alpha, thickness)
	local th = thickness or internal.STROKE_THIN
	local b = frame._guiuBord
	if not b then
		b = {}
		for i = 1, 4 do
			b[i] = frame:CreateTexture(nil, "BORDER")
		end
		b[1]:SetPoint("TOPLEFT", 0, 0) b[1]:SetPoint("TOPRIGHT", 0, 0)
		b[1]:SetHeight(th)
		b[2]:SetPoint("BOTTOMLEFT", 0, 0)
		b[2]:SetPoint("BOTTOMRIGHT", 0, 0) b[2]:SetHeight(th)
		b[3]:SetPoint("TOPLEFT", 0, 0) b[3]:SetPoint("BOTTOMLEFT", 0, 0)
		b[3]:SetWidth(th)
		b[4]:SetPoint("TOPRIGHT", 0, 0)
		b[4]:SetPoint("BOTTOMRIGHT", 0, 0) b[4]:SetWidth(th)
		frame._guiuBord = b
	end
	local r, g, bl = self:Color(key)
	for i = 1, 4 do
		b[i]:SetColorTexture(r, g, bl, alpha or 1)
	end
	return b
end

function ctxMT:SetBorder(frame, key, alpha)
	if not frame._guiuBord then
		return self:Border(frame, key, alpha)
	end
	local r, g, b = self:Color(key)
	for i = 1, 4 do
		frame._guiuBord[i]:SetColorTexture(r, g, b, alpha or 1)
	end
end

-- ============ Panel ============
-- ctx:Panel(parent, {title=, pad=, slim=, fill=, border=, gap=})
-- -> leaf node with .body (a managed Column arrange-root inside).
-- slim=true drops the header to a 22px strip with a 13px title —
-- dense data panes that can't spend 44px on a label
function ctxMT:Panel(parent, opts)
	opts = opts or {}
	local pad = Space(opts.pad ~= nil and opts.pad or "md")
	local headerH = opts.title and (opts.slim and 22 or internal.HEADER_H) or 0
	local shell = self.widgets.Panel(type(parent) == "table" and parent.frame or parent, {
		title = opts.title or nil, raw = true, fill = opts.fill or "contLow",
		border = opts.border ~= false, pad = pad, headerHeight = headerH,
		paint = function(frame, fill, border)
			self:Fill(frame, fill)
			if border then self:Border(frame, "outlineVar") end
		end,
		color = function(key) return self:Color(key) end,
		makeLabel = function(frame, role)
			local label = frame:CreateFontString(nil, "OVERLAY")
			local title = role == "title"
			if opts.slim then
				self:ApplyStyle(label, title and "panelTitle" or "panelCount")
			else
				label:SetFont(self:Font(title and "semibold" or "regular"),
					(title and 16 or 14) * self.textScale, "")
				label:SetTextColor(self:Color(title and "text" or "textDim"))
			end
			return label
		end,
	})
	local cont = self:Leaf(parent, { frame = shell })
	if shell.header then
		cont._header, cont._titleFS, cont._countFS = shell.header, shell.title, shell.count
		function cont:SetTitle(t) shell.title:SetText(t) end
		function cont:SetCount(c) shell.count:SetText(c or "") end
	end

	-- body: managed column inset by pad under the header
	local body = CreateFrame("Frame", nil, shell)
	body:SetPoint("TOPLEFT", pad, -(headerH + (opts.title and 4 or pad)))
	body:SetPoint("BOTTOMRIGHT", -pad, pad)
	cont._bodyFrame = body

	-- the managed body is its own arrange root inside the panel;
	-- registered as a sub-root so it flushes with the parent's pass
	local inner = self:AttachRoot(body,
		{ direction = "column", gap = opts.gap or "sm" })
	cont.body = inner
	cont._subRoots = { inner }

	-- natural panel height = header + body content + pads
	function cont:measure(availW)
		local iw = math.max(0, (availW or 0) - pad * 2)
		local _, bh = internal.MeasureNode(inner, iw, math.huge)
		return availW or 0,
			headerH + (opts.title and 4 or 0) + pad * 2 + bh
	end

	return cont
end

-- ============ Window ============
-- ctx:Window(name, {title=, width=, height=, strata=,
-- onClose=, movable=true}) -> node-ish object with .frame and
-- .body (managed Column arrange-root). The window frame anchors
-- absolutely — it's a root, not a managed child.
function ctxMT:Window(name, opts)
	opts = opts or {}
	self._winN = (self._winN or 0) + 1
	local function color(key) return self:Color(key) end
	local function label(parent, key)
		local fs = parent:CreateFontString(nil, "OVERLAY")
		fs:SetFont(self:Font("semibold"), 16 * self.textScale, "")
		fs:SetTextColor(color(key))
		return fs
	end
	local f, ttl, _, hdr = self.widgets.Window({
		name = name or "GoblinUIWin" .. self._winN, template = "BackdropTemplate",
		w = opts.width, h = opts.height, x = opts.x, y = opts.y,
		point = opts.point or "CENTER", strata = opts.strata or "DIALOG",
		minWidth = opts.minWidth or 320, minHeight = opts.minHeight or 240,
		movable = opts.movable, escape = false, raise = false,
		title = opts.title, raw = true, fill = "surface", border = "outlineVar",
		headerHeight = internal.WIN_HEADER_H,
		onClose = opts.onClose, overrideClose = true,
		paint = function(frame, fill, border)
			self:Fill(frame, fill)
			self:Border(frame, border)
		end,
		paintHeader = function(header)
			self:Fill(header, "contMedium")
			local divider = header:CreateTexture(nil, "BORDER")
			divider:SetPoint("BOTTOMLEFT", 0, 0)
			divider:SetPoint("BOTTOMRIGHT", 0, 0)
			divider:SetHeight(1)
			divider:SetColorTexture(color("outlineVar"))
		end,
		makeTitle = function(header)
			local fs = label(header, "accent")
			fs:SetPoint("LEFT", SP.lg, 0)
			return fs
		end,
		close = {
			w = internal.CONTROL_H, h = internal.WIN_HEADER_H,
			label = "×", raw = true, hoverColor = "text", color = color,
			makeLabel = function(button) return label(button, "textDim") end,
		},
	})

	-- body = managed Column filling under the header
	local body = CreateFrame("Frame", nil, f)
	body:SetPoint("TOPLEFT", SP.lg, -(internal.WIN_HEADER_H + SP.md))
	body:SetPoint("BOTTOMRIGHT", -SP.lg, SP.lg)
	local win = {
		frame = f, header = hdr, titleFS = ttl,
		body = self:AttachRoot(body,
			{ direction = "column", gap = opts.gap or "sm" }),
		ctx = self,
	}
	function win:SetTitle(t) ttl:SetText(t) end
	function win:Show() f:Show() end
	function win:Hide() f:Hide() end
	function win:IsShown() return f:IsShown() end
	function win:Toggle() f:SetShown(not f:IsShown()) end
	return win
end

-- ============ PageTabs ============
-- ctx:PageTabs(parent, {tabs={labels}, onChange=fn(idx)}) ->
-- leaf node, underline-selected row of tabs
function ctxMT:PageTabs(parent, opts)
	opts = opts or {}
	local tabs = opts.tabs or {}
	local node = self:Leaf(parent, {})
	local f = node.frame
	local row = self:AttachRoot(f,
		{ direction = "row", gap = "xs", align = "center" })
	node._subRoots = { row }
	node._selected = 1
	node._btns = {}

	for i, label in ipairs(tabs) do
		local b = self:Button(node, {
			text = label,
			variant = "ghost",
			onClick = function()
				node:SetPage(i)
				if opts.onChange then opts.onChange(i) end
			end,
		})
		row:Add(b, { height = "fill" })
		node._btns[i] = b
	end

	function node:measure() return 0, internal.CONTROL_H end
	function node:SetPage(i)
		self._selected = i
		for j, b in ipairs(self._btns) do
			b:SetSelected(j == i)
		end
	end
	function node:GetPage() return self._selected end
	node:SetPage(1)
	return node
end
