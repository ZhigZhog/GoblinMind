local addonName, GM = ...

-- ================================================================
-- EUI.lua — optional runtime adapter for EllesmereUI.
-- Detects EllesmereUI without LoadAddOn, maps its active accent,
-- surfaces, and font onto GoblinUI + GM.C/GM.FONT* with WCAG 4.5:1
-- contrast clamping, registers Montserrat to LibSharedMedia-3.0,
-- and stays completely inert and silent when EllesmereUI is absent.
-- ================================================================

GM.EUI = {}
local EUI = GM.EUI

local FILLS = {
	"surface", "surfaceVariant", "contLowest", "contLow",
	"contMedium", "contHigh", "contHighest",
}

-- Keep every surface fill below 0.045 relative luminance so all
-- stock semantic text roles (err #ff8b80 has L=0.4128, max fill
-- L=0.0529 for 4.5:1) remain >= 4.8:1 across every container.
local MAX_FILL_LUM = 0.045
local TARGET_CONTRAST = 4.6
local MIN_CONTRAST = 4.5

-- Snapshot stock Goblin gold palette and vendored Montserrat paths
-- at load time (right after Core/Theme.lua) so opting out restores
-- the exact stock look.
local STOCK_PALETTE = {}
for k, v in pairs(GM.C or {}) do
	STOCK_PALETTE[k] = v
end

local STOCK_FONTS = {
	regular  = GM.FONT,
	medium   = GM.FONT_MED,
	semibold = GM.FONT_BOLD,
}

local applied = false
local refreshHooked = false
local lsmRegistered = false

-- ============ color math ============

local function Clamp01(x)
	if type(x) ~= "number" or x ~= x then return nil end
	if x < 0 then return 0 end
	if x > 1 then return 1 end
	return x
end

local function HexToRGB(hex)
	if type(hex) ~= "string" or #hex ~= 6 then return 0, 0, 0 end
	local r = tonumber(string.sub(hex, 1, 2), 16)
	local g = tonumber(string.sub(hex, 3, 4), 16)
	local b = tonumber(string.sub(hex, 5, 6), 16)
	if not (r and g and b) then return 0, 0, 0 end
	return r / 255, g / 255, b / 255
end

local function RGBToHex(r, g, b)
	local ri = math.floor(math.max(0, math.min(1, r)) * 255 + 0.5)
	local gi = math.floor(math.max(0, math.min(1, g)) * 255 + 0.5)
	local bi = math.floor(math.max(0, math.min(1, b)) * 255 + 0.5)
	return string.format("%02x%02x%02x", ri, gi, bi)
end

local function Linear(c)
	if c <= 0.04045 then return c / 12.92 end
	return ((c + 0.055) / 1.055) ^ 2.4
end

local function Lum(r, g, b)
	return 0.2126 * Linear(r) + 0.7152 * Linear(g) + 0.0722 * Linear(b)
end

local function HexLum(hex)
	local r, g, b = HexToRGB(hex)
	return Lum(r, g, b)
end

local function ContrastL(l1, l2)
	if l1 > l2 then l1, l2 = l2, l1 end
	return (l2 + 0.05) / (l1 + 0.05)
end

local function LerpRGB(r1, g1, b1, r2, g2, b2, t)
	return r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t
end

local function ClampMaxLum(r, g, b, maxL)
	if Lum(r, g, b) <= maxL then return r, g, b end
	local lo, hi = 0, 1
	for _ = 1, 18 do
		local mid = (lo + hi) * 0.5
		if Lum(r * mid, g * mid, b * mid) <= maxL then
			lo = mid
		else
			hi = mid
		end
	end
	return r * lo, g * lo, b * lo
end

local function EnsureMinContrast(r, g, b, maxFillL)
	if ContrastL(Lum(r, g, b), maxFillL) < TARGET_CONTRAST then
		local lo, hi = 0, 1
		for _ = 1, 18 do
			local mid = (lo + hi) * 0.5
			local nr, ng, nb = LerpRGB(r, g, b, 1, 1, 1, mid)
			if ContrastL(Lum(nr, ng, nb), maxFillL) >= TARGET_CONTRAST then
				hi = mid
			else
				lo = mid
			end
		end
		r, g, b = LerpRGB(r, g, b, 1, 1, 1, hi)
	end
	local hex = RGBToHex(r, g, b)
	-- Guard against 8-bit quantization dipping below 4.5:1
	local step = 0
	while ContrastL(HexLum(hex), maxFillL) < MIN_CONTRAST and step < 8 do
		step = step + 1
		r = math.min(1, r + 1 / 255)
		g = math.min(1, g + 1 / 255)
		b = math.min(1, b + 1 / 255)
		hex = RGBToHex(r, g, b)
	end
	return hex, r, g, b
end

-- ============ safe EUI calls ============

local function GetEUI()
	local e = rawget(_G, "EllesmereUI")
	if type(e) == "table" and type(e.GetAccentColor) == "function" then
		return e
	end
	return nil
end

local function SafeCall(fn, ...)
	if type(fn) ~= "function" then return false end
	return pcall(fn, ...)
end

local function ReadRGB(fn, ...)
	local ok, a, b, c = SafeCall(fn, ...)
	if not ok then return nil end
	if type(a) == "table" then
		local r = Clamp01(a.r or a[1])
		local g = Clamp01(a.g or a[2])
		local bl = Clamp01(a.b or a[3])
		if r and g and bl then return r, g, bl end
		return nil
	end
	local r, g, bl = Clamp01(a), Clamp01(b), Clamp01(c)
	if r and g and bl then return r, g, bl end
	return nil
end

-- ============ public API ============

function EUI.Detected()
	return GetEUI() ~= nil
end

function EUI.Enabled()
	if not EUI.Detected() then return false end
	local pref
	if GM.db and GM.Model and GM.Model.Pref then
		pref = GM.Model.Pref("ellesmereTheme")
	elseif GM.db then
		pref = GM.db.ellesmereTheme
	else
		local sv = rawget(_G, "GoblinMindSettings")
		if type(sv) == "table" then
			pref = sv.ellesmereTheme
		end
	end
	return pref ~= false
end

function EUI.RegisterLSM()
	if lsmRegistered then return true end
	local ls = rawget(_G, "LibStub")
	if not ls then return false end
	local ok, lsm = pcall(ls, "LibSharedMedia-3.0", true)
	if ok and type(lsm) == "table" and type(lsm.Register) == "function" then
		local regOk = pcall(lsm.Register, lsm, "font",
			"GoblinMind Montserrat", STOCK_FONTS.regular)
		if regOk then
			lsmRegistered = true
			return true
		end
	end
	return false
end

function EUI.Palette()
	-- Start with our stock palette so semantic keys (pos/err/warn,
	-- alliance/horde, secondary) and hierarchy keys keep our values.
	local pal = {}
	for k, v in pairs(STOCK_PALETTE) do
		pal[k] = v
	end

	local e = GetEUI()
	if not e then return pal end

	-- Surfaces: dark mode ramp from GetDarkModeBg/Fill when dark mode
	-- is on, else our cont* ramp tinted toward their bg.
	local bgR, bgG, bgB = ReadRGB(e.GetDarkModeBg)
	local flR, flG, flB = ReadRGB(e.GetDarkModeFill)
	local darkMode = false
	if type(e.IsDarkMode) == "function" then
		local ok, dm = pcall(e.IsDarkMode)
		if ok then darkMode = dm and true or false end
	elseif bgR or flR then
		local bgL = bgR and Lum(bgR, bgG, bgB) or 1
		local flL = flR and Lum(flR, flG, flB) or 1
		darkMode = bgL <= 0.15 or flL <= 0.15
	end

	if darkMode and (bgR or flR) then
		if not bgR then
			bgR, bgG, bgB = flR * 0.45, flG * 0.45, flB * 0.45
		end
		if not flR then
			flR = math.min(1, bgR + 0.12)
			flG = math.min(1, bgG + 0.12)
			flB = math.min(1, bgB + 0.12)
		end
		local rawFills = {
			contLowest     = { bgR * 0.72, bgG * 0.72, bgB * 0.72 },
			surface        = { bgR, bgG, bgB },
			contLow        = { LerpRGB(bgR, bgG, bgB, flR, flG, flB, 0.35) },
			contMedium     = { LerpRGB(bgR, bgG, bgB, flR, flG, flB, 0.60) },
			contHigh       = { LerpRGB(bgR, bgG, bgB, flR, flG, flB, 0.85) },
			contHighest    = { flR, flG, flB },
			surfaceVariant = {
				math.min(1, flR + 0.03),
				math.min(1, flG + 0.03),
				math.min(1, flB + 0.03),
			},
		}
		for _, key in ipairs(FILLS) do
			local rgb = rawFills[key]
			local cr, cg, cb = ClampMaxLum(rgb[1], rgb[2], rgb[3], MAX_FILL_LUM)
			pal[key] = RGBToHex(cr, cg, cb)
		end
	elseif bgR then
		for _, key in ipairs(FILLS) do
			local sr, sg, sb = HexToRGB(STOCK_PALETTE[key])
			local tr, tg, tb = LerpRGB(sr, sg, sb, bgR, bgG, bgB, 0.25)
			local cr, cg, cb = ClampMaxLum(tr, tg, tb, MAX_FILL_LUM)
			pal[key] = RGBToHex(cr, cg, cb)
		end
	end

	-- Max fill luminance across all 7 surface roles
	local maxFillL = 0
	for _, key in ipairs(FILLS) do
		local l = HexLum(pal[key])
		if l > maxFillL then maxFillL = l end
	end

	-- Accent from GetAccentColor(), clamped to pass >= 4.5:1 on every fill
	local ar, ag, ab = ReadRGB(e.GetAccentColor)
	if not ar then
		ar, ag, ab = HexToRGB(STOCK_PALETTE.accent)
	end
	local accentHex
	accentHex, ar, ag, ab = EnsureMinContrast(ar, ag, ab, maxFillL)
	pal.accent = accentHex

	-- accentDark: darken via EllesmereUI.DarkenColor when available,
	-- clamped so accent text on accentDark also clears 4.5:1.
	local dr, dg, db = ReadRGB(e.DarkenColor, ar, ag, ab, 0.45)
	if not dr then
		dr, dg, db = ar * 0.45, ag * 0.45, ab * 0.45
	end
	local accentL = HexLum(pal.accent)
	local maxDarkL = math.max(0, (accentL + 0.05) / TARGET_CONTRAST - 0.05)
	dr, dg, db = ClampMaxLum(dr, dg, db, maxDarkL)
	local darkHex = RGBToHex(dr, dg, db)
	local step = 0
	while ContrastL(accentL, HexLum(darkHex)) < MIN_CONTRAST and step < 8 do
		step = step + 1
		dr = math.max(0, dr - 1 / 255)
		dg = math.max(0, dg - 1 / 255)
		db = math.max(0, db - 1 / 255)
		darkHex = RGBToHex(dr, dg, db)
	end
	pal.accentDark = darkHex

	-- onAccent: highest-contrast text color against accent fill
	local lowL = HexLum(pal.contLowest)
	local txtL = HexLum(pal.text)
	if ContrastL(accentL, lowL) >= ContrastL(accentL, txtL) then
		pal.onAccent = pal.contLowest
	else
		pal.onAccent = pal.text
	end

	return pal
end

function EUI.Fonts()
	local out = {
		regular  = STOCK_FONTS.regular,
		medium   = STOCK_FONTS.medium,
		semibold = STOCK_FONTS.semibold,
	}
	local e = GetEUI()
	if not e then return out end
	local ok, path = SafeCall(e.CurrentFontPath, STOCK_FONTS.regular)
	if ok and type(path) == "string" and path ~= "" then
		if path ~= STOCK_FONTS.regular then
			out.regular = path
			out.medium = path
			out.semibold = path
		end
	end
	return out
end

local function RepaintOpenViews()
	if not (GM.View and GM.View.Keys and GM.View.Refresh) then return end
	for _, key in ipairs(GM.View.Keys()) do
		if GM.View.IsShown and GM.View.IsShown(key) then
			pcall(GM.View.Refresh, key)
		end
	end
end

local function ApplyGoblinUITheme(themeId, pal, fonts)
	if not GM.ui then return end
	local ls = rawget(_G, "LibStub")
	local ok, lib
	if ls then ok, lib = pcall(ls, "GoblinUI-1.0", true) end
	if themeId == "ellesmere" and ok and lib and lib.RegisterTheme then
		local themes = lib._internal and lib._internal.themes
		local base = themes and (themes.goblinmind or themes.default)
		if base then
			local f = {}
			for k, v in pairs(base.fonts or {}) do f[k] = v end
			f.regular = fonts.regular
			f.medium = fonts.medium
			f.semibold = fonts.semibold
			local p = {}
			for k, v in pairs(pal) do p[k] = v end
			local regOk = lib:RegisterTheme("ellesmere", {
				palette = p,
				fonts = f,
				styles = base.styles,
				chrome = base.chrome,
				roles = base.roles,
			})
			if regOk and GM.ui.SetTheme then
				GM.ui:SetTheme("ellesmere")
			end
		end
	elseif GM.ui.SetTheme then
		GM.ui:SetTheme(themeId)
	end
end

function EUI.Apply()
	if EUI.Enabled() then
		local pal = EUI.Palette()
		local fonts = EUI.Fonts()
		ApplyGoblinUITheme("ellesmere", pal, fonts)
		for k, v in pairs(pal) do
			GM.C[k] = v
		end
		GM.FONT = fonts.regular
		GM.FONT_MED = fonts.medium
		GM.FONT_BOLD = fonts.semibold
		if GM.RepaintTheme then GM.RepaintTheme() end
		if GM.Widgets and GM.Widgets.ResetColorCache then
			GM.Widgets.ResetColorCache()
		end
		if GM.FixupFonts then GM.FixupFonts() end
		RepaintOpenViews()
		applied = true
		return true
	end

	if not applied then return false end

	-- Opted back out to stock Goblin gold
	for k, v in pairs(STOCK_PALETTE) do
		GM.C[k] = v
	end
	GM.FONT = STOCK_FONTS.regular
	GM.FONT_MED = STOCK_FONTS.medium
	GM.FONT_BOLD = STOCK_FONTS.semibold
	ApplyGoblinUITheme("goblinmind")
	if GM.RepaintTheme then GM.RepaintTheme() end
	if GM.Widgets and GM.Widgets.ResetColorCache then
		GM.Widgets.ResetColorCache()
	end
	if GM.FixupFonts then GM.FixupFonts() end
	RepaintOpenViews()
	applied = false
	return false
end

local function HookRefresh()
	if refreshHooked then return end
	local e = GetEUI()
	if not e then return end
	local ok = SafeCall(e.RegisterDarkModeRefresh, function()
		EUI.Apply()
	end)
	if ok then refreshHooked = true end
end

local evFrame = CreateFrame("Frame")
pcall(evFrame.RegisterEvent, evFrame, "ADDON_LOADED")
pcall(evFrame.RegisterEvent, evFrame, "PLAYER_LOGIN")
evFrame:SetScript("OnEvent", function(_, event, arg1)
	if event == "ADDON_LOADED" then
		EUI.RegisterLSM()
		if EUI.Detected() then
			HookRefresh()
			if arg1 == addonName or not applied then
				EUI.Apply()
			end
		end
	elseif event == "PLAYER_LOGIN" then
		EUI.RegisterLSM()
		if EUI.Detected() then
			HookRefresh()
			EUI.Apply()
		end
	end
end)
