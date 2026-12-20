local _, GM = ...

-- TaskList float (/goblin tasks). A compact peer window listing open
-- work: undercut auctions, pending sniper hits, the active plan,
-- waiting mail, queued/profitable crafts. Each row carries a GO
-- button that jumps to the surface that handles it. Purely a
-- launcher — scans/actions still live in their own modules.

GM.TaskListUI = {}
local TU = GM.TaskListUI
local ui
local W = GM.Widgets
local Btn, Tip = W.Btn, W.Tip

local function AHOpen() return GM.AH.open == true end

-- structured task list — same inputs as Dashboard's TaskLines but
-- each entry carries an action
local function Tasks()
	local t = {}
	-- owned auctions / undercuts
	local posted, under = 0, 0
	for _, a in pairs(GM.Inventory.auctions or {}) do
		posted = posted + 1
		local e = GM.ItemEntry(a.itemID)
		if e and e.mb and a.buyout and a.buyout > e.mb then
			under = under + 1
		end
	end
	if under > 0 then
		t[#t + 1] = {
			text = format("%d of %d posted auctions undercut",
				under, posted),
			key = "warn",
			go = AHOpen() and "CANCEL SCAN" or "open AH",
			fn = function()
				if AHOpen() then GM.Auctioning.CancelScan()
				elseif GM.View then GM.View.Toggle("ah") end
			end,
		}
	elseif posted > 0 then
		t[#t + 1] = {
			text = format("%d auctions posted · all priced best", posted),
			key = "pos",
		}
	end
	-- auctions we bid on and lost the lead in — rebid from MINE
	local ob = GM.Inventory.Outbids and GM.Inventory.Outbids() or {}
	if #ob > 0 then
		t[#t + 1] = {
			text = format("outbid on %d auction%s%s", #ob,
				#ob == 1 and "" or "s",
				ob[1].itemID and (" — " ..
					(GM.QHex(ob[1].itemID) or "") ..
					((ob[1].ctx and ob[1].ctx.name)
						or (GM.ItemName and GM.ItemName(ob[1].itemID))
						or "item") .. "|r now " ..
					(GM.Money and GM.Money(ob[1].curBid or 0) or "?"))
					or ""),
			key = "warn",
			go = AHOpen() and "MINE" or "open AH",
			fn = function()
				GM.View.Toggle("ah")
			end,
		}
	end
	-- sniper hits awaiting action — the same filtered set the sniper
	-- window renders (SOON/GOLD/BID), not the raw row dump
	local hits = (GM.Sniper.PendingCount and GM.Sniper.PendingCount()) or 0
	if hits > 0 then
		t[#t + 1] = {
			text = format("%d sniper hit%s pending", hits,
				hits == 1 and "" or "s"),
			key = "pos",
			go = "SNIPER",
			fn = function() GM.View.Toggle("sniper") end,
		}
	end
	-- active plan
	local PQ = GM.PlanQueue
	if PQ.plan and PQ.plan.steps and PQ.stepIndex <= #PQ.plan.steps then
		local st = PQ.plan.steps[PQ.stepIndex]
		t[#t + 1] = {
			text = format("plan: step %d/%d — %s", PQ.stepIndex,
				#PQ.plan.steps, (st and st.desc) or "…"),
			key = "accent",
			go = "PLAN",
			fn = function() PQ.Show() end,
		}
	end
	-- reset positions under attack or stale, then fresh opportunities
	local alerts = GM.Reset and GM.Reset.Alerts() or 0
	local opps = GM.Reset and next(GM.Reset.opps) and true
	if alerts > 0 or opps then
		t[#t + 1] = {
			text = alerts > 0 and format("%d reset position%s need%s you",
				alerts, alerts == 1 and "" or "s", alerts == 1 and "s" or "")
				or "reset opportunities qualified",
			key = alerts > 0 and "warn" or "pos",
			go = "RESETS",
			fn = function() GM.View.Show("ah") end,
		}
	end
	-- mail waiting
	local mail = GM.MailCount()
	if mail > 0 then
		t[#t + 1] = {
			text = format("%d mail message%s waiting", mail,
				mail == 1 and "" or "s"),
			key = "text",
			go = "MAIL",
			fn = function() GM.View.Toggle("mail") end,
		}
	end
	-- craft queue
	local queued = 0
	if GM.Crafting.QueueList then
		queued = #GM.Crafting.QueueList()
	end
	if queued > 0 then
		t[#t + 1] = {
			text = format("%d recipe%s in craft queue", queued,
				queued == 1 and "" or "s"),
			key = "text",
			go = "CRAFTS",
			fn = function() GM.View.Toggle("crafting") end,
		}
	end
	-- profitable craftable recipes
	local crafts = 0
	for _, r in ipairs(GM.Crafting.List()) do
		if r.effProfit and r.effProfit > 0 and r.craftable and r.craftable > 0 then
			crafts = crafts + 1
		end
	end
	if crafts > 0 then
		t[#t + 1] = {
			text = format("%d profitable recipe%s craftable", crafts,
				crafts == 1 and "" or "s"),
			key = "pos",
			go = "CRAFTS",
			fn = function()
				GM.View.Toggle("crafting")
				if GM.CraftingUI and GM.CraftingUI.ProfitOnly then
					GM.CraftingUI.ProfitOnly(true)
				end
			end,
		}
	end
	return t
end

-- ============ window ============

local function Build()
	if ui then return end
	ui = {}
	local f = GM.Widgets.Window({
		name = "GoblinMindTaskList", title = "TASKS",
		w = 320, h = 160, x = -260,
	})
	ui.frame = f
	Tip(f.closeBtn, "close")

	ui.rows = {}
	ui.body = f
	local pollT = 0
	f:SetScript("OnUpdate", function(_, e)
		pollT = pollT + e
		if pollT >= 1 then pollT = 0; TU.Refresh() end
	end)
	f:HookScript("OnShow", function() TU.Refresh() end)
end

function TU.Refresh(vm)
	if not (ui and ui.frame:IsShown()) then return end
	-- vm comes from the registry's Data() pass; direct callers
	-- (Show, the 1s poll) compute it here
	local tasks = vm or Tasks()
	for i, row in ipairs(ui.rows) do
		if i > #tasks then row:Hide() end
	end
	local y = -28
	for i, task in ipairs(tasks) do
		local row = ui.rows[i]
		if not row then
			row = W.Row(ui.body, { w = 300, h = 22 })
			row.txt = GM.MakeFontString(row, GM.FONT, 11, "text")
			row.txt:SetPoint("LEFT", 8, 0)
			row.txt:SetWidth(210)
			row.txt:SetMaxLines(1)
			row.go = Btn(row, 76, "", function() end)
			row.go:SetPoint("RIGHT", -6, 0)
			ui.rows[i] = row
		end
		row:ClearAllPoints()
		row:SetPoint("TOPLEFT", 0, y)
		row.txt:SetText(GM.CC(task.key or "text") .. task.text .. "|r")
		if task.go then
			row.go.text:SetText(task.go)
			row.go:SetAction(task.fn)
			row.go:Show()
			row.txt:SetWidth(210)
		else
			row.go:Hide()
			row.txt:SetWidth(290)
		end
		row:Show()
		y = y - 24
	end
	local h = math.max(64, 34 + #tasks * 24)
	ui.frame:SetHeight(h)
	if #tasks == 0 then
		local row = ui.rows[1]
		if not row then
			row = W.Row(ui.body, { w = 300, h = 22 })
			row.txt = GM.MakeFontString(row, GM.FONT, 11, "textDim")
			row.txt:SetPoint("LEFT", 8, 0)
			row.go = Btn(row, 76, "", function() end)
			row.go:Hide()
			ui.rows[1] = row
		end
		row:ClearAllPoints()
		row:SetPoint("TOPLEFT", 0, -28)
		row.txt:SetText(GM.CC("textDim") ..
			"nothing open — scans generate work here|r")
		row.go:Hide()
		row:Show()
	end
end

function TU.IsOpen() return ui and ui.frame:IsShown() end

function TU.Show()
	Build()
	ui.frame:Show()
	TU.Refresh()
end

function TU.Hide()
	if ui and ui.frame then ui.frame:Hide() end
end

function TU.Toggle()
	Build()
	if ui.frame:IsShown() then ui.frame:Hide() else TU.Show() end
end

GM.Module.Register({
	id = "tasks", class = "contextual",
	view = {
		Show = TU.Show, Hide = TU.Hide, Toggle = TU.Toggle,
		Data = Tasks,
		Refresh = TU.Refresh, IsShown = TU.IsOpen,
	},
	commands = {
		{ "tasks", function() GM.View.Toggle("tasks") end, true },
	},
	options = {
		page = "general",
		fields = {
			{
				label = "Task list window", kind = "bool", col = 2, order = 6,
				get = function()
					return GM.View.IsShown("tasks") and true or false
				end,
				set = function(v)
					if v ~= (GM.View.IsShown("tasks") and true or false) then
						GM.View.Toggle("tasks")
					end
				end,
			},
		},
	},
})

if GM.OnItemInfoLoaded then
	GM.OnItemInfoLoaded(function()
		if TU.IsOpen() then TU.Refresh() end
	end)
end
