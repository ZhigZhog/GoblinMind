local _, GM = ...
local W = GM.Widgets
local L = GM.L or function(s) return s end

-- Crafting queue manager (/goblin crafts). TSM-parity crafting window:
-- left = professions browser · middle = recipe table (profit, can-
-- craft, queue controls) · right = the persistent queue (per-recipe
-- qty, est. profit, missing-mat rollup) and execution-plan actions.
-- Queue persists in GoblinMindCrafting.queue; EMIT builds one
-- aggregated plan (mat buys + craft notes) into the plan window.

GM.CraftingUI = {}
local CU = GM.CraftingUI
local ui
local unpack = unpack or table.unpack

local ROW_H = 18

local Btn = W.ActionBtn
local Tip = W.Tip
local function L(key) return GM.L and GM.L(key) or key end
local function Footer(msg, err) W.Footer(ui.footer, msg, err) end

-- ============ window ============

local WIN_W, WIN_H = 1040, 560
local PROF_W, REC_W = 180, 470
local PROF_ROWS, LIST_ROWS = 16, 21
local QUEUE_DETAIL_ROWS = 9

local EditBox = W.EditBox
local SEARCH_HINT = L("filter recipes…")

local function RecipeQuery()
	local text = ui.search:GetText() or ""
	return text == SEARCH_HINT and "" or text:lower()
end

local ItemInfo = C_Item and C_Item.GetItemInfo or GetItemInfo

-- tree group for a recipe's output item: the fine-grained type
-- (subclass — "Food & Drink", "Parts", "Cloth") when it exists,
-- else the class name; uncached items re-group on GET_ITEM_INFO_
-- RECEIVED, same as names do
local function ItemGroup(id)
	local t = id and ItemInfo and (select(7, ItemInfo(id)))
	if type(t) ~= "string" or t == "" then
		t = id and ItemInfo and (select(6, ItemInfo(id)))
	end
	return (type(t) == "string" and t ~= "") and t or "Miscellaneous"
end

-- PROFIT cell: single-output rows show the signed per-unit number;
-- multi-output recipes price the WHOLE craft — "200×2c +3g 94s" —
-- so ammo-class rows read as what a craft actually nets, not a
-- per-unit sliver. craftProfit = median-yield revenue − per-craft
-- mat bill (computed in Crafting.lua); ranged outputs show the
-- median multiplier.
local function ProfitCell(row)
	local cp = row.craftProfit
	if not cp then return "—" end
	cp = floor(cp + 0.5)
	local est = row.estMade or 1
	if est <= 1 then return GM.Signed(cp) end
	return format("%g×%s %s", est, GM.Money(row.price or 0),
		GM.Signed(cp))
end

local function ListRow(parent, w)
	-- width cap + no-wrap: a long name clips instead of bleeding
	-- into the right-anchored level/count sub (AGENTS header rule) —
	-- 78px reserve covers "186/225 · 39" in MED 8
	return W.TextRow(parent, { interactive = true, w = w, h = ROW_H,
		fill = "contLowest", highlight = true, cols = {
			{ key = "text", left = 6, w = w - 78, align = "LEFT" },
		} })
end

-- shared name prompt for category create/assign flows — the existing
-- categories list under the editbox doubles as the dropdown: click
-- one to reuse it, or type a new name + OK
local function CatPrompt(title, cb)
	if not ui.catBox then
		local p = W.Panel(ui.frame, { fill = "contHigh" })
		p:SetSize(260, 64)
		p:SetPoint("BOTTOMLEFT", 10, 30)
		p:SetFrameStrata("DIALOG")
		p.title = GM.MakeFontString(p, GM.FONT_BOLD, 9, "accent")
		p.title:SetPoint("TOPLEFT", 8, -6)
		p.eb = EditBox(p, 176, "category name…")
		p.eb:SetPoint("TOPLEFT", 10, -22)
		local ok = Btn(p, "OK", 44, 16)
		ok:SetPoint("LEFT", p.eb, "RIGHT", 6, 0)
		local function finish(name)
			if name and name ~= "" and name ~= "category name…" and p.cb then
				p.cb(name)
			end
			p.eb:SetText("")
			p.eb:ClearFocus()
			p:Hide()
		end
		ok:SetAction(function() finish(p.eb:GetText()) end)
		GM.Widgets.BindCommit(p.eb, function() ok:Click() end)
		-- existing categories — dropdown rows under the input
		p.catBtns = {}
		for i = 1, 8 do
			local b = Btn(p, "", 240, 15)
			b:SetPoint("TOPLEFT", 8, -42 - (i - 1) * 16)
			b.text:SetJustifyH("LEFT")
			b:Hide()
			p.catBtns[i] = b
		end
		ui.catBox = p
	end
	local p = ui.catBox
	p.title:SetText(title)
	p.cb = cb
	local cats = GM.Crafting.CatList()
	p:SetHeight(46 + min(#cats, 8) * 16)
	for i, b in ipairs(p.catBtns) do
		local c = cats[i]
		if c then
			b:Show()
			b.text:SetText(c.name .. "  ×" .. c.n)
			local name = c.name
			b:SetAction(function()
				if p.cb then p.cb(name) end
				p.eb:SetText("")
				p.eb:ClearFocus()
				p:Hide()
			end)
		else
			b:Hide()
		end
	end
	p:Show()
	p.eb:SetFocus()
end

-- CraftRecipe only acts on the open tradeskill line, and opening the
-- line is a protected spell cast — when a craft's line isn't open,
-- C.GateButton covers the button with a secure OPEN overlay that casts
-- the profession spell (Crafting.lua — shared with the plan window's
-- exec button). Two clicks: spell cast → TRADE_SKILL_SHOW → the gate
-- clears and the next click runs C.Craft (CraftRecipe needs its own
-- hardware event — nothing may fire it for the user).
local function GateCraft(btn, recipeID, qty, allow)
	return GM.Crafting.GateButton
		and GM.Crafting.GateButton(btn, recipeID, qty, allow)
end

local function BuildUI()
	if ui then return end
	ui = {}
	local f = GM.Widgets.Window({
		name = "GoblinMindCrafts", title = "CRAFTING",
		w = WIN_W, h = WIN_H, tab = "crafting",
		onClose = function() ui.closing = true end,
	})
	ui.frame = f
	-- craftable counts move with the bags — the registry's
	-- def.events wiring coalesces BAG_UPDATE into one repaint
	-- closing our window: if the user asked for the Blizzard frame it
	-- gets its spot back. CloseTradeSkill fires ONLY on a deliberate
	-- close (ui.closing set by the X button / toggle-off) — every other
	-- hide (tab swap via Dashboard, the UISpecialFrames ESC sweep, any
	-- programmatic hide) must keep the session alive: killing it was
	-- the "open sound, close sound, frozen OPEN" bug — the window hid
	-- right after the spell opened the line and took the line with it.
	f:HookScript("OnHide", function()
		-- DefaultFrame() is declared below this scope — inline it.
		-- IsShown can return secret values on protected frames —
		-- read + compare inside one pcall (FramePark convention)
		local pf = ProfessionsFrame or TradeSkillFrame
		-- deliberate close: end the session FIRST — the parked frame's
		-- own close path can then hide it before we touch the parking
		if ui.closing and not ui.wantDefault
			and C_TradeSkillUI and C_TradeSkillUI.CloseTradeSkill then
			pcall(C_TradeSkillUI.CloseTradeSkill)
		end
		-- session close may leave the native frame shown (handler
		-- gaps) — hide it ourselves; safe now that the session is
		-- dead, its OnHide can't kill anything we still need
		if ui.closing and not ui.wantDefault and pf then
			local stillShown = select(2, pcall(function()
				return pf:IsShown() == true end)) == true
			if stillShown then pcall(function() pf:Hide() end) end
		end
		-- restore the native frame only when the user asked for it
		-- (wantDefault), the window is deliberately closing (unpark
		-- the bookkeeping — the frame is hidden by now), or the
		-- parked frame is already hidden (session died elsewhere —
		-- unpark quietly). Tab swaps and other programmatic hides
		-- keep it parked: restoring a still-shown parked frame pops
		-- Blizzard's UI over ours.
		local pfHidden = pf ~= nil and select(2, pcall(function()
			return pf:IsShown() == false end)) == true
		if ui.wantDefault or ui.closing or pfHidden then
			CU.RestoreDefault()
		end
		ui.closing = nil
	end)

	-- toolbar: name filter + recipe toggles
	ui.search = EditBox(f, 150, SEARCH_HINT, function()
		ui.recOff = 0
		CU.Refresh()
	end)
	ui.search:SetPoint("TOPLEFT", 12, -32)
	ui.filters = {}
	local function FilterToggle(text, w, key, anchor, exclusive)
		local b = Btn(f, text, w, 16)
		ui.filters[key] = b
		b:SetPoint("LEFT", anchor, "RIGHT", 8, 0)
		b:SetAction(function()
			ui[key] = not ui[key] or nil
			if exclusive and ui[key] then ui[exclusive] = nil end
			ui.recOff = 0
			CU.Refresh()
		end)
		return b
	end
	local matsOnly = FilterToggle("CRAFTABLE ONLY", 104, "matsOnly",
		ui.search, "canLearn")
	local profitOnly = FilterToggle("PROFITABLE", 84, "profitOnly",
		matsOnly)
	local skillUp = FilterToggle("HAS SKILL UP", 96, "skillUp",
		profitOnly)
	local canLearn = FilterToggle("CAN LEARN", 82, "canLearn",
		skillUp, "matsOnly")
	local blizz = Btn(f, "BLIZZARD UI", 84, 16)
	blizz:SetPoint("LEFT", canLearn, "RIGHT", 8, 0)
	blizz.text:SetTextColor(GM.RGB("secondary"))
	Tip(blizz, function()
		return { "Blizzard default UI",
			"Brings the default professions frame back and hides this",
			"window. The GOBLINMIND button on that frame switches back." }
	end)
	blizz:SetAction(function()
		ui.wantDefault = true
		ui.frame:Hide() -- OnHide → RestoreDefault parks it back on-screen
	end)
	local clearFilters = Btn(f, L("Clear filters"), 110, 16, true)
	ui.clearFilters = clearFilters
	clearFilters:SetPoint("LEFT", blizz, "RIGHT", 8, 0)
	clearFilters:SetAction(function()
		ui.matsOnly, ui.skillUp, ui.canLearn, ui.profitOnly,
			ui.recOff = nil, nil, nil, nil, 0
		ui.search:ClearFocus()
		if ui.search:GetText() ~= SEARCH_HINT then
			ui.search:SetText(SEARCH_HINT) -- OnTextChanged repaints
			ui.search:SetTextColor(GM.RGB("textDim"))
		else
			CU.Refresh()
		end
	end)

	-- left: professions (+ user categories)
	local profP = W.ColPanel(f, 10, PROF_W, "PROFESSIONS")
	ui.profP = profP
	ui.profRows = {}
	function ui.MakeProfRow(i)
		local r = ListRow(profP, PROF_W - 16)
		r:SetPoint("TOPLEFT", 8, -24 - (i - 1) * (ROW_H + 2))
		r:RegisterForClicks("LeftButtonUp", "RightButtonUp")
		r.sub = GM.MakeFontString(r, GM.FONT_MED, 8, "textDim")
		r.sub:SetPoint("RIGHT", -6, 0)
		r.sub:SetWidth(120)
		r.sub:SetJustifyH("RIGHT")
		r.sub:SetWordWrap(false)
		r:Hide()
		ui.profRows[i] = r
	end
	for i = 1, PROF_ROWS do ui.MakeProfRow(i) end
	profP:EnableMouseWheel(true)
	profP:SetScript("OnMouseWheel", function(_, d)
		ui.profOff = math.max(0, (ui.profOff or 0) - d * 4)
		CU.Refresh()
	end)
	-- LEVEL PLAN: the P5 surface — solve the selected profession's
	-- profit path to its cap and preview it in the queue panel
	local planBtn = Btn(profP, "Preview leveling plan", PROF_W - 16, 20)
	planBtn:SetPoint("BOTTOMLEFT", 8, 28)
	planBtn.text:SetWordWrap(true)
	planBtn.text:SetTextColor(GM.RGB("secondary"))
	GM.Widgets.Tip(planBtn, function()
		return { "level plan",
			"solve the cheapest profitable craft path",
			"from your current skill to the rank cap —",
			"preview it here, then queue the steps" }
	end)
	planBtn:SetAction(function()
		local prof = ui.selProf or ui.selCatProf
		if not prof then
			Footer("select a profession first", true) return
		end
		local lv = ui.levels and ui.levels[prof]
		if not (lv and lv.lvl and lv.max and lv.max > lv.lvl) then
			Footer("no skill range to plan — at cap or unknown", true)
			return
		end
		if not (GM.Trade and GM.Trade.LevelPlan) then
			Footer("tradeskill planner unavailable", true) return
		end
		local plan, err = GM.Trade.LevelPlan(prof, lv.lvl, lv.max)
		if not plan then
			Footer("plan failed: " .. tostring(err), true) return
		end
		ui.plan, ui.planProf = plan, prof
		ui.qOff = 0
		ui.planDetails:SetVerticalScroll(0)
		Footer("")
		CU.Refresh()
	end)

	local addCat = Btn(profP, "+ CATEGORY", 92, 16)
	addCat:SetPoint("BOTTOMLEFT", 8, 6)
	addCat.text:SetTextColor(GM.RGB("secondary"))
	addCat:SetAction(function()
		CatPrompt("new category", function(name)
			GM.Crafting.CatCreate(name)
			ui.selCat, ui.selProf, ui.selCatProf, ui.recOff =
				name, nil, nil, 0
			CU.Refresh()
			Footer("category '" .. name .. "' created — CAT+ on a recipe adds it")
		end)
	end)

	-- middle: recipes of the selected profession
	local recP = W.ColPanel(f, 10 + PROF_W + 6, REC_W, "RECIPES")
	ui.recP = recP
	-- column headers riding under the panel title — the tree's
	-- group bands share these columns
	local recHead = {}
	for i, hx in ipairs({ 26, 198, 290, 352 }) do
		local fs = GM.MakeFontString(recP, GM.FONT_BOLD, 9, "secondary")
		fs:SetPoint("TOPLEFT", hx, -22)
		recHead[i] = fs
	end
	recHead[1]:SetText("RECIPE")
	recHead[2]:SetText("PROFIT")
	recHead[3]:SetText("CAN")
	recHead[4]:SetText("SALES/D")
	ui.recHead = recHead
	local fs = GM.MakeFontString(recP, GM.FONT_BOLD, 9, "secondary")
	fs:SetPoint("TOPRIGHT", -8, -22)
	fs:SetText("Q")
	ui.recRows = {}
	function ui.MakeRecRow(i)
		local r = W.RowButton(recP, { w = REC_W - 16, h = ROW_H, fill = "contLowest" })
		r:SetPoint("TOPLEFT", 8, -40 - (i - 1) * (ROW_H + 2))
		r:RegisterForClicks("LeftButtonUp", "RightButtonUp")
		r.skill = GM.MakeFontString(r, GM.FONT_BOLD, 9, "pos")
		r.skill:SetPoint("LEFT", 1, 0)
		r.skill:SetWidth(16)
		r.skill:SetJustifyH("LEFT")
		r.skill:SetWordWrap(false)
		r.skill:SetText("▲")
		r.skill:Hide()
		r.name = GM.MakeFontString(r, GM.FONT, 10, "text")
		r.name:SetPoint("LEFT", 18, 0)
		r.name:SetWidth(168)
		r.name:SetJustifyH("LEFT")
		r.name:SetWordWrap(false)
		r.profit = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.profit:SetPoint("LEFT", 190, 0)
		r.profit:SetWidth(88) -- "200×2c +3g 94s" fits without clipping
		r.profit:SetJustifyH("LEFT")
		r.profit:SetWordWrap(false)
		r.sale = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.sale:SetPoint("LEFT", 344, 0)
		r.sale:SetWidth(52)
		r.sale:SetJustifyH("LEFT")
		r.sale:SetWordWrap(false)
		r.can = GM.MakeFontString(r, GM.FONT_MED, 9, "textDim")
		r.can:SetPoint("LEFT", 282, 0)
		r.can:SetWidth(58) -- clipped so "bags 99 +99" can't reach qbtn
		r.can:SetJustifyH("LEFT")
		r.can:SetWordWrap(false)
		r.qbtn = W.Button(r, { w = 40, h = ROW_H - 2,
			size = 9, textColor = "accent", fill = "contHigh" })
		r.qbtn:SetPoint("RIGHT", -2, 0)
		r.qbtn.text:SetWidth(40)
		r.qbtn.text:SetWordWrap(false)
		-- tip bound ONCE — Refresh assigns r._row per slot; hooking
		-- inside the render loop stacked OnEnter handlers that
		-- captured stale rows (and group headers need nil tips)
		Tip(r, function()
			local row = r._row
			if not row or row.hdr then return nil end
			local lines = { row.name or "recipe",
				row.prof or "" }
			tinsert(lines, format("cost %s → price %s · profit %s",
				row.cost and GM.Money(row.cost) or "?",
				row.price and GM.Money(row.price) or "?",
				row.profit and GM.Signed(row.profit) or "?"))
			if (row.estMade or 1) > 1 then
				tinsert(lines, format("per craft ×%g → %s", row.estMade,
					row.craftProfit
						and GM.Signed(floor(row.craftProfit + 0.5))
						or "?"))
			end
			if row.effProfit ~= row.profit then
				tinsert(lines, format("with owned mats: cost %s · profit %s (%d%% covered)",
					row.effCost and GM.Money(row.effCost) or "?",
					row.effProfit and GM.Signed(row.effProfit) or "?",
					floor((row.coverage or 0) * 100)))
			end
			for _, m in ipairs(row.mats or {}) do
				local have = GM.Crafting.Available(m.id)
				tinsert(lines, format("  %s ×%d  have %d  @%s",
					(GM.QHex(m.id) or "")
						.. (GM.ItemName(m.id) or ("item " .. m.id))
						.. "|r", m.qty, have,
					GM.Money(GM.Crafting.MatPrice(m.id) or 0)))
			end
			return lines
		end)
		r:Hide()
		ui.recRows[i] = r
	end
	-- paging buttons in the panel header + mouse-wheel scrolling —
	-- the bottom pair overlapped the list's last row. Left of the
	-- count zone (TOPRIGHT owns ~100px) so the count can't sit
	-- under the buttons.
	local recUp = Btn(recP, "▲", 22, 14)
	recUp:SetPoint("TOPRIGHT", -124, -4)
	local recDn = Btn(recP, "▼", 22, 14)
	recDn:SetPoint("TOPRIGHT", -100, -4)
	recUp:SetAction(function()
		ui.recOff = math.max(0, (ui.recOff or 0) - (ui.recWant or LIST_ROWS))
		CU.Refresh()
	end)
	recDn:SetAction(function()
		ui.recOff = (ui.recOff or 0) + (ui.recWant or LIST_ROWS)
		CU.Refresh()
	end)
	recP:EnableMouseWheel(true)
	recP:SetScript("OnMouseWheel", function(_, d)
		ui.recOff = math.max(0, (ui.recOff or 0) - d * 4)
		CU.Refresh()
	end)
	ui.recEmpty = GM.MakeFontString(recP, GM.FONT_BOLD, 11, "text")
	ui.recEmpty:SetPoint("TOPLEFT", 10, -44)
	ui.recEmpty:SetWidth(REC_W - 20)
	ui.recEmpty:SetJustifyH("LEFT")
	ui.recEmpty:SetWordWrap(false)
	ui.recEmptyHint = GM.MakeFontString(recP, GM.FONT, 10, "textDim")
	ui.recEmptyHint:SetPoint("TOPLEFT", 10, -62)
	ui.recEmptyHint:SetWidth(REC_W - 20)
	ui.recEmptyHint:SetJustifyH("LEFT")
	ui.recEmptyHint:SetWordWrap(false)
	ui.recEmptyHint:SetText(L("Open a profession window to capture its recipes."))

	-- right: the queue
	local qP = W.ColPanel(f, 10 + PROF_W + 6 + REC_W + 6,
		WIN_W - PROF_W - REC_W - 38, "QUEUE")
	ui.qP = qP
	ui.qRows = {}
	local qw = WIN_W - PROF_W - REC_W - 38 - 16
	for i = 1, 11 do
		local r = W.RowButton(qP, { w = qw, h = ROW_H, fill = "contLowest", highlight = true })
		r:SetPoint("TOPLEFT", 8, -24 - (i - 1) * (ROW_H + 2))
		r.name = GM.MakeFontString(r, GM.FONT, 10, "text")
		r.name:SetPoint("LEFT", 6, 0)
		r.name:SetWidth(130)
		r.name:SetJustifyH("LEFT")
		r.qty = W.Edit(r, { w = 34, h = ROW_H - 4, font = GM.FONT_BOLD,
			textColor = "accent", fill = "contLow", noFocusTint = true,
			nativeInsets = true, nativeText = true,
			onFocus = function(self)
				self:SetText(self._q and tostring(self._q) or "")
				self:HighlightText()
			end,
			onCommit = function(self)
				local n = tonumber((self:GetText():gsub("%D", "")))
				if n and self._id then
					GM.Crafting.QueueSet(self._id, n)
				end
				self:ClearFocus()
				CU.Refresh()
			end,
			onBlur = function(self)
				if self._q then self:SetText("×" .. self._q) end
			end })
		r.qty:SetPoint("LEFT", 138, 0)
		r.name:SetWordWrap(false)
		r.skipped = GM.MakeFontString(r, GM.FONT, 9, "warn")
		r.skipped:SetPoint("RIGHT", -6, 0)
		r.skipped:SetText(L("Skipped"))
		r.skipped:Hide()
		r.qty:SetJustifyH("RIGHT")
		r.qty:EnableMouse(true)
		W.Tip(r.qty, function()
			return { "queued quantity",
				"click · type a number · Enter commits · Esc reverts",
				"0 removes the row · +/- fine-adjust by one" }
		end)
		r.profit = GM.MakeFontString(r, GM.FONT, 9, "textDim")
		r.profit:SetPoint("LEFT", 178, 0)
		r.profit:SetWidth(64)
		r.profit:SetJustifyH("LEFT")
		local function StepBtn(dx, label)
			local b = W.Button(r, { w = 16, h = ROW_H - 2,
				size = 9, textColor = "textDim", fill = "contHigh" })
			b:SetPoint("RIGHT", dx, 0)
			b.text:SetWidth(14)
			b.text:SetWordWrap(false)
			b.text:SetText(label)
			return b
		end
		r.del = StepBtn(-2, "x")
		r.plus = StepBtn(-20, "+")
		r.minus = StepBtn(-38, "-")
		r.craft = StepBtn(-56, "»")
		-- tip bound ONCE — Refresh assigns r._q per row; hooking in
		-- the render loop stacked OnEnter hooks per refresh (Tip uses
		-- HookScript) — the pile-up blew the C stack mid-craft-run
		Tip(r, function()
			local step = r._step
			if step then
				local lines = { (step.name or "recipe")
					.. format("  ×%d", step.qty or 1),
					format("skill %d → %d (%d level%s)",
						step.learnAt or 0, step.toLvl or 0,
						step.skillups or 1,
						(step.skillups or 1) > 1 and "s" or "") }
				if step.unlearned then
					tinsert(lines, GM.CC("warn")
						.. L("Skipped — recipe not learned") .. "|r")
				end
				if step.note then
					tinsert(lines, GM.CC("textDim") .. step.note .. "|r")
				end
				return lines
			end
			local q = r._q
			if not q then return nil end
			local extra = (q.craftableAll or 0) - (q.craftable or 0)
			local short = q.qty - (q.craftable or 0)
			local lines = { q.name or "recipe",
				format("queue ×%d · can craft %d on hand%s%s", q.qty,
					q.craftable or 0,
					extra > 0 and format(" · +%d with bank/alts", extra) or "",
					short > 0 and format(" (%d short)", short) or "") }
			for _, m in ipairs(GM.Crafting.MatSources(r._id, q.qty)) do
				local nm = GM.ItemName(m.id) or ("item " .. m.id)
				if m.fetch > 0 then
					tinsert(lines, format("  fetch %s ×%d (bank/mail/gbank)", nm, m.fetch))
				end
				if m.alt > 0 then
					tinsert(lines, format("  alt has %s ×%d", nm, m.alt))
				end
				if m.buy > 0 then
					tinsert(lines, format("  buy %s ×%d", nm, m.buy))
				end
			end
			if #lines == 2 then tinsert(lines, "all mats on hand") end
			return lines
		end)
		r:Hide()
		ui.qRows[i] = r
	end
	qP:EnableMouseWheel(true)
	qP:SetScript("OnMouseWheel", function(_, d)
		ui.qOff = math.max(0, (ui.qOff or 0) - d * 3)
		CU.Refresh()
	end)

	-- detail pane: the selected recipe — Blizzard's right pane
	-- equivalent (output, reagents with have/need, craft actions)
	local det = W.Panel(qP, { fill = "contLow" })
	det:SetPoint("TOPLEFT", 8, -32 - QUEUE_DETAIL_ROWS * (ROW_H + 2))
	det:SetSize(qw + 8, 192)
	ui.det = det
	ui.detIcon = det:CreateTexture(nil, "ARTWORK")
	ui.detIcon:SetSize(22, 22)
	ui.detIcon:SetPoint("TOPLEFT", 10, -8)
	-- hover → the real item tooltip (textures can't take scripts)
	ui.detIconBtn = W.RowButton(det, { itemField = "itemID" })
	ui.detIconBtn:SetAllPoints(ui.detIcon)
	-- ctrl+click = dress-up preview, shift+click = chat link —
	-- Blizzard's modified-click chain via the shared helper
	ui.detIconBtn:SetAction(function(self)
		if IsModifiedClick() and self.itemID then
			GM.Ops.Click(self.itemID)
		end
	end)
	ui.detName = GM.MakeFontString(det, GM.FONT_BOLD, 10, "text")
	ui.detName:SetPoint("LEFT", ui.detIcon, "RIGHT", 8, 0)
	ui.detName:SetWidth(280)
	ui.detName:SetJustifyH("LEFT")
	ui.detSub = GM.MakeFontString(det, GM.FONT, 9, "textDim")
	ui.detSub:SetPoint("TOPLEFT", ui.detName, "BOTTOMLEFT", 0, -4)
	ui.detSub:SetWidth(qw - 32) -- inside the pane; wraps, never clips
	ui.detSub:SetJustifyH("LEFT")
	ui.detSub:SetWordWrap(true)
	ui.detName:SetWordWrap(false)
	ui.detMats = {}
	for i = 1, 6 do
		local m = {}
		m.icon = det:CreateTexture(nil, "ARTWORK")
		m.icon:SetSize(12, 12)
		m.icon:SetPoint("TOPLEFT", 10, -54 - (i - 1) * 15)
		m.name = GM.MakeFontString(det, GM.FONT, 9, "text")
		m.name:SetPoint("LEFT", m.icon, "RIGHT", 6, 0)
		m.name:SetWidth(200)
		m.name:SetJustifyH("LEFT")
		m.have = GM.MakeFontString(det, GM.FONT_MED, 9, "textDim")
		m.have:SetPoint("TOPRIGHT", det, "TOPRIGHT", -10, -54 - (i - 1) * 15)
		m.have:SetWidth(40)
		m.have:SetJustifyH("LEFT")
		m.have:SetWordWrap(false)
		m.name:SetWordWrap(false)
		-- invisible hover region for the location tooltip — anchored
		-- top+height, NOT top+bottom-right: the latter stretches each
		-- box to the pane's lower edge and swallows clicks meant for
		-- the buttons below
		m.hit = W.RowButton(det, { h = 14 })
		m.hit:SetPoint("TOPLEFT", det, "TOPLEFT", 6, -52 - (i - 1) * 15)
		m.hit:SetPoint("RIGHT", det, "RIGHT", -6, 0)
		m.hit:SetAction(function(self)
			if IsModifiedClick() and self.itemID then
				GM.Ops.Click(self.itemID)
			end
		end)
		-- tip bound ONCE — Refresh assigns m._mat per slot; hooking
		-- inside the render loop stacked OnEnter hooks (Tip uses
		-- HookScript), and a craft-run refresh per cast piled ~65
		-- hooks on this row — the hover chain blew the C stack
		Tip(m.hit, function()
			local mat = m._mat
			if not mat then return nil end
			local have = (mat.ctx or GM.Ctx(mat.id)).bags
			local all = GM.Crafting.Available
				and GM.Crafting.Available(mat.id) or have
			return { GM.ItemName(mat.id) or ("item " .. mat.id),
				format("bags+bank %d · mail/gbank/ah/alts %d · total %d",
					have, all - have, all) }
		end)
		ui.detMats[i] = m
	end
	-- CRAFT ×N: Blizzard's multicraft call — one click, one protected
	-- call, N casts via the full-arg CraftRecipe (verified live).
	ui.craft1 = Btn(det, "CRAFT", 66)
	ui.craft1:SetPoint("BOTTOMLEFT", 8, 8)
	ui.craftHint = GM.MakeFontString(det, GM.FONT, 8, "textDim")
	ui.craftHint:SetPoint("LEFT", ui.craft1, "RIGHT", 8, 0)
	ui.craftHint:SetWidth(136)
	ui.craftHint:SetJustifyH("LEFT")
	ui.craft1:SetAction(function()
		if ui.foreign then return CU.ForeignRequest() end
		if not ui.sel then return end
		local n = GM.Crafting.Craftable(ui.sel)
		if n < 1 then
			Footer("no materials on hand", true)
			return
		end
		local ok, err = GM.Crafting.Craft(ui.sel, n)
		if not ok then Footer(err, true) end
		CU.Refresh()
	end)
	-- objective-tracker toggle, Blizzard's Track Recipe parity —
	-- C_TradeSkillUI.SetRecipeTracked drives the Profession section
	-- in the quest tracker; not hardware-gated
	ui.trackBtn = Btn(det, "TRACK", 52)
	ui.trackBtn:SetPoint("RIGHT", det, "RIGHT", -58, 0)
	ui.trackBtn:SetPoint("BOTTOM", det, "BOTTOM", 0, 8)
	Tip(ui.trackBtn, function()
		return { "Track recipe",
			"Adds this recipe's reagent checklist to the quest",
			"tracker, same as Blizzard's Track Recipe button." }
	end)
	ui.trackBtn:SetAction(function()
		if not ui.sel then return end
		local set = C_TradeSkillUI and C_TradeSkillUI.SetRecipeTracked
		if not set then
			Footer("recipe tracking unsupported on this client", true)
			return
		end
		-- Forever's Usage wants (recipeID, isRecraft) — ask with the
		-- arg first, retry bare for older builds. select(2,pcall) alone
		-- would hand back the error STRING on failure — truthy, reads
		-- as "tracked" — so gate on the pcall flag, not the value.
		local on
		if C_TradeSkillUI.IsRecipeTracked then
			local okq
			okq, on = pcall(C_TradeSkillUI.IsRecipeTracked, ui.sel, false)
			if not okq then
				okq, on = pcall(C_TradeSkillUI.IsRecipeTracked, ui.sel)
			end
			if not okq then on = false end
		end
		local ok = pcall(set, ui.sel, not on, false)
		if not ok then ok = pcall(set, ui.sel, not on) end
		if ok then
			Footer((not on) and "tracking recipe" or "untracked")
		else
			Footer("tracking failed — client refused", true)
		end
		CU.Refresh()
	end)
	ui.catBtn = Btn(det, "+CAT", 44)
	ui.catBtn:SetPoint("BOTTOMRIGHT", -8, 8)
	Tip(ui.catBtn, function()
		return { "Add to category",
			"File this recipe under a custom category (created if new).",
			"Categories list at the bottom of the professions panel —",
			"right-click a category to delete it." }
	end)
	ui.catBtn:SetAction(function()
		if not ui.sel then return end
		local id = ui.sel
		CatPrompt("category for " .. (GoblinMindCrafting.recipes[id]
			and GoblinMindCrafting.recipes[id].name or "recipe"), function(name)
			GM.Crafting.CatAssign(name, id)
			ui.selCat, ui.selProf, ui.recOff = name, nil, 0
			CU.Refresh()
			Footer("added to '" .. name .. "'")
		end)
	end)

	local emit = Btn(qP, "Build execution plan", 175)
	emit:SetPoint("BOTTOMRIGHT", -8, 6)
	GM.Panel(emit, "accent")
	emit.text:SetTextColor(GM.RGB("contLowest"))
	emit:SetAction(function()
		-- pcall: a math/UI error in the emit path must surface in the
		-- footer, not die silently inside the click handler — and the
		-- plan window opens before Refresh so a refresh fault can't
		-- hide an emitted plan
		local ok, res, err = pcall(GM.Crafting.QueueEmit)
		if not ok then
			Footer("emit error: " .. tostring(res), true)
		elseif res then
			GM.PlanQueue.SetHome(false)
			GM.PlanQueue.Show()
			Footer("plan emitted — plan window has the steps")
		else
			Footer(err or "queue is empty", true)
		end
		CU.Refresh()
	end)
	local clear = Btn(qP, "CLEAR", 60)
	emit.text:SetWordWrap(true)
	clear:SetPoint("RIGHT", emit, "LEFT", -6, 0)
	ui.emitBtn, ui.clearBtn = emit, clear
	clear:SetAction(function()
		GM.Crafting.QueueClear()
		CU.Refresh()
		Footer("queue cleared")
	end)
	-- plan mode actions — shown only while a level plan previews
	local qplan = Btn(qP, "Add craftable steps", 175)
	qplan:SetPoint("BOTTOMRIGHT", -8, 6)
	qplan.text:SetWordWrap(true)
	GM.Panel(qplan, "accent")
	qplan.text:SetTextColor(GM.RGB("contLowest"))
	qplan:SetAction(function()
		local plan = ui.plan
		if not plan then return end
		local res, err = GM.Trade.QueuePlan(plan)
		ui.plan, ui.planProf = nil, nil
		if not res then
			Footer("queue failed: " .. tostring(err), true)
		else
			Footer(format(L("Steps added: %d"), res.queued))
		end
		CU.Refresh()
	end)
	-- raw=true: a literal-x dismiss glyph is not display text —
	-- LT on it logs 'unregistered L key' (single chars are
	-- deliberately unextractable, so they can never register)
	local xplan = Btn(qP, "x", 22, nil, true)
	xplan:SetPoint("RIGHT", qplan, "LEFT", -6, 0)
	xplan:SetAction(function()
		ui.plan, ui.planProf = nil, nil
		CU.Refresh()
	end)
	ui.qplanBtn, ui.xplanBtn = qplan, xplan
	qplan:Hide() xplan:Hide()

	ui.qTotals = GM.MakeFontString(qP, GM.FONT, 9, "secondary")
	ui.qTotals:SetPoint("BOTTOMLEFT", 8, 32)
	ui.qTotals:SetPoint("BOTTOMRIGHT", -8, 32)
	ui.qTotals:SetJustifyH("LEFT")
	ui.qTotals:SetWordWrap(true)

	local details = CreateFrame("ScrollFrame", nil, qP, "UIPanelScrollFrameTemplate")
	details:SetPoint("TOPLEFT", 8, -252)
	details:SetPoint("BOTTOMRIGHT", -28, 34)
	GM.Panel(details, "contLow")
	local content = CreateFrame("Frame", nil, details)
	content:SetWidth(qw - 20)
	details:SetScrollChild(content)
	local summary = GM.MakeFontString(content, GM.FONT, 10, "text")
	summary:SetPoint("TOPLEFT", 8, -8)
	summary:SetPoint("TOPRIGHT", -8, -8)
	summary:SetJustifyH("LEFT")
	summary:SetWordWrap(true)
	ui.planDetails, ui.planContent, ui.planSummary = details, content, summary
	details:Hide()

	ui.footer = GM.MakeFontString(f, GM.FONT, 9, "secondary")
	ui.footer:SetPoint("BOTTOMLEFT", 10, 8)
	ui.footer:SetText("▲ = grants skill-ups (orange optimal · yellow medium · green easy · N = multi) · +N queues suggested")

	-- ============ GoblinUI managed layout ============
	-- hand-laid: filter toolbar chained LEFT off the search box at
	-- -32, three ColPanes spanning -52..bottom, footer BOTTOMLEFT.
	-- As a column: the toolbar becomes one left-packed row, the three
	-- panes adopt into a fill row (QUEUE absorbs the slack), footer
	-- pins the bottom edge. Pane innards keep their anchors.
	local u = GM.ui
	if u then
		local root = u:AttachRoot(f, { direction = "column", gap = 6,
			pad = { top = 30, left = 10, right = 10, bottom = 8 } })
		local bar = u:Row(root, { gap = 8 })
		root:Add(bar, { width = "fill", height = 18 })
		bar:Add(u:Adopt(ui.search), { width = 150, height = 18 })
		bar:Add(u:Adopt(matsOnly), { width = 104, height = 16 })
		bar:Add(u:Adopt(profitOnly), { width = 84, height = 16 })
		bar:Add(u:Adopt(skillUp), { width = 96, height = 16 })
		bar:Add(u:Adopt(canLearn), { width = 82, height = 16 })
		bar:Add(u:Adopt(blizz), { width = 84, height = 16 })
		bar:Add(u:Adopt(clearFilters), { width = 110, height = 16 })
		local panes = u:Row(root, { gap = 6 })
		root:Add(panes, { width = "fill", height = "fill" })
		panes:Add(u:Adopt(profP), { width = PROF_W, height = "fill" })
		panes:Add(u:Adopt(recP), { width = REC_W, height = "fill" })
		panes:Add(u:Adopt(qP), { width = "fill", height = "fill" })
		root:Add(u:Adopt(ui.footer), { width = "fill", height = 12 })
	end

	if GM.OnItemInfoLoaded then
		GM.OnItemInfoLoaded(function()
			if ui and ui.frame:IsShown() then CU.Refresh() end
		end)
	end
end

-- ============ refresh ============

-- professions THIS character knows — the recipe DB is account-wide
-- so an alt's tradeskills otherwise masquerade as local. nil when
-- the client can't answer (Forever API gaps) → show all as local.
-- The enumeration lives on the tradeskill registry — same raw-name
-- set + nil contract.
local function MyProfs()
	return GM.Trade and GM.Trade.MyProfs and GM.Trade.MyProfs()
end

-- skill levels for professions THIS character knows, keyed by the
-- display name recipes are tagged with (GetProfessionInfo return 3/4)
local function ProfLevels()
	return GM.Trade and GM.Trade.ProfLevels
		and GM.Trade.ProfLevels()
end

local function ProfList()
	-- distinct professions with recipe counts, "ALL" first — C.Prof
	-- resolves via the recipe's category root, which also heals stored
	-- mistags as it reads
	local counts, toons, total = {}, {}, 0
	for id, r in pairs(GoblinMindCrafting
			and GoblinMindCrafting.recipes or {}) do
		local p = GM.Crafting.Prof(id)
		counts[p] = (counts[p] or 0) + 1
		total = total + 1
		local t = type(r) == "table" and r.toon
		if t then
			toons[p] = toons[p] or {}
			toons[p][t] = true
		end
	end
	local mine = MyProfs()
	local out = { { prof = nil, label = "ALL", n = total } }
	for p, n in pairs(counts) do
		-- alt-profession recipes stay browsable (account planning)
		-- but sorted after the char's own and marked — with the
		-- owning toon's name whenever the scan stamped one
		local alt = mine and not mine[p]
		local tag
		if alt then
			local ts = toons[p]
			local who = ts and next(ts)
			if who and not next(ts, who) then
				tag = GM.CC("textDim") .. " · "
					.. (GM.NameColored and GM.NameColored(who) or who)
					.. "|r"
			elseif who then
				local n2 = 0
				for _ in pairs(ts) do n2 = n2 + 1 end
				tag = GM.CC("textDim") .. " · " .. n2 .. " toons|r"
			else
				tag = GM.CC("textDim") .. " · alt|r"
			end
		end
		tinsert(out, { prof = p, n = n, alt = alt,
			label = p .. (tag or "") })
	end
	sort(out, function(a, b)
		if a.prof == nil then return true end
		if b.prof == nil then return false end
		if (a.alt or false) ~= (b.alt or false) then return not a.alt end
		return a.label < b.label
	end)
	-- user categories ride under the professions, TSM-group style
	local cats = GM.Crafting.CatList and GM.Crafting.CatList() or {}
	if #cats > 0 then
		tinsert(out, { hdr = true, label = "CATEGORIES" })
		for _, c in ipairs(cats) do
			tinsert(out, { cat = c.name, label = c.name, n = c.n })
		end
	end
	return out
end

-- foreign (linked/NPC) session rows: the live tradeskill list is
-- the OTHER player's — our recipe DB can't model it, so the view
-- reads the session APIs directly. Prices reuse W.Suggest's math
-- (mats value + market anchor); controls become REQUEST, not CRAFT.
local function ForeignRows()
	local out = {}
	if not (C_TradeSkillUI and C_TradeSkillUI.GetFilteredRecipeIDs
			and C_TradeSkillUI.GetRecipeInfo) then return out end
	local ok, ids = pcall(C_TradeSkillUI.GetFilteredRecipeIDs)
	if not (ok and type(ids) == "table") then return out end
	for _, id in ipairs(ids) do
		local info = C_TradeSkillUI.GetRecipeInfo(id)
		local sc = C_TradeSkillUI.GetRecipeSchematic
			and select(2, pcall(C_TradeSkillUI.GetRecipeSchematic,
				id, false))
		if info and info.name then
			local itemID = sc and sc.outputItemID
			local mats, mlist = 0, {}
			for _, slot in ipairs(
					sc and sc.reagentSlotSchematics or {}) do
				local rr = slot.reagents and slot.reagents[1]
				if rr and rr.itemID and slot.quantityRequired then
					mlist[#mlist + 1] = { id = rr.itemID,
						qty = slot.quantityRequired }
					mats = mats + ((GM.Price("dbmarket", rr.itemID)
						or (GM.ItemEntry(rr.itemID) or {}).mb or 0)
						* slot.quantityRequired)
				end
			end
			local market = itemID and (GM.Price("dbmarket", itemID)
				or (GM.ItemEntry(itemID) or {}).mb)
			local price
			if market and market > 0 then
				price = math.floor(math.max(market * 0.97,
					mats * 1.15) + 0.5)
			elseif mats > 0 then
				price = math.floor(mats * 1.25 + 0.5)
			end
			out[#out + 1] = { recipeID = id, name = info.name,
				itemID = itemID, mats = mlist, price = price,
				cost = mats > 0 and mats or nil, foreign = true }
		end
	end
	sort(out, function(a, b) return (a.name or "") < (b.name or "") end)
	return out
end

local function RecipeRows(recipes)
	local out = {}
	local queue = GoblinMindCrafting.queue or {}
	local q = RecipeQuery()
	for _, row in ipairs(recipes) do
		local inSel = ui.selCat and GM.Crafting.CatHas(ui.selCat, row.recipeID)
			or (not ui.selCat and (not ui.selProf
				or GM.Crafting.Prof(row.recipeID) == ui.selProf))
		-- HAS SKILL UP: relativeDifficulty is authoritative — on this
		-- client numSkillUps is the recipe's DESIGNED ups (a trivial
		-- grey recipe still reports 1), so nup only counts when diff
		-- is absent. Rows with neither signal stay visible — hiding a
		-- real skill-up is worse than showing an extra recipe.
		local skillUp
		if row.diff then skillUp = row.diff <= 2
		elseif row.nup then skillUp = row.nup > 0
		else skillUp = true end
		if inSel
			-- spoiler-free mode (options page / settings): unlearned
			-- recipes drop out of the list entirely
			and not (GM.Model.Pref("hideUnlearned") and row.unlearned)
			and (not ui.matsOnly
				or (not row.unlearned and (row.craftable or 0) > 0))
			-- the SHOPPING · CRAFT list's actionable definition:
			-- positive effective profit AND mats on hand
			and (not ui.profitOnly
				or (not row.unlearned
					and (row.effProfit or row.profit or 0) > 0
					and (row.craftable or 0) > 0))
			and (not ui.canLearn or row.unlearned)
			and (not ui.skillUp or skillUp)
			and (q == "" or (row.name or ""):lower():find(q, 1, true)) then
			if row.unlearned then
				-- "in our level range" = required skill at/below current,
				-- or — when the client won't give req — not trivial-grey.
				-- Unknown-both rows still list: an unlearned recipe IS
				-- learnable info; hiding it helps nobody.
				local lv = ui.levels and row.prof
					and ui.levels[row.prof]
				local specID, _, specKnown
				if GM.Trade and GM.Trade.SpecReq then
					specID, _, specKnown = GM.Trade.SpecReq(row.recipeID)
				end
				local qName, qDone
				if GM.Trade and GM.Trade.QuestReq then
					qName, qDone = GM.Trade.QuestReq(row.recipeID)
				end
				if (not ui.canLearn
						or ((not specID or specKnown == true)
							and (not qName or qDone == true)))
					and ((row.req and (not lv or row.req <= lv.lvl))
						or (not row.req
							and (not row.diff or row.diff <= 2))) then
					out[#out + 1] = row
				end
			else
				row.queued = queue[row.recipeID] or 0
				out[#out + 1] = row
			end
		end
	end
	return out
end

-- filtered recipes → collapsible class tree (vendor-window style):
-- one header per output item type, A-Z, recipe order preserved
-- inside each group. The scroll/paging list is the flattened array
local function RecDisplay(recipes)
	local groups, order = {}, {}
	for _, r in ipairs(RecipeRows(recipes)) do
		local c = r.grp or ItemGroup(r.itemID)
		r.grp = c
		local g = groups[c]
		if not g then
			g = { n = 0 }
			groups[c] = g
			order[#order + 1] = c
		end
		g.n = g.n + 1
		g[#g + 1] = r
	end
	sort(order)
	local disp, n = {}, 0
	local col = ui.recCollapsed or {}
	for _, c in ipairs(order) do
		local g = groups[c]
		disp[#disp + 1] = { hdr = true, cls = c, n = g.n,
			closed = col[c] }
		n = n + g.n
		if not col[c] then
			for _, r in ipairs(g) do disp[#disp + 1] = r end
		end
	end
	return disp, n
end

local DIFF_NAMES = { "optimal", "medium", "easy", "trivial" }

-- view-model for the registry's Data() pass — professions/levels,
-- the collapse-aware recipe tree, and the queue list. ui.levels is
-- assigned in Refresh — a view-side cache the detail pane reads
local function Data()
	if ui.foreign then
		local disp = ForeignRows()
		return {
			profs = { { hdr = true,
				label = (ui.foreignChar and (ui.foreignChar .. " — ") or "")
					.. (ui.foreignProf or "linked tradeskill") } },
			levels = nil, disp = disp, nItems = #disp, qs = {},
		}
	end
	local recipes = GM.Crafting.List()
	local disp, nItems = RecDisplay(recipes)
	return {
		profs = ProfList(),
		levels = ProfLevels(),
		disp = disp, nItems = nItems, hasCaptured = #recipes > 0,
		qs = GM.Crafting.QueueList(),
	}
end

local function PaintPlanSummary(plan, skipped)
	local tt = plan.totals or {}
	local lines = {
		GM.CC("secondary") .. format(L("%s · %d crafts"),
			ui.planProf, tt.crafts or 0) .. "|r",
		format(L("Cost %s · Revenue %s"),
			GM.Money(tt.cost or 0), GM.Money(tt.revenue or 0)),
		format(L("Estimated profit: %s"), GM.Signed(tt.profit or 0)),
		"",
		GM.CC(skipped > 0 and "warn" or "text")
			.. format(L("Steps skipped (unlearned): %d"), skipped) .. "|r",
	}
	local shortfalls = GM.Trade.PlanShortfalls(plan)
	tinsert(lines, GM.CC("secondary")
		.. format(L("Material shortfalls for the full plan: %d"), #shortfalls) .. "|r")
	for _, m in ipairs(shortfalls) do
		local name = GM.ItemName(m.itemID) or ("item " .. m.itemID)
		tinsert(lines, m.src == "farm" and format(L("×%d %s (farm)"), m.qty, name)
			or format("×%d %s", m.qty, name))
	end
	if plan.honest then
		tinsert(lines, "")
		tinsert(lines, GM.CC("warn") .. plan.honest .. "|r")
	end
	local sug = plan.suggest and plan.suggest[1]
	if sug then
		tinsert(lines, format(L("Better if learned: %s (%s)"),
			sug.name or "?", sug.srcTxt or "world"))
	end
	ui.planSummary:SetText(table.concat(lines, "\n"))
	ui.planContent:SetHeight(ui.planSummary:GetStringHeight() + 16)
end

function CU.Refresh(vm)
	CU._refreshes = (CU._refreshes or 0) + 1
	if not ui then return end
	vm = vm or Data()
	for key, b in pairs(ui.filters) do
		b.text:SetTextColor(GM.RGB(ui[key] and "accent" or "textDim"))
	end
	ui.clearFilters:SetShown(not ui.foreign
		and (ui.matsOnly or ui.skillUp or ui.canLearn or ui.profitOnly
			or RecipeQuery() ~= ""))

	-- professions + categories (scrolled)
	local profs = vm.profs
	ui.levels = vm.levels
	-- the level-plan button strip reserves the pane bottom
	local profWant = W.FitCount(ui.profP, 24, ROW_H + 2, PROF_ROWS, 52)
	for i = #ui.profRows + 1, profWant do ui.MakeProfRow(i) end
	ui.profOff = math.min(ui.profOff or 0,
		math.max(0, #profs - profWant))
	W.ScrollText(ui.profP.count, ui.profOff, profWant, #profs)
	for i, r in ipairs(ui.profRows) do
		local p = i <= profWant
			and profs[(ui.profOff or 0) + i] or nil
		if p and p.hdr then
			r:Show()
			r._gmBg:SetColorTexture(GM.RGB("contLowest"))
			r.text:SetText(p.label)
			r.text:SetTextColor(GM.RGB("textDim"))
			r.sub:SetText("")
			r:SetAction(nil)
		elseif p then
			r:Show()
			local sel = p.cat and ui.selCat == p.cat
				or (not p.cat and not ui.selCat
					and (p.prof or false) == (ui.selProf or false))
			r._gmBg:SetColorTexture(GM.RGB(sel and "contHighest" or "contLowest"))
			r.text:SetText(p.label)
			r.text:SetTextColor(GM.RGB(p.cat
				and (sel and "accent" or "warn")
				or (p.alt and not sel and "textDim")
				or (sel and "accent" or "text")))
			local lv = ui.levels and p.prof and ui.levels[p.prof]
			r.sub:SetText(lv and lv.lvl
				and ((lv.max and lv.max > 0
					and (lv.lvl .. "/" .. lv.max) or lv.lvl)
					.. " · " .. p.n)
				or p.n)
			local key, cat = p.prof, p.cat
			r:SetAction(function(_, btn)
				if cat and btn == "RightButton" then
					GM.Crafting.CatDelete(cat)
					if ui.selCat == cat then
						ui.selCat, ui.selCatProf = nil, nil
					end
					Footer("category '" .. cat .. "' deleted")
				elseif cat then
					ui.selCat, ui.selProf, ui.selCatProf = cat, nil, key
				else
					ui.selProf, ui.selCat, ui.selCatProf = key, nil, nil
				end
				ui.recOff = 0
				CU.Refresh()
			end)
		else
			r:Hide()
		end
	end

	-- recipes → collapsible item-type tree
	local disp, nItems = vm.disp, vm.nItems
	local recWant = W.FitCount(ui.recP, 40, ROW_H + 2, LIST_ROWS)
	ui.recWant = recWant
	for i = #ui.recRows + 1, recWant do ui.MakeRecRow(i) end
	ui.recOff = math.min(ui.recOff or 0,
		math.max(0, #disp - recWant))
	W.ScrollText(ui.recP.count, ui.recOff, recWant, #disp)
	local noneCaptured = not ui.foreign and not vm.hasCaptured
	if nItems == 0 then
		ui.recEmpty:SetText(noneCaptured and L("No recipes captured")
			or L("No matching recipes"))
	end
	ui.recEmpty:SetShown(nItems == 0)
	ui.recEmptyHint:SetShown(nItems == 0 and noneCaptured)
	-- keep a live selection — the detail pane needs one (skip headers)
	if not (ui.sel and GoblinMindCrafting.recipes[ui.sel]) then
		ui.sel = nil
		for _, e in ipairs(disp) do
			if not e.hdr then ui.sel = e.recipeID break end
		end
	end
	for i, r in ipairs(ui.recRows) do
		local row = i <= recWant and disp[ui.recOff + i] or nil
		if row and row.hdr then
			-- group band: click collapses/expands the item-type group
			r:Show()
			r._row = row
			r._gmBg:SetColorTexture(GM.RGB("contHigh"))
			r.skill:Hide()
			r.name:ClearAllPoints()
			r.name:SetPoint("LEFT", 6, 0)
			r.name:SetWidth(300)
			r.name:SetText((row.closed and "▶ " or "▼ ") .. row.cls
				.. GM.CC("secondary") .. "  ×" .. row.n .. "|r")
			r.name:SetTextColor(GM.RGB("accent"))
			r.profit:SetText("")
			r.sale:SetText("")
			r.can:SetText("")
			r.qbtn:Hide()
			local cls = row.cls
			r:SetAction(function()
				ui.recCollapsed = ui.recCollapsed or {}
				ui.recCollapsed[cls] = not ui.recCollapsed[cls] or nil
				CU.Refresh()
			end)
		elseif row then
			r:Show()
			r._row = row
			local isSel = row.recipeID == ui.sel
			r._gmBg:SetColorTexture(GM.RGB(isSel and "contHigh" or "contLowest"))
			r.name:ClearAllPoints()
			r.name:SetPoint("LEFT", 18, 0)
			r.name:SetWidth(168)
			-- verdict color: can-craft accent, profitable green, loss red —
			-- on EFFECTIVE profit (mats you already own don't count as cost)
			local ep = row.effProfit or row.profit
			local nc = ep and (ep > 0
				and ((row.craftable or 0) > 0 and "accent" or "pos") or "err")
				or "textDim"
			if row.foreign then
				-- linked-session row: name + suggested price — the
				-- detail pane carries the REQUEST action
				r.name:SetText(row.name or ("recipe " .. row.recipeID))
				r.name:SetTextColor(GM.NameColor(row.itemID, "text"))
				r.skill:Hide()
				r.profit:SetText(row.price and GM.Money(row.price) or "—")
				r.profit:SetTextColor(GM.RGB(
					row.price and "pos" or "textDim"))
				r.sale:SetText("")
				r.can:SetText("")
				r.qbtn:Hide()
			elseif row.unlearned then
				-- missing recipe: ghosted name, "req N" instead of bags,
				-- no queue button — clicking selects it and the detail
				-- pane explains where it comes from
				r.name:SetText("◇ " .. (row.name
					or ("recipe " .. row.recipeID)))
				r.name:SetTextColor(GM.RGB("textDim"))
				r.skill:Hide()
				r.profit:SetText(ProfitCell(row))
				r.profit:SetTextColor(GM.RGB("textDim"))
				local vel = row.itemID
					and GM.Price("dbregionsalerate", row.itemID)
				r.sale:SetText(GM.VelRate(vel)
					and (GM.VelRate(vel) .. "/d") or "—")
				r.can:SetText(row.req and ("req " .. row.req) or "learn")
				r.qbtn:Hide()
			else
				r.qbtn:Show()
				r.name:SetText(row.name or ("recipe " .. row.recipeID))
				-- skill-ups: TradeskillRelativeDifficulty 0-2 grants
				-- (optimal/medium/easy), 3 = trivial is grayed out;
				-- optimal recipes may award >1 (numSkillUps)
				if row.diff and row.diff < 3 then
					r.skill:SetText("▲" .. ((row.nup or 1) > 1
						and row.nup or ""))
					r.skill:Show()
					r.skill:SetTextColor(GM.RGB(
						row.diff == 0 and "warn"
						or row.diff == 1 and "accent" or "pos"))
				else
					r.skill:Hide()
				end
				r.name:SetTextColor(GM.NameColor(row.itemID, nc))
				-- GM.Signed: +pos/-err colored, abs — GM.Money(-x) renders
				-- garbage through the floored-modulo math
				r.profit:SetText(ProfitCell(row))
				r.profit:SetTextColor(GM.RGB("textDim"))
				-- sale volume: ledger feed's units/day for the product
				local vel = row.itemID
					and GM.Price("dbregionsalerate", row.itemID)
				r.sale:SetText(GM.VelRate(vel)
					and (GM.VelRate(vel) .. "/d") or "—")
				-- on-hand vs raid-everything: bags 2 +5 = 2 craftable now,
				-- +5 more's worth fetchable from bank/alts
				local extra = (row.craftableAll or 0) - (row.craftable or 0)
				r.can:SetText("bags " .. (row.craftable or 0)
					.. (extra > 0 and " +" .. extra or ""))
				-- +N queues the suggested amount; ×N shows it's queued.
				-- a 0-suggest row (over-stocked vs sell-through, or
				-- mats the purse can't cover) greys the button — the
				-- click still queues 1 as an explicit override
				if row.queued > 0 then
					r.qbtn.text:SetText("×" .. row.queued)
					r.qbtn.text:SetTextColor(GM.RGB("warn"))
				elseif (row.suggest or 0) > 0 then
					r.qbtn.text:SetText("+" .. row.suggest)
					r.qbtn.text:SetTextColor(GM.RGB("accent"))
				else
					r.qbtn.text:SetText("—")
					r.qbtn.text:SetTextColor(GM.RGB("textDim"))
				end
				local id2, sug = row.recipeID, row.suggest
				r.qbtn:SetAction(function()
					GM.Crafting.QueueAdd(id2, max(1, sug or 1))
					CU.Refresh()
				end)
			end
			local id = row.recipeID
			r:SetAction(function(_, btn)
				-- right-click in a category view pulls the recipe out
				if IsModifiedClick() and row.itemID then
					GM.Ops.Click(row.itemID)
				elseif btn == "RightButton" and ui.selCat
					and not row.unlearned then
					GM.Crafting.CatUnassign(ui.selCat, id)
					Footer("removed from '" .. ui.selCat .. "'")
				else
					ui.sel = id
					-- foreign rows aren't in our recipe DB — the
					-- detail pane reads the row itself
					ui.selRow = row.foreign and row or nil
				end
				CU.Refresh()
			end)
		else
			r:Hide()
			r._row = nil
		end
	end

	-- queue
	local qs = vm.qs
	local matsN = 0
	for _ in pairs(GM.Crafting.QueueMissing()) do matsN = matsN + 1 end

	local plan = not ui.foreign and ui.plan or nil
	local dr = ui.sel and GoblinMindCrafting.recipes
		and GoblinMindCrafting.recipes[ui.sel]
	local hasDetail = (ui.foreign and ui.selRow) or (not ui.foreign and dr)
	local queueRows = hasDetail and QUEUE_DETAIL_ROWS or #ui.qRows
	ui.qP.titleFs:SetText(plan and L("LEVEL PLAN PREVIEW") or L("QUEUE"))
	ui.planDetails:SetShown(plan ~= nil)
	ui.qTotals:SetShown(plan == nil)
	if ui.qplanBtn then
		ui.qplanBtn:SetShown(plan ~= nil)
		ui.xplanBtn:SetShown(plan ~= nil)
	end
	if ui.emitBtn then
		ui.emitBtn:SetShown(plan == nil)
		ui.clearBtn:SetShown(plan == nil)
	end
	if plan then
		local steps = plan.steps or {}
		local skipped = 0
		for _, st in ipairs(steps) do
			if st.unlearned then skipped = skipped + 1 end
		end
		ui.qOff = math.min(ui.qOff or 0,
			math.max(0, #steps - #ui.qRows))
		W.ScrollText(ui.qP.count, ui.qOff, #ui.qRows, #steps)
		for i, r in ipairs(ui.qRows) do
			local st = steps[(ui.qOff or 0) + i]
			r._step = st
			if st then
				r:Show()
				r._q, r._id = nil, nil
				r.name:SetText((st.name or "?"))
				r.name:SetTextColor(GM.RGB(
					st.unlearned and "warn" or "text"))
				r.qty._q, r.qty._id = nil, nil
				if r.qty:HasFocus() then r.qty:ClearFocus() end
				r.qty:EnableMouse(false)
				r.qty:SetText("×" .. (st.qty or 1))
				r.skipped:SetShown(not not st.unlearned)
				r.profit:SetText(format("%d→%d",
					(st.learnAt or 0), (st.toLvl or 0)))
				r.profit:SetTextColor(GM.RGB("textDim"))
				r.plus:Hide() r.minus:Hide()
				r.del:Hide() r.craft:Hide()
				r:SetAction(nil)
			else
				r._q, r._id = nil, nil
				r:Hide()
			end
		end
		PaintPlanSummary(plan, skipped)
	else
		ui.qOff = math.min(ui.qOff or 0, math.max(0, #qs - queueRows))
		W.ScrollText(ui.qP.count, ui.qOff, queueRows, #qs)
	end
	for i, r in ipairs(ui.qRows) do
		if plan then break end
		r._step = nil
		r.skipped:Hide()
		local q = i <= queueRows and qs[(ui.qOff or 0) + i]
		local id = q and q.recipeID or nil
		if r.qty._id ~= id and r.qty:HasFocus() then
			r.qty:ClearFocus()
		end
		if q then
			r:Show()
			r._q, r._id = q, q.recipeID -- the creation-time tip reads these
			r.name:SetText((q.name or "?") )
			r.name:SetTextColor(GM.NameColor(q.itemID))
			r.qty._id, r.qty._q = id, q.qty
			r.qty:EnableMouse(true)
			if not r.qty:HasFocus() then r.qty:SetText("×" .. q.qty) end
			local p = q.craftProfit and q.craftProfit * q.qty
			r.profit:SetText(p and GM.Signed(p) or "—")
			r.profit:SetTextColor(GM.RGB("textDim"))
			r.plus:Show() r.minus:Show() r.del:Show() r.craft:Show()
			r.plus:SetAction(function()
				GM.Crafting.QueueAdd(id, 1) CU.Refresh()
			end)
			r.minus:SetAction(function()
				GM.Crafting.QueueAdd(id, -1) CU.Refresh()
			end)
			r.del:SetAction(function()
				GM.Crafting.QueueSet(id, 0) CU.Refresh()
			end)
			-- » = craft the queued amount in one call — Blizzard's
			-- multicraft path (full-arg CraftRecipe, verified live).
			-- closed line → the secure OPEN overlay takes the click
			-- (only when there's something to make — missing mats
			-- should still reach the footer)
			GateCraft(r.craft, id, q.qty, (q.craftable or 0) > 0)
			r.craft.text:SetTextColor(GM.RGB(
				(q.craftable or 0) > 0 and "accent" or "textDim"))
			r.craft:SetAction(function()
				if (q.craftable or 0) < 1 then
					Footer("no materials on hand", true)
					return
				end
				local ok, err = GM.Crafting.Craft(id, q.qty)
				if not ok then Footer(err, true) end
				CU.Refresh()
			end)
			r:SetAction(function()
				if IsModifiedClick() and q.itemID then
					GM.Ops.Click(q.itemID)
				else
					ui.sel = id
				end
				CU.Refresh()
			end)
		else
			r._q, r._id = nil, nil
			r.qty._id, r.qty._q = nil, nil
			r:Hide()
		end
	end
	-- bottom line leads with the active profession's skill so the cap
	-- is visible without the Blizzard pane — context order: selected
	-- recipe's prof > tree prof > category's parent prof
	local prof = (ui.sel and GM.Crafting.Prof(ui.sel))
		or ui.selProf or ui.selCatProf
	local skill
	local lv = prof and ui.levels and ui.levels[prof]
	if lv and lv.lvl and lv.max and lv.max > 0 then
		skill = lv.lvl >= lv.max and format(
				"%s %d/%d — %sat cap — train next rank|r",
				prof, lv.lvl, lv.max, GM.CC("warn"))
			or format("%s %d/%d", prof, lv.lvl, lv.max)
	end
	if not plan then
		local totCost, totProfit = 0, 0
		for _, q in ipairs(qs) do
			totCost = totCost + (q.craftCost or 0) * q.qty
			totProfit = totProfit + (q.craftProfit or 0) * q.qty
		end
		ui.qTotals:SetText((skill and (skill .. "  ·  ") or "") .. (#qs > 0
			and format("%d recipes · cost %s · est %s · %d mats short",
				#qs, GM.Money(totCost), GM.Money(totProfit), matsN)
			or "queue empty — +N on a recipe adds it"))
	end

	-- selected-recipe detail — Blizzard's right pane
	if plan then
		ui.det:Hide()
	elseif ui.foreign then
		-- linked session: read-only detail + a REQUEST button that
		-- mail-writs the crafter (the link poster, via ItemInput's
		-- ring). recipeID here isn't ours — selRow carries the row.
		local r = ui.selRow
		if r then
			ui.det:Show()
			ui.detIcon:SetTexture(GM.ItemIcon(r.itemID) or 134400)
			ui.detIconBtn.itemID = r.itemID
			ui.detName:SetText(GM.ItemName(r.itemID) or r.name or "?")
			ui.detName:SetTextColor(GM.NameColor(r.itemID))
			ui.trackBtn:Hide()
			ui.catBtn:Hide()
			ui.craft1:Show()
			ui.craft1.text:SetText("REQUEST")
			ui.craft1.text:SetTextColor(GM.RGB("contLowest"))
			ui.craft1._gmBg:SetColorTexture(GM.RGB(
				ui.foreignChar and "accent" or "contHigh"))
			ui.craft1:SetWidth(max(66,
				(ui.craft1.text:GetStringWidth() or 0) + 18))
			ui.detSub:SetText((ui.foreignChar
					and ("from " .. (GM.NameColored
						and GM.NameColored(ui.foreignChar)
						or ui.foreignChar)) or "crafter unknown")
				.. (r.cost and (" · mats ≈ " .. GM.Money(r.cost)) or "")
				.. (r.price and (" · suggest " .. GM.Money(r.price)) or ""))
			for i, m in ipairs(ui.detMats) do
				local mat = r.mats and r.mats[i]
				if mat then
					m.icon:Show()
					m.icon:SetTexture(GM.ItemIcon(mat.id) or 134400)
					m.hit.itemID = mat.id
					m.hit:Show()
					m._mat = mat
					m.name:Show()
					m.name:SetText(GM.ItemName(mat.id)
						or ("item " .. mat.id))
					m.name:SetTextColor(GM.NameColor(mat.id))
					m.have:Show()
					m.have:SetText("×" .. mat.qty)
					m.have:SetTextColor(GM.RGB("textDim"))
				else
					m._mat = nil
					m.hit:Hide()
					m.icon:Hide()
					m.name:Hide()
					m.have:Hide()
				end
			end
			ui.craftHint:SetText(ui.foreignChar
				and ("mails a craft request to " .. ui.foreignChar)
				or "link poster unknown — can't address a request")
		else
			ui.det:Hide()
		end
	elseif dr and dr.unlearned then
		-- missing-recipe detail: never queues — the pane explains
		-- acquisition instead of showing craft controls
		ui.det:Show()
		ui.detIcon:SetTexture(GM.ItemIcon(dr.itemID) or 134400)
		ui.detIconBtn.itemID = dr.itemID
		ui.detName:SetText(dr.name or ("recipe " .. ui.sel))
		ui.detName:SetTextColor(GM.RGB("textDim"))
		ui.trackBtn:Hide()
		ui.craft1:Hide()
		ui.craftHint:SetText("")
		local lv = ui.levels and dr.prof and ui.levels[dr.prof]
		local req = (GM.Trade and GM.Trade.ReqSkill
			and GM.Trade.ReqSkill(ui.sel, dr.req)) or dr.req
		local specID, specName, specKnown
		if GM.Trade and GM.Trade.SpecReq then
			specID, specName, specKnown = GM.Trade.SpecReq(ui.sel)
		end
		local qName, qDone
		if GM.Trade and GM.Trade.QuestReq then
			qName, qDone = GM.Trade.QuestReq(ui.sel)
		end
		local reqStr = req and format(" — requires %s (%d)",
			dr.prof or "profession", req) or ""
		if specID then
			reqStr = reqStr .. (req and (", " .. specName)
				or (" — requires " .. specName))
		end
		local reach = ""
		if req and lv then
			if lv.lvl < req then
				reach = " — above your skill"
			elseif specID and specKnown ~= true then
				reach = " — missing " .. specName
			elseif qName and qDone ~= true then
				reach = " — requires quest: " .. qName
			else
				reach = " — learnable now"
			end
		end
		-- emitted acquisition data (import_vmangos_db → GoblinMindDB
		-- .recipeSources) beats the generic fallback — coverage is
		-- partial by design, so the generic text stays for misses
		local srcs = GoblinMindDB and GoblinMindDB.recipeSources
			and GoblinMindDB.recipeSources[ui.sel]
		local srcTxt
		if srcs and #srcs > 0 then
			local parts = {}
			for _, s in ipairs(srcs) do
				local p
				if s.kind == "trainer" then
					p = "• trained by " .. (s.name or "a trainer")
						.. (s.cost and s.cost > 0
							and " (" .. GM.Money(s.cost) .. ")" or "")
						.. (s.quest
							and (" (after quest: " .. s.quest .. ")") or "")
				elseif s.kind == "vendor" then
					p = "• sold by " .. (s.name or "a vendor")
				elseif s.kind == "drop" then
					p = "• drops from " .. (s.name or "?")
						.. (s.chance and " (~" .. s.chance .. "%)"
							or "")
				elseif s.kind == "quest" then
					p = "• quest reward — " .. (s.name or "?")
				elseif s.kind == "auto" then
					p = "• " .. (s.name or "learned automatically")
				end
				if p then
					-- location tail: " — Town, Zone" when both are
					-- known, else whichever we have (pos yards stay
					-- data-only — useless to display raw)
					local loc = s.town and s.zone
						and (s.town .. ", " .. s.zone)
						or (s.zone or s.town)
					if loc and s.kind ~= "auto" then
						p = p .. " — " .. loc
					end
					parts[#parts + 1] = p
				end
			end
			if #parts > 0 then srcTxt = table.concat(parts, "\n") end
		end
		ui.detSub:SetText(
			GM.CC("warn") .. "UNLEARNED|r"
			.. reqStr
			.. reach
			.. (dr.reqTxt and "\n" .. dr.reqTxt or "") .. "\n"
			.. (srcTxt
				or (dr.srcTxt and "Source: " .. dr.srcTxt)
				or ("Missing recipes in your range are usually "
					.. "trainer-taught — check a "
					.. (dr.prof or "profession")
					.. " trainer first.\n"
					.. "Not listed there? It's a vendor, drop, or "
					.. "quest recipe — Blizzard's profession window "
					.. "shows the source on hover.")))
		for _, m in ipairs(ui.detMats) do
			m.icon:Hide()
			m.name:Hide()
			m.have:Hide()
		end
	elseif dr then
		ui.det:Show()
		ui.detIcon:SetTexture(GM.ItemIcon(dr.itemID) or 134400)
		ui.detIconBtn.itemID = dr.itemID
		-- Forever's Usage wants (recipeID, isRecraft); a failed pcall's
		-- error string is truthy — reads as "tracked" — so gate on the
		-- pcall flag, not the value
		local tracked
		if C_TradeSkillUI and C_TradeSkillUI.IsRecipeTracked then
			local okq
			okq, tracked = pcall(C_TradeSkillUI.IsRecipeTracked,
				ui.sel, false)
			if not okq then
				okq, tracked = pcall(C_TradeSkillUI.IsRecipeTracked,
					ui.sel)
			end
			if not okq then tracked = nil end
		end
		ui.detName:SetText((tracked and "★ " or "")
			.. (GM.ItemName(dr.itemID) or dr.name or "?"))
		ui.detName:SetTextColor(GM.NameColor(dr.itemID))
		ui.trackBtn:Show()
		ui.catBtn:Show() -- a foreign view hides it
		ui.craft1:Show()
		ui.trackBtn.text:SetText(tracked and "TRACKED" or "TRACK")
		ui.trackBtn.text:SetTextColor(GM.RGB(
			tracked and "accent" or "textDim"))
		local profit, price, cost = GM.Crafting.Profit(ui.sel)
		local sub = {}
		local nm, nx = dr.numMade or 1, dr.numMax or dr.numMade or 1
		if nx > 1 then
			tinsert(sub, "makes ×" .. (nx > nm and (nm .. "-" .. nx) or nm))
		end
		if dr.diff then
			tinsert(sub, DIFF_NAMES[(dr.diff or 0) + 1] or tostring(dr.diff))
		end
		if dr.cd and dr.cd > 0 then
			tinsert(sub, format("cd %ds", dr.cd))
		end
		tinsert(sub, format("cost %s → %s (%s)",
			cost and GM.Money(cost) or "?",
			price and GM.Money(price) or "?",
			profit and GM.Signed(profit) or "?"))
		local vel = dr.itemID
			and GM.Price("dbregionsalerate", dr.itemID)
		if vel and vel > 0 then
			tinsert(sub, "sells ~" .. (GM.VelRate(vel) or "?") .. "/day")
		end
		ui.detSub:SetText(table.concat(sub, " · "))
		local craftable = GM.Crafting.Craftable(ui.sel)
		for i, m in ipairs(ui.detMats) do
			local mat = dr.mats and dr.mats[i]
			if mat then
				m.icon:Show()
				m.icon:SetTexture(GM.ItemIcon(mat.id) or 134400)
				m.hit.itemID = mat.id
				m.hit:Show()
				m._mat = mat -- the creation-time tip hook reads this
				m.name:Show()
				m.name:SetText(GM.ItemName(mat.id) or ("item " .. mat.id))
				-- bags-only, matching the row's "bags N" — a banked mat
				-- still shows via the +N suffix from Available
				local have = (mat.ctx or GM.Ctx(mat.id)).bags
				local all = GM.Crafting.Available
					and GM.Crafting.Available(mat.id) or have
				m.have:Show()
				m.have:SetText(have .. " / " .. mat.qty
					.. (all > have and " +" .. (all - have) or ""))
				m.have:SetTextColor(GM.RGB(have >= mat.qty and "pos" or "err"))
				m.name:SetTextColor(GM.NameColor(
					have >= mat.qty and mat.id,
					have >= mat.qty and "text" or "warn"))
			else
				m._mat = nil
				m.hit:Hide() -- invisible row must not catch stale clicks
				m.icon:Hide()
				m.name:Hide()
				m.have:Hide()
			end
		end
		ui.craft1._gmBg:SetColorTexture(GM.RGB(
			craftable > 0 and "accent" or "contHigh"))
		local opening = GateCraft(ui.craft1, ui.sel, craftable,
			craftable > 0)
		local prof = GM.Crafting.Prof and GM.Crafting.Prof(ui.sel)
		ui.craft1.text:SetText(opening
			and ("OPEN " .. (prof and prof:upper() or "TRADESKILL"))
			or (craftable > 0 and ("CRAFT ×" .. craftable) or "CRAFT"))
		-- profession names run long ("OPEN ENGINEERING") — grow the
		-- button to fit instead of letting the label bleed past its edge
		ui.craft1:SetWidth(max(66,
			(ui.craft1.text:GetStringWidth() or 0) + 18))
		ui.craft1.text:SetTextColor(GM.RGB(
			craftable > 0 and "contLowest" or "textDim"))
		local allCraftable = GM.Crafting.CraftableAll
			and GM.Crafting.CraftableAll(ui.sel) or craftable
		ui.craftHint:SetText(opening
			and "opens the tradeskill · click again to craft"
			or (craftable > 0
				and ("tradeskill must be open · one click crafts the batch"
					.. (allCraftable > craftable
						and format(" · +%d w/ bank+alts", allCraftable - craftable) or ""))
				or (allCraftable > 0
					and format("0 on hand — %d possible with bank/alts", allCraftable)
					or "missing materials")))
	else
		ui.det:Hide()
	end
end

-- ============ default-frame takeover (TSM parity) ============
-- TRADE_SKILL_SHOW opens OUR window and parks the Blizzard
-- ProfessionsFrame offscreen. Never Hide() it — its OnHide closes the
-- tradeskill session CraftRecipe needs. TSM's Move approach: collapse
-- the UIPanel footprint + pin at 100000,100000 + a SetPoint hook that
-- re-parks it whenever Blizzard's panel manager repositions it.
-- ProfessionsFrame is combat-locked on Forever → lockdown defers to
-- PLAYER_REGEN_ENABLED.

local function DefaultFrame()
	return ProfessionsFrame or TradeSkillFrame
end

-- parking mechanics live in FramePark.lua — shared with VendoringUI's
-- MerchantFrame takeover (offscreen pin, SetPoint re-park hook,
-- UIPanelWindows/UISpecialFrames strip, combat-lockdown deferral)
function CU.ParkDefault()
	GM.FramePark.Park(DefaultFrame())
end

-- a foreign session opens on a chat-link click — the user is
-- usually mid-read on the writs board, and both windows anchor
-- screen-center. Tile beside it rather than painting over it.
local function TileForeign()
	local ou = _G["GoblinMindOrders"]
	if ui and ui.foreign and ou and ou:IsShown() then
		ui.frame:ClearAllPoints()
		ui.frame:SetPoint("TOPLEFT", ou, "TOPRIGHT", 8, 0)
	end
end

-- installed at load, not lazily on first tradeskill open: K's
-- professions OVERVIEW fires no TRADE_SKILL_SHOW, so the event path
-- never sees it — the native frame's own OnShow is the only signal.
-- The frame may be load-on-demand, so poll until it exists.
local hookedPF
function CU.HookDefault()
	if hookedPF then return end
	-- TSM parity (TradeSkill.LoadAddon): ProfessionsFrame lives in a
	-- load-on-demand addon — force it or the frame doesn't exist to
	-- hook until the first K, by which time it's too late
	if C_AddOns and C_AddOns.LoadAddOn then
		pcall(C_AddOns.LoadAddOn, "Blizzard_Professions")
		pcall(C_AddOns.LoadAddOn, "Blizzard_ProfessionsBook")
	end
	local pf = DefaultFrame()
	if not pf then
		CU._hookTries = (CU._hookTries or 0) + 1
		if CU._hookTries < 30 and GM.Time then
			GM.Time.After(1, CU.HookDefault)
		elseif GM.Crafting and GM.Crafting.Tr then
			GM.Crafting.Tr("HookDefault gave up — no ProfessionsFrame")
		end
		return
	end
	if GM.Crafting and GM.Crafting.Tr then
		GM.Crafting.Tr("hooked", pf:GetName())
	end
	hookedPF = pf
	pf:HookScript("OnShow", function()
		if GM.Crafting and GM.Crafting.Tr then
			GM.Crafting.Tr("pf OnShow — wantDefault:",
				ui and ui.wantDefault)
		end
		if ui and ui.wantDefault then return end
		CU.ParkDefault()
		BuildUI()
		ui.selProf = nil -- overview carries no profession context
		-- linked/NPC sessions open in foreign mode — their recipes,
		-- suggested prices, REQUEST instead of CRAFT
		ui.foreign = GM.Crafting and GM.Crafting.Foreign
			and GM.Crafting.Foreign() or nil
		if ui.foreign then
			-- a linked session outlives its window (ESC hides keep it
			-- by design) — a K-overview that inherits one without a
			-- fresh TRADE_SKILL_SHOW is leftover state, not an open:
			-- paint local and kill the stale session on a delay so a
			-- link-open whose event lands the same beat still wins
			local last = GM.Crafting and GM.Crafting._lastShowT
			if not (last and GetTime() - last < 2) then
				ui.foreign, ui.foreignChar, ui.foreignProf =
					nil, nil, nil
				GM.Time.After(0.5, function()
					if not ui then return end
					local l = GM.Crafting and GM.Crafting._lastShowT
					if l and GetTime() - l < 2 then return end
					ui._closingStale = true
					pcall(C_TradeSkillUI.CloseTradeSkill)
					ui._closingStale = nil
				end)
			end
		end
		ui.foreignChar = ui.foreign and GM.LinkFrom
			and GM.LinkFrom.t and time() - GM.LinkFrom.t < 120
			and GM.LinkFrom.char or nil
		ui.selRow = nil
		if ui.recHead then
			ui.recHead[2]:SetText(ui.foreign and "SUGGEST" or "PROFIT")
		end
		if ui.foreign then
			local ok, line = pcall(C_TradeSkillUI.GetTradeSkillLine)
			ui.foreignProf = ok and line or nil
		end
		ui.frame:Show()
		TileForeign()
		CU.Refresh()
		Footer("tradeskill open — BLIZZARD UI gives the "
			.. "default frame back")
	end)
	-- the mirror half of the takeover (TSM parity): K's second press
	-- hides the native frame — ours must follow or there's no way to
	-- tell the session visually ended. The hide itself is enough;
	-- TRADE_SKILL_CLOSE handles the bookkeeping.
	pf:HookScript("OnHide", function()
		if GM.Crafting and GM.Crafting.Tr then
			GM.Crafting.Tr("pf OnHide")
		end
		if ui and ui.wantDefault then return end
		if ui and ui.frame and ui.frame:IsShown() then
			ui.frame:Hide()
		end
	end)
end

function CU.RestoreDefault()
	GM.FramePark.Restore(DefaultFrame())
end

-- GOBLINMIND button ON the Blizzard frame — the round-trip back once
-- the user has switched to default (TSM's defaultUISwitchBtn)
local function EnsureSwitchBtn()
	W.EnsureSwitchBtn(ui, DefaultFrame(), CU.OnTradeSkillOpen, CU.ParkDefault)
end

-- TRADE_SKILL_CLOSE entry — the session ended, so our window goes
-- with it (TSM parity: their frame closes on the same action). Our
-- OnHide restores the parked frame; CloseTradeSkill stays gated on
-- ui.closing because the client already ended the session itself.
-- foreign-session REQUEST: a mail-writ addressed to whoever linked
-- the profession (ItemInput's linkRing captured them at click time)
function CU.ForeignRequest()
	local r = ui and ui.selRow
	if not r then return end
	local to = ui.foreignChar
	if not to then
		Footer("link poster unknown — can't address a request", true)
		return
	end
	local wid = GM.Writs and GM.Writs.MailRequest(to, {
		name = r.name, itemID = r.itemID, qty = 1,
		offer = r.price,
		mats = "buyer", deliver = "trade",
		note = "from your professions link" })
	Footer(wid and ("craft request mailed to " .. to)
		or "request send failed", not wid)
end

function CU.OnTradeSkillClose()
	if ui then
		ui.foreign, ui.foreignChar, ui.selRow = nil, nil, nil
		-- _closingStale: the K-overview stale-session kill — the
		-- close is bookkeeping, not a real session end, so the
		-- local-mode window we just painted stays up
		if ui.frame and ui.frame:IsShown() and not ui._closingStale then
			ui.frame:Hide()
		end
		ui._closingStale = nil
	end
end

-- TRADE_SKILL_SHOW entry — called from Crafting.lua's event frame
function CU.OnTradeSkillOpen()
	BuildUI()
	EnsureSwitchBtn()
	if ui.wantDefault then return end
	ui.selProf = nil -- scan selects the opened profession (C.lastProf)
	ui.foreign = GM.Crafting and GM.Crafting.Foreign
		and GM.Crafting.Foreign() or nil
	ui.foreignChar = ui.foreign and GM.LinkFrom
		and GM.LinkFrom.t and time() - GM.LinkFrom.t < 120
		and GM.LinkFrom.char or nil
	ui.selRow = nil
	if ui.recHead then
		ui.recHead[2]:SetText(ui.foreign and "SUGGEST" or "PROFIT")
	end
	if ui.foreign then
		local ok, line = pcall(C_TradeSkillUI.GetTradeSkillLine)
		ui.foreignProf = ok and line or nil
	end
	ui.frame:Show()
	TileForeign()
	CU.Refresh()
	-- say who owns the open — otherwise a user who pressed the default
	-- professions button sees our window appear with no explanation and
	-- no visible route back to the Blizzard frame
	local prof
	if C_TradeSkillUI and C_TradeSkillUI.GetTradeSkillLine then
		local ok, v = pcall(C_TradeSkillUI.GetTradeSkillLine)
		if ok and type(v) == "string" and v ~= "" then prof = v end
	end
	Footer((prof or "tradeskill")
		.. " open — BLIZZARD UI gives the default frame back")
	-- the frame may not be shown at event time; park now and retry
	CU.ParkDefault()
	GM.Time.After(0.3, CU.ParkDefault)
end

function CU.SelectProf(name)
	if not ui then return end
	if ui.selProf == name then return end
	ui.selProf = name
	ui.recOff = 0
	CU.Refresh()
end

function CU.Show()
	BuildUI()
	ui.frame:Show()
	CU.Refresh()
end

-- open-with-filter entry point: the task list's "profitable recipes"
-- card lands here — the SHOPPING window's flat profit list lives on
-- as this filter, not its own window
function CU.ProfitOnly(on)
	BuildUI()
	ui.profitOnly = on and true or nil
	ui.recOff = 0
	CU.Refresh()
end

function CU.Hide()
	if ui and ui.frame then ui.frame:Hide() end
end

function CU.GetFrame()
	BuildUI()
	return ui.frame
end

function CU.Toggle()
	BuildUI()
	if ui.frame:IsShown() then
		ui.closing = true -- toggle-off is a deliberate close
		ui.frame:Hide()
	else CU.Show() end
end

GM.Module.Register({
	id = "crafting", label = "CRAFT", short = "CRFT", order = 50,
	hint = "Browse recipes, check materials and queue crafts.",
	class = "peer",
	view = {
		events = { "BAG_UPDATE" }, evDelay = 0.3,
		Show = CU.Show, Hide = CU.Hide, Toggle = CU.Toggle,
		Data = Data,
		Refresh = CU.Refresh,
		IsShown = function() return ui and ui.frame and ui.frame:IsShown() end,
	},
	commands = {
		{ "crafts", function() GM.View.Toggle("crafting") end, true },
	},
	options = {
		page = "general",
		fields = {
			{
				label = "Hide unlearned recipes", kind = "bool", order = 8,
				get = function()
					return GM.Model.Pref("hideUnlearned") and true or false
				end,
				set = function(v)
					GM.Model.SetPref("hideUnlearned", v and true or nil)
				end,
			},
		},
	},
})
