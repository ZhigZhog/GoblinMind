local _, GM = ...

-- Package manifest: Vendor
GM.Module.Register({
	id = "pkg:vendor",
	package = "Vendor",
	tab = false,
	views = { "vendor", "destroy" },
})
