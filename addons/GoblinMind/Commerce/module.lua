local _, GM = ...

-- Package manifest: Commerce
GM.Module.Register({
	id = "pkg:commerce",
	package = "Commerce",
	tab = false,
	views = { "orders" },
	options = {
		page = "general",
		fields = {
			{
				label = "Yell memory (min)", kind = "num", order = 5,
				get = function()
					return GM.Model.Pref("yellTTL")
						or (GM.Writs and GM.Writs.YellTTL and GM.Writs.YellTTL())
						or 10
				end,
				set = function(v) GM.Model.SetPref("yellTTL", max(1, floor(v))) end,
			},
			{
				label = "Trade-yell listener", kind = "bool", col = 2, order = 5,
				get = function() return GM.Model.Pref("yellListen") ~= false end,
				set = function(v)
					if v then GM.Model.SetPref("yellListen", nil)
					else GM.Model.SetPref("yellListen", false) end
				end,
			},
		},
	},
	commands = {
		{ "board ", function(arg)
			local name = arg
			if name ~= "" and GM.Orders then
				local rid = GM.Orders.JoinBoard(name, true)
				GM.Print("joining board '" .. name ..
					"' (" .. rid .. ") — applies after next flush")
			else
				GM.Print("usage: /goblin board <name>")
			end
		end, true },
	},
	locale = {
		["ACCEPT"] = "ACCEPT",
		["BATCH"] = "BATCH",
		["CATALOGUE MATCHES (ungrouped)"] = "CATALOGUE MATCHES (ungrouped)",
		["CLAIM"] = "CLAIM",
		["CRAFTERS"] = "CRAFTERS",
		["DENY"] = "DENY",
		["Drop item or search below…"] = "Drop item or search below…",
		["FORCE"] = "FORCE",
		["hrs"] = "hrs",
		["MAIL MATS"] = "MAIL MATS",
		["mats:buyer"] = "mats:buyer",
		["mats:crafter"] = "mats:crafter",
		["MESH"] = "MESH",
		["MY WRITS"] = "MY WRITS",
		["name, crafter or prof…"] = "name, crafter or prof…",
		["orders"] = "orders",
		["OTHER"] = "OTHER",
		["Post and fill buy orders or browse crafting services."] = "Post and fill buy orders or browse crafting services.",
		["POST BUY"] = "POST BUY",
		["PUBLISH"] = "PUBLISH",
		["REQUEST"] = "REQUEST",
		["Search groups, items, or #itemID…"] = "Search groups, items, or #itemID…",
		["SERVICES"] = "SERVICES",
		["SHOPS"] = "SHOPS",
		["shops"] = "shops",
		["STOREFRONT"] = "STOREFRONT",
		["SUGGEST"] = "SUGGEST",
		["Trade-yell listener"] = "Trade-yell listener",
		["units"] = "units",
		["writs"] = "writs",
		["Yell memory (min)"] = "Yell memory (min)",
		["« CRAFTERS"] = "« CRAFTERS",
		["« ITEMS"] = "« ITEMS",
	},
})
