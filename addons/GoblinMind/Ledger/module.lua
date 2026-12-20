local _, GM = ...

-- Package manifest: Ledger
GM.Module.Register({
	id = "pkg:ledger",
	package = "Ledger",
	tab = false,
	views = { "dash", "plan", "overview" },
})
