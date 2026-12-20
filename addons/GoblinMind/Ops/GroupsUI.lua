local _, GM = ...
local W = GM.Widgets

-- Groups window (/goblin groups): group tree · members · searchable
-- catalogue. Ops editing lives in the dedicated OPS tab — the
-- cascade helpers live on GM.Groups: OpResolve/OpRawLocal/
-- OpSetLocal/OpForPath.

GM.GroupsUI = {}
local GU = GM.GroupsUI
local ui

local function editPath()
	return ui.editPath or "Base Group"
end

-- ============ widget helpers ============

local Btn = W.ActionBtn
local Tip = W.Tip

local function Footer(msg, err) W.Footer(ui.footer, msg, err) end

local FOOTER_DEFAULT = "drag items to assign · Enter saves · Esc discards"

-- ============ window ============
-- TSM-parity groups page: group tree · members · searchable
-- catalogue (click assigns to the selected group, drop items
-- anywhere to add).

local WIN_W, WIN_H = 980, 640
local TREE_ROWS, LIST_ROWS = 22, 20
-- col A width — group paths clip hard at 186 once the op badge
-- reserves its right edge; the badge sizes to its own text so the
-- name keeps every px the op doesn't need
local TREE_W = 290

-- placeholder text the compare sites need identical — one localized
-- constant, not five driftable literals
local NEWG_LBL = (GM.L or function(s) return s end)("new group path…")

-- item row: the shared W.ItemRow (icon, rarity name, tooltip,
-- modified clicks) + this panel's sub-line, right text, remove
-- button, and drag-to-move pickup
local function ItemRow(parent, w)
	local row = W.ItemRow(parent, { h = 22, w = w, icon = 16,
		auto = false })
	-- two-line variant: name moves up, sub sits under it; the
	-- widget's free right slot carries the dim right text
	row.name:ClearAllPoints()
	row.name:SetPoint("TOPLEFT", 22, -3)
	row.name:SetPoint("RIGHT", row.vel, "LEFT", -8, 0)
	row.sub = GM.MakeFontString(row, GM.FONT, 8, "secondary")
	row.sub:SetPoint("TOPLEFT", 22, -13)
	row.sub:SetPoint("TOPRIGHT", row.vel, "LEFT", -8, -2)
	row.sub:SetHeight(9)
	row.sub:SetJustifyH("LEFT")
	row.sub:SetWordWrap(false)
	if row.sub.SetMaxLines then row.sub:SetMaxLines(1) end
	-- right text lives in the vel slot — shift it clear of the x
	row.vel:ClearAllPoints()
	row.vel:SetPoint("RIGHT", -18, 0)
	row.x = W.XBtn(row)
	row.x:SetPoint("RIGHT", -2, 0)
	row:SetScript("OnMouseDown", function(self, btn)
		if btn == "LeftButton" and self.id
			and not IsModifiedClick() then
			local x, y = GetCursorPosition()
			ui.pending = { kind = "item", id = self.id,
				icon = self.icon:GetTexture(), x = x, y = y }
		end
	end)
	return row
end

local function ListPanel(parent, x, w, title, onWheel, topPad)
	local p = W.ColPanel(parent, x, w, title, 0, 0)
	p:EnableMouseWheel(true)
	p:SetScript("OnMouseWheel", onWheel)
	local rows = {}
	local function MakeRow(i)
		local row = ItemRow(p, w - 16)
		row:SetPoint("TOPLEFT", 8, -(topPad or 24) - (i - 1) * 23)
		rows[i] = row
	end
	for i = 1, LIST_ROWS do MakeRow(i) end
	return p, p.titleFs, rows, MakeRow
end

local RowName -- defined below with the name-cache helpers

local function FillItemRow(row, id, right, sub)
	row:SetItem({ id = id, name = id and RowName(id) or nil })
	row.sub:SetText(sub or "")
	row.vel:SetText(right or "")
end

-- shared flat-fill painter for the small toggle buttons (OWNED,
-- SUBTREE) — the button paint needs a bg texture, not a panel
local function PaintFlat(button, color)
	if not button.bg then
		button.bg = button:CreateTexture(nil, "BACKGROUND")
		button.bg:SetAllPoints()
	end
	button.bg:SetColorTexture(GM.RGB(color))
end

local function BuildUI()
	if ui then return end
	ui = { catOff = 0, memOff = 0, treeOff = 0, collapsed = {} }
	local f = GM.Widgets.Window({
		name = "GoblinMindGroupsUI", title = "GROUPS",
		w = WIN_W, h = WIN_H, x = -40, y = 20, level = 100,
		tab = "groups",
		onHide = function() ui.pending, ui.drag = nil, nil end,
	})
	ui.frame = f

	-- ============ surface ============
	local items = CreateFrame("Frame", nil, f)
	items:SetPoint("TOPLEFT", 10, -34)
	items:SetPoint("BOTTOMRIGHT", -10, 30)

	-- col A: group tree + management
	local treeP = W.ColPanel(items, 0, TREE_W, "GROUPS", 0, 0)
	local treeT = treeP.titleFs
	ui.treePanel = treeP
	treeP:EnableMouseWheel(true)
	treeP:SetScript("OnMouseWheel", function(_, d)
		ui.treeOff = math.max(0, ui.treeOff - d * 2)
		GU.RefreshTree()
	end)
	ui.treeRows = {}
	local function MakeTreeRow(i)
		local row = W.RowButton(treeP, { w = TREE_W - 14, h = 18, highlight = true })
		row:SetPoint("TOPLEFT", 6, -22 - (i - 1) * 20)
		row.gmTreeRow = true
		-- real expander (was a decorative ▼ in the row text — it
		-- collapsed nothing and its clicks fell through to the
		-- move-drag handler → "Base Group can't be moved")
		row.collapse = W.Button(row, { w = 14, h = 18, font = GM.FONT,
			size = 10, textColor = "secondary" })
		row.collapse:SetPoint("LEFT", 0, 0)
		row.collapse:SetFrameLevel(row:GetFrameLevel() + 1)
		row.collapse:SetAction(function(self)
			local p = self:GetParent().path
			if not p then return end
			ui.collapsed[p] = not ui.collapsed[p] or nil
			GU.RefreshTree()
		end)
		row.collapse:Hide()
		row.text = GM.MakeFontString(row, GM.FONT, 10, "text")
		row.text:SetPoint("LEFT", 2, 0)
		row.text:SetJustifyH("LEFT")
		row.text:SetWordWrap(false)
		-- resolved auctioning op badge — the whole "which op applies
		-- here" story lives on the row (accent = pinned on this
		-- group, dim = inherited from an ancestor)
		row.op = GM.MakeFontString(row, GM.FONT, 8, "textDim")
		row.op:SetPoint("RIGHT", -4, 0)
		row.op:SetWidth(60)
		row.op:SetJustifyH("RIGHT")
		row.op:SetWordWrap(false)
		row:SetAction(function(self)
			-- a drop resolving on this row shouldn't also select it —
			-- ui.drag is still set when the release's OnClick fires
			if ui.drag
				or (ui.lastDrop and GetTime() - ui.lastDrop < 0.3) then
				return
			end
			ui.editPath = self.path
			GU.Refresh()
		end)
		row:SetScript("OnMouseDown", function(self, btn)
			if btn == "LeftButton" and self.path then
				if self.path == "Base Group" then
					Footer("Base Group can't be moved", true)
					return
				end
				local x, y = GetCursorPosition()
				ui.pending = { kind = "group", path = self.path,
					icon = "Interface\\Icons\\INV_Misc_Gift_02",
					x = x, y = y }
			end
		end)
		GM.Widgets.Tooltip(row, {
			show = function(self)
				if not self.path then return end
				-- every op type's resolved assignment + the group it's
				-- pinned on — "(via X)" marks an inherited resolution
				local lines = { self.path }
				for _, t in ipairs(GM.Groups.OP_TYPES) do
					local n, at = GM.Groups.OpSource(self.path, t)
					if n then
						lines[#lines + 1] = t .. ": " .. n
							.. (at ~= self.path
								and ("  (via " .. at .. ")") or "")
					end
				end
				lines[#lines + 1] = "drag to nest · drop items to assign"
				GM.Widgets.HintShow(self, lines)
			end,
			hide = GM.Widgets.HintHide,
		})
		-- drop an item on a group name → assign it there
		row:SetScript("OnReceiveDrag", function(self)
			local ty, id = GetCursorInfo()
			if ty == "item" and id and self.path then
				GM.Groups.Assign(id, GM.Groups.Ensure(self.path))
				ClearCursor()
				GU.Refresh()
			end
		end)
		ui.treeRows[i] = row
	end
	ui.MakeTreeRow = MakeTreeRow
	for i = 1, TREE_ROWS do MakeTreeRow(i) end
	ui.newBox = W.Edit(treeP, { w = TREE_W - 14, h = 20, mode = "mark",
		raw = true, hint = NEWG_LBL, focusPlaceholder = true, onEscape = GU.Refresh })
	ui.newBox:SetPoint("BOTTOMLEFT", 6, 52)
	local addG = Btn(treeP, "+", 18, 18)
	addG:SetPoint("BOTTOMLEFT", 6, 30)
	addG:SetAction(function()
		local v = strtrim(ui.newBox:GetText() or "")
		if v == "" or v == NEWG_LBL then return end
		local leaf = GM.Groups.Ensure(v)
		ui.editPath = leaf
		ui.newBox:SetText("")
		GU.Refresh()
	end)
	local renG = Btn(treeP, "REN", 32, 18)
	renG:SetPoint("LEFT", addG, "RIGHT", 2, 0)
	renG:SetAction(function()
		local v = strtrim(ui.newBox:GetText() or "")
		if v == "" or v == NEWG_LBL or not ui.editPath then return end
		local _, err = GM.Groups.Rename(ui.editPath, v)
		if err then
			Footer(err, true)
			return
		end
		ui.editPath = v
		ui.newBox:SetText("")
		GU.Refresh()
	end)
	-- wide enough for the armed "SURE?" label — it used to squeeze
	-- into DEL's box and read "S…"
	local delG = Btn(treeP, "DEL", 44, 18)
	ui.delBtn = delG
	delG:SetPoint("LEFT", renG, "RIGHT", 2, 0)
	delG:SetAction(function(self)
		local path = editPath()
		if path == "Base Group" then return end
		if ui.delArm ~= path then
			ui.delArm = path
			self.text:SetText("SURE?")
			return
		end
		ui.delArm = nil
		self.text:SetText("DEL")
		GM.Groups.Delete(path)
		ui.editPath = "Base Group"
		GU.Refresh()
	end)
	Tip(delG, function() return { "Delete group",
		"Removes the group + subgroups; items become ungrouped",
		"Click twice to confirm" } end)
	local protG = Btn(treeP, "PROT", 36, 18)
	protG:SetPoint("LEFT", delG, "RIGHT", 2, 0)
	protG:SetAction(function()
		if not ui.editPath then return end
		local g = GM.Groups.db.groups[ui.editPath]
		if not g then return end
		GM.Groups.SetProtected(ui.editPath, not g.protected)
		GU.RefreshTree()
	end)
	Tip(protG, function() return { "Protect group",
		"Items in this group (or a subgroup) are excluded",
		"from post scans — things that shouldn't be on the",
		"AH. A manual sell/post step still asks once." } end)
	ui.protBtn = protG

	-- col B: members of selected group — also a drop target
	local memP, memT, memRows, memMake = ListPanel(items, TREE_W + 8, 320, "ITEMS IN GROUP",
		function(_, d)
			ui.memOff = math.max(0, ui.memOff - d * 2)
			GU.RefreshMembers()
		end, 48)
	ui.memPanel, ui.memTitle, ui.memRows = memP, memT, memRows
	ui.memMake = memMake
	memT:SetWidth(200) -- clip before it can reach the TOPRIGHT count
	memT:SetWordWrap(false)
	memP:SetScript("OnReceiveDrag", function()
		local ty, id = GetCursorInfo()
		if ty == "item" and id then
			GM.Groups.Assign(id, GM.Groups.Ensure(editPath()))
			ClearCursor()
			GU.Refresh()
		end
	end)
	ui.memHint = GM.MakeFontString(memP, GM.FONT, 8, "secondary")
	ui.memHint:SetPoint("BOTTOMLEFT", 8, 4)
	ui.memHint:SetText("type·op@pinning group · drop items here · x removes")
	-- resolved-ops strip under the title: every type's effective op
	-- + where it's pinned — the "which rules apply here" answer the
	-- tree badge abbreviates (accent = pinned on this group)
	ui.memOps = GM.MakeFontString(memP, GM.FONT, 8, "secondary")
	ui.memOps:SetPoint("TOPLEFT", 8, -24)
	ui.memOps:SetWidth(304)
	ui.memOps:SetHeight(22)
	ui.memOps:SetJustifyH("LEFT")
	ui.memOps:SetWordWrap(true)
	-- SUBTREE toggle: members + every descendant group, each row
	-- tagged with the group it actually lives in
	local sub = W.Button(memP, { w = 62, h = 14, label = "SUBTREE", raw = true,
		fill = "contHigh", selectedFill = "accentDark", selectedColor = "accent",
		paintFill = PaintFlat })
	sub:SetPoint("BOTTOMRIGHT", -6, 4)
	ui.subBtn = sub
	sub:SetAction(function()
		ui.subtree = not ui.subtree
		ui.memCache = nil
		ui.memOff = 0
		sub:SetControlSelected(ui.subtree)
		GU.RefreshMembers()
	end)

	-- col C: catalogue — search + click to assign
	local catP, catT, catRows, catMake = ListPanel(items, TREE_W + 336, 324, "CATALOGUE",
		function(_, d)
			ui.catOff = math.max(0, ui.catOff - d * 2)
			GU.RefreshCatalogue(true)
		end)
	ui.catPanel, ui.catTitle, ui.catRows = catP, catT, catRows
	ui.catMake = catMake
	-- header row is a search row: the count owns TOPRIGHT and the
	-- shown/ungrouped stats live on the bottom hint line — a title
	-- string here collides with both
	catT:SetText("")
	ui.search = W.Edit(catP, { w = 200, h = 20, mode = "mark",
		onEscape = GU.Refresh, markOnChange = false,
		onChange = function(_, user)
			if user then
				ui.catDirty = true
				ui.catOff = 0
				GM.Time.Debounce("gu-catq", 0.15,
					function() GU.RefreshCatalogue() end)
			end
		end })
	ui.search:SetPoint("TOPLEFT", 8, -2)
	ui.search:SetHeight(16)
	ui.catHint = GM.MakeFontString(catP, GM.FONT, 8, "secondary")
	ui.catHint:SetPoint("BOTTOMLEFT", 8, 4)
	ui.catHint:SetText("click adds to selected group")
	-- OWNED toggle: bags-only view vs the full DB catalogue
	local own = W.Button(catP, { w = 54, h = 14, label = "OWNED", raw = true,
		fill = "contHigh", selectedFill = "accentDark", selectedColor = "accent",
		paintFill = PaintFlat })
	own:SetPoint("BOTTOMRIGHT", -6, 4)
	ui.catHint:SetWidth(220)
	ui.catHint:SetJustifyH("LEFT")
	ui.catHint:SetWordWrap(false)
	ui.ownBtn = own
	local function PaintOwn()
		own:SetControlSelected(ui.ownedOnly)
	end
	PaintOwn()
	own:SetAction(function()
		ui.ownedOnly = not ui.ownedOnly
		ui.catDirty = true
		ui.catOff = 0
		PaintOwn()
		GU.RefreshCatalogue()
	end)

	-- ============ drag & drop ============
	-- Pending → armed after a few px of movement so clicks still work;
	-- release resolves the drop target by hit-testing the pane under the
	-- cursor. Items: drop on tree row/member pane = assign, catalogue =
	-- unassign. Groups: drop on tree row = re-nest, catalogue = flatten.
	local proxy = CreateFrame("Frame", nil, f)
	proxy:SetSize(18, 18)
	proxy:SetFrameStrata("TOOLTIP")
	proxy:EnableMouse(false)
	proxy.tex = proxy:CreateTexture(nil, "ARTWORK")
	proxy.tex:SetAllPoints()
	proxy:Hide()

	-- Hit-test the panes geometrically — the client's focus API is gone
	-- (neither GetMouseFocus nor GetMouseFoci exists), but IsMouseOver
	-- is a bounds check and works regardless. Tree rows first: they sit
	-- inside the tree panel, so test the more specific target first.
	-- "treeroot" = the tree panel's empty space; groups dropped there
	-- (or anywhere off a specific row) flatten to top level.
	local function DropTarget()
		for _, row in ipairs(ui.treeRows) do
			if row:IsShown() and row.path and row:IsMouseOver() then
				return "tree", row
			end
		end
		if ui.treePanel:IsMouseOver() then return "treeroot" end
		if ui.memPanel:IsMouseOver() then return "members" end
		if ui.catPanel:IsMouseOver() then return "catalogue" end
	end

	local function ResolveDrop(d)
		local kind, t = DropTarget()
		if not kind then
			Footer("drop missed — no pane under cursor", true)
			return
		end
		local msg, isErr
		if d.kind == "item" then
			if kind == "tree" then
				GM.Groups.Assign(d.id, GM.Groups.Ensure(t.path))
				msg = RowName(d.id) .. " → " .. t.path
			elseif kind == "members" then
				GM.Groups.Assign(d.id, GM.Groups.Ensure(editPath()))
				msg = RowName(d.id) .. " → " .. editPath()
			elseif kind == "catalogue" or kind == "treeroot" then
				GM.Groups.Unassign(d.id)
				msg = RowName(d.id) .. " ungrouped"
			end
			ui.catDirty = true
		elseif d.kind == "group" then
			if kind == "tree" then
				local new, err = GM.Groups.Nest(d.path, t.path)
				msg, isErr = new and (d.path .. " → " .. new) or err, not new
				if new then ui.editPath = new end
			elseif kind ~= "tree" then
				-- anywhere that isn't a specific group row = move to
				-- top level (TSM's "drop on empty space un-nests")
				local new, err = GM.Groups.Nest(d.path, nil)
				msg, isErr = new and (d.path .. " → " .. new) or err, not new
				if new then ui.editPath = new end
			end
		end
		-- Refresh resets the footer to the default — message must land last
		GU.Refresh()
		if msg then Footer(msg, isErr) end
	end

	ui.dragWatch = CreateFrame("Frame", nil, f)
	ui.dragWatch:SetScript("OnUpdate", function()
		local d = ui.pending
		if d then
			local x, y = GetCursorPosition()
			if math.abs(x - d.x) > 6 or math.abs(y - d.y) > 6 then
				ui.drag = d
				ui.pending = nil
				proxy.tex:SetTexture(d.icon
					or "Interface\\Icons\\INV_Misc_QuestionMark")
				proxy:Show()
				Footer(d.kind == "group"
					and ("dragging " .. d.path
						.. " — drop on a group to nest, catalogue to flatten")
					or ("dragging " .. RowName(d.id)
						.. " — drop on a group, member pane, or catalogue"))
			elseif not IsMouseButtonDown(1) then
				ui.pending = nil
			end
			return
		end
		d = ui.drag
		if not d then return end
		if IsMouseButtonDown(1) then
			local x, y = GetCursorPosition()
			local s = UIParent:GetEffectiveScale()
			proxy:ClearAllPoints()
			proxy:SetPoint("CENTER", UIParent, "BOTTOMLEFT",
				x / s, y / s)
			return
		end
		proxy:Hide()
		ui.drag = nil
		ui.lastDrop = GetTime()
		ResolveDrop(d)
	end)

	-- ============ import / export ============
	local function ShowXfer(mode)
		local d = ui.xfer
		if not d then
			d = W.Modal({ name = "GoblinMindXfer",
				w = 560, h = 420, y = 40, border = "outline" })
			d.title = GM.MakeFontString(d, GM.FONT_BOLD, 12, "accent")
			d.title:SetPoint("TOPLEFT", 12, -10)
			local close = W.XBtn(d, 16)
			close:SetPoint("TOPRIGHT", -6, -6)
			close:SetAction(function() W.CloseWindow(d) end)
			local scroll, eb = W.ScrollEdit(d, 524)
			scroll:SetPoint("TOPLEFT", 10, -30)
			scroll:SetPoint("BOTTOMRIGHT", -10, 40)
			eb:SetTextInsets(4, 4, 4, 4)
			eb:SetHeight(340)
			d.eb = eb
			d.status = GM.MakeFontString(d, GM.FONT, 9, "secondary")
			d.status:SetPoint("BOTTOMLEFT", 12, 12)
			d.status:SetWidth(200)
			d.status:SetJustifyH("LEFT")
			d.status:SetWordWrap(false)
			d.ok = Btn(d, "IMPORT", 90, 20)
			d.ok:SetPoint("BOTTOMRIGHT", -10, 8)
			ui.xfer = d
		end
		d.eb:SetText("")
		d.status:SetText(mode == "import"
			and "paste a TSM export, group: list, or item ids — then IMPORT"
			or "Ctrl+A, Ctrl+C — format is TSM-compatible")
		d.title:SetText(mode == "import" and "IMPORT GROUPS"
			or "EXPORT GROUPS")
		d.ok.text:SetText(mode == "import" and "IMPORT" or "CLOSE")
		d.ok:SetAction(function()
			if mode == "export" then d:Hide() return end
			local ok, n = GM.Groups.Import(d.eb:GetText())
			if ok then
				d.status:SetText("imported " .. n .. " items")
				d:Hide()
				ui.catDirty = true
				GU.Refresh()
			else
				d.status:SetText(n or "import failed")
			end
		end)
		if mode == "export" then
			d.eb:SetText(GM.Groups.ExportString())
			d.eb:HighlightText()
		end
		d:Show()
		if mode == "export" then d.eb:SetFocus() d.eb:HighlightText() end
	end

	-- transfer ops get their own bottom row — six buttons never
	-- fitted the 186px column on one line and read "R… D… P…"
	local impG = Btn(treeP, "IMP", 34, 18)
	impG:SetPoint("BOTTOMLEFT", 6, 8)
	impG:SetAction(function() ShowXfer("import") end)
	Tip(impG, function() return { "Import groups",
		"TSM exports, group: lists, or bare item ids",
		"paste → IMPORT" } end)
	local expG = Btn(treeP, "EXP", 34, 18)
	expG:SetPoint("LEFT", impG, "RIGHT", 2, 0)
	expG:SetAction(function() ShowXfer("export") end)
	Tip(expG, function() return { "Export groups",
		"TSM-compatible format — paste straight into TSM",
		"Base Group items export ungrouped" } end)

	ui.footer = GM.MakeFontString(f, GM.FONT, 9, "secondary")
	ui.footer:SetPoint("BOTTOMLEFT", 10, 8)
	ui.footer:SetText(FOOTER_DEFAULT)

	-- ============ GoblinUI managed layout ============
	-- items surface fills the column; footer pins the bottom edge.
	-- pad.top clears the window chrome (title -10 / X -6..-22) — the
	-- old head row provided that clearance; without it the surface
	-- must pad past the header itself. Pane innards keep anchors.
	local u = GM.ui
	if u then
		local root = u:AttachRoot(f, { direction = "column", gap = 4,
			pad = { top = 34, left = 10, right = 10, bottom = 8 } })
		ui.itemsNode = u:Adopt(items)
		root:Add(ui.itemsNode, { width = "fill", height = "fill" })
		root:Add(u:Adopt(ui.footer), { width = "fill", height = 12 })
	end

	-- async names resolve → repaint the visible rows only. Rebuilding
	-- the list here would re-request every uncached name and re-sort
	-- 7k rows on every resolve burst (the flicker/lag loop).
	if GM.OnItemInfoLoaded then
		GM.OnItemInfoLoaded(function()
			if ui and ui.frame:IsShown() then
				GU.RefreshMembers()
				GU.RefreshCatalogue(true)
			end
		end)
	end
end

-- ============ refresh: tree ============

local function TreeList()
	-- flat path sort renders children ABOVE their parent whenever
	-- the parent's name sorts later ("Adventuring Supplies" over
	-- "Base Group") — the tree needs depth-first order: each parent
	-- immediately followed by its alphabetically-sorted subtree
	local counts = {}
	for _, g in ipairs(GM.Groups.List()) do counts[g.path] = g.n end
	local all = GM.Groups.db.groups
	local kidsOf = {}
	for path in pairs(all) do
		local parent = path:match("^(.*)/[^/]+$") or "Base Group"
		if parent ~= path then
			kidsOf[parent] = kidsOf[parent] or {}
			tinsert(kidsOf[parent], path)
		end
	end
	for _, arr in pairs(kidsOf) do table.sort(arr) end
	local out, seen = {}, {}
	local function Visit(path, depth)
		if seen[path] or not all[path] then return end
		seen[path] = true
		out[#out + 1] = { path = path, n = counts[path] or 0,
			depth = depth, leaf = path:match("[^/]+$") or path,
			kids = kidsOf[path] ~= nil }
		for _, c in ipairs(kidsOf[path] or {}) do
			Visit(c, depth + 1)
		end
	end
	Visit("Base Group", 1)
	-- orphan paths (a parent deleted out from under them) surface
	-- as root rows rather than vanishing from the tree entirely
	for _, g in ipairs(GM.Groups.List()) do
		if not seen[g.path] then Visit(g.path, 1) end
	end
	-- collapsed ancestor hides the whole subtree; Base Group's own
	-- row always survives (it's the root even when shut)
	local collapsed = ui and ui.collapsed or {}
	for i = #out, 1, -1 do
		local p = out[i].path
		local hide = p ~= "Base Group" and collapsed["Base Group"]
		local j = p:find("/", 1, true)
		while j and not hide do
			hide = collapsed[p:sub(1, j - 1)] or false
			j = p:find("/", j + 1, true)
		end
		if hide then tremove(out, i) end
	end
	return out
end

-- depth ramp: parents bright, deeper levels progressively dimmer —
-- the indentation + fade is what makes nesting readable at a glance
local TREE_DEPTH_COLOR = { "text", "text", "textDim", "secondary" }

function GU.RefreshTree(vm)
	-- PROT toggle mirrors the selected group's protected flag —
	-- accent when the subtree shields its items from sell/post
	if ui.protBtn then
		local on = vm and vm.protOn
		ui.protBtn.text:SetText(on and "ON" or "PROT")
		ui.protBtn.text:SetTextColor(GM.RGB(on and "accent" or "textDim"))
	end
	local groups = (vm and vm.groups) or TreeList()
	-- bottom strip (newBox + group buttons) reserves ~74px
	local want = W.FitCount(ui.treePanel, 22, 20, TREE_ROWS, 74)
	for i = #ui.treeRows + 1, want do ui.MakeTreeRow(i) end
	local maxOff = math.max(0, #groups - want)
	if ui.treeOff > maxOff then ui.treeOff = maxOff end
	W.ScrollText(ui.treePanel.count, ui.treeOff, want, #groups)
	for i, row in ipairs(ui.treeRows) do
		local g = i <= want and groups[i + ui.treeOff] or nil
		if g then
			row:Show()
			row.path = g.path
			local indent = (g.depth - 1) * 14
			row.collapse:ClearAllPoints()
			row.collapse:SetPoint("LEFT", indent, 0)
			row.collapse:SetShown(g.kids and true or false)
			row.collapse.text:SetText(
				ui.collapsed[g.path] and "▶" or "▼")
			row.text:ClearAllPoints()
			row.text:SetPoint("LEFT", indent + 14, 0)
			local marker = g.depth > 1
				and (GM.CC("secondary") .. "· |r") or ""
			row.text:SetText(marker .. g.leaf
				.. GM.CC("secondary") .. "  " .. g.n .. "|r")
			-- badge takes only the px its op name actually renders —
			-- deep-indented rows keep their name width
			local opName, opAt = GM.Groups.OpSource(g.path, "auctioning")
			row.op:SetText(opName or "")
			row.op:SetTextColor(GM.RGB(
				opAt == g.path and "accent" or "textDim"))
			local bw = opName
				and (row.op.GetStringWidth
					and min(70, math.ceil(row.op:GetStringWidth()) + 2)
					or min(70, #opName * 4)) or 0
			row.op:SetWidth(bw)
			row.text:SetWidth(TREE_W - 14 - indent - 14 - bw - 6)
			row.text:SetTextColor(GM.RGB(
				g.path == ui.editPath and "accent"
					or TREE_DEPTH_COLOR[min(g.depth, #TREE_DEPTH_COLOR)]))
		else
			row:Hide()
		end
	end
end

-- ============ refresh: members ============

-- name tiers ride the shared GM.names cache (Core): CatName is the
-- bulk read — cache-only, never requests (the catalogue iterates
-- every DB item — request-per-miss would loop forever); RowName may
-- request, for the ~15 visible rows. Resolved names pin forever, so
-- the client's own item-cache evictions can't flicker rows back to
-- "item N".
local function CatName(id) return GM.NameOr(id) end

RowName = function(id) return GM.ItemNameOr(id) end

local function MemberList()
	local path = editPath()
	local v = GM.Groups.Version()
	local c = ui.memCache
	if c and c.path == path and c.v == v
		and c.subtree == (ui.subtree and true or false) then
		return c.ids, c.owners
	end
	local ids, owners = {}, {}
	if ui.subtree then
		for _, r in ipairs(GM.Groups.SubtreeItems(path)) do
			ids[#ids + 1] = r.id
			owners[r.id] = r.path
		end
	else
		for id in GM.Groups.IterateItems(path) do
			ids[#ids + 1] = id
			owners[id] = path
		end
		-- Base Group holds every ungrouped item implicitly (TSM root
		-- semantics): shown here but NOT written to the SV — moving
		-- one out means assigning it somewhere via the catalogue
		if path == "Base Group" then
			for _, id in ipairs(GM.Groups.UngroupedIds()) do
				if not owners[id] then ids[#ids + 1] = id end
			end
		end
	end
	sort(ids, function(a, b) return CatName(a) < CatName(b) end)
	ui.memCache = { path = path, v = v, ids = ids,
		owners = owners, subtree = ui.subtree and true or false }
	return ids, owners
end

function GU.RefreshMembers(vm)
	local path = editPath()
	local ids = (vm and vm.ids) or MemberList()
	local owners = (vm and vm.owners) or (ui.memCache and ui.memCache.owners) or {}
	ui.memTitle:SetText(format("%s %s (%d)",
		ui.subtree and "ITEMS UNDER" or "ITEMS IN", path, #ids))
	-- resolved-ops strip: type·name@pinning-group per op type;
	-- accent = pinned on the selected group, dim = inherited
	local chunks = {}
	for _, t in ipairs(GM.Groups.OP_TYPES) do
		local n, at = GM.Groups.OpSource(path, t)
		local localPin = at == path
		chunks[#chunks + 1] = GM.CC(localPin and "accent" or "textDim")
			.. t:sub(1, 3) .. "·" .. (n or "—")
			.. (at and not localPin
				and ("@" .. (GM.Groups.Leaf(at) or "")) or "")
			.. "|r"
	end
	local g = GM.Groups.db.groups[path]
	ui.memOps:SetText(table.concat(chunks, " ")
		.. (g and g.protected and (GM.CC("accent") .. "  PROT|r") or ""))
	-- strip (~24px) + bottom hint line reserve
	local want = W.FitCount(ui.memPanel, 48, 23, LIST_ROWS, 20)
	for i = #ui.memRows + 1, want do ui.memMake(i) end
	local maxOff = math.max(0, #ids - want)
	if ui.memOff > maxOff then ui.memOff = maxOff end
	W.ScrollText(ui.memPanel.count, ui.memOff, want, #ids)
	for i, row in ipairs(ui.memRows) do
		local id = i <= want and ids[i + ui.memOff] or nil
		if id then
			row:Show()
			local ctx = GM.Ctx and GM.Ctx(id)
			local e = ctx and ctx.entry or GM.ItemEntry(id)
			local own = ctx and ctx.stock.total
				or GM.Inventory.Count and GM.Inventory.Count(id).total
				or 0
			local sub = own > 0 and ("own " .. own) or ""
			-- subtree rows tag the group each item actually lives in
			local owner = owners[id]
			if owner and owner ~= path then
				sub = sub .. (sub ~= "" and " · " or "· ")
					.. (GM.Groups.Leaf(owner) or owner)
			end
			FillItemRow(row, id,
				(e and e.p) and GM.Money(e.p) or "", sub)
			-- Base Group members are the ungrouped set — an x there
			-- can't remove them, so it's hidden; catalogue click is
			-- the move path
			local implicit = (owner or path) == "Base Group"
				and not GM.Groups.GroupForItem(id)
			if implicit then
				row.x:Hide()
			else
				row.x:Show()
				row.x:SetAction(function()
					GM.Groups.Unassign(id)
					ui.catDirty = true
					GU.Refresh()
				end)
			end
			row:SetAction(nil)
		else
			row:Hide()
		end
	end
end

-- ============ refresh: catalogue ============

local function CatList()
	if ui.catList and not ui.catDirty
		and ui.catV == GM.Groups.Version() then
		return ui.catList, ui.catUngrouped
	end
	local q = strtrim((ui.search and ui.search:GetText() or "")):lower()
	if q == NEWG_LBL then q = "" end
	local owned = ui.ownedOnly and GM.BagItems() or nil
	local out, ungrouped = {}, 0
	local gidx = GM.Groups.ItemIndex()
	local items = GM.EmittedItems()
	if items then
		for id in pairs(items) do
			if not owned or owned[id] then
				local grp = gidx[id] or gidx[tostring(id)]
				local name = CatName(id)
				if q == "" or name:lower():find(q, 1, true)
					or tostring(id):find(q, 1, true) then
					out[#out + 1] = { id = id, name = name, grp = grp }
					if not grp then ungrouped = ungrouped + 1 end
				end
			end
		end
	end
	sort(out, function(a, b)
		if (a.grp ~= nil) ~= (b.grp ~= nil) then return a.grp == nil end
		return a.name < b.name
	end)
	ui.catList, ui.catUngrouped = out, ungrouped
	ui.catDirty = nil
	ui.catV = GM.Groups.Version()
	return out, ungrouped
end

function GU.RefreshCatalogue(skipRebuild, vm)
	local list, ungrouped
	if skipRebuild and ui.catList then
		list, ungrouped = ui.catList, ui.catUngrouped
	elseif vm and vm.catList then
		list, ungrouped = vm.catList, vm.ungrouped
	else
		list, ungrouped = CatList()
	end
	ui.catHint:SetText(format("%d shown · %d ungrouped · click adds",
		#list, ungrouped))
	local want = W.FitCount(ui.catPanel, 24, 23, LIST_ROWS, 20)
	for i = #ui.catRows + 1, want do ui.catMake(i) end
	local maxOff = math.max(0, #list - want)
	if ui.catOff > maxOff then ui.catOff = maxOff end
	W.ScrollText(ui.catPanel.count, ui.catOff, want, #list)
	for i, row in ipairs(ui.catRows) do
		local e = i <= want and list[i + ui.catOff] or nil
		if e then
			row:Show()
			local ent = GM.ItemEntry(e.id)
			FillItemRow(row, e.id,
				(ent and ent.p) and GM.Money(ent.p) or "",
				e.grp and ("· " .. e.grp) or "")
			row.x:Hide()
			row.name:SetTextColor(GM.NameColor(
				not e.grp and e.id, "textDim"))
			row:SetAction(function()
				if ui.drag
					or (ui.lastDrop and GetTime() - ui.lastDrop < 0.3) then
					return
				end
				-- modified click already handled by FillItemRow's
				-- ModifiedClick hook on mousedown — just swallow the
				-- assign click
				if IsModifiedClick() then return end
				GM.Groups.Assign(e.id, GM.Groups.Ensure(editPath()))
				ui.catDirty = true
				GU.Refresh()
			end)
		else
			row:Hide()
		end
	end
end

-- ============ refresh orchestrator ============

-- view-model for the registry's Data() pass — the tree list, the
-- selected group's protected flag, and the items page's member/
-- catalogue lists. Per-row ItemEntry/Count enrichment stays in
-- the painters on purpose: it runs per VISIBLE row only, and a
-- 700-item catalogue would pay 700 lookups for a 12-row viewport.
-- Lives below MemberList/CatList — both are upvalues
local function Data()
	-- the registry computes Data() before Refresh — apply the same
	-- selection default here or protOn goes nil on first show
	local path = ui.editPath or "Base Group"
	local g = GM.Groups.db.groups[path]
	local vm = {
		groups = TreeList(),
		protOn = g and g.protected,
	}
	vm.ids, vm.owners = MemberList()
	vm.catList, vm.ungrouped = CatList()
	return vm
end

function GU.Refresh(vm)
	if not ui then return end
	ui.editPath = editPath()
	if ui.delArm and ui.delArm ~= ui.editPath then
		ui.delArm = nil
		ui.delBtn.text:SetText("DEL")
	end
	vm = vm or Data()
	if ui.itemsNode then ui.itemsNode:SetVisible(true) end
	GU.RefreshTree(vm)
	GU.RefreshMembers(vm)
	GU.RefreshCatalogue(false, vm)
	ui.footer:SetText(FOOTER_DEFAULT)
end

function GU.Retarget()
	if ui then ui.editPath = nil end
	GU.Refresh()
end

function GU.Show()
	BuildUI()
	ui.frame:Show()
	GU.Refresh()
end

function GU.Hide()
	if ui and ui.frame then ui.frame:Hide() end
end

function GU.Toggle()
	BuildUI()
	if ui.frame:IsShown() then ui.frame:Hide() else GU.Show() end
end


GM.Module.Register({
	id = "groups", label = "GROUPS", short = "GRPS", order = 30,
	hint = "Organize items and assign operations.",
	view = {
		Show = GU.Show, Hide = GU.Hide, Toggle = GU.Toggle,
		Data = Data,
		Refresh = GU.Refresh,
		IsShown = function() return ui and ui.frame and ui.frame:IsShown() end,
	},
	commands = {
		{ "groups", function() GM.View.Toggle("groups") end, true },
	},
})
