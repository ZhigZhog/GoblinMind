local _, GM = ...

local function InvParts(bags, bank, auction, mail)
	local p = {}
	if bags > 0 then p[#p + 1] = bags .. " bags" end
	if bank > 0 then p[#p + 1] = bank .. " bank" end
	if auction > 0 then p[#p + 1] = auction .. " listed" end
	if mail > 0 then p[#p + 1] = mail .. " mail" end
	return table.concat(p, " · ")
end

local function P_InventoryFull(t, id)
	local inv = GM.Inventory.Count(id)
	if inv.total == 0 then return end
	t:AddTextLine("You own", GM.CC("text") .. inv.total .. "|r")
	local who = (GM.OwnName and GM.OwnName()) or "player"
	local mine = InvParts(inv.bags, inv.bank, inv.auction, inv.mail)
	t:AddTextLine("    " .. who,
		GM.CC("text") .. (mine ~= "" and mine or "0 held") .. "|r")
	if inv.guild > 0 then
		local g = GetGuildInfo("player") or "guild"
		t:AddTextLine("    " .. g,
			GM.CC("text") .. format("%d in guild bank", inv.guild) .. "|r")
	end
end

local function P_InventorySimple(t, id)
	local inv = GM.Inventory.Count(id)
	if inv.total == 0 then return end
	local p = {}
	local mine = inv.bags + inv.bank + inv.mail
	if mine > 0 then p[#p + 1] = mine .. " yours" end
	if inv.guild > 0 then p[#p + 1] = inv.guild .. " guild" end
	if inv.auction > 0 then p[#p + 1] = inv.auction .. " listed" end
	t:AddTextLine("You own", GM.CC("text") .. inv.total
		.. (#p > 0 and (" (" .. table.concat(p, " · ") .. ")") or "") .. "|r")
end

local function P_Purchase(t, id, stack)
	local ctx = GM.Ctx and GM.Ctx(id)
	local s = ctx and ctx.lstats
	if not s or not s.buyQ or s.buyQ == 0 then return end
	local TT = GM.Tooltip
	t.hasShiftTotals = true
	if stack then
		t:AddTextLine("You bought ×" .. s.buyQ,
			TT.MoneyFmt(s.buyT) .. " total")
	else
		t:AddTextLine("You bought ×" .. s.buyQ,
			"avg " .. TT.MoneyFmt(s.buyT / s.buyQ))
		if not t.simple
			and s.buyMin ~= math.huge and s.buyMin ~= s.buyMax then
			t:AddTextLine("    range",
				TT.MoneyFmt(s.buyMin) .. " – " .. TT.MoneyFmt(s.buyMax))
		end
	end
	local smart = GM.Ledger.Avg(id, "paid")
	if smart then t:AddItemValueLine("Avg cost (on hand)", smart) end
	if s.lastBuy then t:AddTextLine("Last bought", GM.CC("textDim") .. TT.AgeStr(s.lastBuy) .. "|r") end
end

local function P_Sale(t, id, stack)
	local ctx = GM.Ctx and GM.Ctx(id)
	local s = ctx and ctx.lstats
	if not s or not s.sellQ or s.sellQ == 0 then return end
	local TT = GM.Tooltip
	t.hasShiftTotals = true
	if stack then
		t:AddTextLine("You sold ×" .. s.sellQ,
			TT.MoneyFmt(s.sellT) .. " total")
	else
		t:AddTextLine("You sold ×" .. s.sellQ,
			"avg " .. TT.MoneyFmt(s.sellT / s.sellQ))
		if not t.simple
			and s.sellMin ~= math.huge and s.sellMin ~= s.sellMax then
			t:AddTextLine("    range",
				TT.MoneyFmt(s.sellMin) .. " – " .. TT.MoneyFmt(s.sellMax))
		end
	end
	if s.lastSell then t:AddTextLine("Last sold", GM.CC("textDim") .. TT.AgeStr(s.lastSell) .. "|r") end
end

local function P_SaleRate(t, id)
	local st = GM.Ledger and GM.Ledger.Stats and GM.Ledger.Stats(id)
	if st and st.saleRate then
		t:AddTextLine("Your sell rate", GM.CC("text")
			.. format("%.0f%%", st.saleRate * 100) .. "|r")
	end
end

local function P_Expired(t, id)
	local st = GM.Ledger and GM.Ledger.Stats and GM.Ledger.Stats(id)
	if st and st.expireSinceSell > 0 then
		t:AddTextLine("Expired (since sale)", tostring(st.expireSinceSell))
	end
end

local function P_Cancelled(t, id)
	local st = GM.Ledger and GM.Ledger.Stats and GM.Ledger.Stats(id)
	if st and st.cancelSinceSell > 0 then
		t:AddTextLine("Cancelled (since sale)", tostring(st.cancelSinceSell))
	end
end

local function BuildCharsTab(f, ctx)
	local W = GM.Widgets
	local st = { charRows = {} }
	local cks = GM.Budget and GM.Budget.CharsOrdered
		and GM.Budget.CharsOrdered() or {}
	local cpH = 30 + math.max(1, #cks) * 22
	local cp = W.Panel(f, { w = 600, h = cpH, title = "CHARACTERS · LEDGER" })
	local function paintCharRow(r)
		r.name:SetText(GM.Budget.Crest(r.ck)
			.. GM.Budget.CharCC(r.ck)
			.. (GM.Budget.CharDisp and GM.Budget.CharDisp(r.ck)
				or GM.Budget.CharName(r.ck))
			.. "|r")
		local cr, cg, cb = GM.Budget.CharRGB(r.ck)
		r.sw._gmCustomBg = true
		r.sw._gmBg:SetColorTexture(cr, cg, cb)
		local cls = GM.Budget.CharColorMode(r.ck) ~= "custom"
		r.chk:SetChecked(cls)
		r.sw:SetAlpha(cls and 0.45 or 1)
	end
	local function pickCharColor(r)
		local cr, cg, cb = GM.Budget.CharRGB(r.ck)
		local function apply(rr, gg, bb)
			GM.Budget.SetCharColor(r.ck, format("%02x%02x%02x",
				floor(rr * 255 + 0.5), floor(gg * 255 + 0.5),
				floor(bb * 255 + 0.5)))
			paintCharRow(r)
			GM.View.Refresh("overview")
		end
		local CPF = ColorPickerFrame
		if not CPF then return end
		if CPF.SetupColorPickerAndShow then
			CPF:SetupColorPickerAndShow({
				r = cr, g = cg, b = cb,
				swatchFunc = function() apply(CPF:GetColorRGB()) end,
				cancelFunc = function(prev) apply(prev.r, prev.g, prev.b) end,
			})
		else
			CPF.func = function() apply(CPF:GetColorRGB()) end
			CPF.cancelFunc = function(prev) apply(prev.r, prev.g, prev.b) end
			CPF.previousValues = { r = cr, g = cg, b = cb }
			CPF:SetColorRGB(cr, cg, cb)
			CPF:Show()
		end
	end
	for i, ck in ipairs(cks) do
		local r = { ck = ck }
		r.name = GM.MakeFontString(cp, GM.FONT, 10, "text")
		r.name:SetPoint("TOPLEFT", 14, -20 - (i - 1) * 22)
		r.name:SetWidth(220)
		r.name:SetJustifyH("LEFT")
		r.name:SetWordWrap(false)
		r.sw = W.RowButton(cp, { w = 16, h = 16, fill = "contHigh",
			clicks = { "LeftButtonUp", "RightButtonUp" } })
		r.sw:SetPoint("TOPLEFT", 244, -22 - (i - 1) * 22)
		r.sw:SetAction(function(_, btn)
			if btn == "RightButton" then
				GM.Budget.SetCharColor(r.ck)
				paintCharRow(r)
				GM.View.Refresh("overview")
			else
				pickCharColor(r)
			end
		end)
		W.Tip(r.sw, function() return {
			"Ledger color for " .. (GM.Budget.CharDisp
				and GM.Budget.CharDisp(ck)
				or GM.Budget.CharName(ck)),
			"click = pick a custom color",
			"class default box = Blizzard class color" } end)
		r.chk = W.TickButton(cp, 12)
		r.chk:SetPoint("LEFT", r.sw, "RIGHT", 8, 0)
		r.chkLab = GM.MakeFontString(cp, GM.FONT, 9, "textDim")
		r.chkLab:SetPoint("LEFT", r.chk, "RIGHT", 5, 0)
		r.chkLab:SetJustifyH("LEFT")
		r.chkLab:SetText("class default")
		r.chk:SetAction(function()
			if GM.Budget.CharColorMode(r.ck) == "custom" then
				GM.Budget.SetCharColor(r.ck)
			else
				local cr, cg, cb = GM.Budget.CharRGB(r.ck)
				GM.Budget.SetCharColor(r.ck,
					format("%02x%02x%02x", floor(cr * 255 + 0.5),
						floor(cg * 255 + 0.5), floor(cb * 255 + 0.5)))
			end
			paintCharRow(r)
			GM.View.Refresh("overview")
		end)
		st.charRows[i] = r
		paintCharRow(r)
	end
	st.paintCharRow = paintCharRow
	ctx.StackPanel(cp, cpH, true)
	return st
end

local function RefreshCharsTab(st)
	if not st or not st.charRows or not st.paintCharRow then return end
	for _, r in ipairs(st.charRows) do st.paintCharRow(r) end
end

-- Package manifest: Ledger
GM.Module.Register({
	id = "pkg:ledger",
	package = "Ledger",
	tab = false,
	views = { "dash", "plan", "overview" },
	options = {
		tab = {
			key = "chars", label = "CHARS", order = 60,
			build = BuildCharsTab,
			refresh = RefreshCharsTab,
		},
	},
	tooltips = {
		entries = {
			{ section = "general", order = 90, key = "inventoryTooltipFormat", set = "full",
				default = "simple", label = "You own",
				settingLabel = "How many you own",
				gloss = "How many you have, and where.",
				fn = P_InventoryFull },
			{ section = "general", order = 91, key = "inventoryTooltipFormat", set = "simple",
				default = "simple", label = "You own",
				settingLabel = "How many you own",
				gloss = "Count across your bags, bank, mail, guild bank, and live auctions.",
				fn = P_InventorySimple },
		},
		sections = {
			{
				id = "accounting", order = 30,
				heading = "Your history", name = "Your history",
				module = "Accounting",
				entries = {
					{ key = "purchase", module = "Accounting", set = true, default = false,
						label = "You bought",
						gloss = "How many you've bought on the AH and what you paid on average.",
						fn = P_Purchase },
					{ key = "sale", module = "Accounting", set = true, default = true,
						label = "You sold",
						gloss = "How many you've sold and the average you got.",
						fn = P_Sale },
					{ key = "saleRate", module = "Accounting", set = true, default = false,
						label = "Your sell rate",
						gloss = "Share of your posts that sold, versus expired or cancelled.",
						fn = P_SaleRate },
					{ key = "expiredAuctions", module = "Accounting", set = true, default = false,
						label = "Expired (since sale)",
						gloss = "Your posts that expired unsold since your last sale. Many = priced too high.",
						fn = P_Expired },
					{ key = "cancelledAuctions", module = "Accounting", set = true, default = false,
						label = "Cancelled (since sale)",
						gloss = "Your posts you cancelled since your last sale.",
						fn = P_Cancelled },
				},
			},
		},
	},
	commands = {
		{ "void", function(arg)
			local txs = GM.Ledger.db and GM.Ledger.db.transactions or {}
			local n = tonumber(arg)
			if n then
				local e = GM.Ledger.Void(n)
				if e then
					GM.Print(format("voided #%d: %s %s ×%s%s", n, e.ty or "?",
						e.i and (GM.ItemName(e.i) or e.i) or "-",
						tostring(e.q or "-"),
						e.u and e.q and (" · " .. GM.Money(e.u * e.q)) or ""))
				else
					GM.Print("void: no record at #" .. tostring(n)
						.. " (or already void)")
				end
				return
			end
			GM.Print("largest sells — /goblin void N voids a record:")
			local idx = {}
			for i, e in ipairs(txs) do
				if e.ty == "sell" then idx[#idx + 1] = i end
			end
			table.sort(idx, function(a, b)
				return (txs[a].u or 0) * (txs[a].q or 0)
					> (txs[b].u or 0) * (txs[b].q or 0)
			end)
			for k = 1, math.min(12, #idx) do
				local i, e = idx[k], txs[idx[k]]
				GM.Print(format("#%d %s %-9s %s ×%s%s%s", i,
					date("%m-%d %H:%M", e.t or 0), e.ty or "?",
					e.i and (GM.ItemName(e.i) or e.i) or "-",
					tostring(e.q or "-"),
					e.u and e.q and (" · " .. GM.Money(e.u * e.q)) or "",
					e.void and " ·VOID" or ""))
			end
		end, true },
		{ "ledger ", function(arg)
			local n = tonumber(arg) or 8
			if not GM.Ledger.db then
				GM.Print("ledger not initialized")
				return
			end
			local rows = GM.Ledger.Recent(n)
			if #rows == 0 then
				GM.Print("ledger empty — buy/post/cancel actions get recorded")
				return
			end
			for _, r in ipairs(rows) do
				GM.Print(format("%s %s id=%s q=%d u=%s",
					date("%H:%M", r.t), r.ty, tostring(r.i or "—"), r.q or 0,
					r.u and GM.Money(r.u) or "—"))
			end
		end, true },
	},
	locale = {
		["24H"] = "24H",
		["7D"] = "7D",
		["ACCOUNTS"] = "ACCOUNTS",
		["ACCOUNTS · FUNCTION"] = "ACCOUNTS · FUNCTION",
		["ACTIVITY"] = "ACTIVITY",
		["ACTIVITY LOG"] = "ACTIVITY LOG",
		["BUDGETS"] = "BUDGETS",
		["Cancelled (since sale)"] = "Cancelled (since sale)",
		["CHARACTERS · LEDGER"] = "CHARACTERS · LEDGER",
		["CHARS"] = "CHARS",
		["chars"] = "chars",
		["CR"] = "CR",
		["DR"] = "DR",
		["EXPENSES"] = "EXPENSES",
		["EXPENSES — PURCHASES"] = "EXPENSES — PURCHASES",
		["Expired (since sale)"] = "Expired (since sale)",
		["FAILED"] = "FAILED",
		["FAILED AUCTIONS"] = "FAILED AUCTIONS",
		["HOME"] = "HOME",
		["INVENTORY"] = "INVENTORY",
		["INVENTORY — STOCK BY VALUE"] = "INVENTORY — STOCK BY VALUE",
		["ITEM"] = "ITEM",
		["JOURNAL"] = "JOURNAL",
		["LEDGER"] = "LEDGER",
		["LEDGER →"] = "LEDGER →",
		["PAGES"] = "PAGES",
		["RECENT LEDGER"] = "RECENT LEDGER",
		["RESALE"] = "RESALE",
		["REVENUE — RESALE (BUY→SELL MARGIN)"] = "REVENUE — RESALE (BUY→SELL MARGIN)",
		["REVENUE — SALES"] = "REVENUE — SALES",
		["Review wealth, accounts and transactions."] = "Review wealth, accounts and transactions.",
		["SALES"] = "SALES",
		["Target an item and execute queued steps."] = "Target an item and execute queued steps.",
		["Tasks and an account snapshot."] = "Tasks and an account snapshot.",
		["TIME"] = "TIME",
		["TX"] = "TX",
		["WEALTH"] = "WEALTH",
		["You bought"] = "You bought",
		["You own"] = "You own",
		["You sold"] = "You sold",
		["Your sell rate"] = "Your sell rate",
	},
})
