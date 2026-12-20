local _, GM = ...

-- Package manifest: AH
GM.Module.Register({
	id = "pkg:ah",
	package = "AH",
	tab = false,
	views = { "ah", "market", "auctions", "xscan", "sniper" },
})
