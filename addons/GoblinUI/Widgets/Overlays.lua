-- ================================================================
-- GoblinUI/Widgets/Overlays.lua — shared hint (full text +
-- glossary), interactive tip, popup menu, and hover tint. One
-- hint frame and one popup frame per context; owned here.
-- ================================================================

local lib = LibStub("GoblinUI-1.0")
local internal = lib._internal
local ctxMT = internal.ctxMT.__index
local SP = internal.SP

-- ============ shared hint frame ============
-- rich hover surface: title + wrapped body + optional glossary
-- section; pins to a target frame, clamps to screen

local function hintFrame(ctx)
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
	f._ttl = ttl

	local body = f:CreateFontString(nil, "OVERLAY")
	body:SetPoint("TOPLEFT", SP.md, -(SP.sm + 18))
	body:SetFont(ctx:Font("regular"), 14 * ctx.textScale, "")
	body:SetTextColor(ctx:Color("text"))
	body:SetWidth(280)
	body:SetWordWrap(true)
	body:SetJustifyH("LEFT")
	f._body = body
	ctx._hint = f
	return f
end

-- ctx:HintShow(target, content) — content = string, or
-- {title=, body=, glossary={{"code","def"},...}}
function ctxMT:HintShow(target, content)
	local f = hintFrame(self)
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

function ctxMT:HintHide()
	if self._hint then self._hint:Hide() end
end

-- ctx:Tip(node, content) — bind hover hints to any node/frame
function ctxMT:Tip(node, content)
	local f = type(node) == "table" and node.frame or node
	if f._guiuTip then
		f._guiuTip = content
		return
	end
	f._guiuTip = content
	local prev = f:GetScript("OnEnter")
	f:SetScript("OnEnter", function(...)
		if prev then prev(...) end
		self:HintShow(f, f._guiuTip)
	end)
	local prevL = f:GetScript("OnLeave")
	f:SetScript("OnLeave", function(...)
		if prevL then prevL(...) end
		self:HintHide()
	end)
	f:SetScript("OnHide", function() self:HintHide() end)
end

-- ============ PopupMenu ============
-- ctx:PopupMenu(anchor, entries, {onPick=fn(entry)}) — entries =
-- {{label=, value=, disabled=}, ...}; one shared frame
function ctxMT:PopupMenu(anchor, entries, opts)
	return self.widgets.OverlayMenu(self, anchor, entries, {
		inset = SP.xs, rowHeight = internal.ROW_RO_H, textInset = SP.sm,
		textPadding = SP.lg, onPick = opts and opts.onPick,
		color = function(key) return self:Color(key) end,
		paint = function(frame, key, border)
			self:Fill(frame, key)
			if border then self:Border(frame, border) end
		end,
		makeLabel = function(button)
			local label = button:CreateFontString(nil, "OVERLAY")
			label:SetFont(self:Font("regular"), 14 * self.textScale, "")
			return label
		end,
	})
end

-- ============ HoverTint ============
-- ctx:HoverTint(node, {r=,g=,b=,a=}) — overlay tint on hover
function ctxMT:HoverTint(node, opts)
	local f = type(node) == "table" and node.frame or node
	return self.widgets.HoverTint(f, opts or {})
end
