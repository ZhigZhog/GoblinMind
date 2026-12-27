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

-- How far each surface fill lerps toward the live EUI accent —
-- a visible cast of their theme color, capped afterward at the
-- fill's stock luminance so adoption never washes the ramp out.
local FILL_TINT = 0.16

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
local loggedIn = false
local moversRegistered = false
local listenerHooked = false
local unlockActive = false
local unlockSnapshot = nil
local unlockDimmed = nil
local unlockDirty = nil
local UNLOCK_DIM_ALPHA = 0.55

local GOBLIN_GOLD_R, GOBLIN_GOLD_G, GOBLIN_GOLD_B = 225 / 255, 186 / 255, 0
local PRESET_NAME = "GoblinMind"
local presetRegistered = false
local presetTargets = nil
local unregistering = false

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

	-- Accent from GetAccentColor(), clamped to pass >= 4.5:1 on every fill
	local ar, ag, ab = ReadRGB(e.GetAccentColor)
	if not ar then
		ar, ag, ab = HexToRGB(STOCK_PALETTE.accent)
	end

	-- Surfaces: a subtle cast of the ACTIVE THEME's resolved color —
	-- the same color that tints their options panel — over our own
	-- luminance ladder. EUI's window chrome is neutral dark, so
	-- adoption here means "our fills, their cast": hue shifts,
	-- brightness never rises past stock. (GetDarkModeBg/Fill are
	-- EUI's unit-frame bar palette — fill #111111 under bg #4f4f4f —
	-- NOT window chrome; mapping them inverted our ramp and read as
	-- washed-out grey.)
	local tintR, tintG, tintB
	if type(e.GetActiveTheme) == "function" and type(e.ResolveThemeColor) == "function" then
		local okT, theme = SafeCall(e.GetActiveTheme)
		if okT and type(theme) == "string" then
			tintR, tintG, tintB = ReadRGB(e.ResolveThemeColor, theme)
		end
	end
	if not tintR then tintR, tintG, tintB = ar, ag, ab end

	local stockFillCap = {}
	for _, key in ipairs(FILLS) do
		stockFillCap[key] = math.min(HexLum(STOCK_PALETTE[key]) or 0, MAX_FILL_LUM)
	end
	for _, key in ipairs(FILLS) do
		local sr, sg, sb = HexToRGB(STOCK_PALETTE[key])
		local tr, tg, tb = LerpRGB(sr, sg, sb, tintR, tintG, tintB, FILL_TINT)
		local cr, cg, cb = ClampMaxLum(tr, tg, tb, stockFillCap[key])
		pal[key] = RGBToHex(cr, cg, cb)
	end

	-- Max fill luminance across all 7 surface roles
	local maxFillL = 0
	for _, key in ipairs(FILLS) do
		local l = HexLum(pal[key])
		if l > maxFillL then maxFillL = l end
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
		EUI.RegisterPreset()
		return true
	end

	EUI.UnregisterPreset()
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

-- ============ window position persistence (GoblinMindSettings.winPos) ============

GM.WinPos = {}
local WinPos = GM.WinPos

local VALID_POINTS = {
	TOPLEFT = true, TOP = true, TOPRIGHT = true,
	LEFT = true, CENTER = true, RIGHT = true,
	BOTTOMLEFT = true, BOTTOM = true, BOTTOMRIGHT = true,
}

local function IsFinite(v)
	return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function PosStore(create)
	local db = GM.db or rawget(_G, "GoblinMindSettings")
	if type(db) ~= "table" then return nil end
	if not db.winPos and create then db.winPos = {} end
	return db.winPos
end

local function CopyPos(p)
	if type(p) ~= "table" then return nil end
	if type(p.point) ~= "string" or not VALID_POINTS[p.point] then return nil end
	local rp = type(p.relPoint) == "string" and VALID_POINTS[p.relPoint] and p.relPoint or p.point
	if not (IsFinite(p.x) and IsFinite(p.y)) then return nil end
	return { point = p.point, relPoint = rp, x = p.x, y = p.y }
end

local function ParsePosTable(t)
	if type(t) ~= "table" then return nil end
	local pt = t.point or t[1]
	if type(pt) ~= "string" or not VALID_POINTS[pt] then return nil end
	local rp = t.relPoint or t.relativePoint or t[2]
	if type(rp) ~= "string" or not VALID_POINTS[rp] then rp = pt end
	local x = t.x or t.xOfs or t[3]
	local y = t.y or t.yOfs or t[4]
	if not (IsFinite(x) and IsFinite(y)) then return nil end
	return { point = pt, relPoint = rp, x = x, y = y }
end

-- Tolerant parser for EUI's 4- and 6-arg savePosition call sites as well as
-- 3-arg (pt, x, y), 5-arg (pt, relTo, relPt, x, y), leading self/key arg,
-- and table ({point, relPoint, x, y}) forms.
local function ParsePos(...)
	local n = select("#", ...)
	if n == 0 then return nil end
	local a1 = select(1, ...)
	if n == 1 and type(a1) == "table" then
		return ParsePosTable(a1)
	end
	if n == 2 and type(select(2, ...)) == "table" then
		return ParsePosTable(select(2, ...))
	end
	local pt, rp, x, y
	local start = 1
	if type(a1) == "table" or (type(a1) == "string" and not VALID_POINTS[a1]) then
		start = 2
	end
	for i = start, n do
		local v = select(i, ...)
		if not pt then
			if type(v) == "string" and VALID_POINTS[v] then
				pt = v
			end
		elseif not x then
			if type(v) == "string" and VALID_POINTS[v] and not rp then
				rp = v
			elseif IsFinite(v) then
				x = v
			end
		elseif not y then
			if IsFinite(v) then
				y = v
				break
			end
		end
	end
	if not (pt and x and y) then return nil end
	return { point = pt, relPoint = rp or pt, x = x, y = y }
end

WinPos.Parse = ParsePos

function WinPos.Load(key)
	if type(key) ~= "string" or key == "" then return nil end
	local store = PosStore(false)
	if not store then return nil end
	return CopyPos(store[key])
end

function WinPos.Save(key, ...)
	if type(key) ~= "string" or key == "" then return false end
	local pos = ParsePos(...)
	if not pos then return false end
	local store = PosStore(true)
	if not store then return false end
	store[key] = pos
	return true
end

function WinPos.Clear(key)
	if type(key) ~= "string" or key == "" then return end
	local store = PosStore(false)
	if store then store[key] = nil end
end

function WinPos.SaveFrame(frame, key)
	if not (frame and type(key) == "string" and key ~= "") then return false end
	if type(frame.GetPoint) == "function" then
		local ok, pt, relTo, rp, x, y = pcall(frame.GetPoint, frame, 1)
		if ok and type(pt) == "string" and VALID_POINTS[pt] then
			local uiParent = rawget(_G, "UIParent")
			if relTo ~= nil and relTo ~= uiParent and relTo ~= "UIParent"
				and type(frame.GetCenter) == "function"
				and uiParent and type(uiParent.GetCenter) == "function" then
				local okC, cx, cy = pcall(frame.GetCenter, frame)
				local okU, ux, uy = pcall(uiParent.GetCenter, uiParent)
				if okC and okU and IsFinite(cx) and IsFinite(cy)
					and IsFinite(ux) and IsFinite(uy) then
					return WinPos.Save(key, "CENTER", "CENTER", cx - ux, cy - uy)
				end
			end
			return WinPos.Save(key, pt, rp or pt, x or 0, y or 0)
		end
	end
	return false
end

function WinPos.ApplyFrame(frame, key, pos)
	if not frame then return false end
	local p = CopyPos(pos) or (key and WinPos.Load(key)) or CopyPos(frame._defaultPos)
	if not p then return false end
	local uiParent = rawget(_G, "UIParent")
	if type(frame.ClearAllPoints) == "function" then
		pcall(frame.ClearAllPoints, frame)
	end
	if type(frame.SetPoint) == "function" then
		pcall(frame.SetPoint, frame, p.point, uiParent, p.relPoint, p.x, p.y)
		return true
	end
	return false
end

function WinPos.RestoreFrame(frame, key)
	if not (frame and type(key) == "string" and key ~= "") then return false end
	local p = WinPos.Load(key)
	if not p then return false end
	return WinPos.ApplyFrame(frame, key, p)
end

-- ============ EUI unlock-mode movers ============

-- Windows registered as EUI unlock elements at PLAYER_LOGIN.
-- Note: Dashboard is a home mode mounted inside GoblinMindPlanFrame,
-- not a separate frame, so it shares the Planner mover.
local UNLOCK_WINDOWS = {
	{ key = "GoblinMindAH",        label = "GoblinMind Auction House", mod = "AHUI" },
	{ key = "GoblinMindPlanFrame", label = "GoblinMind Planner",       mod = "PlanQueue" },
	{ key = "GoblinMindCrafts",    label = "GoblinMind Crafting",      mod = "CraftingUI" },
	{ key = "GoblinMindOrders",    label = "GoblinMind Writs",         mod = "OrdersUI" },
	{ key = "GoblinMindMail",      label = "GoblinMind Mail",          mod = "MailUI" },
	{ key = "GoblinMindOverview",  label = "GoblinMind Overview",      mod = "Overview" },
}

local function ResolveWindowFrame(spec, ensure)
	local m = GM[spec.mod]
	if ensure and type(m) == "table" and type(m.GetFrame) == "function" then
		local ok, f = pcall(m.GetFrame)
		if ok and f then return f end
	end
	return rawget(_G, spec.key)
end

local function PosEqual(a, b)
	if not a and not b then return true end
	if type(a) ~= "table" or type(b) ~= "table" then return false end
	return a.point == b.point and a.relPoint == b.relPoint and a.x == b.x and a.y == b.y
end

local function RestoreDimmed()
	if not unlockDimmed then return end
	for frame, prevAlpha in pairs(unlockDimmed) do
		if type(frame.SetAlpha) == "function" then
			pcall(frame.SetAlpha, frame, prevAlpha)
		end
	end
	unlockDimmed = nil
end

local function OnUnlockMode(a1, a2)
	local isOpen, reason
	if type(a1) == "boolean" then
		isOpen, reason = a1, a2
	elseif a1 == "exit" or a1 == "save" or a1 == "discard" then
		isOpen, reason = false, a1
	elseif a1 == "open" or a1 == "enter" then
		isOpen, reason = true, nil
	else
		isOpen = a1 and true or false
		reason = a2
	end

	if isOpen then
		if unlockActive then return end
		unlockActive = true
		unlockSnapshot = {}
		unlockDimmed = {}
		unlockDirty = {}
		for _, spec in ipairs(UNLOCK_WINDOWS) do
			local saved = WinPos.Load(spec.key)
			unlockSnapshot[spec.key] = saved or false
			local f = ResolveWindowFrame(spec, false)
			if f and type(f.IsShown) == "function" then
				local okS, shown = pcall(f.IsShown, f)
				if okS and shown then
					local prev = 1
					if type(f.GetAlpha) == "function" then
						local okA, a = pcall(f.GetAlpha, f)
						if okA and IsFinite(a) then prev = a end
					end
					unlockDimmed[f] = prev
					if GM.Widgets and GM.Widgets.CancelAnim then
						pcall(GM.Widgets.CancelAnim, f)
					end
					if type(f.SetAlpha) == "function" then
						pcall(f.SetAlpha, f, UNLOCK_DIM_ALPHA)
					end
				end
			end
		end
		return
	end

	-- Closing unlock mode: restore dimmed alphas and honor save/discard/exit
	-- only for windows touched during this unlock session, so transient anchors
	-- (e.g. CraftingUI's TileForeign beside GoblinMindOrders) stay intact.
	RestoreDimmed()
	if reason == "discard" and unlockSnapshot then
		for _, spec in ipairs(UNLOCK_WINDOWS) do
			local prev = unlockSnapshot[spec.key]
			local prevPos = type(prev) == "table" and prev or nil
			local touched = (unlockDirty and unlockDirty[spec.key])
				or not PosEqual(WinPos.Load(spec.key), prevPos)
			if touched then
				if prev == false then
					WinPos.Clear(spec.key)
				elseif prevPos then
					WinPos.Save(spec.key, prevPos)
				end
				local f = ResolveWindowFrame(spec, false)
				if f then WinPos.ApplyFrame(f, spec.key) end
			end
		end
	else
		for _, spec in ipairs(UNLOCK_WINDOWS) do
			local prev = unlockSnapshot and unlockSnapshot[spec.key]
			local prevPos = type(prev) == "table" and prev or nil
			local curPos = WinPos.Load(spec.key)
			local touched = (unlockDirty and unlockDirty[spec.key])
				or not PosEqual(curPos, prevPos)
			if touched then
				local f = ResolveWindowFrame(spec, false)
				if f and curPos then
					WinPos.ApplyFrame(f, spec.key)
				end
			end
		end
	end
	unlockSnapshot = nil
	unlockDirty = nil
	unlockActive = false
end

function EUI.IsUnlocked()
	return unlockActive
end

function EUI.RegisterMovers()
	if moversRegistered then return true end
	local e = GetEUI()
	if not e or type(e.RegisterUnlockElements) ~= "function" then
		return false
	end

	local elements = {}
	for _, spec in ipairs(UNLOCK_WINDOWS) do
		local key = spec.key
		-- Ensure each window frame exists at PLAYER_LOGIN before registration.
		ResolveWindowFrame(spec, true)
		local label = GM.L and GM.L(spec.label) or spec.label
		elements[#elements + 1] = {
			key = key,
			label = label,
			getFrame = function()
				return ResolveWindowFrame(spec, true)
			end,
			loadPosition = function()
				return WinPos.Load(key)
			end,
			savePosition = function(...)
				local saved
				if select("#", ...) == 0 then
					local f = ResolveWindowFrame(spec, false)
					saved = f and WinPos.SaveFrame(f, key) or false
				else
					saved = WinPos.Save(key, ...)
				end
				if saved and unlockActive and unlockDirty then
					unlockDirty[key] = true
				end
				return saved
			end,
			applyPosition = function(...)
				local f = ResolveWindowFrame(spec, true)
				if not f then return false end
				local p = select("#", ...) > 0 and ParsePos(...) or nil
				return WinPos.ApplyFrame(f, key, p)
			end,
			clearPosition = function()
				WinPos.Clear(key)
				if unlockActive and unlockDirty then
					unlockDirty[key] = true
				end
				local f = ResolveWindowFrame(spec, false)
				if f then WinPos.ApplyFrame(f, key) end
			end,
		}
	end

	local ok = SafeCall(e.RegisterUnlockElements, elements, "GoblinMind")
	if not ok then return false end
	moversRegistered = true

	if not listenerHooked and type(e.RegisterUnlockModeListener) == "function" then
		local okL = SafeCall(e.RegisterUnlockModeListener, "GoblinMind", OnUnlockMode)
		if okL then listenerHooked = true end
	end
	return true
end

function EUI.UnregisterMovers()
	if not moversRegistered then return false end
	local e = GetEUI()
	if e and type(e.UnregisterUnlockElement) == "function" then
		for _, spec in ipairs(UNLOCK_WINDOWS) do
			SafeCall(e.UnregisterUnlockElement, spec.key)
		end
	end
	if unlockActive then
		RestoreDimmed()
		unlockSnapshot = nil
		unlockDirty = nil
		unlockActive = false
	end
	moversRegistered = false
	return true
end

-- ============ E3: Goblin gold inside EllesmereUI ============

local function GetThemeTables(e)
	local presets = rawget(_G, "THEME_PRESETS")
	if type(presets) ~= "table" and e then presets = rawget(e, "THEME_PRESETS") end
	local order = rawget(_G, "THEME_ORDER")
	if type(order) ~= "table" and e then order = rawget(e, "THEME_ORDER") end
	local bgFiles = rawget(_G, "_THEME_BG_FILES")
	if type(bgFiles) ~= "table" and e then bgFiles = rawget(e, "_THEME_BG_FILES") end
	return presets, order, bgFiles
end

local function ExtractPresetRGB(entry)
	if type(entry) ~= "table" then return nil end
	if type(entry.bg) == "table" then
		local r, g, b = ExtractPresetRGB(entry.bg)
		if r then return r, g, b end
	end
	local r = Clamp01(entry.r or entry[1])
	local g = Clamp01(entry.g or entry[2])
	local b = Clamp01(entry.b or entry[3])
	if r and g and b then return r, g, b end
	return nil
end

local DARK_THEME_KEYWORDS = {
	"dark", "black", "obsidian", "noir", "charcoal", "void", "midnight",
}

local function DarkKeywordRank(name, bgFile)
	local lower = string.lower(name)
	for rank, kw in ipairs(DARK_THEME_KEYWORDS) do
		if lower == kw then return rank end
	end
	for rank, kw in ipairs(DARK_THEME_KEYWORDS) do
		if string.find(lower, kw, 1, true) then
			return #DARK_THEME_KEYWORDS + rank
		end
	end
	if type(bgFile) == "string" and bgFile ~= "" then
		local lowerBg = string.lower(bgFile)
		for rank, kw in ipairs(DARK_THEME_KEYWORDS) do
			if string.find(lowerBg, kw, 1, true) then
				return #DARK_THEME_KEYWORDS * 2 + rank
			end
		end
	end
	return nil
end

local function FindDarkestPreset(presets, order, bgFiles)
	local seen = {}
	local candidates = {}
	local function add(name)
		if type(name) == "string" and name ~= "" and name ~= PRESET_NAME and not seen[name] then
			seen[name] = true
			candidates[#candidates + 1] = name
		end
	end
	if type(order) == "table" then
		local ok, n = pcall(function() return #order end)
		if ok and type(n) == "number" then
			for i = 1, n do
				local okV, v = pcall(function() return order[i] end)
				if okV then add(v) end
			end
		end
	end
	local extra = {}
	local function collectKeys(tbl)
		if type(tbl) ~= "table" then return end
		pcall(function()
			for k in pairs(tbl) do
				if type(k) == "string" and k ~= "" and k ~= PRESET_NAME and not seen[k] then
					extra[#extra + 1] = k
				end
			end
		end)
	end
	collectKeys(presets)
	collectKeys(bgFiles)
	table.sort(extra)
	for i = 1, #extra do add(extra[i]) end

	local function getBg(name)
		if type(bgFiles) ~= "table" then return nil end
		local ok, v = pcall(function() return bgFiles[name] end)
		if ok and type(v) == "string" and v ~= "" then return v end
		return nil
	end

	local hasBg = false
	for i = 1, #candidates do
		if getBg(candidates[i]) then
			hasBg = true
			break
		end
	end

	-- 1. Prefer presets with an explicit .bg color table (actual backdrop luminance).
	local bestName, bestLum
	for i = 1, #candidates do
		local name = candidates[i]
		local okBg = (not hasBg) or (getBg(name) ~= nil)
		if okBg and type(presets) == "table" then
			local okE, entry = pcall(function() return presets[name] end)
			if okE and type(entry) == "table" and type(entry.bg) == "table" then
				local r, g, b = ExtractPresetRGB(entry.bg)
				if r then
					local l = Lum(r, g, b)
					if not bestLum or l < bestLum then
						bestLum = l
						bestName = name
					end
				end
			end
		end
	end

	-- 2. Otherwise THEME_PRESETS holds accent colors, not backdrops: match dark
	--    backdrop preset names / bg filenames first (e.g. Dark ahead of Midnight).
	if not bestName then
		local bestRank
		for i = 1, #candidates do
			local name = candidates[i]
			local bg = getBg(name)
			local okBg = (not hasBg) or (bg ~= nil)
			if okBg then
				local rank = DarkKeywordRank(name, bg)
				if rank and (not bestRank or rank < bestRank) then
					bestRank = rank
					bestName = name
				end
			end
		end
	end

	-- 3. Fallback: lowest RGB luminance in THEME_PRESETS, then first bg-backed preset.
	if not bestName then
		for i = 1, #candidates do
			local name = candidates[i]
			local okBg = (not hasBg) or (getBg(name) ~= nil)
			if okBg and type(presets) == "table" then
				local okE, entry = pcall(function() return presets[name] end)
				if okE then
					local r, g, b = ExtractPresetRGB(entry)
					if r then
						local l = Lum(r, g, b)
						if not bestLum or l < bestLum then
							bestLum = l
							bestName = name
						end
					end
				end
			end
		end
	end
	if not bestName then
		for i = 1, #candidates do
			local name = candidates[i]
			local okBg = (not hasBg) or (getBg(name) ~= nil)
			if okBg then
				bestName = name
				break
			end
		end
	end

	return bestName, bestName and getBg(bestName) or nil
end

local function OrderHas(order, name)
	for i = 1, #order do
		if order[i] == name then return true end
	end
	return false
end

local function RemoveFromOrder(order, name)
	local removed = false
	for i = #order, 1, -1 do
		if order[i] == name then
			table.remove(order, i)
			removed = true
		end
	end
	return removed
end

local function BuildPresetColor(presets)
	local named = false
	pcall(function()
		for k, v in pairs(presets) do
			if k ~= PRESET_NAME and type(v) == "table" then
				if v.r ~= nil and v[1] == nil then
					named = true
				end
				break
			end
		end
	end)
	if named then
		return { r = GOBLIN_GOLD_R, g = GOBLIN_GOLD_G, b = GOBLIN_GOLD_B }
	end
	return { GOBLIN_GOLD_R, GOBLIN_GOLD_G, GOBLIN_GOLD_B }
end

function EUI.PresetRegistered()
	return presetRegistered
end

function EUI.DarkestPreset()
	local presets, order, bgFiles = GetThemeTables(GetEUI())
	return FindDarkestPreset(presets, order, bgFiles)
end

function EUI.RegisterPreset()
	if not EUI.Enabled() then return false end
	local e = GetEUI()
	local presets, order, bgFiles = GetThemeTables(e)
	if type(presets) ~= "table" or type(order) ~= "table" then
		return false
	end

	local _, bgFile = FindDarkestPreset(presets, order, bgFiles)
	local entry = BuildPresetColor(presets)
	local wrotePreset, wroteOrder, wroteBg = false, false, false

	local ok1 = pcall(function()
		presets[PRESET_NAME] = entry
		wrotePreset = true
	end)
	local ok2 = ok1 and pcall(function()
		if not OrderHas(order, PRESET_NAME) then
			order[#order + 1] = PRESET_NAME
			wroteOrder = true
		end
	end)
	local ok3 = ok2
	if ok2 and type(bgFiles) == "table" and bgFile then
		ok3 = pcall(function()
			bgFiles[PRESET_NAME] = bgFile
			wroteBg = true
		end)
	end

	if not (ok1 and ok2 and ok3) then
		if wroteBg then pcall(function() bgFiles[PRESET_NAME] = nil end) end
		if wroteOrder then pcall(RemoveFromOrder, order, PRESET_NAME) end
		if wrotePreset then pcall(function() presets[PRESET_NAME] = nil end) end
		return false
	end

	presetRegistered = true
	presetTargets = { presets = presets, order = order, bgFiles = bgFiles }
	return true
end

function EUI.UnregisterPreset()
	if unregistering then return false end
	unregistering = true

	local e = GetEUI()
	local presets, order, bgFiles = GetThemeTables(e)
	if e and type(e.SetActiveTheme) == "function" then
		local getter = type(e.GetActiveTheme) == "function" and e.GetActiveTheme
			or (type(e.GetActiveThemeName) == "function" and e.GetActiveThemeName)
			or nil
		if getter then
			local okA, active = SafeCall(getter)
			if okA and active == PRESET_NAME then
				local fallback = FindDarkestPreset(presets, order, bgFiles)
				if fallback then
					SafeCall(e.SetActiveTheme, fallback)
				end
			end
		end
	end

	local removed = false
	local function clean(p, o, bg)
		if type(p) == "table" then
			pcall(function()
				if p[PRESET_NAME] ~= nil then
					p[PRESET_NAME] = nil
					removed = true
				end
			end)
		end
		if type(o) == "table" then
			local ok, did = pcall(RemoveFromOrder, o, PRESET_NAME)
			if ok and did then removed = true end
		end
		if type(bg) == "table" then
			pcall(function()
				if bg[PRESET_NAME] ~= nil then
					bg[PRESET_NAME] = nil
					removed = true
				end
			end)
		end
	end

	if presetTargets then
		clean(presetTargets.presets, presetTargets.order, presetTargets.bgFiles)
	end
	clean(presets, order, bgFiles)

	local wasRegistered = presetRegistered
	presetRegistered = false
	presetTargets = nil
	unregistering = false
	return wasRegistered or removed
end

function EUI.SyncToEUI()
	if not EUI.Enabled() then return false end
	local e = GetEUI()
	if not e then return false end

	-- Activate OUR injected preset: it already pairs Goblin gold with
	-- the darkest backdrop and lands named in their theme dropdown —
	-- grabbing the darkest stock theme instead silently stomps the
	-- user's active theme. Fall back to darkest only if the
	-- injection couldn't write.
	local presets, order, bgFiles = GetThemeTables(e)
	if type(presets) == "table" and presets[PRESET_NAME] == nil then
		EUI.RegisterPreset()
	end
	local theme = (type(presets) == "table" and presets[PRESET_NAME] ~= nil)
		and PRESET_NAME or FindDarkestPreset(presets, order, bgFiles)
	if theme and type(e.SetActiveTheme) == "function" then
		SafeCall(e.SetActiveTheme, theme)
	end

	if type(e.SetAccentColor) ~= "function" then
		return false
	end
	local ok = SafeCall(e.SetAccentColor, GOBLIN_GOLD_R, GOBLIN_GOLD_G, GOBLIN_GOLD_B)
	if not ok then return false end
	EUI.Apply()
	return true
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

-- Repaint on live accent/theme changes: every ApplyAccentLive pass —
-- accent swatches, class-color flips, and theme-dropdown picks (their
-- setValue re-resolves the accent) — fires `callback` entries in the
-- exported _accentElements registry, so we re-pull the palette.
local accentHooked = false
local accentCb = function() EUI.Apply() end
local function HookAccent()
	if accentHooked then return end
	local e = GetEUI()
	if not e or type(e._accentElements) ~= "table" then return end
	local ok = pcall(function()
		local t = e._accentElements
		if type(t._idx) == "table" and t._idx[accentCb] then return end
		t[#t + 1] = { type = "callback", fn = accentCb }
		if type(t._idx) == "table" then t._idx[accentCb] = #t end
	end)
	if ok then accentHooked = true end
end

local evFrame = CreateFrame("Frame")
pcall(evFrame.RegisterEvent, evFrame, "ADDON_LOADED")
pcall(evFrame.RegisterEvent, evFrame, "PLAYER_LOGIN")
evFrame:SetScript("OnEvent", function(_, event, arg1)
	if event == "ADDON_LOADED" then
		EUI.RegisterLSM()
		if EUI.Detected() then
			HookRefresh()
			HookAccent()
			if arg1 == addonName or not applied then
				EUI.Apply()
			end
			if loggedIn and not moversRegistered then
				EUI.RegisterMovers()
			end
		end
	elseif event == "PLAYER_LOGIN" then
		loggedIn = true
		EUI.RegisterLSM()
		if EUI.Detected() then
			HookRefresh()
			HookAccent()
			EUI.Apply()
			EUI.RegisterMovers()
		end
	end
end)
