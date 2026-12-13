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

function ctxMT:HintShow(target, content)
	return self.widgets.RichHintShow(self, target, content, SP)
end

function ctxMT:HintHide()
	self.widgets.RichHintHide(self)
end

function ctxMT:Tip(node, content)
	local f = type(node) == "table" and node.frame or node
	self.widgets.Tooltip(f, {
		show = function() self:HintShow(f, content) end,
		hide = function() self:HintHide() end,
		hideOnHide = true,
	}, "context")
end

-- ============ PopupMenu ============
-- ctx:PopupMenu(anchor, entries, {onPick=fn(entry)}) — entries =
-- {{label=, value=, disabled=}, ...}; one shared frame
function ctxMT:PopupMenu(anchor, entries, opts)
	return self.widgets.OverlayMenu(self, anchor, entries, {
		template = "BackdropTemplate", strata = "TOOLTIP", raw = true,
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
