local _, GM = ...

-- Package manifest: System
GM.Module.Register({
	id = "pkg:system",
	package = "System",
	tab = false,
	views = { "settings", "tasks" },
	options = {
		page = "general",
		tab = {
			key = "tuning", label = "TUNING", order = 25,
			build = function(...) return GM.Settings.BuildTuningTab(...) end,
			refresh = function(...) GM.Settings.RefreshTuningTab(...) end,
		},
		fields = {
			{
				label = "Minimap button", kind = "bool", col = 2, order = 1,
				get = function() return not GM.Model.Pref("minimapHide") end,
				set = function(v)
					GM.Model.SetPref("minimapHide", not v)
					if GM.minimapBtn then GM.minimapBtn:SetShown(v) end
				end,
			},
			{
				label = "Show beside tooltip", kind = "bool", col = 2, order = 2,
				get = function()
					return not (GM.Model.Pref("tooltip") or {}).embeddedTooltip
				end,
				set = function(v) GM.Tooltip.SetOption("embeddedTooltip", nil, not v) end,
			},
			{
				label = "Show on modifier", kind = "cycle", col = 2, order = 3,
				get = function()
					return (GM.Model.Pref("tooltip") or {}).tooltipShowModifier
						or "none"
				end,
				set = function(v)
					GM.Tooltip.SetOption("tooltipShowModifier", nil, v)
				end,
				domain = { "none", "alt", "ctrl" },
				display = { none = "always", alt = "hold Alt", ctrl = "hold Ctrl" },
			},
			{
				label = "Price format", kind = "cycle", col = 2, order = 4,
				get = function()
					return (GM.Model.Pref("tooltip") or {}).tooltipPriceFormat
						or "text"
				end,
				set = function(v) GM.Tooltip.SetOption("tooltipPriceFormat", nil, v) end,
				domain = { "text", "icon" },
				display = { text = "text", icon = "coin icons" },
			},
			{
				label = "First-run guide", kind = "action", col = 2, order = 7,
				text = "replay",
				run = function()
					GM.Model.SetPref("obDone", nil)
					GM.Model.SetPref("obDismissed", nil)
					if GM.Onboard and GM.Onboard.MaybeShow then
						GM.Onboard.MaybeShow()
					end
				end,
			},
		},
	},
	tooltips = {
		sections = {
			{ id = "general", name = "Item", order = 10 },
		},
	},
	commands = {
		{ "bug", function()
			if GM.BugReport then GM.BugReport.Show() end
		end },
		{ "backend", function()
			if GM.Onboard then GM.Onboard.Show() end
		end },
		{ "onboard", function()
			if GM.db then
				GM.db.onboarded = nil
				GM.db.obDone = nil
				GM.db.obDismissed = nil
				GM.db.obDbg = nil
			end
			if GM.Onboard then GM.Onboard.Show() end
			GM.Print("onboarding reset — pops at every login until DONE")
		end },
		{ "import", function()
			if GM.Import then GM.Import.Show() end
		end },
		{ "api", function()
			if GM.Onboard then GM.Onboard.Show("api") end
		end },
		{ "options", function()
			if GM.Onboard then GM.Onboard.Show("options") end
		end },
		{ "minimap", function()
			GM.db.minimapHide = not GM.db.minimapHide
			if GM.minimapBtn then GM.minimapBtn:SetShown(not GM.db.minimapHide) end
			GM.Print("minimap button " .. (GM.db.minimapHide and "hidden" or "shown"))
		end },
	},
	locale = {
		["%s–%s (default %s)"] = "%s–%s (default %s)",
		["/reload to send now"] = "/reload to send now",
		["< BACK"] = "< BACK",
		["Adjust GoblinMind preferences."] = "Adjust GoblinMind preferences.",
		["api"] = "api",
		["app"] = "app",
		["automatically in ~90s (SavedVariables autosave), or "] = "automatically in ~90s (SavedVariables autosave), or ",
		["backend"] = "backend",
		["bug report filed ("] = "bug report filed (",
		["can't check"] = "can't check",
		["center"] = "center",
		["column"] = "column",
		["CONNECT"] = "CONNECT",
		["crafting"] = "crafting",
		["CUSTOM PRICE SOURCES"] = "CUSTOM PRICE SOURCES",
		["drop item here"] = "drop item here",
		["FILE REPORT"] = "FILE REPORT",
		["First-run guide"] = "First-run guide",
		["GENERAL"] = "GENERAL",
		["general"] = "general",
		["GoblinMind Auction House"] = "GoblinMind Auction House",
		["GoblinMind Crafting"] = "GoblinMind Crafting",
		["GoblinMind Mail"] = "GoblinMind Mail",
		["GoblinMind Overview"] = "GoblinMind Overview",
		["GoblinMind Planner"] = "GoblinMind Planner",
		["GoblinMind Writs"] = "GoblinMind Writs",
		["HIDE UNLEARNED RECIPES: "] = "HIDE UNLEARNED RECIPES: ",
		["import"] = "import",
		["IMPORT FROM OTHER ADDONS"] = "IMPORT FROM OTHER ADDONS",
		["ISSUES ↗"] = "ISSUES ↗",
		["LATER"] = "LATER",
		["Match EllesmereUI theme"] = "Match EllesmereUI theme",
		["Match EllesmereUI to GoblinMind"] = "Match EllesmereUI to GoblinMind",
		["Minimap button"] = "Minimap button",
		["NEXT >"] = "NEXT >",
		["no companion app "] = "no companion app ",
		["OFF"] = "OFF",
		["ON"] = "ON",
		["OPEN IMPORTER"] = "OPEN IMPORTER",
		["options"] = "options",
		["Price format"] = "Price format",
		["PROFILE"] = "PROFILE",
		["profile"] = "profile",
		["PROFILE · EXPORT / IMPORT"] = "PROFILE · EXPORT / IMPORT",
		["run"] = "run",
		["SCREENSHOT"] = "SCREENSHOT",
		["seen — it'll upload once the app is running "] = "seen — it'll upload once the app is running ",
		["SELECT ALL"] = "SELECT ALL",
		["SETTINGS"] = "SETTINGS",
		["Show beside tooltip"] = "Show beside tooltip",
		["Show on modifier"] = "Show on modifier",
		["sm"] = "sm",
		["Task list window"] = "Task list window",
		["TICKER"] = "TICKER",
		["ticker"] = "ticker",
		["TICKER TAPE"] = "TICKER TAPE",
		["TOOLTIP LINES"] = "TOOLTIP LINES",
		["TOOLTIPS"] = "TOOLTIPS",
		["tooltips"] = "tooltips",
		["TUNING"] = "TUNING",
		["tuning"] = "tuning",
	},
})
