local _, GM = ...

local function P_CraftingCost(t, id)
	local TT = GM.Tooltip
	local v = TT.Price("crafting", id)
	if not v then return end
	local p = TT.Price("dbmarket", id)
	local profit = p and (p - v)
	t:AddTextLine("Cost to craft", TT.MoneyFmt(v)
		.. (profit and (" · " .. GM.CC(profit >= 0 and "pos" or "err")
			.. (profit >= 0 and "+" or "-") .. TT.MoneyFmt(math.abs(profit))
			.. (profit >= 0 and " profit" or " loss") .. "|r") or ""))
end

local function P_MatPrice(t, id)
	local v = GM.Tooltip.Price("matprice", id)
	if v then t:AddItemValueLine("Value as material", v) end
end

-- Package manifest: Craft
GM.Module.Register({
	id = "pkg:craft",
	package = "Craft",
	tab = false,
	views = { "crafting" },
	options = {
		page = "general",
		tuning = {
			{ key = "craft.bandWeight.orange", label = "Orange rank weight",
				default = 1.25, min = 0.01, max = 5, group = "Crafting — Profession leveling" },
			{ key = "craft.bandWeight.yellow", label = "Yellow rank weight",
				default = 1, min = 0.01, max = 5, group = "Crafting — Profession leveling" },
			{ key = "craft.bandWeight.green", label = "Green rank weight",
				default = 0.5, min = 0.01, max = 5, group = "Crafting — Profession leveling" },
			{ key = "craft.plan.horizonDays", label = "Leveling sales horizon (days)",
				default = 7, min = 0, max = 365, group = "Crafting — Profession leveling" },
			{ key = "craft.plan.haircut", label = "Revenue retained past horizon (fraction)",
				default = 0.5, min = 0, max = 1, group = "Crafting — Profession leveling" },
		},
		fields = {
			{
				label = "Craft queue horizon (days)", kind = "num", order = 9,
				get = function()
					return GM.Model.Pref("craftQueueDays") or 2
				end,
				set = function(v)
					GM.Model.SetPref("craftQueueDays", max(1, floor(v)))
				end,
			},
		},
	},
	tooltips = {
		sections = {
			{
				id = "crafting", order = 50,
				heading = "Crafting", name = "Crafting", module = "Crafting",
				entries = {
					{ key = "craftingCost", module = "Crafting", set = true, default = true,
						label = "Cost to craft",
						gloss = "Price of the materials, and what's left after selling at the typical price (before the AH's cut).",
						fn = P_CraftingCost },
					{ key = "detailedMats", module = "Crafting", set = true, default = false, hidden = true, fn = function() end },
					{ key = "matPrice", module = "Crafting", set = true, default = false,
						label = "Value as material",
						gloss = "Price GoblinMind uses for this item when it's an ingredient in a craft.",
						fn = P_MatPrice },
				},
			},
		},
	},
	commands = {
		{ "craftdebug", function(arg)
			GM.Crafting.Debug(arg)
		end, true },
		{ "craftpurge", function(arg)
			local n = GM.Crafting.PurgeProf(arg)
			GM.Print(n > 0 and ("purged " .. n .. " recipes")
				or "nothing purged — no recipes with that profession")
			GM.View.Refresh("crafting")
		end, true },
		{ "craftprobe", function(arg)
			GM.Crafting.CraftProbe(arg)
		end, true },
		{ "tsclose", function()
			if C_TradeSkillUI and C_TradeSkillUI.CloseTradeSkill then
				local ok, err = pcall(C_TradeSkillUI.CloseTradeSkill)
				GM.Print("tsclose: " .. tostring(ok and "closed" or err))
			else
				GM.Print("tsclose: C_TradeSkillUI.CloseTradeSkill missing")
			end
			GM.Print("watch fps now — /goblin perf to re-sample")
		end },
		{ "crafttrace", function()
			GM.Crafting.trace = not GM.Crafting.trace
			GM.Print("craft trace " .. (GM.Crafting.trace and "ON" or "OFF"))
		end, true },
	},
	locale = {
		["%s · %d crafts"] = "%s · %d crafts",
		["+ CATEGORY"] = "+ CATEGORY",
		["+CAT"] = "+CAT",
		["Add craftable steps"] = "Add craftable steps",
		["Better if learned: %s (%s)"] = "Better if learned: %s (%s)",
		["Browse recipes, check materials and queue crafts."] = "Browse recipes, check materials and queue crafts.",
		["Build execution plan"] = "Build execution plan",
		["CAN LEARN"] = "CAN LEARN",
		["CATEGORIES"] = "CATEGORIES",
		["category name…"] = "category name…",
		["Clear filters"] = "Clear filters",
		["Cost %s · Revenue %s"] = "Cost %s · Revenue %s",
		["Cost to craft"] = "Cost to craft",
		["CRAFT"] = "CRAFT",
		["Craft queue horizon (days)"] = "Craft queue horizon (days)",
		["CRAFTABLE ONLY"] = "CRAFTABLE ONLY",
		["CRAFTING"] = "CRAFTING",
		["Crafting — Profession leveling"] = "Crafting — Profession leveling",
		["Estimated profit: %s"] = "Estimated profit: %s",
		["filter recipes…"] = "filter recipes…",
		["Green rank weight"] = "Green rank weight",
		["HAS SKILL UP"] = "HAS SKILL UP",
		["Hide unlearned recipes"] = "Hide unlearned recipes",
		["LEVEL PLAN PREVIEW"] = "LEVEL PLAN PREVIEW",
		["Leveling sales horizon (days)"] = "Leveling sales horizon (days)",
		["Material shortfalls for the full plan: %d"] = "Material shortfalls for the full plan: %d",
		["No matching recipes"] = "No matching recipes",
		["No recipes captured"] = "No recipes captured",
		["Open a profession window to capture its recipes."] = "Open a profession window to capture its recipes.",
		["Orange rank weight"] = "Orange rank weight",
		["Preview leveling plan"] = "Preview leveling plan",
		["PROFESSIONS"] = "PROFESSIONS",
		["PROFITABLE"] = "PROFITABLE",
		["QUEUE"] = "QUEUE",
		["RECIPES"] = "RECIPES",
		["Revenue retained past horizon (fraction)"] = "Revenue retained past horizon (fraction)",
		["Skipped"] = "Skipped",
		["Skipped — recipe not learned"] = "Skipped — recipe not learned",
		["Steps added: %d"] = "Steps added: %d",
		["Steps skipped (unlearned): %d"] = "Steps skipped (unlearned): %d",
		["TRACK"] = "TRACK",
		["Value as material"] = "Value as material",
		["Yellow rank weight"] = "Yellow rank weight",
		["×%d %s (farm)"] = "×%d %s (farm)",
	},
})
