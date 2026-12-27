local _, GM = ...

local function A_RightText(id)
	local TT = GM.Tooltip
	local e = GM.ItemEntry(id, TT.CtxKey(id))
	local n = e and e.sup or 0
	local src, srcT = e and e._src, e and e._srcT
	local age = srcT and (time() - srcT) or GM.DataAge()
	local maxAge = GM.Model.Pref("dataMaxAge") or 7200
	local tag = src == "book" and " · your scan"
		or src == "mesh" and " · shared" or ""
	return GM.CC("text") .. format("%d listed", n) .. GM.CC("textDim")
		.. " · " .. GM.CC(age and age >= maxAge and "warn" or "textDim")
		.. (age and (GM.FmtAge(age) .. " ago") or "no scan yet")
		.. tag .. "|r"
end

local function P_MinBuyout(t, id)
	local v = GM.Tooltip.Price("dbminbuyout", id)
	if v then t:AddItemValueLine("Lowest buyout", v) end
end

local function P_Recent(t, id)
	local v = GM.Tooltip.Price("dbrecent", id)
	if v then t:AddItemValueLine("Recent price", v) end
end

local function P_Market(t, id, trend)
	local TT = GM.Tooltip
	local v = TT.Price("dbmarket", id)
	if not v then return end
	t:AddItemValueLine("Typical price", v, trend and TT.Trend(v, TT.Price("dbhistorical", id)) or nil)
end

local function P_Historical(t, id)
	local v = GM.Tooltip.Price("dbhistorical", id)
	if v then t:AddItemValueLine("Long-run price", v) end
end

local function P_RegionMarket(t, id, trend)
	local TT = GM.Tooltip
	local v = TT.Price("dbregionmarketavg", id)
	if not v then return end
	t:AddItemValueLine("Typical (region)", v,
		trend and TT.Trend(v, TT.Price("dbregionhistorical", id)) or nil)
end

local function P_RegionHistorical(t, id)
	local v = GM.Tooltip.Price("dbregionhistorical", id)
	if v then t:AddItemValueLine("Long-run (region)", v) end
end

local function P_RegionSale(t, id)
	local v = GM.Tooltip.Price("dbregionsale", id)
	if v then t:AddItemValueLine("Sold for (region)", v) end
end

local function P_RegionSaleRate(t, id)
	local v = GM.Tooltip.Price("dbregionsalepercent", id)
	if v then
		t:AddTextLine("Sell chance (region)", GM.CC("text")
			.. (v < 0.005 and "<1%" or format("%.0f%%", v * 100)) .. "|r")
	end
end

local function P_RegionSoldPerDay(t, id)
	local v = GM.Tooltip.Price("dbregionsalerate", id)
	if v then t:AddTextLine("Sold/day (region)", GM.CC("text") .. (GM.VelRate(v) or format("%0.1f", v)) .. "|r") end
end

local function P_Band(t, id)
	local TT = GM.Tooltip
	local e = GM.ItemEntry(id, TT.CtxKey(id))
	if e and e.p10 and e.p90 then
		t:AddTextLine("±15% of price",
			TT.MoneyFmt(e.p10) .. " – " .. TT.MoneyFmt(e.p90))
	end
end

local function P_VsTSM(t, id)
	local e = GM.ItemEntry(id, GM.Tooltip.CtxKey(id))
	local m = GM.TSMMarket(id)
	if e and e.p and m and m > 0 then
		local d = (e.p - m) / m * 100
		t:AddTextLine("vs TSM price", GM.CC(d >= 0.5 and "pos" or d <= -0.5 and "err" or "textDim")
			.. format("%+.0f%%", d) .. "|r")
	end
end

local function P_XMarket(t, id)
	local TT = GM.Tooltip
	local x = GM.XEntry and GM.XEntry(id, TT.CtxKey(id))
	local v = x and (x.mkt or x.p or x.mb)
	if not v then return end
	local e = GM.ItemEntry and GM.ItemEntry(id, TT.CtxKey(id))
	local suspect = GM.Venue and GM.Venue.SuspectSell
		and GM.Venue.SuspectSell(id, v, e and (e.mkt or e.p))
	t:AddTextLine(((GM.XHouse and GM.XHouse() or "neutral") == "neutral"
			and "Neutral" or "Faction") .. " market",
		GM.CC("textDim") .. TT.MoneyFmt(v)
		.. (x.vel and x.vel > 0
			and (" · vel " .. (GM.VelRate and GM.VelRate(x.vel)
				or x.vel) .. "/d")
			or "")
		.. (suspect and (GM.CC("warn") .. " · laundering?|r") or "")
		.. "|r")
end

local function P_Reset(t, id)
	local e = GM.ItemEntry(id, GM.Tooltip.CtxKey(id))
	local rs = e and e.reset
	if type(rs) == "table" then
		if not rs.below then return end
		t:AddTextLine("Bargain listed", GM.CC("warn") .. GM.Money(rs.below)
			.. (rs.gap and (" · flip ~" .. GM.Money(rs.gap) .. "/ea") or "")
			.. "|r")
	elseif type(rs) == "number" and rs > 0 then
		t:AddTextLine("Bargain listed", GM.CC("warn")
			.. (e.mb and GM.Money(e.mb) or "cheap")
			.. " · half price or less|r")
	end
end

local function P_LiveBook(t, id)
	local fresh = GM.AH.BookLive and GM.AH.BookLive()
	if not fresh then return end
	local mn, sup = GM.AH.BookMin(id), GM.AH.BookSupply(id)
	if mn then
		t:AddTextLine("Your scan", GM.CC("text") .. GM.Money(mn)
			.. (sup and (" · " .. sup .. " listed") or "") .. "|r")
	end
end

local function P_PostQuantity(t, id)
	local ops = GM.Groups.GetOps(id, "auctioning")
	if not ops then return end
	local cap, stack = tonumber(ops.postCap), tonumber(ops.stackSize)
	if not cap or cap == 0 then
		t:AddTextLine("Posts at a time", "not set") return end
	t:AddTextLine("Posts at a time", stack and stack > 0
		and format("%d stacks of %d", cap, stack) or tostring(cap))
end

local function P_OpPrices(t, id)
	local ops = GM.Groups.GetOps(id, "auctioning")
	if not ops then return end
	local minimum = GM.Groups.EvalOp(ops, "min", id)
	local normal = GM.Groups.EvalOp(ops, "normal", id)
	local maximum = GM.Groups.EvalOp(ops, "max", id)
	t:AddItemValuesLine("Post min/normal/max", minimum, normal, maximum)
end

local function P_ShoppingMax(t, id)
	local v = GM.Groups.EvalOp(GM.Groups.GetOps(id, "shopping"), "maxPrice", id)
	if v then t:AddItemValueLine("Shopping buys under", v) end
end

local function P_SniperBelow(t, id)
	local v = GM.Groups.EvalOp(GM.Groups.GetOps(id, "sniper"), "belowPrice", id)
	if v then t:AddItemValueLine("Sniper buys under", v) end
end

-- Package manifest: AH
GM.Module.Register({
	id = "pkg:ah",
	package = "AH",
	tab = false,
	views = { "ah", "market", "auctions", "xscan", "sniper" },
	options = {
		tuning = {
			{ key = "ah.model.cut", label = "Projected auction fee (fraction)",
				default = 0.05, min = 0, max = 0.99, group = "Auction House — Pricing and planning" },
			{ key = "ah.model.velocityEvents", label = "Confident sales sample floor",
				default = 5, min = 0, max = 100, group = "Auction House — Pricing and planning" },
			{ key = "ah.model.wallMultiple", label = "Solver ask-wall price cap (multiple)",
				default = 3, min = 1, max = 100, group = "Auction House — Pricing and planning" },
			{ key = "ah.pricing.vendorReject", label = "Vendor price reject threshold (copper)",
				default = 1000000, min = 1, max = 1000000, group = "Auction House — Pricing and planning" },
			{ key = "ah.pricing.farmVendorCap", label = "Farm vendor price cap (copper)",
				default = 50000, min = 0, max = 10000000, group = "Auction House — Pricing and planning" },
			{ key = "ah.pricing.farmAskCap", label = "Unconfirmed farm ask cap (copper)",
				default = 500000, min = 0, max = 100000000, group = "Auction House — Pricing and planning" },
			{ key = "ah.venue.deadband", label = "Venue switch margin (fraction)",
				default = 0.02, min = 0, max = 1, group = "Auction House — Venue and spreads" },
			{ key = "ah.venue.minSpread", label = "Arbitrage spread floor (fraction)",
				default = 0.1, min = 0, max = 10, group = "Auction House — Venue and spreads" },
			{ key = "ah.venue.minTotal", label = "Arbitrage trip profit floor (copper)",
				default = 50000, min = 0, max = 100000000, group = "Auction House — Venue and spreads" },
			{ key = "ah.venue.launderMarket", label = "Laundering check vs market (multiple)",
				default = 20, min = 1, max = 1000, group = "Auction House — Venue and spreads" },
			{ key = "ah.venue.launderVendor", label = "Laundering check vs vendor (multiple)",
				default = 50, min = 1, max = 1000, group = "Auction House — Venue and spreads" },
			{ key = "ah.venue.buyWarning", label = "Cross-venue buy warning gap (fraction)",
				default = 0.05, min = 0, max = 0.99, group = "Auction House — Venue and spreads" },
			{ key = "ah.intel.stepGap", label = "Exact ladder step (copper)",
				default = 1, min = 1, max = 10000, group = "Auction House — Market intel" },
			{ key = "ah.intel.stepPct", label = "Micro-step cap (fraction)",
				default = 0.02, min = 0, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.stepMin", label = "Ladder step chain minimum",
				default = 3, min = 2, max = 100, group = "Auction House — Market intel" },
			{ key = "ah.intel.stepSellerShare", label = "Ladder seller concentration (fraction)",
				default = 0.5, min = 0.01, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.baitDrop", label = "Bait ceiling vs next ask (fraction)",
				default = 0.6, min = 0, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.baitMedian", label = "Bait ceiling vs median (fraction)",
				default = 0.45, min = 0, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallMin", label = "Seller wall listing minimum",
				default = 4, min = 1, max = 100, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallShare", label = "Seller share of book (fraction)",
				default = 0.35, min = 0, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallTop", label = "Cheapest wall window size",
				default = 6, min = 1, max = 100, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallTopMin", label = "Wall listings in cheapest window",
				default = 3, min = 1, max = 100, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallTopShare", label = "Wall share of cheapest window (fraction)",
				default = 0.5, min = 0, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallHeldShare", label = "Repost fingerprint retention (fraction)",
				default = 0.5, min = 0, max = 1, group = "Auction House — Market intel" },
			{ key = "ah.intel.suspectAt", label = "Suspicion score threshold",
				default = 4, min = 0, max = 100, group = "Auction House — Market intel" },
			{ key = "ah.intel.suspectHalfLife", label = "Suspicion score half-life (seconds)",
				default = 259200, min = 1, max = 2592000, group = "Auction House — Market intel" },
			{ key = "ah.intel.obsMin", label = "Suspect observation minimum",
				default = 2, min = 1, max = 100, group = "Auction House — Market intel" },
			{ key = "ah.intel.obsBucket", label = "Intel observation window (seconds)",
				default = 900, min = 1, max = 86400, group = "Auction House — Market intel" },
			{ key = "ah.intel.baitPoints", label = "Bait evidence points",
				default = 2, min = 0, max = 20, group = "Auction House — Market intel" },
			{ key = "ah.intel.stepPoints", label = "Ladder evidence points",
				default = 1, min = 0, max = 20, group = "Auction House — Market intel" },
			{ key = "ah.intel.wallPoints", label = "Wall evidence points",
				default = 2, min = 0, max = 20, group = "Auction House — Market intel" },
		},
		page = "general",
		fields = {
			{
				label = "Data stale after (sec)", kind = "num", order = 4,
				get = function() return GM.Model.Pref("dataMaxAge") or "" end,
				set = function(v)
					GM.Model.SetPref("dataMaxAge", max(60, floor(v)))
				end,
			},
			{
				label = "Auto-scan while AH open", kind = "bool", order = 6,
				get = function() return GM.AH.AutoScanOn() end,
				set = function(v) GM.AH.SetAutoScan(v) end,
			},
			{
				label = "Market item autoscan", kind = "bool", order = 7,
				get = function()
					return GM.Model.Pref("mktAutoscan") and true or false
				end,
				set = function(v)
					GM.Model.SetPref("mktAutoscan", v and true or nil)
				end,
			},
		},
	},
	tooltips = {
		sections = {
			{
				id = "auctiondb", order = 20,
				heading = "Auction House", name = "Auction House",
				module = "AuctionDB",
				right = A_RightText,
				entries = {
					{ key = "minBuyout", module = "AuctionDB", set = true, default = true,
						label = "Lowest buyout",
						gloss = "Cheapest buyout on the Auction House right now, per item.",
						fn = P_MinBuyout },
					{ key = "marketValueRecent", module = "AuctionDB", set = true, default = false,
						label = "Recent price",
						gloss = "Market price weighted toward the latest scans.",
						fn = P_Recent },
					{ key = "marketValue", module = "AuctionDB", set = "noTrend", default = "withTrend",
						label = "Typical price",
						gloss = "What this usually goes for, averaged over recent days with odd listings ignored.",
						fn = function(t, id) P_Market(t, id, false) end },
					{ key = "marketValue", module = "AuctionDB", set = "withTrend", default = "withTrend",
						label = "Typical price",
						gloss = "What this usually goes for, averaged over recent days with odd listings ignored. The % compares it with the long-run price.",
						fn = function(t, id) P_Market(t, id, true) end },
					{ key = "historical", module = "AuctionDB", set = true, default = false,
						label = "Long-run price",
						gloss = "Average over a longer stretch (up to 60 days on TSM data, 14 on your own scans).",
						fn = P_Historical },
					{ key = "xMarket", module = "AuctionDB", set = true, default = true,
						label = "Cross-market",
						gloss = "The other auction house's own market price and sales rate — neutral at your faction AH, faction at a goblin house. Shown dimmed — a second opinion, not the local price.",
						fn = P_XMarket },
					{ key = "altMinBuyout", module = "AuctionDB", set = true, default = false, hidden = true, fn = function() end },
					{ key = "altMarketValueRecent", module = "AuctionDB", set = true, default = false, hidden = true, fn = function() end },
					{ key = "altMarketValue", module = "AuctionDB", set = "noTrend", default = "none", hidden = true, fn = function() end },
					{ key = "altMarketValue", module = "AuctionDB", set = "withTrend", default = "none", hidden = true, fn = function() end },
					{ key = "altHistorical", module = "AuctionDB", set = true, default = false, hidden = true, fn = function() end },
					{ key = "regionMarketValue", module = "AuctionDB", set = "noTrend", default = "none",
						label = "Typical (region)",
						gloss = "Typical price averaged across every realm in your region.",
						fn = function(t, id) P_RegionMarket(t, id, false) end },
					{ key = "regionMarketValue", module = "AuctionDB", set = "withTrend", default = "none",
						label = "Typical (region)",
						gloss = "Typical price averaged across every realm in your region.",
						fn = function(t, id) P_RegionMarket(t, id, true) end },
					{ key = "regionHistorical", module = "AuctionDB", set = true, default = false,
						label = "Long-run (region)",
						gloss = "Long-run price across the whole region.",
						fn = P_RegionHistorical },
					{ key = "regionSale", module = "AuctionDB", set = true, default = false,
						label = "Sold for (region)",
						gloss = "Average price that actually sold, not just listed. Can come from this realm's scans when fresher.",
						fn = P_RegionSale },
					{ key = "regionSalePercent", module = "AuctionDB", set = true, default = true,
						label = "Sell chance (region)",
						gloss = "How often a listing actually sells instead of expiring. 33% ≈ 1 sale per 3 posts.",
						fn = P_RegionSaleRate },
					{ key = "regionSoldPerDay", module = "AuctionDB", set = true, default = true,
						label = "Sold/day (region)",
						gloss = "Average number sold per day per Auction House. High = sells fast.",
						fn = P_RegionSoldPerDay },
					{ key = "band", module = "AuctionDB", set = true, default = false,
						label = "±15% of price", settingLabel = "±15% reference",
						gloss = "A fixed ±15% around the typical price, for reference only. It is not a forecast.",
						fn = P_Band },
					{ key = "vsTSM", module = "AuctionDB", set = true, default = false,
						label = "vs TSM price",
						gloss = "How GoblinMind's price compares with TradeSkillMaster's. Only shown when TSM is installed.",
						fn = P_VsTSM },
					{ key = "resetSignal", module = "AuctionDB", set = true, default = false,
						label = "Bargain listed",
						gloss = "Someone is listing well under the typical price. Buying those and reposting could earn about this much.",
						fn = P_Reset },
					{ key = "liveBook", module = "AuctionDB", set = true, default = false,
						label = "Your scan", settingLabel = "Your latest scan",
						gloss = "Lowest price and count from your own latest AH scan.",
						fn = P_LiveBook },
				},
			},
			{
				id = "auctioning", order = 40,
				heading = "Your posting rules", name = "Your posting rules",
				module = "Auctioning",
				entries = {
					{ key = "postQuantity", module = "Auctioning", set = true, default = false,
						label = "Posts at a time",
						gloss = "How many auctions your rules post in one go.",
						fn = P_PostQuantity },
					{ key = "operationPrices", module = "Auctioning", set = true, default = false,
						label = "Post min/normal/max",
						gloss = "The floor, normal, and ceiling prices your auctioning rules use.",
						fn = P_OpPrices },
				},
			},
			{
				id = "shopping", order = 60,
				heading = "Shopping list", name = "Shopping list",
				module = "Shopping",
				entries = {
					{ key = "maxPrice", module = "Shopping", set = true, default = false,
						label = "Shopping buys under",
						gloss = "Your shopping list only buys this below this price.",
						fn = P_ShoppingMax },
				},
			},
			{
				id = "sniper", order = 70,
				heading = "Sniper", name = "Sniper", module = "Sniper",
				entries = {
					{ key = "belowPrice", module = "Sniper", set = true, default = false,
						label = "Sniper buys under",
						gloss = "Your sniper flags listings below this price.",
						fn = P_SniperBelow },
				},
			},
		},
	},
	commands = {
		{ "ahfaction", function(arg)
			local sub = GetSubZoneText and GetSubZoneText()
			if not (GM.AH.open and sub and sub ~= "") then
				GM.Print("open the auction house first")
				return
			end
			local want = arg and arg:lower()
			if want ~= "neutral" and want ~= "faction" then
				GM.Print("usage: /goblin ahfaction neutral|faction"
					.. " — teaching the " .. sub .. " house")
				return
			end
			GM.db.ahHouses = GM.db.ahHouses or {}
			GM.db.ahHouses[sub] = want == "neutral"
			GM.AH.neutralHouse = GM.AH.IsNeutralHouse()
			GM.AH.RestoreBook()
			GM.Print(format("%s house learned as %s", sub,
				GM.AH.neutralHouse and "NEUTRAL" or "faction"))
		end, true },
		{ "intel", function() GM.Intel.Dump() end, true },
		{ "ahdump", function(arg)
			local pid = tonumber(arg) or (GM.ParseItemRef and GM.ParseItemRef(arg))
			GM.AH.DumpRows(pid ~= "" and pid or nil)
		end, true },
		{ { "autoscan", "autosc" }, function(arg)
			local sub = (arg or ""):match("^%s*(%S*)") or ""
			if sub == "on" then GM.AH.SetAutoScan(true)
			elseif sub == "off" then GM.AH.SetAutoScan(false)
			else GM.AH.SetAutoScan(not GM.AH.AutoScanOn()) end
			GM.Print(format("auto-scan %s%s — book refreshes while the AH is open",
				GM.AH.AutoScanOn() and GM.CC("pos") .. "on" or GM.CC("textDim") .. "off",
				"|r"))
		end, true },
	},
	locale = {
		["+ SAVE CURRENT"] = "+ SAVE CURRENT",
		["+/EA"] = "+/EA",
		["1H Axes"] = "1H Axes",
		["1H Maces"] = "1H Maces",
		["1H Swords"] = "1H Swords",
		["2H Axes"] = "2H Axes",
		["2H Maces"] = "2H Maces",
		["2H Swords"] = "2H Swords",
		["All Items"] = "All Items",
		["Ammo"] = "Ammo",
		["Arbitrage spread floor (fraction)"] = "Arbitrage spread floor (fraction)",
		["Arbitrage trip profit floor (copper)"] = "Arbitrage trip profit floor (copper)",
		["Armor"] = "Armor",
		["Arrows"] = "Arrows",
		["Ask Book"] = "Ask Book",
		["AUCTION HOUSE"] = "AUCTION HOUSE",
		["Auction House — Market intel"] = "Auction House — Market intel",
		["Auction House — Pricing and planning"] = "Auction House — Pricing and planning",
		["Auction House — Venue and spreads"] = "Auction House — Venue and spreads",
		["AUTO"] = "AUTO",
		["Auto"] = "Auto",
		["Auto-scan while AH open"] = "Auto-scan while AH open",
		["BAGS"] = "BAGS",
		["bags"] = "bags",
		["Bait ceiling vs median (fraction)"] = "Bait ceiling vs median (fraction)",
		["Bait ceiling vs next ask (fraction)"] = "Bait ceiling vs next ask (fraction)",
		["Bait evidence points"] = "Bait evidence points",
		["Bandages"] = "Bandages",
		["Bargain listed"] = "Bargain listed",
		["BID"] = "BID",
		["bid"] = "bid",
		["Bid +1c"] = "Bid +1c",
		["Books"] = "Books",
		["Bows"] = "Bows",
		["BROWSE"] = "BROWSE",
		["Bullets"] = "Bullets",
		["Buy"] = "Buy",
		["Buy now"] = "Buy now",
		["Buy this lot"] = "Buy this lot",
		["BUYOUT / EA"] = "BUYOUT / EA",
		["CANCEL SCAN"] = "CANCEL SCAN",
		["Cheapest wall window size"] = "Cheapest wall window size",
		["Checking…"] = "Checking…",
		["CLASS"] = "CLASS",
		["class: "] = "class: ",
		["class: any"] = "class: any",
		["CLEAR DONE"] = "CLEAR DONE",
		["Click a row to select · Buy or Bid +1c checks the listing first · Shift-click = plan · × dismisses"] = "Click a row to select · Buy or Bid +1c checks the listing first · Shift-click = plan · × dismisses",
		["Cloth"] = "Cloth",
		["CONF"] = "CONF",
		["Confident sales sample floor"] = "Confident sales sample floor",
		["Confirm"] = "Confirm",
		["Consumables"] = "Consumables",
		["Containers"] = "Containers",
		["Cross vs mkt"] = "Cross vs mkt",
		["Cross-market"] = "Cross-market",
		["Cross-market buyout"] = "Cross-market buyout",
		["Cross-market sales"] = "Cross-market sales",
		["Cross-venue buy warning gap (fraction)"] = "Cross-venue buy warning gap (fraction)",
		["Crossbows"] = "Crossbows",
		["Daggers"] = "Daggers",
		["Data stale after (sec)"] = "Data stale after (sec)",
		["Depth"] = "Depth",
		["Devices"] = "Devices",
		["Elemental"] = "Elemental",
		["Elixirs"] = "Elixirs",
		["Exact ladder step (copper)"] = "Exact ladder step (copper)",
		["Execute"] = "Execute",
		["Explosives"] = "Explosives",
		["Farm vendor price cap (copper)"] = "Farm vendor price cap (copper)",
		["FILTER"] = "FILTER",
		["Fist"] = "Fist",
		["Flasks"] = "Flasks",
		["Food & Drink"] = "Food & Drink",
		["FULL SCAN"] = "FULL SCAN",
		["Gem"] = "Gem",
		["GOLD"] = "GOLD",
		["Guns"] = "Guns",
		["Herb"] = "Herb",
		["Herbs"] = "Herbs",
		["Historic"] = "Historic",
		["Holiday"] = "Holiday",
		["Idols"] = "Idols",
		["Intel"] = "Intel",
		["Intel observation window (seconds)"] = "Intel observation window (seconds)",
		["Item Enhancements"] = "Item Enhancements",
		["Jewelcrafting"] = "Jewelcrafting",
		["Junk"] = "Junk",
		["Ladder evidence points"] = "Ladder evidence points",
		["Ladder seller concentration (fraction)"] = "Ladder seller concentration (fraction)",
		["Ladder step chain minimum"] = "Ladder step chain minimum",
		["Last refreshed %s ago"] = "Last refreshed %s ago",
		["Laundering check vs market (multiple)"] = "Laundering check vs market (multiple)",
		["Laundering check vs vendor (multiple)"] = "Laundering check vs vendor (multiple)",
		["Leather"] = "Leather",
		["Librams"] = "Librams",
		["Live"] = "Live",
		["Long-run (region)"] = "Long-run (region)",
		["Long-run price"] = "Long-run price",
		["Lots"] = "Lots",
		["Lowest buyout"] = "Lowest buyout",
		["Mail"] = "Mail",
		["market"] = "market",
		["Market item autoscan"] = "Market item autoscan",
		["Market value"] = "Market value",
		["Meat"] = "Meat",
		["Metal & Stone"] = "Metal & Stone",
		["Micro-step cap (fraction)"] = "Micro-step cap (fraction)",
		["Min buyout"] = "Min buyout",
		["Min excl. mine"] = "Min excl. mine",
		["mine"] = "mine",
		["Misc"] = "Misc",
		["Mounts"] = "Mounts",
		["MY AUCTIONS"] = "MY AUCTIONS",
		["name…"] = "name…",
		["Neutral AH (Blackwater)"] = "Neutral AH (Blackwater)",
		["Not yet refreshed"] = "Not yet refreshed",
		["Numbers"] = "Numbers",
		["open the auction house first"] = "open the auction house first",
		["open the auction house — resets dock at the bottom of its window"] = "open the auction house — resets dock at the bottom of its window",
		["Other"] = "Other",
		["Parts"] = "Parts",
		["Pets"] = "Pets",
		["pick an item in the planner first"] = "pick an item in the planner first",
		["Plan"] = "Plan",
		["Polearms"] = "Polearms",
		["POST"] = "POST",
		["Post min/normal/max"] = "Post min/normal/max",
		["POST SCAN"] = "POST SCAN",
		["POSTED"] = "POSTED",
		["Posts at a time"] = "Posts at a time",
		["Potions"] = "Potions",
		["Price"] = "Price",
		["Projected auction fee (fraction)"] = "Projected auction fee (fraction)",
		["Quest Items"] = "Quest Items",
		["RARITY"] = "RARITY",
		["rarity: "] = "rarity: ",
		["rarity: any"] = "rarity: any",
		["Reagents"] = "Reagents",
		["Recent"] = "Recent",
		["Recent price"] = "Recent price",
		["Recipes"] = "Recipes",
		["Region market"] = "Region market",
		["Repost fingerprint retention (fraction)"] = "Repost fingerprint retention (fraction)",
		["Rescan"] = "Rescan",
		["Review listings, bids and bag posting decisions."] = "Review listings, bids and bag posting decisions.",
		["Sales/day"] = "Sales/day",
		["SAVED"] = "SAVED",
		["Scrolls"] = "Scrolls",
		["search…"] = "search…",
		["Sell chance (region)"] = "Sell chance (region)",
		["SELL NET"] = "SELL NET",
		["Seller share of book (fraction)"] = "Seller share of book (fraction)",
		["Seller wall listing minimum"] = "Seller wall listing minimum",
		["Shields"] = "Shields",
		["Shift-click: buy out every lot up to this price"] = "Shift-click: buy out every lot up to this price",
		["SHOP"] = "SHOP",
		["shop"] = "shop",
		["Shopping buys under"] = "Shopping buys under",
		["SHOPPING SCAN"] = "SHOPPING SCAN",
		["Skip"] = "Skip",
		["SLOT"] = "SLOT",
		["slot: "] = "slot: ",
		["slot: any"] = "slot: any",
		["SNAPSHOT"] = "SNAPSHOT",
		["SNIPER"] = "SNIPER",
		["sniper"] = "sniper",
		["Sniper buys under"] = "Sniper buys under",
		["Sold for (region)"] = "Sold for (region)",
		["Sold/day (region)"] = "Sold/day (region)",
		["Solver ask-wall price cap (multiple)"] = "Solver ask-wall price cap (multiple)",
		["SOON"] = "SOON",
		["soon"] = "soon",
		["Soul"] = "Soul",
		["Source"] = "Source",
		["Staves"] = "Staves",
		["Supply"] = "Supply",
		["Suspect observation minimum"] = "Suspect observation minimum",
		["Suspicion score half-life (seconds)"] = "Suspicion score half-life (seconds)",
		["Suspicion score threshold"] = "Suspicion score threshold",
		["target — drop · shift-click · [link]"] = "target — drop · shift-click · [link]",
		["Thrown"] = "Thrown",
		["TOTAL"] = "TOTAL",
		["Totems"] = "Totems",
		["Trade Goods"] = "Trade Goods",
		["Typical (region)"] = "Typical (region)",
		["Typical price"] = "Typical price",
		["Unconfirmed farm ask cap (copper)"] = "Unconfirmed farm ask cap (copper)",
		["usage: /goblin ladder <max unit price, e.g. 12g50s> [qty]"] = "usage: /goblin ladder <max unit price, e.g. 12g50s> [qty]",
		["VEL"] = "VEL",
		["Vendor price reject threshold (copper)"] = "Vendor price reject threshold (copper)",
		["Venue switch margin (fraction)"] = "Venue switch margin (fraction)",
		["vs TSM price"] = "vs TSM price",
		["Wall evidence points"] = "Wall evidence points",
		["Wall listings in cheapest window"] = "Wall listings in cheapest window",
		["Wall share of cheapest window (fraction)"] = "Wall share of cheapest window (fraction)",
		["Wands"] = "Wands",
		["Weapons"] = "Weapons",
		["X-SCAN"] = "X-SCAN",
		["xs"] = "xs",
		["Your scan"] = "Your scan",
		["±15% of price"] = "±15% of price",
		["×N"] = "×N",
	},
})
