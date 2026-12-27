local _, GM = ...

local function PrintDeprobeInfo(id, ...)
	local n, _, q, il, _, _, _, _, eq, _, _, cid = ...
	GM.Print(format("deprobe %d: name=%s q=%s ilvl=%s equipLoc=%s classID=%s (ret=%d)",
		id, tostring(n), tostring(q), tostring(il), tostring(eq), tostring(cid), select("#", ...)))
end

local function CmdDeprobe(arg)
	local id = tonumber(arg:match("(%d+)"))
	if not id then
		if GameTooltip then
			local _, link = GameTooltip:GetItem()
			id = GM.LinkID(link)
		end
		id = id or GM.lastTooltipItemID
	end
	if not id then GM.Print("usage: /goblin deprobe [itemID] (or hover an item)") return end
	local info = C_Item and C_Item.GetItemInfo or GetItemInfo
	if info then PrintDeprobeInfo(id, info(id)) else PrintDeprobeInfo(id) end
	local qfn = C_Item and C_Item.GetItemQualityByID
	local lfn = C_Item and C_Item.GetDetailedItemLevelInfo
	local tfn = C_Item and C_Item.GetItemInventoryTypeByID
	local efn = _G.IsEquippableItem
	GM.Print(format("  alt: qByID=%s dlv=%s invType=%s equippable=%s",
		tostring(qfn and qfn(id)), tostring(lfn and lfn(id)),
		tostring(tfn and tfn(id)), tostring(efn and efn(id))))
	for i = 2, min(6, GameTooltip:NumLines() or 0) do
		local fs = _G["GameTooltipTextLeft" .. i]
		local s = fs and fs:GetText()
		if s and s ~= "" and not s:find("Soldier") then
			GM.Print(format("  tipL%d: %s", i, s:sub(1, 40)))
		end
	end
	local d = GM.Destroying and GM.Destroying.DisenchantDrops
	local drops = d and d(id)
	if drops then
		for _, r in ipairs(drops) do
			GM.Print(format("  %s x%d-%d ~%d%%", GM.ItemNameOr(r.id),
				r.lo, r.hi, r.pct))
		end
	else
		GM.Print("  DisenchantDrops = nil")
	end
end

local function P_VendorBuy(t, id)
	local v = GM.Tooltip.Price("vendorbuy", id)
	if v and v > 0 then t:AddItemValueLine("Buy from vendor", v) end
end

local function P_VendorSell(t, id)
	local v = GM.VendorSellPrice(id)
	if v then t:AddItemValueLine("Sell to vendor", v) end
end

local function P_Destroy(t, id)
	if GM.Gathering and GM.Gathering.IsHerb and GM.Gathering.IsHerb(id) then
		return
	end
	local TT = GM.Tooltip
	local v = TT.Price("destroy", id)
	local drops = TT.Opts().destroyTooltipFormat == "full"
		and GM.Destroying and GM.Destroying.DisenchantDrops
		and GM.Destroying.DisenchantDrops(id)
	local vendor = GM.VendorSellPrice(id) or 0
	if v and v > vendor then t:AddItemValueLine("Disenchant value", v) end
	if not drops then return end
	for _, d in ipairs(drops) do
		local p = TT.Price("dbmarket", d.id)
		local range = d.lo == d.hi and tostring(d.lo)
			or format("%d–%d", d.lo, d.hi)
		t:AddTextLine(
			"    " .. GM.CC("text") .. GM.ItemNameOr(d.id) .. "|r "
				.. GM.CC("textDim") .. range .. " · " .. d.pct .. "%|r",
			p and (TT.MoneyFmt(p) .. " each") or nil)
	end
end

local function P_Convert(t, id)
	if GM.Gathering and GM.Gathering.IsHerb and GM.Gathering.IsHerb(id) then
		return
	end
	local v = GM.Tooltip.Price("convert", id)
	if not v then return end
	t:AddItemValueLine("Convert value", v)
end

-- Package manifest: Vendor
GM.Module.Register({
	id = "pkg:vendor",
	package = "Vendor",
	tab = false,
	views = { "vendor", "destroy" },
	tooltips = {
		entries = {
			{ section = "general", order = 30, key = "destroyTooltipFormat", set = "full",
				default = "simple", label = "Disenchant value",
				gloss = "Typical AH worth of the materials from disenchanting one. Only shown when it beats the vendor price.",
				fn = P_Destroy },
			{ section = "general", order = 31, key = "destroyTooltipFormat", set = "simple",
				default = "simple", label = "Disenchant value",
				gloss = "Typical AH worth of the materials from disenchanting one. Only shown when it beats the vendor price.",
				fn = P_Destroy },
			{ section = "general", order = 50, key = "convertTooltipFormat", set = "full",
				default = "none", hidden = true, label = "Convert value",
				gloss = "Worth of what this turns into (e.g. combining essences). Not active yet.",
				fn = P_Convert },
			{ section = "general", order = 51, key = "convertTooltipFormat", set = "simple",
				default = "none", hidden = true, label = "Convert value",
				gloss = "Worth of what this turns into (e.g. combining essences). Not active yet.",
				fn = P_Convert },
			{ section = "general", order = 60, key = "vendorBuyTooltip", set = true,
				default = false, label = "Buy from vendor",
				gloss = "What an NPC merchant charges you for one.",
				fn = P_VendorBuy },
			{ section = "general", order = 70, key = "vendorSellTooltip", set = true,
				default = true, label = "Sell to vendor",
				gloss = "What an NPC merchant pays you for one.",
				fn = P_VendorSell },
		},
	},
	commands = {
		{ "deprobe", CmdDeprobe, true },
		{ "destroydemo", function()
			if GM.Destroying.demo then
				GM.Destroying.demo = nil
				GM.Print("destroy demo data cleared")
				GM.View.Refresh("destroy")
			else
				GM.Destroying.SeedDemo()
				GM.Print("destroy demo data seeded — /goblin destroydemo to clear")
				GM.View.Show("destroy")
			end
		end },
		{ "vendor", function(arg)
			local sub = arg
			if sub:sub(1, 9) == "blacklist" then
				local a = strtrim(sub:sub(10))
				if a == "" then
					local n = 0
					for id in pairs(GoblinMindSettings
						and GoblinMindSettings.vendorBlacklist or {}) do
						n = n + 1
						GM.Print("  " .. GM.ItemName(id))
					end
					if n == 0 then GM.Print("vendor blacklist is empty") end
				else
					local pid = GM.ParseItemRef and GM.ParseItemRef(a)
					if pid then GM.Vendoring.BlacklistToggle(pid)
					else GM.Print("usage: /goblin vendor blacklist [item|i:id|link]") end
				end
				return
			end
			GM.View.Toggle("vendor")
		end, true },
	},
	locale = {
		["Buy from vendor"] = "Buy from vendor",
		["BUYBACK"] = "BUYBACK",
		["COLLAPSE ALL"] = "COLLAPSE ALL",
		["Compare the value of materials from destroying items."] = "Compare the value of materials from destroying items.",
		["Convert value"] = "Convert value",
		["demo data active — "] = "demo data active — ",
		["DESTROY"] = "DESTROY",
		["DESTROYING"] = "DESTROYING",
		["Disenchant value"] = "Disenchant value",
		["filter…"] = "filter…",
		["FLIPS ONLY"] = "FLIPS ONLY",
		["REPAIR"] = "REPAIR",
		["SCAN → PLAN"] = "SCAN → PLAN",
		["Sell to vendor"] = "Sell to vendor",
		["VENDOR"] = "VENDOR",
	},
})
