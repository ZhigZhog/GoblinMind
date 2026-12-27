local _, GM = ...

-- ================================================================
-- GoblinUIHost.lua — GoblinMind's GoblinUI context. Loads right
-- after Theme.lua so every UI file sees GM.ui/GM.L. The library is
-- a hard toc dependency (## Dependencies: GoblinUI); the pcall
-- keeps a missing-lib install diagnosable instead of hard-failing.
-- ================================================================

local ok, lib = pcall(LibStub, "GoblinUI-1.0")
if not ok or not lib then
	GM.ui = nil
	-- printed lazily from Core init where GM.Print exists
	GM._uiMissing = true
	local fallbackLocale = {}
	local fallbackOwners = {}
	GM._localeCollisions = GM._localeCollisions or {}
	function GM.RegisterLocale(strings, locale, owner)
		if type(strings) ~= "table" then return end
		locale = locale or "enUS"
		owner = owner or "unknown"
		local t = fallbackLocale[locale]
		if not t then t = {} fallbackLocale[locale] = t end
		local owned = fallbackOwners[locale]
		if not owned then owned = {} fallbackOwners[locale] = owned end
		for k, v in pairs(strings) do
			local prev = owned[k]
			if prev then
				if prev.val ~= v then
					local rec = { locale = locale, key = k,
						first = prev.owner, second = owner,
						kept = prev.val, dropped = v }
					GM._localeCollisions[#GM._localeCollisions + 1] = rec
					if GM.Print then
						GM.Print(GM.CC("warn") .. "locale collision [" .. locale .. "] '"
							.. tostring(k) .. "' (" .. tostring(owner)
							.. " vs " .. tostring(prev.owner) .. ") — keeping first|r")
					end
				end
			else
				owned[k] = { val = v, owner = owner }
				t[k] = v
			end
		end
	end
	if not GM.L then
		GM.L = function(k)
			local t = fallbackLocale.enUS
			return (t and t[k]) or k
		end
	end
	return
end

-- ============ host theme: "goblinmind" ============
-- the neutral/gold default ramp + Montserrat + the market
-- terminal's extra data-cell styles (dense rows aren't captions —
-- they carry prices; 13px is the ratified cell size for tables)

local base = lib._internal.themes.default
local styles = {}
for k, v in pairs(base.styles) do
	local s = {}
	for k2, v2 in pairs(v) do s[k2] = v2 end
	styles[k] = s
end
styles.cell = { font = "regular", size = 11, color = "text", line = 14 }
styles.cellAccent = { font = "medium", size = 11, color = "accent", line = 14 }
styles.cellDim = { font = "regular", size = 11, color = "textDim", line = 14 }
-- widget chrome at the addon's scale — the lib defaults (14px)
-- are window-scale; GoblinMind's conventions run 9-11px
styles.button = { font = "semibold", size = 10, color = "text", line = 12 }
styles.input = { font = "regular", size = 11, color = "text", line = 14 }
styles.panelTitle = { font = "semibold", size = 10, color = "textDim",
	line = 12 }
styles.panelCount = { font = "regular", size = 10, color = "textDim",
	line = 12 }

local fonts = {}
for k, v in pairs(base.fonts) do fonts[k] = v end
fonts.regular  = GM.FONT
fonts.medium   = GM.FONT_MED
fonts.semibold = GM.FONT_BOLD

local palette = {}
for k, v in pairs(GM.C) do palette[k] = v end

assert(lib:RegisterTheme("goblinmind", {
	palette = palette,
	fonts = fonts,
	styles = styles,
	chrome = base.chrome,
	roles = base.roles,
}))

GM.ui = lib:CreateContext("GoblinMind", {
	theme = "goblinmind",
	diagnostics = true,        -- dev: reports layout guard trips
})

-- GoblinMind's Core + shared enUS table — package-exclusive keys
-- live in each package's module.lua `locale` table and merge via
-- GM.RegisterLocale. English keys ARE the lookup keys.
local CORE_ENUS = {
	[" (%d suppressed)"] = " (%d suppressed)",
	[" (avg %.1fs, max %.1fs)"] = " (avg %.1fs, max %.1fs)",
	[" · %d %s"] = " · %d %s",
	[" · %d deduped/rejected"] = " · %d deduped/rejected",
	[" · %d dropped"] = " · %d dropped",
	[" · %d failed"] = " · %d failed",
	[" · %d lost"] = " · %d lost",
	[" · %d open"] = " · %d open",
	[" · %d suppressed"] = " · %d suppressed",
	["%.1fh"] = "%.1fh",
	["%dm"] = "%dm",
	["%ds"] = "%ds",
	["%s %d/%d"] = "%s %d/%d",
	["%s 0"] = "%s 0",
	["%s down"] = "%s down",
	["+ NEW ACCOUNT"] = "+ NEW ACCOUNT",
	["0g"] = "0g",
	["12h"] = "12h",
	["24h"] = "24h",
	["48h"] = "48h",
	["ACCOUNT"] = "ACCOUNT",
	["account name already in use"] = "account name already in use",
	["Alchemy"] = "Alchemy",
	["ALL"] = "ALL",
	["already current"] = "already current",
	["AUCTIONS"] = "AUCTIONS",
	["Auto buy"] = "Auto buy",
	["Auto sell"] = "Auto sell",
	["Bags"] = "Bags",
	["Bank"] = "Bank",
	["Bank keep"] = "Bank keep",
	["beacons: M %s · S %s · T %s%s · peers %d · boards %d"] = "beacons: M %s · S %s · T %s%s · peers %d · boards %d",
	["Bid %"] = "Bid %",
	["Blacksmithing"] = "Blacksmithing",
	["BLIZZARD UI"] = "BLIZZARD UI",
	["BUY"] = "BUY",
	["Buy margin %"] = "Buy margin %",
	["Buy max"] = "Buy max",
	["Cancel under"] = "Cancel under",
	["CHEST"] = "CHEST",
	["CLEAR"] = "CLEAR",
	["CLOSE"] = "CLOSE",
	["CLOTH"] = "CLOTH",
	["COLLAPSE"] = "COLLAPSE",
	["COOK"] = "COOK",
	["Cooking"] = "Cooking",
	["Craft cost"] = "Craft cost",
	["craft/ah/vendor: gold · save: %"] = "craft/ah/vendor: gold · save: %",
	["creds"] = "creds",
	["Custom price sources"] = "Custom price sources",
	["Destroy max"] = "Destroy max",
	["Destroy min"] = "Destroy min",
	["DONE"] = "DONE",
	["drops"] = "drops",
	["Duration"] = "Duration",
	["Enchanting"] = "Enchanting",
	["Engineering"] = "Engineering",
	["First Aid"] = "First Aid",
	["FISH"] = "FISH",
	["Fishing"] = "Fishing",
	["Gathered nodes"] = "Gathered nodes",
	["GoblinMind Auction House"] = "GoblinMind Auction House",
	["GoblinMind Crafting"] = "GoblinMind Crafting",
	["GoblinMind Mail"] = "GoblinMind Mail",
	["GoblinMind Overview"] = "GoblinMind Overview",
	["GoblinMind Planner"] = "GoblinMind Planner",
	["GoblinMind Writs"] = "GoblinMind Writs",
	["gold"] = "gold",
	["GROUPS"] = "GROUPS",
	["Groups + item membership"] = "Groups + item membership",
	["HERB"] = "HERB",
	["Herbalism"] = "Herbalism",
	["HUNT"] = "HUNT",
	["IMPORT"] = "IMPORT",
	["In-game bug report"] = "In-game bug report",
	["kinds tx/rx: channel %s · whisper %s"] = "kinds tx/rx: channel %s · whisper %s",
	["Language"] = "Language",
	["Leatherworking"] = "Leatherworking",
	["MAIL"] = "MAIL",
	["Mail all"] = "Mail all",
	["Mail keep"] = "Mail keep",
	["Mail max"] = "Mail max",
	["Mail to"] = "Mail to",
	["MARKET"] = "MARKET",
	["Max price"] = "Max price",
	["mesh traffic counters (reset)"] = "mesh traffic counters (reset)",
	["meshprobe · %s window · %s/%s · tx %d · rx %d · queue %d%s%s"] = "meshprobe · %s window · %s/%s · tx %d · rx %d · queue %d%s%s",
	["meshprobe: counters reset"] = "meshprobe: counters reset",
	["Min price"] = "Min price",
	["Min profit"] = "Min profit",
	["MINE"] = "MINE",
	["Mining"] = "Mining",
	["Miscellaneous"] = "Miscellaneous",
	["Module %s requires API version %s; GoblinMind supports %d. Registration refused."] = "Module %s requires API version %s; GoblinMind supports %d. Registration refused.",
	["Move to"] = "Move to",
	["name"] = "name",
	["no error by TTL"] = "no error by TTL",
	["node trickle: G %s · %d merged%s"] = "node trickle: G %s · %d merged%s",
	["Normal price"] = "Normal price",
	["note…"] = "note…",
	["nothing"] = "nothing",
	["nothing heard yet — is a second install on this realm and both channels?"] = "nothing heard yet — is a second install on this realm and both channels?",
	["observed"] = "observed",
	["Off"] = "Off",
	["OK"] = "OK",
	["On"] = "On",
	["Operations"] = "Operations",
	["order ops"] = "order ops",
	["PLAN"] = "PLAN",
	["Post cap"] = "Post cap",
	["presence: L %s · heartbeats accepted %d · live peers %d"] = "presence: L %s · heartbeats accepted %d · live peers %d",
	["qty"] = "qty",
	["quiet"] = "quiet",
	["REFRESH"] = "REFRESH",
	["Refresh sec"] = "Refresh sec",
	["relay host: R in %d · Y out %d · X out %d · %d staged for watcher"] = "relay host: R in %d · Y out %d · X out %d · %d staged for watcher",
	["relay trips: %s · %s · %s · %s (no success reply on the relay)"] = "relay trips: %s · %s · %s · %s (no success reply on the relay)",
	["RESCAN"] = "RESCAN",
	["Restock"] = "Restock",
	["Restock qty"] = "Restock qty",
	["Restore empty"] = "Restore empty",
	["SAVE"] = "SAVE",
	["Saved shopping searches"] = "Saved shopping searches",
	["SELL"] = "SELL",
	["SEND"] = "SEND",
	["shopping scan"] = "shopping scan",
	["SKIN"] = "SKIN",
	["Skinning"] = "Skinning",
	["skinning"] = "skinning",
	["SKIP"] = "SKIP",
	["snapshots"] = "snapshots",
	["Snipe max"] = "Snipe max",
	["Snipe off %"] = "Snipe off %",
	["Snipe sound"] = "Snipe sound",
	["Stack size"] = "Stack size",
	["Tailoring"] = "Tailoring",
	["TASKS"] = "TASKS",
	["to"] = "to",
	["TRANSFER"] = "TRANSFER",
	["tx %d (%d) · rx %d (%d)"] = "tx %d (%d) · rx %d (%d)",
	["tx %d · rx %d"] = "tx %d · rx %d",
	["Undercut"] = "Undercut",
	["Vendor buy"] = "Vendor buy",
	["Version %s is available (you have %s). Update on CurseForge."] = "Version %s is available (you have %s). Update on CurseForge.",
	["writ ops"] = "writ ops",
	["WRITS"] = "WRITS",
	["— unbound"] = "— unbound",

}
lib:RegisterLocale("GoblinMind", "enUS", CORE_ENUS)

-- the English-keyed localizer: L('Post Scan') — enUS source of
-- truth, missing keys degrade to the literal English key
GM.L = GM.ui:GetLocalizer()

-- Host locale registry: packages merge their own key tables into
-- GoblinMind's locale without touching GoblinUIHost.lua directly.
-- Same-key collisions use first-wins + warn when the value differs.
local localeOwners = { enUS = {} }
GM._localeCollisions = GM._localeCollisions or {}
for k, v in pairs(CORE_ENUS) do
	localeOwners.enUS[k] = { val = v, owner = "core" }
end
function GM.RegisterLocale(strings, locale, owner)
	if type(strings) ~= "table" then return end
	locale = locale or "enUS"
	owner = owner or "unknown"
	local owned = localeOwners[locale]
	if not owned then owned = {} localeOwners[locale] = owned end
	local filtered = {}
	local any = false
	for k, v in pairs(strings) do
		local prev = owned[k]
		if prev then
			if prev.val ~= v then
				local rec = { locale = locale, key = k,
					first = prev.owner, second = owner,
					kept = prev.val, dropped = v }
				GM._localeCollisions[#GM._localeCollisions + 1] = rec
				if GM.Print then
					GM.Print(GM.CC("warn") .. "locale collision [" .. locale .. "] '"
						.. tostring(k) .. "' (" .. tostring(owner)
						.. " vs " .. tostring(prev.owner) .. ") — keeping first|r")
				end
			end
		else
			owned[k] = { val = v, owner = owner }
			filtered[k] = v
			any = true
		end
	end
	if any then
		lib:RegisterLocale("GoblinMind", locale, filtered)
	end
end
if GM.Module and GM.Module.AttachHost then
	GM.Module.AttachHost("locale", function(l)
		GM.RegisterLocale(l.strings, l.locale, l.id)
	end)
end

-- GoblinUI Text nodes get the same deferred font heal the
-- MakeFontString path has — Refont re-applies dead styles once the
-- client can rasterize them (first-login load-order failure)
local origFixup = GM.FixupFonts
function GM.FixupFonts()
	if origFixup then origFixup() end
	if GM.ui and GM.ui.Refont then GM.ui:Refont() end
end
