local _, GM = ...

-- Package manifest: Plan
GM.Module.Register({
	id = "pkg:plan",
	package = "Plan",
	tab = false,
	views = { "planqueue" },
	commands = {
		{ "plan", function()
			if not GM.lastTooltipItemID then
				GM.Print("hover an item first, then /goblin plan")
				return
			end
			GM.PlanQueue.SetItem(GM.lastTooltipItemID, GM.lastTooltipLink)
			GM.PlanQueue.Show()
		end },
	},
	locale = {
		["ABORT"] = "ABORT",
		["ah"] = "ah",
		["buyer"] = "buyer",
		["cod"] = "cod",
		["COLLAPSE"] = "COLLAPSE",
		["crafter"] = "crafter",
		["DEFEND"] = "DEFEND",
		["defend under (%)"] = "defend under (%)",
		["drop item here · shift-click one · /goblin [link]"] = "drop item here · shift-click one · /goblin [link]",
		["drop · shift-click · /goblin [link]"] = "drop · shift-click · /goblin [link]",
		["EXECUTE NEXT STEP"] = "EXECUTE NEXT STEP",
		["EXPAND"] = "EXPAND",
		["fair price"] = "fair price",
		["fair range"] = "fair range",
		["headroom %s · at risk %s"] = "headroom %s · at risk %s",
		["HOLD"] = "HOLD",
		["listed"] = "listed",
		["listed · live"] = "listed · live",
		["listed · mesh"] = "listed · mesh",
		["listed · saved"] = "listed · saved",
		["long-run avg"] = "long-run avg",
		["lowest ask"] = "lowest ask",
		["mail-writ sent to "] = "mail-writ sent to ",
		["Max days to clear"] = "Max days to clear",
		["min profit"] = "min profit",
		["Min profit margin (%)"] = "Min profit margin (%)",
		["no data for this realm"] = "no data for this realm",
		["no resets tracked"] = "no resets tracked",
		["none qualified — scans fill this in"] = "none qualified — scans fill this in",
		["POST ANYWAY"] = "POST ANYWAY",
		["prepaid"] = "prepaid",
		["PRICE"] = "PRICE",
		["recent change"] = "recent change",
		["recipient…"] = "recipient…",
		["RESET OPPORTUNITIES"] = "RESET OPPORTUNITIES",
		["Reset planner · nothing to act on"] = "Reset planner · nothing to act on",
		["reset signal"] = "reset signal",
		["Risk budget (% of gold)"] = "Risk budget (% of gold)",
		["sells/day"] = "sells/day",
		["SIGNAL"] = "SIGNAL",
		["SKIPPED"] = "SKIPPED",
		["spend limit"] = "spend limit",
		["stale"] = "stale",
		["stale after (days)"] = "stale after (days)",
		["TRACKED RESETS"] = "TRACKED RESETS",
		["TREND"] = "TREND",
		["undercut"] = "undercut",
		["work request"] = "work request",
		["writ send failed"] = "writ send failed",
	},
})
