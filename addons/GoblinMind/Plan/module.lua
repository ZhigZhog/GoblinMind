local _, GM = ...

-- Package manifest: Plan
GM.Module.Register({
	id = "pkg:plan",
	package = "Plan",
	tab = false,
	views = { "planqueue" },
})
