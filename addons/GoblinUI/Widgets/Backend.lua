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
	local hoverTextures = setmetatable({}, { __mode = "k" })

	function W.ResetColorCache()
		HL_R, HL_G, HL_B = nil, nil, nil
		if host.RGB then
			local r, g, b = host.RGB("contHighest")
			for tex in pairs(hoverTextures) do
				if tex.SetColorTexture then
					tex:SetColorTexture(r, g, b, 0.35)
				end
			end
		end
	end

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
			-- a hint anchored to a hidden frame is orphaned — the
			-- OnLeave that would dismiss it can't fire while hidden,
			-- so it pins on screen forever. Hide on parent-hide unless
			-- the caller explicitly opted out.
			if tip.hideOnHide ~= false and tip.hide then tip.hide(self) end
		end)
	end

	local function EnsureHintFrame(owner, opts)
		if owner._hint then return owner._hint end
		local f = CreateFrame("Frame", opts.name, UIParent, opts.template)
		f:SetFrameStrata("TOOLTIP")
		pcall(f.SetClampedToScreen, f, true)
		if opts.paint then
			opts.paint(f)
		elseif host.Panel then
			host.Panel(f, opts.fill or "contHigh", opts.border)
		end
		f:Hide()
		owner._hint = f
		return f
	end

	local function RichHintFrame(ctx, SP)
		local f = EnsureHintFrame(ctx, {
			template = "BackdropTemplate",
			paint = function(frame)
				ctx:Fill(frame, "contMedium")
				ctx:Border(frame, "outline")
			end,
		})
		if f._ttl then return f end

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
		return f
	end

	-- Enter/leave delivery is cursor-driven: when the TARGET moves
	-- under a still cursor (drag, layout shift, scroll) OnLeave can be
	-- lost and the owned hint orphans on screen. Poll the rect while
	-- the hint is shown — throttled, and OnUpdate never fires hidden.
	local function WatchHint(tip, target)
		tip._watch = target
		if tip._watchOn then return end
		tip._watchOn = true
		local acc = 0
		tip:SetScript("OnUpdate", function(self, dt)
			acc = acc + (dt or 0)
			if acc < 0.1 then return end
			acc = 0
			local t = self._watch
			if not t or not t:IsVisible() then self:Hide() return end
			-- no reliable probe → keep the pre-watchdog behavior
			-- (hint lives on OnLeave) rather than instantly hide
			if t.IsMouseOver and not t:IsMouseOver() then self:Hide() end
		end)
	end

	-- Owned hover hint in lines mode (pooled single-line rows above target)
	function W.HintShow(target, lines, opts)
		if not lines or not lines[1] then return end
		opts = opts or {}
		local owner = opts.owner or W
		local tip = EnsureHintFrame(owner, {
			name = opts.name or "GoblinMindHint",
			fill = opts.fill or "contHigh",
			border = opts.border,
			paint = opts.paint,
		})
		tip.lines = tip.lines or {}
		local w, n = 0, math.min(#lines, opts.maxLines or 12)
		for i = 1, n do
			local fs = tip.lines[i]
			if not fs then
				fs = opts.makeLine and opts.makeLine(tip)
					or host.MakeFontString(tip, host.FONT, 10, "text")
				fs:SetPoint("TOPLEFT", 8, -7 - (i - 1) * 13)
				tip.lines[i] = fs
			end
			-- truncate on DISPLAY length: a byte-wise sub() can sever a
			-- |cff…|r escape mid-code or a UTF-8 glyph mid-sequence.
			local s = tostring(lines[i])
			if #s:gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", "") > 96 then
				s = s:gsub("|c%x%x%x%x%x%x%x%x", "")
					:gsub("|r", ""):sub(1, 96)
			end
			fs:SetText(s)
			fs:SetTextColor(i == 1 and 1 or 0.8,
				i == 1 and 1 or 0.8, i == 1 and 1 or 0.75)
			fs:Show()
			local sw = fs.GetStringWidth and fs:GetStringWidth() or 0
			if sw > w then w = sw end
		end
		for j = n + 1, #tip.lines do tip.lines[j]:Hide() end
		tip:SetSize(w + 16, 10 + n * 13)
		tip:ClearAllPoints()
		if opts.point then
			tip:SetPoint(opts.point[1], target, opts.point[2], opts.point[3] or 0, opts.point[4] or 0)
		else
			tip:SetPoint("BOTTOMLEFT", target, "TOPLEFT", 0, 4)
		end
		tip:Show()
		WatchHint(tip, target)
		return tip
	end

	function W.HintHide(owner)
		local tip = (owner or W)._hint
		if tip then tip:Hide() end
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
		WatchHint(f, target)
		return f
	end

	function W.RichHintHide(self)
		W.HintHide(self)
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
		hoverTextures[row.hl] = true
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

	-- Shared segmented strip: supports controlled (get/set) and uncontrolled
	-- (value/SetValue/GetValue) binding over W.Button segments.
	function W.SegmentStrip(parent, opts)
		opts = opts or {}
		local holder = opts.holder or CreateFrame("Frame", nil, parent)
		if opts.w and opts.h then holder:SetSize(opts.w, opts.h) end
		local controlled = opts.get ~= nil
		local values, segs = {}, {}
		local current = not controlled and opts.value or nil

		local function readValue()
			if controlled then return opts.get() end
			return current
		end

		local function paint()
			local v = readValue()
			for i, b in ipairs(segs) do
				b:SetControlSelected(values[i] == v)
			end
		end

		local prev
		for i, item in ipairs(opts.options or {}) do
			local label, val
			if type(item) == "table" then
				label, val = item.label, item.value
			else
				label, val = item, i
			end
			values[i] = val
			local b = W.Button(holder, {
				w = opts.segW, h = opts.h,
				font = opts.font, label = label, raw = opts.raw,
				makeLabel = opts.makeLabel, color = opts.color,
				paintFill = opts.paintFill,
				fill = opts.fill or "contHigh",
				selectedFill = opts.selectedFill,
				selectedColor = opts.selectedColor or "accent",
				onClick = function()
					if controlled then
						if opts.set then opts.set(val) end
					else
						current = val
					end
					paint()
					if opts.onChange then opts.onChange(val) end
				end,
			})
			if not opts.managed then
				if prev then
					b:SetPoint("LEFT", prev, "RIGHT", opts.gap or 1, 0)
				else
					b:SetPoint("LEFT")
				end
				prev = b
			end
			segs[i] = b
		end

		holder._segs = segs
		holder._values = values
		holder.paint = paint
		function holder.SetValue(v)
			if controlled then
				if opts.set then opts.set(v) end
			else
				current = v
			end
			paint()
		end
		function holder.GetValue() return readValue() end
		paint()
		return holder
	end

	-- Shared wrap-around cycle policy (recovers to domain[1] if outside).
	function W.CycleAdvance(domain, current)
		if not domain or #domain == 0 then return nil end
		for i, v in ipairs(domain) do
			if v == current then
				return domain[i % #domain + 1]
			end
		end
		return domain[1]
	end

	-- Shared cycle button: controlled (get/set/domain/display) or uncontrolled
	-- (options/value) over W.Button.
	function W.CycleControl(parent, opts)
		opts = opts or {}
		local controlled = opts.get ~= nil
		local domain = opts.domain
		if not domain and opts.options then
			domain = {}
			for i = 1, #opts.options do domain[i] = i end
		end
		local display = opts.display or opts.options
		local current = not controlled and (opts.value or (domain and domain[1])) or nil

		local function readValue()
			if controlled then return opts.get() end
			return current
		end

		local b = opts.button or W.Button(parent, {
			w = opts.w or 76, h = opts.h or 18,
			font = opts.font or host.FONT_MED,
			fill = opts.fill or "contHigh",
			textColor = opts.textColor or "text",
		})

		local function paint()
			local v = readValue()
			local text = (display and display[v]) or tostring(v)
			if opts.setText then opts.setText(text)
			elseif b.SetControlText then b:SetControlText(text)
			elseif b.SetText then b:SetText(text) end
		end

		local function onClick()
			local nextValue = W.CycleAdvance(domain, readValue())
			if controlled then
				if opts.set then opts.set(nextValue) end
			else
				current = nextValue
			end
			paint()
			if opts.onChange then opts.onChange(nextValue) end
		end

		if b.SetAction then b:SetAction(onClick) end
		b.paint = paint
		function b.SetValue(v)
			if controlled then
				if opts.set then opts.set(v) end
			else
				current = v
			end
			paint()
		end
		function b.GetValue() return readValue() end
		paint()
		return b
	end

	-- Shared tab strip: supports keyed ({key, label}) or indexed ({label})
	-- defs, fixed underline layout or managed layout via makeButton.
	function W.TabStrip(parent, defs, onPick, opts)
		opts = opts or {}
		local strip = { btns = {} }
		local selected
		local x = 0
		local step = opts.step or 62
		local color = opts.color or host.RGB

		for i, d in ipairs(defs or {}) do
			local key, label
			if type(d) == "table" then
				key, label = d[1], d[2]
			else
				key, label = i, d
			end
			local b
			if opts.makeButton then
				b = opts.makeButton(i, key, label, function()
					if opts.autoSelect then strip.set(key) end
					if onPick then onPick(key) end
				end)
			else
				b = W.Button(parent, {
					w = opts.w or 56, h = opts.h or 20,
					font = opts.font or host.FONT_BOLD,
					size = opts.size or 9,
					label = label, raw = opts.raw,
					textColor = opts.textColor or "textDim",
					hoverColor = opts.hoverColor or "text",
					selectedColor = opts.selectedColor or "accent",
					textPoint = opts.textPoint or { "CENTER", 0, 2 },
					textWidth = opts.textWidth or 52,
					wrap = false,
					onClick = function()
						if opts.autoSelect then strip.set(key) end
						if onPick then onPick(key) end
					end,
				})
				b:SetPoint("TOPLEFT", x, 0)
				if opts.underline ~= false then
					local ul = type(opts.underline) == "table" and opts.underline or {}
					b.line = b:CreateTexture(nil, "ARTWORK")
					b.line:SetSize(ul.w or 44, ul.h or 2)
					b.line:SetPoint("BOTTOM", 0, ul.y or 1)
					b.line:SetColorTexture(color(ul.color or "accent"))
					b.line:Hide()
				end
				x = x + step
			end
			strip.btns[key] = b
		end

		function strip.set(key)
			selected = key
			for k, b in pairs(strip.btns) do
				local active = (k == key)
				if b.SetSelected then
					b:SetSelected(active)
				else
					b.active = active or nil
					if b.line then b.line:SetShown(active) end
					if b.SetControlSelected then
						b:SetControlSelected(active)
					end
				end
			end
		end
		function strip.get() return selected end
		return strip
	end

	function W.OverlayMenu(owner, anchor, entries, opts)
		opts = opts or {}
		local key = opts.slot or "_popup"
		local p = owner[key]
		if opts.toggleOnSameAnchor and p and p:IsShown() and p.btn == anchor then
			p:Hide()
			if p.catcher then p.catcher:Hide() end
			return p
		end
		if not p then
			local parent = opts.parent or UIParent
			p = W.Panel(parent, {
				fill = opts.fill or "contMedium",
				border = opts.border or "outline",
				template = opts.template,
				paint = opts.paint,
			})
			if opts.strata then p:SetFrameStrata(opts.strata) end
			if opts.level and owner.GetFrameLevel then
				p:SetFrameLevel(owner:GetFrameLevel() + opts.level)
			end
			if opts.clamped ~= false then p:SetClampedToScreen(true) end
			p:EnableMouse(true)
			p._items = {}
			p.btns = p._items
			p:Hide()
			if opts.catcher then
				local catcher = W.DismissLayer(owner, UIParent, (opts.level or 40) - 1, function(c)
					p:Hide()
					c:Hide()
				end)
				p.catcher = catcher
				p:SetScript("OnHide", function(self)
					if self._searchEb then self._searchEb:ClearFocus() end
				end)
			else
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
			end
			owner[key] = p
		end
		if not (entries and #entries > 0) then return end

		local function hideMenu()
			p:Hide()
			if p.catcher then p.catcher:Hide() end
		end

		p._l10nExempt = opts.l10nExempt and true or nil
		local inset = opts.inset or 2
		local rowH = opts.rowHeight or 18
		local rawAll = opts.raw
		local function labelOf(e)
			return (rawAll or e.raw) and e.label or LT(e.label)
		end

		local w = opts.w
		if not w then
			w = opts.minW or 120
			local probe = p._probe
			if not probe then
				probe = opts.makeLabel and opts.makeLabel(p)
					or host.MakeFontString(p, host.FONT, 10, "text")
				if probe.Hide then probe:Hide() end
				p._probe = probe
			end
			local pad = opts.textPadding and (opts.textPadding * 2) or 24
			for _, e in ipairs(entries) do
				probe:SetText(labelOf(e))
				w = math.max(w, math.ceil(probe:GetStringWidth()) + pad)
			end
			if opts.maxW then w = math.min(w, opts.maxW) end
		end

		local MAX = opts.maxRows or #entries
		p.off = 0
		local q = ""
		local filtered = entries
		local function Refilter()
			if q == "" then
				filtered = entries
			else
				filtered = {}
				local needle = q:lower()
				for _, e in ipairs(entries) do
					if tostring(labelOf(e)):lower():find(needle, 1, true) then
						filtered[#filtered + 1] = e
					end
				end
			end
			p.off = 0
		end

		local head = 0
		if opts.search then
			local eb = p._searchEb
			if not eb then
				eb = W.Edit(p, { w = 152, hint = "search…", mode = "overlay",
					onChange = function(self)
						if p._searchFn then p._searchFn(self:GetText() or "") end
					end })
				p._searchEb = eb
			end
			eb:SetWidth(w - 8)
			eb:SetPoint("TOPLEFT", 4, -4)
			eb:SetText("")
			eb:Show()
			if eb.SetFocus then eb:SetFocus() end
			head = 20
		elseif p._searchEb then
			p._searchEb:Hide()
			p._searchEb:SetText("")
		end

		local Paint
		p._searchFn = function(text)
			q = text
			Refilter()
			Paint()
			p:SetSize(w + inset * 2, inset * 2 + head + math.min(#filtered, MAX) * rowH)
		end

		Paint = function()
			for _, b in ipairs(p._items) do b:Hide() end
			local vis = math.min(#filtered, MAX)
			for i = 1, vis do
				local e = filtered[p.off + i]
				if not e then break end
				local b = p._items[i]
				local lbl = labelOf(e)
				local click = not e.disabled and function()
					hideMenu()
					if opts.onPick then opts.onPick(e) end
					if e.cb then e.cb(e) end
					if e.onClick then e.onClick(e) end
				end or nil
				if opts.makeEntry then
					if not b then
						b = opts.makeEntry(p)
						p._items[i] = b
					end
					b:SetPoint("TOPLEFT", inset, -inset - head - (i - 1) * rowH)
					b:SetEntry(lbl, e.checked, e.disabled, w, opts.justify or "LEFT", click)
				else
					if not b then
						b = W.Button(p, {
							h = rowH, raw = true, label = lbl,
							textPoint = { "LEFT", opts.textInset or 6, 0 },
							makeLabel = opts.makeLabel,
							color = opts.color, paintFill = opts.paint,
							fill = opts.fill or "contMedium",
							hoverFill = opts.hoverFill or "contHighest",
							textColor = e.disabled and "textDim" or "text",
							onClick = click,
						})
						p._items[i] = b
					else
						b:SetControlText(lbl)
						b:SetControlTextColor(e.disabled and "textDim" or "text")
						b:SetAction(click)
					end
					b:SetPoint("TOPLEFT", inset, -inset - head - (i - 1) * rowH)
					b:SetWidth(w)
				end
				b:Show()
			end
			if opts.l10nExempt ~= nil and host.LangSetExemptTree then
				host.LangSetExemptTree(p, p._l10nExempt)
			end
		end

		if opts.maxRows then
			p:EnableMouseWheel(true)
			p:SetScript("OnMouseWheel", function(_, d)
				p.off = math.min(math.max(0, #filtered - MAX),
					math.max(0, p.off - d))
				Paint()
			end)
		end

		Paint()
		local totalW = w + inset * 2
		p:SetSize(totalW, inset * 2 + head + math.min(#filtered, MAX) * rowH)
		p:ClearAllPoints()
		if opts.align == "right" then
			local br = not opts.fixedRight and anchor and anchor.GetRight and anchor:GetRight() or 0
			if not opts.fixedRight and br - totalW < 0 then
				p:SetPoint("TOPLEFT", anchor, "BOTTOMLEFT", 0, -2)
			else
				p:SetPoint("TOPRIGHT", anchor, "BOTTOMRIGHT", 0, -2)
			end
			if not opts.fixedRight then p:SetClampedToScreen(true) end
		else
			p:SetPoint("TOPLEFT", anchor, "BOTTOMLEFT", 0, -2)
		end
		p.btn = anchor
		p:Show()
		if p.catcher then p.catcher:Show() end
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
		f._defaultPos = {
			point = o.point or "CENTER",
			relPoint = o.point or "CENTER",
			x = o.x or 0,
			y = o.y or 0,
		}
		if o.name and host.WinPos and host.WinPos.RestoreFrame then
			host.WinPos.RestoreFrame(f, o.name)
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
			header:SetScript("OnDragStop", function()
				f:StopMovingOrSizing()
				if o.name and host.WinPos and host.WinPos.SaveFrame then
					host.WinPos.SaveFrame(f, o.name)
				end
			end)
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
