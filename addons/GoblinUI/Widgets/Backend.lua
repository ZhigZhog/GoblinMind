local lib = LibStub("GoblinUI-1.0")

-- Context adapters supply their own styling. Hosts can instantiate the
-- same constructors with defaults for direct widget calls and a clock.
function lib:NewWidgetBackend(host)
	local W = {}

	local function LT(s)
		if type(s) == "string" and host.L and s:find("%a")
			and not s:find("|", 1, true) then
			return host.L(s)
		end
		return s
	end

	local HL_R, HL_G, HL_B = nil

	local animations = setmetatable({}, { __mode = "k" })

	function W.CancelAnim(node, channel)
		local active = animations[node]
		channel = channel or "alpha"
		local job = active and active[channel]
		if not job then return end
		active[channel] = nil
		if job.cancel then job.cancel() end
		if job.restore then pcall(job.restore) end
	end

	function W.Anim(node, opts)
		local kind = opts.kind or "fade"
		local channel = opts.channel or (kind == "slide" and "offset" or "alpha")
		W.CancelAnim(node, channel)
		local time = host.Time
		local draw = opts.draw or function(v) node:SetAlpha(v) end
		local from, to = opts.from, opts.to
		local duration = opts.duration or 0.12
		local final = kind == "pulse" and from or to
		local function Draw(v)
			local ok, err = pcall(draw, v)
			if not ok and host.Print then pcall(host.Print, err) end
			return ok
		end
		if not (time and time.FrameJob) or duration <= 0 then
			if Draw(final) and opts.onDone then pcall(opts.onDone) end
			return
		end
		if not Draw(from) then return end
		local active = animations[node] or {}
		animations[node] = active
		local job = { restore = function() draw(final) end }
		active[channel] = job
		local start = time.Monotonic()
		job.cancel = time.FrameJob(function(now)
			if active[channel] ~= job then return end
			if node.IsVisible and not node:IsVisible() then
				W.CancelAnim(node, channel)
				if opts.onDone then opts.onDone() end
				return
			end
			local p = math.min(1, math.max(0, (now - start) / duration))
			local v = kind == "pulse" and (1 - math.abs(2 * p - 1)) or p
			if not Draw(from + (to - from) * v) or p == 1 then
				if active[channel] == job then
					active[channel] = nil
					if opts.onDone then opts.onDone() end
				end
				return
			end
			return active[channel] == job
		end)
	end

	function W.Pulse(node)
		W.Anim(node, { kind = "pulse", from = 1, to = 0.76, duration = 0.18 })
	end

	function W.FadeIn(node)
		W.Anim(node, { from = 0.86, to = 1, duration = 0.10 })
	end

	function W.FadeOnShow(node)
		local time = host.Time
		if not (time and time.FrameJob and node.SetAlpha and node.HookScript) then return end
		node:HookScript("OnShow", W.FadeIn)
		node:HookScript("OnHide", function(self) W.CancelAnim(self) end)
	end

	-- Only the decorative surface lingers; the real controls and lifecycle
	-- (including protected-action and session hooks) disappear immediately.
	local function FadeSurface(node, fill, border)
		if not (host.Time and host.Time.FrameJob and node.GetCenter and node:IsVisible()) then return end
		local x, y = node:GetCenter()
		local w, h = node:GetSize()
		if not (x and y and w > 0 and h > 0) then return end
		local surface = node._closeSurface
		if not surface then
			surface = CreateFrame("Frame", nil, UIParent)
			surface:EnableMouse(false)
			surface:SetFrameLevel(node:GetFrameLevel())
			surface:SetFrameStrata(node:GetFrameStrata())
			local paint = node._windowPaint or host.Panel
			paint(surface, fill, border)
			node._closeSurface = surface
			node:HookScript("OnShow", function()
				W.CancelAnim(surface)
				surface:Hide()
			end)
		end
		surface:SetSize(w, h)
		surface:SetPoint("CENTER", UIParent, "BOTTOMLEFT", x, y)
		surface:Show()
		W.Anim(surface, { from = 0.30, to = 0, duration = 0.09,
			onDone = function() surface:Hide() end })
	end

	function W.CloseWindow(node)
		pcall(FadeSurface, node, node._windowFill, node._windowBorder)
		node:Hide()
	end

	function W.SetPanelShown(node, shown)
		if not shown then pcall(FadeSurface, node, node._panelFill, node._panelBorder) end
		node:SetShown(not not shown)
	end

	function W.Button(parent, opts)
		local b = CreateFrame("Button", nil, parent, opts.template)
		if opts.w then b:SetSize(opts.w, opts.h or 20) end
		if not opts.w and opts.h then b:SetHeight(opts.h) end
		local color = opts.color or host.RGB
		local baseText = opts.textColor or "textDim"
		local paintFill = opts.paintFill or host.Panel
		local action = opts.onClick
		local label = opts.raw and opts.label or LT(opts.label)
		local text
		if not opts.noLabel then
			text = opts.makeLabel and opts.makeLabel(b)
				or host.MakeFontString(b, opts.font or host.FONT_BOLD, opts.size or 9, baseText)
			b.text = text
			if opts.fillLabel then text:SetAllPoints()
			elseif opts.textPoint then text:SetPoint(unpack(opts.textPoint))
			else text:SetPoint("CENTER") end
			if opts.textWidth then text:SetWidth(opts.textWidth) end
			if opts.wrap == false then text:SetWordWrap(false) end
			if label ~= nil then text:SetText(label) end
		end
		local enabled, busy, selected, hovered, pressed = true
		local busyText

		local function Paint()
			local fill, ink = opts.fill, baseText
			if busy and (enabled or not opts.disabledBeforeBusy) then
				fill, ink = opts.busyFill or fill, opts.busyColor or ink
			elseif not enabled then
				fill, ink = opts.disabledFill or fill, opts.disabledColor or ink
			elseif pressed and opts.pressFill then
				fill, ink = opts.pressFill, opts.pressColor or ink
			elseif selected and not (opts.hoverSelected and hovered) then
				fill, ink = opts.selectedFill or fill, opts.selectedColor or ink
			elseif hovered then
				fill, ink = opts.hoverFill or fill, opts.hoverColor or ink
			end
			if fill then paintFill(b, fill, opts.border) end
			if text then text:SetTextColor(color(ink)) end
			if opts.disabledAlpha then b:SetAlpha((enabled and not busy) and 1 or opts.disabledAlpha) end
		end

		function b:SetControlText(value)
			label = value
			if text then text:SetText((busy and not opts.stickyBusyText and busyText) or label or "") end
		end
		function b:SetAction(fn) action = fn end
		function b:SetControlTextColor(key) baseText = key Paint() end
		function b:IsControlEnabled() return enabled end
		function b:IsControlSelected() return not not selected end
		function b:SetControlEnabled(value)
			enabled = not not value
			pressed = nil
			if opts.resetHoverOnState then hovered = nil end
			self:SetEnabled(enabled and not busy)
			if opts.disableMouse then self:EnableMouse(enabled) end
			Paint()
		end
		function b:SetControlBusy(value, text)
			busy, busyText = not not value, text
			pressed = nil
			if opts.resetHoverOnState then hovered = nil end
			self:SetEnabled(enabled and not busy)
			if opts.stickyBusyText then
				if text then self:SetControlText(text) end
			elseif label ~= nil or busyText ~= nil then
				self:SetControlText(label)
			end
			Paint()
		end
		function b:SetControlSelected(value)
			selected = not not value
			if opts.resetHoverOnState then hovered = nil end
			Paint()
		end
		b:SetScript("OnClick", function(self, ...)
			if enabled and not busy and action then
				action(self, ...)
				if opts.clickPulse then pcall(W.Pulse, self) end
			end
		end)
		if opts.hoverFill or opts.hoverColor or opts.onEnter or opts.onLeave or opts.pressFill then
			b:SetScript("OnEnter", function(self)
				hovered = true
				if enabled and not busy and (not self.IsEnabled or self:IsEnabled()) then Paint() end
				if opts.onEnter then opts.onEnter(self) end
			end)
			b:SetScript("OnLeave", function(self)
				hovered, pressed = nil, nil
				if enabled and not busy and (not self.IsEnabled or self:IsEnabled()) then Paint() end
				if opts.onLeave then opts.onLeave(self) end
			end)
		end
		if opts.pressFill then
			b:SetScript("OnMouseDown", function(_, button)
				if button == "LeftButton" and enabled and not busy then pressed = true Paint() end
			end)
			b:SetScript("OnMouseUp", function()
				pressed = nil
				Paint()
			end)
		end
		if opts.tip then W.Tip(b, opts.tip) end
		if opts.disabled then b:SetControlEnabled(false) else Paint() end
		return b
	end

	function W.BindCommit(edit, commit)
		edit:SetScript("OnEnterPressed", commit)
	end

	function W.Edit(parent, opts)
		local eb = CreateFrame("EditBox", nil, parent, opts.template)
		local h = opts.h or 18
		if opts.w then eb:SetSize(opts.w, h) end
		eb:SetAutoFocus(false)
		eb:SetFont(opts.font or host.FONT, opts.size or 10, "")
		local textColor = opts.textColor or "text"
		eb:SetTextColor((opts.color or host.RGB)(textColor))
		local mode = opts.mode
		local hint = opts.raw and opts.hint or LT(opts.hint)
		local inset = opts.inset or (mode == "mark" and 5 or mode == "overlay" and 4 or 6)
		if not opts.nativeInsets then
			eb:SetTextInsets(inset, opts.rightInset or 4, opts.verticalInset or 0, opts.verticalInset or 0)
		end
		if opts.multiline then eb:SetMultiLine(true) end
		if opts.maxLetters then eb:SetMaxLetters(opts.maxLetters) end
		if mode == "mark" then
			local bg = eb:CreateTexture(nil, "BACKGROUND")
			bg:SetAllPoints()
			bg:SetColorTexture(host.RGB("contLowest"))
			local mark = eb:CreateTexture(nil, "ARTWORK")
			mark:SetSize(2, h - 2)
			mark:SetPoint("TOPLEFT", eb, "TOPLEFT", 0, -1)
			mark:SetColorTexture(host.RGB("outlineVar"))
			eb.mark = mark
		elseif opts.background then
			local bg = eb:CreateTexture(nil, "BACKGROUND")
			bg:SetAllPoints()
			bg:SetColorTexture(host.RGB(opts.background))
		elseif not opts.noPanel then
			host.Panel(eb, opts.fill or "contLowest")
		end
		local function SyncHint(self)
			self.hint:SetShown(self:GetText() == "" and (not opts.hideHintOnFocus or not self:HasFocus()))
		end
		if mode == "overlay" then
			eb.hint = opts.makeHint and opts.makeHint(eb)
				or host.MakeFontString(eb, host.FONT, 9, "textDim")
			if not opts.makeHint then eb.hint:SetPoint("LEFT", inset, 0) end
			eb.hint:SetText(hint)
			function eb:SetControlText(text)
				self:SetText(text or "")
				self.dirty = nil
				SyncHint(self)
			end
		elseif opts.focusPlaceholder or (mode ~= "mark" and (not opts.nativeText or opts.text ~= nil)) then
			eb:SetText(opts.text or hint or "")
			eb:SetTextColor(host.RGB(hint and "textDim" or textColor))
		end
		if mode == "mark" or mode == "overlay" or opts.onChange or opts.readOnlyText then
			eb:SetScript("OnTextChanged", function(self, user)
				if mode == "overlay" then
					SyncHint(self)
					if opts.trackDirty and user then self.dirty = true end
				elseif mode == "mark" and user then
					self.dirty = true
					if opts.markOnChange ~= false then W.SetMark(self, "dirty") end
				end
				if opts.readOnlyText and user then
					self:SetText(opts.readOnlyText())
					self:HighlightText()
				end
				if opts.onChange then opts.onChange(self, user) end
			end)
		end
		local focusTint = not opts.noFocusTint and mode ~= "overlay" and mode ~= "mark"
		if focusTint or opts.hideHintOnFocus or opts.focusPlaceholder or opts.onFocus or opts.readOnlyText then
			eb:SetScript("OnEditFocusGained", function(self)
				if opts.hideHintOnFocus then SyncHint(self) end
				if focusTint or opts.focusPlaceholder then
					if hint and self:GetText() == hint then
						self:SetText("")
						self:SetTextColor(host.RGB("text"))
					end
					if focusTint and not opts.readOnlyText and self._gmBg then
						self._gmBg:SetColorTexture(host.RGB("contMedium"))
					end
				end
				if opts.readOnlyText then self:HighlightText() end
				if opts.onFocus then opts.onFocus(self) end
			end)
		end
		if focusTint or opts.hideHintOnFocus or opts.trackDirty or opts.onBlur then
			eb:SetScript("OnEditFocusLost", function(self)
				if opts.hideHintOnFocus then SyncHint(self) end
				if opts.trackDirty then self.dirty = nil end
				if focusTint and self._gmBg then
					self._gmBg:SetColorTexture(host.RGB("contLowest"))
				end
				if opts.onBlur then opts.onBlur(self) end
			end)
		end
		eb:SetScript("OnEscapePressed", function(self)
			if mode == "mark" or opts.trackDirty then self.dirty = nil end
			if not opts.keepFocusOnEscape then self:ClearFocus() end
			if opts.onEscape then opts.onEscape() end
		end)
		if focusTint or opts.clearOnEnter or opts.onCommit then
			W.BindCommit(eb, function(self)
				if opts.trackDirty then self.dirty = nil self:ClearFocus() end
				if opts.onCommit then opts.onCommit(self) else self:ClearFocus() end
			end)
		end
		return eb
	end

	function W.Tooltip(frame, opts, layer)
		layer = layer or "widget"
		local bindings = frame._gmTooltips
		if not bindings then
			bindings = {}
			frame._gmTooltips = bindings
		end
		local bound = bindings[layer]
		bindings[layer] = opts
		if bound then return end
		frame:HookScript("OnEnter", function(self)
			local tip = bindings[layer]
			if tip.show then tip.show(self) end
		end)
		frame:HookScript("OnLeave", function(self)
			local tip = bindings[layer]
			if tip.hide then tip.hide(self) end
		end)
		frame:HookScript("OnHide", function(self)
			local tip = bindings[layer]
			if tip.hideOnHide and tip.hide then tip.hide(self) end
		end)
	end

	local function RichHintFrame(ctx, SP)
		if ctx._hint then return ctx._hint end
		local f = CreateFrame("Frame", nil, UIParent, "BackdropTemplate")
		f:SetFrameStrata("TOOLTIP")
		f:SetClampedToScreen(true)
		ctx:Fill(f, "contMedium")
		ctx:Border(f, "outline")
		f:Hide()

		local ttl = f:CreateFontString(nil, "OVERLAY")
		ttl:SetPoint("TOPLEFT", SP.md, -SP.sm)
		ttl:SetFont(ctx:Font("semibold"), 14 * ctx.textScale, "")
		ttl:SetTextColor(ctx:Color("accent"))
		if host.LangWrapFS then host.LangWrapFS(ttl) end
		f._ttl = ttl

		local body = f:CreateFontString(nil, "OVERLAY")
		body:SetPoint("TOPLEFT", SP.md, -(SP.sm + 18))
		body:SetFont(ctx:Font("regular"), 14 * ctx.textScale, "")
		body:SetTextColor(ctx:Color("text"))
		body:SetWidth(280)
		body:SetWordWrap(true)
		if host.LangWrapFS then host.LangWrapFS(body) end
		body:SetJustifyH("LEFT")
		f._body = body
		ctx._hint = f
		return f
	end

	-- ctx:HintShow(target, content) — content = string, or
	-- {title=, body=, glossary={{"code","def"},...}}
	function W.RichHintShow(self, target, content, SP)
		local f = RichHintFrame(self, SP)
		local title, body = "", ""
		local gloss
		if type(content) == "table" then
			title = content.title or ""
			body = content.body or ""
			gloss = content.glossary
		else
			body = content or ""
		end
		f._ttl:SetText(title)
		f._ttl:SetShown(title ~= "")
		local h = SP.sm + (title ~= "" and 18 or 0)
		f._body:SetPoint("TOPLEFT", SP.md, -(h + 2))
		f._body:SetText(body)
		if gloss and #gloss > 0 then
			local parts = { body }
			for _, g in ipairs(gloss) do
				parts[#parts + 1] = ("|cff%s%s|r — %s")
					:format(self:Hex("accent"), g[1], g[2])
			end
			f._body:SetText(table.concat(parts, "\n"))
		end
		f:SetWidth(300)
		f:SetHeight(h + 2 + f._body:GetStringHeight() + SP.sm)
		f:ClearAllPoints()
		f:SetPoint("TOPLEFT", target, "BOTTOMLEFT", 0, -4)
		f:Show()
		return f
	end

	function W.RichHintHide(self)
		if self._hint then self._hint:Hide() end
	end

	function W.SetMark(eb, state)
		eb.mark:SetColorTexture(host.RGB(
			state == "err" and "err" or state == "ok" and "pos"
				or state == "dirty" and "accent" or "outlineVar"))
	end

	-- full-height column panel with title (+count fs at top right). topY
	-- positions under the toolbar row — CraftingUI uses -52, OpsUI -34.
	-- Was two near-identical Panel()s; p.titleFs and p.count are both set
	-- so either consumer's field name resolves.
	function W.Panel(parent, opts)
		local p = CreateFrame("Frame", nil, parent, opts.template)
		if opts.x then p:SetPoint("TOPLEFT", opts.x, opts.y or 0) end
		if opts.bottom then p:SetPoint("BOTTOM", 0, opts.bottom) end
		if opts.w then
			if opts.h then p:SetSize(opts.w, opts.h) else p:SetWidth(opts.w) end
		end
		if opts.clip then p:SetClipsChildren(true) end
		if opts.fill ~= false then (opts.paint or host.Panel)(p, opts.fill or "contLowest", opts.border) end
		p._panelFill, p._panelBorder = opts.fill or "contLowest", opts.border
		if opts.animate then W.FadeOnShow(p) end
		if opts.title == nil then return p end
		local t, count
		if opts.headerHeight then
			local hdr = CreateFrame("Frame", nil, p)
			hdr:SetPoint("TOPLEFT", 0, 0)
			hdr:SetPoint("TOPRIGHT", 0, 0)
			hdr:SetHeight(opts.headerHeight)
			opts.paint(hdr, "contMedium", false)
			t = opts.makeLabel(hdr, "title")
			t:SetPoint("LEFT", opts.pad, 0)
			count = opts.makeLabel(hdr, "count")
			count:SetPoint("RIGHT", -opts.pad, 0)
			local divider = hdr:CreateTexture(nil, "BORDER")
			divider:SetPoint("BOTTOMLEFT", 0, 0)
			divider:SetPoint("BOTTOMRIGHT", 0, 0)
			divider:SetHeight(1)
			divider:SetColorTexture(opts.color("outlineVar"))
			p.header = hdr
		else
			t = host.MakeFontString(p, host.FONT_BOLD, 9, "secondary")
			t:SetPoint("TOPLEFT", 8, -6)
			t:SetWordWrap(false)
			count = host.MakeFontString(p, host.FONT, 9, "textDim")
			count:SetPoint("TOPRIGHT", -8, -7)
		end
		t:SetText(opts.raw and opts.title or LT(opts.title))
		p.title, p.titleFs = t, t
		p.count = count
		return p, t
	end

	function W.HoverTint(row, opts)
		if opts then
			if not row._guiuHoverT then
				local tint = row:CreateTexture(nil, "OVERLAY")
				tint:SetAllPoints()
				tint:Hide()
				row._guiuHoverT = tint
				row:HookScript("OnEnter", function() tint:Show() end)
				row:HookScript("OnLeave", function() tint:Hide() end)
			end
			row._guiuHoverT:SetColorTexture(opts.r or 1, opts.g or 1,
				opts.b or 1, opts.a or 0.08)
			return row._guiuHoverT
		end
		if not HL_R then HL_R, HL_G, HL_B = host.RGB("contHighest") end
		row.hl = row:CreateTexture(nil, "HIGHLIGHT")
		row.hl:SetAllPoints()
		row.hl:SetColorTexture(HL_R, HL_G, HL_B, 0.35)
	end

	-- zebra stripe background for list rows — odd contLowest, even
	-- contMedium. Creates row.bg once; later calls just recolor, so
	-- repaint paths can re-zebra in place (was ~10 hand-drawn copies)
	function W.Zebra(row, i)
		if not row.bg then
			row.bg = row:CreateTexture(nil, "BACKGROUND")
			row.bg:SetAllPoints()
		end
		row.bg:SetColorTexture(host.RGB(
			i % 2 == 0 and "contMedium" or "contLowest"))
		return row
	end

	function W.ItemTooltip(target, getItem)
		target:HookScript("OnEnter", function(self)
			local id, link = getItem(self)
			if not (id or link) then return end
			GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
			if link then GameTooltip:SetHyperlink(link)
			elseif GameTooltip.SetItemByID then GameTooltip:SetItemByID(id)
			else GameTooltip:SetHyperlink("item:" .. id) end
			GameTooltip:Show()
		end)
		target:HookScript("OnLeave", function() GameTooltip:Hide() end)
	end

	function W.RowButton(parent, opts)
		local row = W.Button(parent, { w = opts.w, h = opts.h, fill = opts.fill,
			border = opts.border, onClick = opts.onClick, noLabel = true,
			onEnter = opts.onEnter, onLeave = opts.onLeave })
		if opts.stripe then W.Zebra(row, opts.stripe) end
		if opts.highlight then W.HoverTint(row) end
		if opts.clicks then row:RegisterForClicks(unpack(opts.clicks)) end
		if opts.wheel then
			row:EnableMouseWheel(true)
			row:SetScript("OnMouseWheel", opts.wheel)
		end
		if opts.itemField then
			W.ItemTooltip(row, function(self) return self[opts.itemField] end)
		end
		return row
	end

	function W.OverlayMenu(owner, anchor, entries, opts)
		if not owner._popup then
			local p = W.Panel(UIParent, { fill = "contMedium", border = "outline",
				template = "BackdropTemplate", paint = opts.paint })
			p:SetFrameStrata("TOOLTIP")
			p:SetClampedToScreen(true)
			p:EnableMouse(true)
			p._items = {}
			p:Hide()
			-- close on outside click
			p:SetScript("OnShow", function()
				p._closeTimer = p._closeTimer
					or CreateFrame("Frame", nil, p)
				p._closeTimer:SetScript("OnUpdate", function()
					if not p:IsMouseOver() and IsMouseButtonDown() then
						p:Hide()
					end
				end)
			end)
			p:SetScript("OnHide", function()
				if p._closeTimer then
					p._closeTimer:SetScript("OnUpdate", nil)
				end
			end)
			owner._popup = p
		end
		local p = owner._popup
		-- rebuild item rows
		for _, it in ipairs(p._items) do it:Hide() end
		wipe(p._items)
		local y = -opts.inset
		local w = 120
		for i, e in ipairs(entries) do
			local b = W.Button(p, { h = opts.rowHeight, raw = true, label = e.label,
				textPoint = { "LEFT", opts.textInset, 0 }, makeLabel = opts.makeLabel,
				color = opts.color, paintFill = opts.paint,
				fill = "contMedium", hoverFill = "contHighest",
				textColor = e.disabled and "textDim" or "text",
				onClick = not e.disabled and function()
					p:Hide()
					if opts.onPick then opts.onPick(e) end
					if e.onClick then e.onClick(e) end
				end or nil })
			b:SetPoint("TOPLEFT", opts.inset, y)
			w = math.max(w, b.text:GetStringWidth() + opts.textPadding * 2)
			y = y - opts.rowHeight
			p._items[i] = b
		end
		for _, it in ipairs(p._items) do it:SetWidth(w - opts.inset * 2) end
		p:SetSize(w, -y + opts.inset)
		p:ClearAllPoints()
		p:SetPoint("TOPLEFT", anchor, "BOTTOMLEFT", 0, -2)
		p:Show()
		return p
	end

	-- Standard module window chrome — every window was hand-copying the
	-- same block (strata/toplevel/movable/drag/clamp/panel/ESC/title/x/
	-- dashboard tabs) with drift: OrdersUI/OpsUI/CraftingUI missed ESC
	-- and clamping, close buttons wandered between "x"/"×" at -6/-8,
	-- titles between 12/13pt at 10/12/14px. One recipe, opts for deltas:
	--   name, title, w, h, x, y        -- frame basics (CENTER offset)
	--   tab                            -- dashboard tab key (nil = no strip)
	--   fill, border                   -- host.Panel colors
	--   strata, level                  -- layering overrides
	--   onHide                         -- session-teardown hook
	--   onClose                        -- fires on X click before Hide
	--     (CraftingUI sets ui.closing — deliberate-close semantics)
	--   noChrome                       -- frame+drag+panel+ESC only: no
	--     title/close/tabs (PlanQueue's title strip is bespoke)
	-- Returns frame, titleFS, closeBtn.
	function W.Window(o)
		local f = CreateFrame("Frame", o.name, UIParent, o.template)
		f:SetSize(o.w or 640, o.h or 480)
		if o.point then
			f:SetPoint(o.point, UIParent, o.point, o.x or 0, o.y or 0)
		else
			f:SetPoint("CENTER", o.x or 0, o.y or 0)
		end
		-- "normal" window strata on this client (PlanQueue's note): HIGH +
		-- Toplevel stacks with TSM/Ellesmere panels. Toplevel's auto-raise
		-- is unreliable here, so clicks raise manually — last-clicked wins.
		f:SetFrameStrata(o.strata or "HIGH")
		f:SetToplevel(true)
		f:EnableMouse(true)
		if o.minWidth and f.SetResizeBounds then f:SetResizeBounds(o.minWidth, o.minHeight) end
		if o.clamp ~= false then f:SetClampedToScreen(true) end
		if o.level then f:SetFrameLevel(o.level) end
		if o.raise ~= false then
			f:SetScript("OnMouseDown", function(fr)
				if fr.Raise then fr:Raise()
				elseif RaiseFrame then RaiseFrame(fr) end
			end)
		end
		f._windowFill, f._windowBorder = o.fill or "contLow", o.border or "outlineVar"
		f._windowPaint = o.paint
		local paint = o.paint or host.Panel
		paint(f, f._windowFill, f._windowBorder)
		if o.name and o.escape ~= false then tinsert(UISpecialFrames, o.name) end
		f:Hide()
		if o.onHide then f:SetScript("OnHide", o.onHide) end
		W.FadeOnShow(f)
		local header = f
		if o.headerHeight then
			header = CreateFrame("Frame", nil, f)
			header:SetPoint("TOPLEFT", 0, 0)
			header:SetPoint("TOPRIGHT", 0, 0)
			header:SetHeight(o.headerHeight)
			if o.paintHeader then o.paintHeader(header) end
		end
		if o.movable ~= false then
			f:SetMovable(true)
			if header ~= f then header:EnableMouse(true) end
			header:RegisterForDrag("LeftButton")
			header:SetScript("OnDragStart", function() f:StartMoving() end)
			header:SetScript("OnDragStop", function() f:StopMovingOrSizing() end)
		end
		if o.noChrome then return f end

		local title = o.makeTitle and o.makeTitle(header)
			or host.MakeFontString(header, host.FONT_BOLD, 13, "accent")
		if not o.makeTitle then title:SetPoint("TOPLEFT", 12, -10) end
		title:SetText(o.raw and (o.title or "") or LT(o.title or ""))
		f.titleFs = title

		local closeOpts = o.close or { w = 16, h = 16, label = "x", raw = true, size = 12 }
		closeOpts.onClick = function()
			if o.onClose then o.onClose(f) end
			if not (o.onClose and o.overrideClose) then W.CloseWindow(f) end
		end
		local close = W.Button(header, closeOpts)
		close:SetPoint("TOPRIGHT", o.headerHeight and 0 or -6, o.headerHeight and 0 or -6)
		f.closeBtn = close

		if o.tab and host.Dashboard and host.Dashboard.AddTabs then
			host.Dashboard.AddTabs(f, title, o.tab)
		end
		return f, title, close, header
	end

	function W.Progress(parent, opts)
		if opts.fill then opts.paint(parent, opts.fill) end
		local bar = parent:CreateTexture(nil, "ARTWORK")
		if opts.height then
			bar:SetPoint("BOTTOMLEFT", 0, 0)
			bar:SetHeight(opts.height)
		else
			bar:SetPoint("TOPLEFT", 0, 0)
			bar:SetPoint("BOTTOMLEFT", 0, 0)
		end
		bar:SetColorTexture((opts.color or host.RGB)("accent"))
		return bar
	end

	function W.SetProgress(bar, width, value, hideAtEnds)
		if hideAtEnds and not (value and value > 0 and value < 1) then
			bar:Hide()
		else
			bar:SetWidth(math.max(hideAtEnds and 0 or 1, width * math.min(1, math.max(0, value))))
			if hideAtEnds then bar:Show() end
		end
	end

	return W, LT
end

lib._internal.widgets = lib:NewWidgetBackend({})
