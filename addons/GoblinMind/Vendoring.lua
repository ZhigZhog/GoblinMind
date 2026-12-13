local _, GM = ...

-- Part 10b: vendor helpers at merchants. Buy: merchant items priced
-- below market (vendor flips) → one BuyMerchantItem per click. Sell:
-- bag items whose group op says autoSell (poor-quality junk by
-- default) → one UseContainerItem sell per click. Both stay
-- click-per-step; `autoBuy`/`autoSell` are flags on the plan, never
-- unattended actions.

GM.Vendoring = {}
local V = GM.Vendoring

local UseItem = C_Container and C_Container.UseContainerItem
	or UseContainerItem
local SplitItem = C_Container and C_Container.SplitContainerItem
	or SplitContainerItem
local PickupItem = C_Container and C_Container.PickupContainerItem
	or PickupContainerItem

local function MerchantOpen()
	return MerchantFrame and MerchantFrame:IsShown()
end
-- the plan executor's vendor gate checks this the same way the
-- AH gate checks GM.AH.open
V.MerchantOpen = MerchantOpen

local function MerchantItemID(index)
	local link = GetMerchantItemLink and GetMerchantItemLink(index)
	return GM.LinkID(link)
end

-- learned vendor stock: every merchant visit records which items are
-- sold in unlimited quantity (numAvailable == -1 on this client).
-- The reset planner excludes them — infinite supply kills the thesis.
function V.IsVendorInfinite(id)
	GoblinMindHistory = GoblinMindHistory or {}
	local s = GoblinMindHistory.vendorInfinite
	return s and id and s[id] and true or nil
end

local function LearnMerchantStock()
	if not MerchantOpen() then return end
	local info = C_MerchantFrame and C_MerchantFrame.GetItemInfo
	local n = GetMerchantNumItems and GetMerchantNumItems() or 0
	if not (info and n > 0) then return end
	GoblinMindHistory = GoblinMindHistory or {}
	local s = GoblinMindHistory.vendorInfinite or {}
	for i = 1, n do
		local id = MerchantItemID(i)
		local inf = id and info(i)
		if id and inf and inf.numAvailable == -1 then
			s[id] = true
		end
	end
	GoblinMindHistory.vendorInfinite = s
end

-- scan merchant stock: items cheaper than our market value
function V.BuyScan()
	if not MerchantOpen() then
		return nil, "open a merchant first"
	end
	local steps = {}
	local n = GetMerchantNumItems and GetMerchantNumItems() or 0
	for i = 1, n do
		local id = MerchantItemID(i)
		local e = id and GM.ItemEntry(id)
		if id and e and e.p then
			-- Forever: C_MerchantFrame.GetItemInfo → {price, stackCount,
			-- numAvailable, hasExtendedCost}; price = full-stack cost
			local info = C_MerchantFrame and C_MerchantFrame.GetItemInfo
				and C_MerchantFrame.GetItemInfo(i)
			local unit = info and info.stackCount and info.stackCount > 0
				and info.price and info.price / info.stackCount
			if unit and not info.hasExtendedCost
				and info.numAvailable ~= 0 and info.numAvailable ~= -1
				and unit < e.p * 0.85 then
				local qty = info.stackCount
				-- sub-copper units (arrows etc.) floor to 0c — show
				-- stack-vs-stack instead: honest at every price level
				tinsert(steps, { kind = "vendbuy", itemID = id,
					qty = qty or 1, index = i, cost = info.price,
					name = GM.ItemName(id),
					desc = format("%s for %d vs %s market",
						GM.Money(info.price), qty,
						GM.Money(e.p * (qty or 1))) })
			end
		end
	end
	return steps
end

-- user-managed sell blacklist: /goblin vendor blacklist <item>, or
-- right-click a row on the vendor window's SELL tab
function V.IsBlacklisted(itemID)
	local bl = GoblinMindSettings and GoblinMindSettings.vendorBlacklist
	return bl and bl[itemID] or false
end

function V.BlacklistToggle(itemID)
	GoblinMindSettings.vendorBlacklist =
		GoblinMindSettings.vendorBlacklist or {}
	local bl = GoblinMindSettings.vendorBlacklist
	bl[itemID] = not bl[itemID] or nil
	GM.Print((bl[itemID] and "vendor blacklist: +" or "vendor blacklist: -")
		.. GM.ItemName(itemID))
	return bl[itemID]
end

-- scan bags: poor-quality items in groups flagged autoSell
function V.SellScan()
	local steps = {}
	for _, s in ipairs(GM.Banking.BagSlots()) do
		if s.itemID then
			local g = GM.Groups.GroupForItem(s.itemID)
			if g then
				local ops = GM.Groups.GetOpsForPath(g, "vendoring")
				if ops.autoSell then
					local sell = GM.ItemQuality(s.itemID) == 0
						and GM.VendorSellPrice(s.itemID)
					if sell and not V.IsBlacklisted(s.itemID) then
						tinsert(steps, { kind = "vendsell",
							bag = s.bag, slot = s.slot, link = s.link,
							guid = GM.Banking.StackGUID(s.bag, s.slot),
							itemID = s.itemID, qty = s.count,
							name = GM.ItemName(s.itemID),
							desc = "junk → vendor " .. GM.Money(sell * s.count) })
					end
				end
			end
		end
	end
	return steps
end

function V.Scan()
	if not MerchantOpen() then
		GM.Print(GM.CC("warn") .. "vendoring needs a merchant open|r")
		return
	end
	local steps = V.SellScan()
	local buys = V.BuyScan() or {}
	for _, s in ipairs(buys) do steps[#steps + 1] = s end
	if #steps == 0 then
		GM.Print(GM.CC("textDim") .. "vendoring: nothing flagged|r")
		return
	end
	GM.PlanQueue.SetScanPlan({ steps = steps, mode = "vendoring",
		itemCount = #steps })
	GM.PlanQueue.Show()
end

function V.BuyCount(itemID)
	local count = C_Item and C_Item.GetItemCount or GetItemCount
	return count and count(itemID) or GM.BagCount(itemID)
end

local function DoBuy(step, qty)
	if not MerchantOpen() then return "bounce", "merchant closed" end
	local idx = step.index
	-- a captured index can drift if the merchant list reloaded since
	-- the scan — verify the slot still holds the item before spending
	if idx and step.itemID and MerchantItemID(idx) ~= step.itemID then
		idx = nil
	end
	if not idx and step.itemID then
		-- plan-emitted steps carry no slot — find it live
		for i = 1, GetMerchantNumItems and GetMerchantNumItems() or 0 do
			if MerchantItemID(i) == step.itemID then
				idx = i break
			end
		end
	end
	if not idx then return "bounce", "vendor doesn't stock it" end
	-- MerchantBuy chunks past the stack cap — a raw call with
	-- step.qty > max fails the whole purchase ("Internal Bag Error")
	GM.MerchantBuy(idx, qty)
	return "submitted"
end

local function ReadSellSlot(target, itemID, link)
	local info = C_Container.GetContainerItemInfo(target.bag, target.slot)
	if not info or info.itemID ~= itemID or (link and info.hyperlink ~= link)
		or (target.guid and GM.Banking.StackGUID(target.bag, target.slot) ~= target.guid) then
		return nil
	end
	return info
end

local function StageSplit(step)
	if not (SplitItem and PickupItem and GetCursorInfo and ClearCursor) then
		return nil, "stack splitting is unavailable"
	end
	local dst = GM.Banking.EmptyBagSlot(step.itemID)
	if not dst then return nil, "need a free bag slot to split the stack" end
	SplitItem(step.bag, step.slot, step.qty)
	local kind, id = GetCursorInfo()
	if kind ~= "item" or id ~= step.itemID then
		if kind then ClearCursor() end
		return nil, "could not split the stack"
	end
	PickupItem(dst.bag, dst.slot)
	if GetCursorInfo() then
		ClearCursor()
		return nil, "could not place the split stack"
	end
	-- Keep the original source pinned; a retry may sell only the staged
	-- split, never split a second batch out of the source.
	step.sellSplit = dst
	local info = ReadSellSlot(dst, step.itemID, step.link)
	if not info or info.stackCount ~= step.qty then
		return nil, "could not verify the split stack — rescan"
	end
	dst.guid = GM.Banking.StackGUID(dst.bag, dst.slot)
	dst.verified = true
	return info
end

local function DoSell(step)
	if not step.manual and V.IsBlacklisted(step.itemID) then
		return "bounce", "vendor sale blacklisted"
	end
	if not MerchantOpen() then
		return "bounce", "merchant closed"
	end
	if not (step.bag and step.slot and step.itemID and step.qty
		and step.qty > 0 and step.qty == math.floor(step.qty)
		and UseItem and C_Container and C_Container.GetContainerItemInfo) then
		return "bounce", "no approved bag stack — rescan"
	end
	if GetCursorInfo and GetCursorInfo() then
		return nil, "cursor is occupied"
	end
	local target = step.sellSplit or step
	local info = ReadSellSlot(target, step.itemID, step.link)
	if not info or not info.stackCount or info.stackCount < step.qty
		or (step.sellSplit and (not target.verified or info.stackCount ~= step.qty)) then
		return "bounce", "approved stack changed — rescan"
	end
	if info.isLocked then return nil, "bag slot is locked — try again" end
	if info.stackCount > step.qty then
		local reason
		info, reason = StageSplit(step)
		if not info then return nil, reason end
		target = step.sellSplit
		if info.isLocked then return nil, "split stack is locked — try again" end
	end
	UseItem(target.bag, target.slot)
	return true
end

function V.Execute(step, qty)
	if step.kind == "vendbuy" then return DoBuy(step, qty or step.qty) end
	if step.kind == "vendsell" then return DoSell(step) end
end

-- ==== universal merchant movement detection ====
-- Every vendor sale lands in the buyback list no matter who made it
-- — our vendoring UI, destroy plans, or a bare Blizzard right-click.
-- Diffing the slots is the single detector for sells: new qty = a
-- sale (vendor leg). A vanished row can be a buyback or an eviction
-- from the capped list. Global hooks journal manual purchases;
-- GM.MerchantBuy's own calls set _hookSkip so they don't double.
local BUYBACK_CAPACITY = 12
local bbSnap = {}
local merchantMoney

function V.BuybackTerms(index)
	if GetBuybackItemInfo then
		local _, _, price, qty = GetBuybackItemInfo(index)
		return price, qty
	end
end

local function ReadBuyback()
	local out = {}
	local n = GetNumBuybackItems and GetNumBuybackItems() or 0
	for i = 1, n do
		local link = GetBuybackItemLink and GetBuybackItemLink(i)
		local price, qty = V.BuybackTerms(i)
		local id = GM.LinkID(link)
		if id then
			out[i] = { id = id, qty = qty or 1, price = price or 0 }
		end
	end
	return out, n
end

local function LastUnit(snap, id)
	for _, e in pairs(snap) do
		if e.id == id and e.qty > 0 and e.price > 0 then
			return e.price / e.qty
		end
	end
end

-- the price authority — ONE place that knows which field answers
-- "what did this cost" per vendor movement. Forever drops merchant
-- and buyback price fields on some items, so every buy-side value
-- is provisional: the real basis is the money outflow ExpectBuy
-- pairs. Sells have no outflow — the sellPrice IS the truth.
V.Price = {
	-- sell: the item's own sellPrice — a merchant pays exactly that
	sell = function(id) return GM.VendorSellPrice(id) end,
	-- buy: the merchant slot's price per purchase unit
	buy = function(idx)
		local ok, price, q = pcall(function()
			local _, _, p, qq = GetMerchantItemInfo(idx)
			return p, qq end)
		if ok and price and price > 0 then return price / (q or 1) end
	end,
	-- buyback: the row's own price, else the sellPrice it paid
	buyback = function(e)
		if e.price and e.price > 0 then return e.price / e.qty end
		return V.Price.sell(e.id)
	end,
}

local function BuybackDiff()
	local now, slotCount = ReadBuyback()
	local before, after = {}, {}
	for _, e in pairs(bbSnap) do
		before[e.id] = (before[e.id] or 0) + e.qty
	end
	for _, e in pairs(now) do
		after[e.id] = (after[e.id] or 0) + e.qty
	end
	-- buybacks the BuybackItem hook already journaled: the diff must
	-- not count them again. Entries expire — a failed buyback leaves
	-- the stamp around ~5s then it's ignored
	local function Vanished(id, q)
		local j = V._bbJourn and V._bbJourn[id]
		if j and time() - j.t > 5 then
			V._bbJourn[id] = nil j = nil
		end
		if j then
			local c = math.min(j.qty, q)
			j.qty = j.qty - c
			if j.qty <= 0 then V._bbJourn[id] = nil end
			q = q - c
		end
		-- A sale can evict an older stack when the list fills up.
		-- Without the hook, a disappearance at capacity isn't proof of a buy.
		if q <= 0 or slotCount >= BUYBACK_CAPACITY then return end
		-- the money outflow is the real basis; the row/sell price
		-- is only the fallback when no delta ever arrives
		GM.Ledger.ExpectBuy(id, q,
			LastUnit(bbSnap, id) or V.Price.sell(id))
	end
	for id, q in pairs(after) do
		local d = q - (before[id] or 0)
		if d > 0 then
			GM.Ledger.Record("vendor", { itemID = id, qty = d,
				unit = LastUnit(now, id) or V.Price.sell(id) })
		elseif d < 0 then
			Vanished(id, -d)
		end
	end
	for id, q in pairs(before) do
		if not after[id] then Vanished(id, q) end
	end
	bbSnap = now
end

local bbf = CreateFrame("Frame")
pcall(bbf.RegisterEvent, bbf, "MERCHANT_SHOW")
pcall(bbf.RegisterEvent, bbf, "MERCHANT_CLOSED")
pcall(bbf.RegisterEvent, bbf, "MERCHANT_UPDATE")
pcall(bbf.RegisterEvent, bbf, "BUYBACK_UPDATE")
bbf:SetScript("OnEvent", function(_, e)
	if e == "MERCHANT_SHOW" then
		merchantMoney = GetMoney and GetMoney()
		bbSnap = ReadBuyback()
		LearnMerchantStock()
	elseif e == "MERCHANT_CLOSED" then
		merchantMoney = nil
	elseif e == "MERCHANT_UPDATE" then
		LearnMerchantStock()
		BuybackDiff()
	else
		BuybackDiff()
	end
end)

if hooksecurefunc then
	hooksecurefunc("BuyMerchantItem", function(idx, count)
		if V._hookSkip then return end
		-- inside a pcall'd BuyMerchantItem the post-hook's errors
		-- would mark the purchase failed — journal defensively
		pcall(function()
			local link = GetMerchantItemLink
				and GetMerchantItemLink(idx)
			local id = link and GM.LinkID(link)
			if not id then return end
			if merchantMoney and GM.Ledger.SeedMoney then
				GM.Ledger.SeedMoney(merchantMoney)
			end
			-- always defer to the money outflow for the real cost;
			-- the merchant price is only the no-delta fallback
			GM.Ledger.ExpectBuy(id, count or 1, V.Price.buy(idx))
		end)
	end)
	-- buyback purchases aren't BuyMerchantItem — BuybackItem is its
	-- own call. The slot's already cleared post-hook, so read the
	-- item out of OUR snapshot and stamp the qty journaled — the
	-- diff subtracts the stamp instead of double-counting, and a
	-- failed buyback just lets the stamp expire
	if type(BuybackItem) == "function" then
		hooksecurefunc("BuybackItem", function(slot)
			if V._hookSkip then return end
			local e = bbSnap and bbSnap[slot]
			if not e then return end
			pcall(function()
				V._bbJourn = V._bbJourn or {}
				local j = V._bbJourn[e.id]
				if j then j.qty = j.qty + e.qty j.t = time()
				else V._bbJourn[e.id] = { qty = e.qty, t = time() } end
				GM.Ledger.ExpectBuy(e.id, e.qty, V.Price.buyback(e))
			end)
		end)
	end
	-- trainer services (learned schematics/recipes) are their own
	-- purchase call — no merchant slot, usually no item. A service
	-- that resolves to an item link journals as a vendorbuy (group
	-- routing still works); a learned spell journals as a "trainer"
	-- expense by name. Cost basis still rides the money outflow.
	if type(BuyTrainerService) == "function" then
		hooksecurefunc("BuyTrainerService", function(idx)
			if V._hookSkip then return end
			pcall(function()
				local link = GetTrainerServiceItemLink
					and GetTrainerServiceItemLink(idx)
				local id = link and GM.LinkID(link)
				local unit
				if GetTrainerServiceCost then
					local ok, c = pcall(GetTrainerServiceCost, idx)
					if ok and type(c) == "number" and c > 0 then
						unit = c
					end
				end
				if id then
					GM.Ledger.ExpectBuy(id, 1, unit)
					return
				end
				local nm
				if GetTrainerServiceInfo then
					local ok, n = pcall(function()
						return (GetTrainerServiceInfo(idx)) end)
					if ok and type(n) == "string" and n ~= "" then
						nm = n
					end
				end
				GM.Ledger.ExpectBuy(nil, 1, unit,
					{ kind = "trainer", nm = nm or "service" })
			end)
		end)
	end
end
