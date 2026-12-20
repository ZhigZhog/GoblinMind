local _, GM = ...

-- Package manifest: Bank
GM.Module.Register({
	id = "pkg:bank",
	package = "Bank",
	tab = false,
	views = { "bank", "gbank", "mail" },
	commands = {
		{ "codprobe", function() GM.MailUI.CodProbe() end, true },
		{ "warehouse", function() GM.Banking.WarehousingScan() end, true },
		{ "warehouse", function() GM.Banking.WarehousingScan() end, true },
		{ "bankdebug", function()
			GM.Banking.debug = not GM.Banking.debug
			GM.Print("bank debug " .. (GM.Banking.debug and "ON" or "off"))
		end, true },
	},
	locale = {
		["BANK"] = "BANK",
		["COD"] = "COD",
		["COMPOSE"] = "COMPOSE",
		["GUILD BANK"] = "GUILD BANK",
		["INBOX"] = "INBOX",
		["MAIL SCAN"] = "MAIL SCAN",
		["message (optional)"] = "message (optional)",
		["OPEN ALL"] = "OPEN ALL",
		["recipient"] = "recipient",
		["subject — default: first attached item"] = "subject — default: first attached item",
		["WAREHOUSING SCAN"] = "WAREHOUSING SCAN",
	},
})
