local addonName, GM = ...

-- ================================================================
-- Languages.lua — pseudo-localization: render the UI in Warcraft
-- RP languages for localization stress-testing. Same mechanic the
-- client itself uses on foreign-language chat: every English word
-- maps deterministically to a same-length word from the target
-- language's lexicon, so labels keep their width (that's the
-- property a l10n test exists to exercise — a layout that fits
-- "SETTINGS" must fit "KAZ'GOT").
--
-- The transform lives inside ctx:L — every L() call (including
-- ctx:Format's) routes through it, so dynamic/unregistered strings
-- localize too: a surface that escapes the enUS table is exactly
-- the surface a pseudo-loc pass is supposed to catch.
-- ================================================================

local LANG = {}

-- ============ lexicons ============
-- flat word lists, indexed by length at load. Authentic-flavored;
-- missing lengths synthesize from the language's syllables to the
-- exact word length (the layout test depends on length surviving).

LANG.orcish = {
	name = "Orcish",
	words = {
		"A", "N", "G", "O", "L",
		"Ha", "Ko", "No", "Mu", "Ag", "Ka", "Gi", "Il", "Ug", "Zo",
		"Lok", "Tar", "Kaz", "Ruk", "Kek", "Mog", "Zug", "Gul", "Nuk",
			"Aga", "Ogg", "Urz",
		"Nogg", "Dabu", "Grom", "Kaga", "Taga", "Doga", "Mago", "Ugra",
		"Regas", "Nogah", "No'bu", "Gazar", "Kazum", "Thonk", "Magan",
			"Grish", "Zug't",
		"Lok'tar", "Zugzug", "Nakazz", "Gor'ek", "Doga'th", "Kargoz",
		"Thrakka", "Gromash", "Revash", "Mok'tar", "Kaz'ruk", "Grom'ka",
		"Gar'mak", "Lok'tra", "Kor'gall", "Mog'zug", "Kaz'rosh",
		"Throm'ka", "No'ku'd", "Kaz'got", "Mok'thar", "Lok'amon",
	},
	syl = { "ka", "zu", "gul", "rok", "thra", "mog", "gar", "nuk",
		"lo", "og" },
}

LANG.darnassian = {
	name = "Darnassian",
	words = {
		"A", "I", "E", "O",
		"An", "El", "Do", "Is", "Na", "Al", "En", "Or", "Sh", "Th",
		"Anu", "Dal", "Tor", "Nor", "Kal", "Elu", "Ish", "Tah", "Fal",
			"Dor", "Ash", "Sen",
		"Andu", "Dena", "Fandu", "Alah", "Nord", "Bant", "Shal",
			"Thor", "Dore", "Selu",
		"Ishnu", "Dorei", "Enshu", "Astor", "Falar", "Nas't", "Shaha",
			"Nithu",
		"Kaldorei", "Quel", "Lor'ma", "Band'u", "Ande't", "Shan'do",
		"Astalor", "Antario", "Thera'n", "Elune'a", "Faldore", "Nas'tar",
		"Shal'nor", "Nordrass", "Tal'dore", "Seldorei",
		"Ande'thor", "Teldrass", "Maldorei", "Antarion",
		"Elune'adore", "Shaha lor'ma", "Ande'thoras", "Nordrassil",
	},
	syl = { "an", "dor", "thas", "nor", "kal", "shu", "lore", "tha",
		"en", "dal" },
}

LANG.dwarvish = {
	name = "Dwarvish",
	words = {
		"A", "E", "O", "U", "R",
		"Gi", "Go", "Ka", "Da", "Na", "Ru", "Mo", "Br", "Du", "Th",
		"Dun", "Gar", "Gwa", "Kaz", "Mod", "Mor", "Ruk", "Thu", "Kha",
			"Bar", "Vor", "Gru",
		"Baru", "Kald", "Khaz", "Loch", "Thor", "Durn", "Bael", "Grom",
			"Vald", "Mold",
		"Baren", "Gorum", "Grimn", "Khagi", "Modr", "Dugan", "Thane",
			"Brann",
		"Baroth", "Gwarran", "Khazgo", "Modan", "Thandol", "Dun'ga",
		"Kaz'mod", "Thorbek", "Magnus", "Dun'mod", "Bael'ga",
		"Thorvain", "Khaz'gor", "Dun Bald", "Bronzeb",
		"Magni's", "Khaz'modan", "Thunderm", "Gwar'uld",
		"Anvilmar", "Ironforge", "Kharano's", "Dun'morogh",
	},
	syl = { "ka", "dun", "bar", "mod", "grim", "thol", "gwa", "rok" },
}

LANG.thalassian = {
	name = "Thalassian",
	words = {
		"A", "I", "O", "E",
		"An", "El", "Qu", "Si", "Al", "Be", "Sh", "Du", "Lo", "Ri",
		"Anu", "Dor", "Quel", "Bel", "Sel", "Sin", "Felo", "Tal", "Ana",
			"Ven", "Sun", "Ash",
		"Dorei", "Belo", "Sela", "Anar", "Vend", "Dala", "Quel'", "Felo",
			"Bala", "Rune",
		"Sin'do", "Selama", "Vende", "Ashal", "Doral", "Belore",
			"Falith", "Endor",
		"Sin'dorei", "Quel'do", "Selama'a", "Anaria", "Felo'me",
			"Shorel", "Vendel'o",
		"Belore'a", "Aranal", "Sunstrid", "Dath'rema", "Endorel",
			"Runewea",
		"Anu'belo", "Felo'melorn", "Quel'dorei", "Thalasso",
			"Belore'dan",
		"Shorel'aran", "Quel'thalas", "Sunwelle", "Anu'belore",
		"Selama'ashalanore", "Al diel shala", "Dath'ramas",
	},
	syl = { "quel", "thas", "dor", "lore", "sin", "ana", "bel", "shal",
		"ven", "ro" },
}

LANG.taurahe = {
	name = "Taur-ahe",
	words = {
		"A", "I", "O", "E", "U",
		"Ah", "Aw", "Ne", "Ch", "Ow", "Na", "Mu", "Pa", "Sh", "Wa",
		"Aki", "Owa", "Nad", "Chi", "Nec", "Apa", "Mu'", "Pow", "Ish",
			"Wak", "Nay", "Chu",
		"Awak", "Owan", "Nadu", "Chiw", "Un'a", "Powo", "Aiya", "Halo",
			"Mite", "Shak",
		"Neche", "Owach", "Awaka", "Mu'sh", "Powaq", "Nayel", "Chuma",
			"Wakan",
		"Apa'chi", "Shakua", "Wakand", "Neyati", "Chalco", "Mukse",
		"Awanashe", "Ish'neh", "Powaqa", "Tamunoh", "Yakecan",
		"Owachiye", "Neyatove", "Chilawe", "Mishtaq",
		"Ishne'alo", "Mawkawin", "Nahank'e",
		"Owachi'shalo", "Awakihewe", "Tashuna",
	},
	syl = { "wa", "chi", "na", "aw", "mu", "ne", "pow", "sha", "ah" },
}

LANG.gutterspeak = {
	name = "Gutterspeak",
	words = {
		"A", "U", "E", "N",
		"Va", "Ur", "Sk", "Gr", "Mo", "Da", "Ne", "Fa", "Ku", "Ve",
		"Val", "Nag", "Dun", "Rev", "Fal", "Mor", "Skr", "Dae", "Tot",
			"Kno", "Pes",
		"Vass", "Nagl", "Scha", "Grab", "Verl", "Umbr", "Fal'", "Dank",
			"Kryp", "Moor",
		"Halgis", "Revan", "Schat", "Grabl", "Verlo", "Knock", "Nebel",
		"Verlore", "Skulde", "Grablic", "Verder", "Knosch", "Morast",
		"Verdamm", "Schattem", "Grablich", "Knochor", "Dunkelm",
		"Verlassen", "Grabmau", "Schaecht", "Verderbt",
		"Totengrub", "Knochmal", "Schattend",
		"Verlassene", "Totenpfuhl", "Grabmauern",
	},
	syl = { "ver", "grab", "sch", "dun", "mor", "nek", "tol", "fen" },
}

LANG.gnomish = {
	name = "Gnomish",
	words = {
		"A", "B", "C", "Z",
		"Gi", "Co", "Me", "Ti", "Wh", "Nu", "Bo", "Ge", "Sp", "Fl",
		"Cog", "Giz", "Tin", "Whi", "Nub", "Bol", "Spr", "Zig", "Mez",
			"Kip", "Fiz",
		"Gyro", "Spro", "Cogs", "Gizm", "Mech", "Widg", "Tink", "Fuzz",
			"Spak", "Zook",
		"Sprock", "Gizmo", "Mecha", "Tinke", "Gearo", "Whirl", "Fuzzl",
			"Nubbi",
		"Sprok", "Tinker", "Gearwh", "Gyzmot", "Cogspa", "Mekka",
		"Sprocket", "Gizmofl", "Whirlig", "Cogsworth", "Gearloose",
		"Spindlebo", "Cogliatus", "Geargrind", "Mekkator",
		"Fizzlespa", "Sprocketor", "Whirlabo",
		"Gearfuzzle", "Mekkatorque", "Sproketnik",
	},
	syl = { "cog", "giz", "spr", "whir", "fuz", "tin", "mek", "zi" },
}

LANG.goblin = {
	-- yes, actual Goblin: Kezan trade-cant flavor. On-theme.
	name = "Goblin",
	words = {
		"A", "I", "Z",
		"Ka", "Ga", "Mo", "Zi", "Ja", "Sn", "Ke", "De", "Bo", "Mu",
		"Gaz", "Kaj", "Zig", "Mog", "Kez", "Bil", "Snz", "Jas", "Mox",
			"Dea", "Boo",
		"Gazo", "Kaja", "Zigg", "Mogu", "Snaz", "Gelt", "Boom", "Mida",
			"Jast", "Kupf",
		"Kezan", "Mogul", "Kajar", "Gazlo", "Nogge", "Fizzb", "Scamm",
			"Dealo",
		"Bilgew", "Gallyw", "Rocket", "Jastor", "Moxien", "Kaja'mo",
		"Gallywix", "Kezanite", "Bilgewater", "Noggenfog",
		"Kaja'cola", "Gallywgold", "Boomdeals", "Profitmong",
		"Kajamite", "Bilgeblast", "Rocketfuel", "Gallymonger",
		"Kaja'colata", "Bilgewatery", "Rocketfinanc",
	},
	syl = { "gaz", "kaj", "zix", "mog", "snaz", "boo", "dek", "jaz" },
}

LANG.draconic = {
	name = "Draconic",
	words = {
		"A", "Z", "X", "I",
		"As", "Ze", "Ki", "Vo", "Re", "Th", "Xa", "Be", "Na", "Vr",
		"Ash", "Zek", "Kir", "Vol", "Rel", "Thr", "Bel", "Xax", "Naz",
			"Zil", "Vet",
		"Zeku", "Kire", "Vrax", "Thra", "Beln", "Xaxx", "Nazi", "Reln",
			"Veth", "Aszh",
		"Ashjz", "Kirel", "Volra", "Thrak", "Belar", "Malad", "Zennn",
		"Belaros", "Malada", "Volrax", "Thraal", "Zekulm", "Xaxasi",
		"Nazjath", "Kirelus", "Relnsha", "Vethiran", "Zennshi",
		"Belarosh", "Maladath", "Thraekil", "Xaxasjin",
		"Nelthari", "Anachron", "Vethirel", "Zekulath",
		"Neltharion", "Ashjzila", "Belanoshi", "Xaxasjinor",
	},
	syl = { "ash", "zek", "nag", "vra", "thi", "xan", "kos", "rel" },
}

LANG.eredun = {
	-- demonic
	name = "Eredun",
	words = {
		"A", "Z", "X", "R",
		"Az", "Re", "Gu", "Xa", "Ma", "Ki", "Ze", "No", "Ur", "Va",
		"Azg", "Ret", "Man", "Arc", "Gul", "Xar", "Kro", "Zil", "Tic",
			"Rak", "Naz",
		"Azga", "Reth", "Mann", "Arch", "Xari", "Kros", "Zenn", "Galt",
			"Raki", "Ered",
		"Azgal", "Rethu", "Manno", "Archi", "Xaril", "Kurel", "Zilaa",
			"Tichr",
		"Azgala", "Rethul", "Mannor", "Xarile", "Gul'zu", "Azhiru",
			"Tichri",
		"Archimo", "Nazther", "Krosnik", "Zennshi", "Ered'na",
			"Galtak",
		"Archimon", "Zennshin", "Naztheros", "Ered'nash", "Rakeesh",
		"Zennshina", "Archimond", "Krosnikar", "Gul'zunar",
		"Archimonde", "Zennshinagas", "Naztherosk", "Rakeeshik",
	},
	syl = { "aza", "gal", "reth", "man", "xar", "zun", "kro", "nag" },
}

LANG.shathyar = {
	-- Old God tongue: apostrophes and doubled consonants
	name = "Shath'yar",
	words = {
		"A", "I", "U", "Y",
		"Y'", "N'", "Sh", "Aq", "Ul", "Ph", "Zz", "Ht", "Mg", "Qx",
		"Yog", "Aqi", "Uul", "Phg", "Shn", "Zza", "Ny'", "Iiq", "H't",
			"Fht", "Uuq",
		"Yogg", "Nzot", "Shat", "Uulw", "Mmgz", "Ykna", "Zaix", "Htho",
			"Fhta", "Iiqa",
		"Shath", "Y'kna", "Mmg'z", "Uulwi", "Zaixl", "H'thon", "Iiqaa",
			"Thoqq",
		"Ny'alo", "Shath'", "Phgth'", "Uulg'm", "Y'knath", "Zaixlm",
		"Shath'ya", "Ny'alot", "Uulwi'i", "H'thony", "Iiqaath",
			"Phgtha'",
		"Ny'aloth", "Shath'yar", "Y'knathy", "Uulg'ma", "Iiqaathy",
		"Shath'yarn", "Ny'alotha", "Phgtha'zu", "Uulwi'ifis",
		"Y'knathde", "Shath'yara", "Ny'alothak", "Iiqaath'ze",
	},
	syl = { "sh", "th'", "ny", "aq", "uul", "zz", "phg", "iit" },
}

-- ============ word translation ============

local byLen = {}      -- lang -> { [len] = { words } }
local wordCache = {}  -- lang -> { english-lower -> pseudo }

local function HashWord(s)
	local h = 5381
	for i = 1, #s do
		h = (h * 33 + s:byte(i)) % 16777216
	end
	return h
end

-- synthesize an exact-length word from syllables, deterministically
-- seeded by the source word's hash
local function SynthWord(lang, n, h)
	local syl = lang.syl
	local out, i = "", h % #syl + 1
	while #out < n do
		out = out .. syl[i]
		i = (i + h) % #syl + 1
		h = floor(h / #syl) + 7
	end
	return out:sub(1, n)
end

local function PseudoWord(langId, w)
	local lang = LANG[langId]
	local lens = byLen[langId]
	local lower = w:lower()
	local cache = wordCache[langId]
	local hit = cache[lower]
	if hit then return hit end
	local h = HashWord(lower .. langId)
	local list = lens[#w]
	local out = list and list[h % #list + 1]
		or SynthWord(lang, #w, h)
	-- case: ALL-CAPS -> upper, Capitalized -> capitalized, else lower
	if w == w:upper() and #w > 1 then
		out = out:upper()
	elseif w:sub(1, 1) == w:sub(1, 1):upper() then
		out = out:sub(1, 1):upper() .. out:sub(2)
	end
	cache[lower] = out
	return out
end

-- ============ string transform ============
-- protected spans ride through verbatim: escape sequences (|c, |H,
-- |T, |A, |r...), format specs (%s, %.1f, %02d, %1$s), and {name}
-- placeholders — scrambling any of them breaks the string, not
-- just looks funny. [link text] still translates: it's display.

local strCache = {}   -- langId -> { input -> xformed } — repaints hit cache
local strCacheN = {}  -- langId -> entry count
local STRCACHE_MAX = 8000  -- dynamic text (gold, names) churns — bound it

local function Xform(langId, input)
	if type(input) ~= "string" or langId == "enUS"
		or not LANG[langId] then
		return input
	end
	local sc = strCache[langId]
	local hit = sc and sc[input]
	if hit ~= nil then return hit end
	local stash = {}
	local function keep(m)
		stash[#stash + 1] = m
		return "\1" .. #stash .. "\2"
	end
	local s = input:gsub("|c%x%x%x%x%x%x%x%x", keep) -- color codes
	s = s:gsub("|H[^|]*|h", keep)   -- link payload
	s = s:gsub("|T[^|]*|t", keep)   -- texture ref
	s = s:gsub("|A[^|]*|a", keep)   -- atlas member ref
	s = s:gsub("|K[^|]*|k", keep)   -- bnet player ref
	s = s:gsub("|.", keep)          -- simple escapes: |r |h |n ...
	s = s:gsub("{[A-Za-z0-9_]+}", keep) -- {name} placeholders
	s = s:gsub("%%[%d%.%$]*[a-zA-Z]", keep) -- %s %.1f %02d %1$s
	-- [A-Za-z], not %a: isalpha is locale-sensitive and eats the
	-- lead byte of UTF-8 punctuation (·, –) on some runtimes
	s = s:gsub("[A-Za-z]+", function(w) return PseudoWord(langId, w) end)
	s = s:gsub("\1(%d+)\2", function(i) return stash[tonumber(i)] end)
	if not sc then sc = {} strCache[langId] = sc strCacheN[langId] = 0 end
	local n = strCacheN[langId]
	if n >= STRCACHE_MAX then wipe(sc) n = 0 end
	sc[input] = s
	strCacheN[langId] = n + 1
	return s
end

-- ============ module ============

local curLang = "enUS"

function GM.LangXform(s)
	return Xform(curLang, s)
end

function GM.Languages()
	local out = {}
	for id, l in pairs(LANG) do out[#out + 1] = id end
	sort(out)
	return out
end

function GM.LanguageName(id)
	return id == "enUS" and "English"
		or (LANG[id] and LANG[id].name) or id
end

function GM.LanguageSet(id)
	curLang = (id and LANG[id]) and id or "enUS"
end

function GM.Language()
	return curLang
end

-- build the length index + per-lang word cache
for id, l in pairs(LANG) do
	local lens = {}
	for _, w in ipairs(l.words) do
		local n = #w
		lens[n] = lens[n] or {}
		tinsert(lens[n], w)
	end
	byLen[id] = lens
	wordCache[id] = {}
end

-- ============ fontstring interception ============
-- The translation seam is SetText, not L(): every painted string
-- (baked chrome, dynamic data, registered keys or not) renders
-- transformed, and the stored _orig lets a language switch re-
-- render every known fontstring live — no reload, no view repaints.
--
-- _nolang exempts a fontstring (the language picker itself must
-- stay readable or you can't find English again); GetText keeps
-- returning the original so comparisons never see translated text.

local wrapped = setmetatable({}, { __mode = "k" })  -- fs -> true

local function WrapFS(fs)
	if not fs or wrapped[fs] then return fs end
	wrapped[fs] = true
	local rawSet = fs.SetText
	local rawFmt = fs.SetFormattedText
	local rawGet = fs.GetText
	fs._l10n = rawGet(fs)
	fs.SetText = function(self, s)
		self._l10n = s
		return rawSet(self, self._nolang and s or Xform(curLang, s))
	end
	if rawFmt then
		-- go through rawSet: formatting then rendering the
		-- result avoids a double transform hop
		fs.SetFormattedText = function(self, fmt, ...)
			local s = format(fmt, ...)
			self._l10n = s
			return rawSet(self, self._nolang and s or Xform(curLang, s))
		end
	end
	fs.GetText = function(self)
		-- engine parity: GetText returns a string ("" for empty),
		-- not nil or a raw number — _l10n stores whatever SetText
		-- received, so normalize on the way out
		if self._l10n == nil then return rawGet(self) end
		return tostring(self._l10n)
	end
	return fs
end

GM.LangWrapFS = WrapFS

-- mark a fontstring l10n-immune and re-render its stored orig raw
function GM.LangExempt(fs)
	if not fs then return end
	WrapFS(fs)
	fs._nolang = true
	if fs._l10n ~= nil then fs:SetText(fs._l10n) end
end

-- walk a subtree: every fontstring under it is exempt. Used for
-- the language menu — entries must stay readable in any tongue.
local function SetFSExempt(fs, on)
	WrapFS(fs)
	on = not not on
	if (fs._nolang and true or false) == on then return end
	fs._nolang = on or nil
	if fs._l10n ~= nil then fs:SetText(fs._l10n) end
end

local function SetExemptTree(f, on)
	if not f then return end
	if f.GetObjectType and f:GetObjectType() == "FontString" then
		SetFSExempt(f, on)
		return
	end
	if f.GetRegions then
		for _, r in ipairs({ f:GetRegions() }) do
			if r.GetObjectType and r:GetObjectType() == "FontString" then
				SetFSExempt(r, on)
			end
		end
	end
	if f.GetChildren then
		for _, c in ipairs({ f:GetChildren() }) do
			SetExemptTree(c, on)
		end
	end
end

function GM.LangExemptTree(f)
	SetExemptTree(f, true)
end

-- PopupMenu pools its entry buttons across opens — the exempt flag
-- must track the CURRENT open, or one exempt menu leaves the shared
-- buttons rendering English in every later menu.
function GM.LangSetExemptTree(f, on)
	SetExemptTree(f, on)
end

-- ============ mint seams ============
-- 370+ call sites mint through MakeFontString; wrapping the
-- factory's product covers nearly the whole UI. GoblinUI Text
-- nodes mint their fontString inside the lib — shadow ctx:Text
-- and wrap node.fontString. Stragglers (measure probes, the
-- lib's own tooltip pair, a handful of raw CreateFontString
-- callsites) either wrap at their site or stay English.

local origMFS = GM.MakeFontString
GM.MakeFontString = function(...)
	return WrapFS(origMFS(...))
end

if GM.ui then
	local origText = GM.ui.Text
	GM.ui.Text = function(self, parent, opts)
		local node = origText(self, parent, opts)
		if node and node.fontString then WrapFS(node.fontString) end
		return node
	end
end

-- ============ setting ============

local ORDER = { "enUS", "orcish", "darnassian", "dwarvish",
	"thalassian", "taurahe", "gutterspeak", "gnomish", "goblin",
	"draconic", "eredun", "shathyar" }
local DISPLAY = {}
for _, id in ipairs(ORDER) do DISPLAY[id] = GM.LanguageName(id) end

local function ApplyLang(v)
	GM.LanguageSet(v)
	-- re-render every wrapped fontstring under the new language —
	-- the registry IS the repaint, views needn't know. SetText
	-- re-runs the shadow which re-transforms the stored orig.
	for fs in pairs(wrapped) do
		if fs._l10n ~= nil then fs:SetText(fs._l10n) end
	end
end

-- restore the persisted choice: GM.db only exists from
-- ADDON_LOADED (our addon) onward — reading the pref at parse
-- time always misses, which is how the language reverted to
-- English on every reload. Apply once the SV is bound; every
-- window still builds after this event.
local initFrame = CreateFrame("Frame")
initFrame:RegisterEvent("ADDON_LOADED")
initFrame:SetScript("OnEvent", function(_, e, a)
	if e == "ADDON_LOADED" and a == addonName then
		GM.LanguageSet(GM.Model.Pref("ui_lang", "enUS"))
		initFrame:UnregisterAllEvents()
	end
end)

GM.Options.Register("general", {
	label = "Language",
	kind = "dropdown",
	search = true,
	l10nExempt = true,   -- the picker must stay readable in any tongue
	order = 90,
	w = 96,
	get = function() return curLang end,
	set = function(v)
		GM.Model.SetPref("ui_lang", v)
		ApplyLang(v)
	end,
	domain = ORDER,
	display = DISPLAY,
})
