local _, GM = ...

-- Package manifest: Bank
GM.Module.Register({
	id = "pkg:bank",
	package = "Bank",
	tab = false,
	views = { "bank", "gbank", "mail" },
})
