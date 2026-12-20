local _, GM = ...

local function P_Group(t, id)
	local path = id and GM.Groups.GroupForItem and GM.Groups.GroupForItem(id)
	if not path or path == "Base Group" then return end
	local a, b = path:match("([^/]+)/([^/]+)$")
	if a and path:find("/[^/]+/[^/]+") then path = "…/" .. a .. "/" .. b end
	t:AddTextLine("Group", path)
end

local function P_Ops(t, id, opType, e)
	local path = id and GM.Groups.GroupForItem and GM.Groups.GroupForItem(id)
	if not path then return end
	local found, acc = false, nil
	for seg in path:gmatch("[^/]+") do
		acc = acc and (acc .. "/" .. seg) or seg
		local g = GM.Groups.db.groups[acc]
		if g and g.ops and g.ops[opType] then found = true end
	end
	if found then
		t:AddTextLine(e.label, path)
	end
end

local tooltipEntries = {
	{ section = "general", order = 10, key = "groupNameTooltip", set = true, default = false,
		label = "Group",
		gloss = "The GoblinMind group this item is filed under; its rules come from here.",
		fn = P_Group },
}

for i, opType in ipairs(GM.Groups and GM.Groups.OP_TYPES or {}) do
	local cap = opType:gsub("^%l", strupper)
	tooltipEntries[#tooltipEntries + 1] = {
		section = "general", order = 20 + i,
		key = "operationTooltips." .. opType, global = true,
		set = true, default = false,
		label = cap .. " rules from",
		settingLabel = cap .. " rules source",
		gloss = "This item's " .. opType .. " settings come from this group, not the defaults.",
		fn = function(t, id, s, e) P_Ops(t, id, opType, e) end,
	}
end

-- Package manifest: Ops
GM.Module.Register({
	id = "pkg:ops",
	package = "Ops",
	tab = false,
	views = { "groups", "ops" },
	tooltips = { entries = tooltipEntries },
	locale = {
		["ASSIGN"] = "ASSIGN",
		["CATALOGUE"] = "CATALOGUE",
		["Configure shopping, auctioning and other operations."] = "Configure shopping, auctioning and other operations.",
		["DEL"] = "DEL",
		["DUP"] = "DUP",
		["EXP"] = "EXP",
		["FIELDS"] = "FIELDS",
		["Group"] = "Group",
		["GROUP ▾"] = "GROUP ▾",
		["IMP"] = "IMP",
		["ITEMS IN GROUP"] = "ITEMS IN GROUP",
		["new group path…"] = "new group path…",
		["new operation…"] = "new operation…",
		["OPERATIONS"] = "OPERATIONS",
		["OPS"] = "OPS",
		["Organize items and assign operations."] = "Organize items and assign operations.",
		["OWNED"] = "OWNED",
		["PROT"] = "PROT",
		["REN"] = "REN",
		["SUBTREE"] = "SUBTREE",
		["TYPE"] = "TYPE",
	},
})
