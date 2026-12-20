local _, GM = ...

-- Package manifest: System
GM.Module.Register({
	id = "pkg:system",
	package = "System",
	tab = false,
	views = { "settings", "tasks" },
})
