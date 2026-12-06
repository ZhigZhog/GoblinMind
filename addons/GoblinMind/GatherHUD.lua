-- GatherHUD.lua — floating node HUD (GatherMate parity): the nearest
-- known gathering nodes within a yard range, each with distance and
-- a facing-relative bearing arrow. Pure view layer — reads the node
-- records Gather.lua already keeps, collects nothing. Clicking a row
-- rides the existing C_Navigation projection (G.PointAt -> NavTo ->
-- the per-tick world marker), so the in-world highlight is the same
-- ring the route runner draws; clicking the tracked row releases it.
--
-- Cost model: the full record walk (every map's list, continent +
-- range filtered) only runs on a RESCAN trigger — data epoch bump,
-- continent/range/layer change, or the player drifting half the
-- candidate slack. Paint ticks (10Hz) only re-measure the small
-- candidate set, so a 5k-node DB never walks per frame.

local addonName, GM = ...
local H = {}
GM.GatherHUD = H

local CreateFrame = CreateFrame
local ipairs, pairs, type = ipairs, pairs, type
local sqrt, cos, sin, floor, pi =
	math.sqrt, math.cos, math.sin, math.floor, math.pi
local atan2 = math.atan2 or function(y, x) return math.atan(y, x) end

local DISC = "Interface\\AddOns\\" .. addonName .. "\\Media\\disc"

H.RANGES = { 75, 150, 300, 600 }   -- settings segments (yards)
H.MAX_ROWS = 6
local DEF_RANGE = 150
local SLACK = 60          -- candidate radius past range; drift of
                          -- SLACK/2 forces a rescan
local RESCAN_MAX = 5      -- safety rescan for in-place record edits
local TICK = 0.1          -- paint throttle (s)
local ARRIVE_YD = 8       -- a HUD-tracked node within this releases
local ROW_H, W_HUD = 22, 236

-- ======================== settings ========================
-- rides GoblinMindGather.mm — the one persistence surface every
-- gather map layer (minimap toggles, overlay opacity/colors) uses

local function mm()
	GoblinMindGather = GoblinMindGather or {}
	GoblinMindGather.mm = GoblinMindGather.mm or {}
	return GoblinMindGather.mm
end

function H.Enabled() return mm().hud == true end
function H.SetEnabled(on) mm().hud = on and true or false end
function H.Range() return tonumber(mm().hudRange) or DEF_RANGE end
function H.SetRange(v)
	v = tonumber(v)
	if v and v > 0 then mm().hudRange = floor(v) end
end
-- opacity channel, same 0..1 domain as the overlay alpha* keys
function H.Alpha() return tonumber(mm().alphaHud) or 1 end
function H.SetAlpha(v) mm().alphaHud = tonumber(v) or 1 end

-- ======================== geometry ========================

-- compass bearing (deg clockwise from north) -> 8-wind label
local WINDS = { "N", "NE", "E", "SE", "S", "SW", "W", "NW" }
function H.Cardinal(deg)
	return WINDS[floor(((deg % 360) + 22.5) / 45) % 8 + 1]
end

-- world-yard delta -> (absolute angle, CCW from north toward west —
-- GetPlayerFacing's convention) so rel = abs - facing rotates an
-- up-pointing arrow straight onto the node
local function AbsAngle(dn, dw) return atan2(dw, dn) end

-- record world position, memoized onto the record like the radar's
-- proj (a flapping WorldPos must not flap the candidate set)
local function RecNW(nd, map)
	local n, w = nd.n, nd.w
	if not (n and w) and nd.x and nd.y and (nd.map or map) then
		n, w = GM.WorldPos(nd.map or map, nd.x, nd.y)
		if n and w then nd.n, nd.w = n, w end
	end
	return n, w
end

local function Player()
	local ok, n, w, _, c = pcall(UnitPosition, "player")
	if not ok or type(n) ~= "number" or n == 0 then return nil end
	local mapID
	if C_Map and C_Map.GetBestMapForUnit then
		local okM, m = pcall(C_Map.GetBestMapForUnit, "player")
		if okM then mapID = m end
	end
	-- 4th return is the instance id on Forever — the map's
	-- continent is what record c-gates compare against
	c = (mapID and GM.MapCont and GM.MapCont(mapID)) or c
	return n, w, c, mapID
end

-- ======================== candidate scan ========================

local S = { cand = {}, scans = 0 }
H._state = S

local function LayerSig(set)
	local G = GM.Gather
	local sig = ""
	for _, k in ipairs(G and G.KINDS or {}) do
		local def = G.KindDefs[k]
		if def and def.node and set[k] ~= false then
			sig = sig .. k .. ","
		end
	end
	return sig
end

local function NeedScan(n, w, c, range, sig, now)
	if not S.at then return true end
	local G = GM.Gather
	if S.v ~= (G.DataV and G.DataV()) or S.c ~= c
		or S.range ~= range or S.sig ~= sig then return true end
	if now - S.at >= RESCAN_MAX then return true end
	local dn, dw = n - S.n, w - S.w
	return dn * dn + dw * dw >= (SLACK / 2) ^ 2
end

-- full walk: every map's list (one place resolves to several
-- mapIDs on Forever — never key-read db.nodes[map]); continent
-- guard + range+slack cull keeps the set small
local function Scan(n, w, c, range, sig, now)
	local G = GM.Gather
	local set = mm()
	local cand = {}
	local lim2 = (range + SLACK) ^ 2
	for map, list in pairs(GoblinMindGather.nodes or {}) do
		for _, nd in ipairs(list) do
			local k = nd.kind
			local def = k and G.KindDefs[k]
			if def and def.node and set[k] ~= false then
				local nn, ww = RecNW(nd, map)
				if nn and ww then
					GM.HealCont(nd)
					if (nd.c or c) == c then
						local dn, dw = nn - n, ww - w
						if dn * dn + dw * dw <= lim2 then
							cand[#cand + 1] = { nd = nd, map = map,
								n = nn, w = ww }
						end
					end
				end
			end
		end
	end
	S.cand, S.n, S.w, S.c, S.range, S.sig, S.at =
		cand, n, w, c, range, sig, now
	S.v = G.DataV and G.DataV()
	S.scans = S.scans + 1
end

-- the record's waypoint coords: G.LinkPos is the one "where does
-- this record pin" answer (stored x,y wins, n,w projects otherwise)
function H.PinPos(map, nd)
	local G = GM.Gather
	if G.LinkPos then return G.LinkPos(nd.map or map, nd) end
	return nd.map or map, nd.x, nd.y
end

-- does the live waypoint (G.NavTarget) sit on this record
function H.IsTracked(nav, map, nd)
	local m, x, y = H.PinPos(map, nd)
	return m ~= nil and x ~= nil and nav.map == m
		and math.abs(nav.x - x) < .001
		and math.abs(nav.y - y) < .001
end

-- the view-model: nearest rows inside range, sorted by distance.
-- Pure reads — paint consumes it, the harness inspects it
function H.Rows()
	local G = GM.Gather
	if not G then return nil end
	local n, w, c = Player()
	if not n then return nil end
	local range = H.Range()
	local sig = LayerSig(mm())
	local now = GM.Time.Now()
	if NeedScan(n, w, c, range, sig, now) then
		Scan(n, w, c, range, sig, now)
	end
	local facing = GetPlayerFacing and GetPlayerFacing()
	local nav = G.NavTarget and G.NavTarget()
	local rows = {}
	local r2 = range * range
	for _, e in ipairs(S.cand) do
		local dn, dw = e.n - n, e.w - w
		local d2 = dn * dn + dw * dw
		if d2 <= r2 then
			local nd = e.nd
			local abs = AbsAngle(dn, dw)
			rows[#rows + 1] = {
				nd = nd, map = e.map, kind = nd.kind,
				dist = sqrt(d2),
				-- compass bearing, degrees clockwise from north
				brg = (-abs * 180 / pi) % 360,
				rel = facing and (abs - facing) or nil,
				depleted = G.NodeDepleted
					and G.NodeDepleted(nd, e.map) or false,
				tracked = nav and H.IsTracked(nav, e.map, nd) or false,
			}
		end
	end
	table.sort(rows, function(a, b) return a.dist < b.dist end)
	for i = #rows, H.MAX_ROWS + 1, -1 do rows[i] = nil end
	return rows
end

-- ======================== frame ========================

local hud
local tracked -- record the HUD itself pointed the waypoint at

-- auto-release: the HUD's own track arrived (never a route's,
-- never a foreign pin — NavClear refuses mid-run). One record's
-- distance, so the driver runs it even while the panel is off
function H.CheckArrival()
	if not tracked then return end
	local G = GM.Gather
	local nav = G.NavTarget and G.NavTarget()
	if not (nav and H.IsTracked(nav, nil, tracked)) then
		tracked = nil
		return
	end
	local n, w = Player()
	local tn, tw = RecNW(tracked)
	if not (n and tn and tw) then return end
	local dn, dw = tn - n, tw - w
	if dn * dn + dw * dw <= ARRIVE_YD * ARRIVE_YD and G.NavClear() then
		tracked = nil
	end
end

local function FS(parent, size, colKey)
	return GM.MakeFontString(parent, GM.FONT, size,
		colKey or "text", "OUTLINE")
end

-- bearing arrow from three Lines on our own frame (no texture-file
-- dependency; Line endpoints anchored to a non-protected frame are
-- fine — only the nav frame is off-limits)
local ARROW = { { 0, -6, 0, 7 }, { 0, 7, -4, 2 }, { 0, 7, 4, 2 } }

local function PaintArrow(a, rel, r, g, b)
	if not rel then
		for _, ln in ipairs(a.lines) do ln:Hide() end
		return
	end
	local cs, sn = cos(rel), sin(rel)
	for i, seg in ipairs(ARROW) do
		local ln = a.lines[i]
		local x1, y1, x2, y2 = seg[1], seg[2], seg[3], seg[4]
		ln:SetStartPoint("CENTER", a, x1 * cs - y1 * sn,
			x1 * sn + y1 * cs)
		ln:SetEndPoint("CENTER", a, x2 * cs - y2 * sn,
			x2 * sn + y2 * cs)
		ln:SetColorTexture(r, g, b, 1)
		ln:Show()
	end
	a.rel = rel
end

local function RowClick(row, btn)
	local G = GM.Gather
	local nd = row.nd
	if not (G and nd) then return end
	if btn == "RightButton" or (IsShiftKeyDown and IsShiftKeyDown()) then
		if G.ShareSpot then G.ShareSpot(row.map, nd, nd.name) end
		return
	end
	-- a running route owns the waypoint slot: its arrival ticker
	-- waits on the current stop, so a HUD pin would strand it
	if G.Route and G.Route() then
		GM.Print(GM.CC("textDim")
			.. "node hud: a route is running — stop it to pin nodes|r")
		return
	end
	if row.isTracked then
		if G.NavClear and G.NavClear() then tracked = nil end
	else
		local m, x, y = H.PinPos(row.map, nd)
		if m and x and y and G.PointAt({ map = m, x = x, y = y }) then
			tracked = nd
		end
	end
	H.Paint()
end

local function MakeRow(i, parent)
	local row = CreateFrame("Button", nil, parent)
	row:SetSize(W_HUD - 8, ROW_H - 2)
	row:SetPoint("TOPLEFT", 4, -16 - (i - 1) * ROW_H)
	row:RegisterForClicks("LeftButtonUp", "RightButtonUp")
	row:SetScript("OnClick", RowClick)
	local bg = row:CreateTexture(nil, "BACKGROUND")
	bg:SetAllPoints()
	bg:SetColorTexture(1, 0.82, 0.25, 0.18)
	row.hl = bg
	local bar = row:CreateTexture(nil, "ARTWORK")
	bar:SetPoint("TOPLEFT")
	bar:SetPoint("BOTTOMLEFT")
	bar:SetWidth(3)
	bar:SetColorTexture(1, 1, 1, 1)
	row.bar = bar
	local ic = row:CreateTexture(nil, "ARTWORK")
	ic:SetSize(16, 16)
	ic:SetPoint("LEFT", 6, 0)
	row.icon = ic
	local tag = FS(row, 8)
	tag:SetPoint("LEFT", ic, "RIGHT", 4, 0)
	tag:SetWidth(34)
	tag:SetJustifyH("LEFT")
	row.tag = tag
	local name = FS(row, 9)
	name:SetPoint("LEFT", tag, "RIGHT", 2, 0)
	name:SetWidth(92)
	name:SetJustifyH("LEFT")
	name:SetWordWrap(false)
	row.name = name
	local a = CreateFrame("Frame", nil, row)
	a:SetSize(18, 18)
	a:SetPoint("RIGHT", -2, 0)
	a:EnableMouse(false)
	a.lines = {}
	for j = 1, #ARROW do
		local ln = a:CreateLine(nil, "OVERLAY")
		ln:SetThickness(2)
		a.lines[j] = ln
	end
	row.arrow = a
	local dist = FS(row, 9)
	dist:SetPoint("RIGHT", a, "LEFT", -2, 0)
	dist:SetWidth(62)
	dist:SetJustifyH("RIGHT")
	row.dist = dist
	row:Hide()
	return row
end

local function Build()
	if hud then return hud end
	local f = CreateFrame("Frame", addonName .. "GatherHUD", UIParent)
	f:SetSize(W_HUD, 16 + H.MAX_ROWS * ROW_H)
	f:SetFrameStrata("MEDIUM")
	f:SetClampedToScreen(true)
	f:SetMovable(true)
	f:EnableMouse(true)
	f:RegisterForDrag("LeftButton")
	f:SetScript("OnDragStart", f.StartMoving)
	f:SetScript("OnDragStop", function(self)
		self:StopMovingOrSizing()
		local x, y = self:GetCenter()
		local ux, uy = UIParent:GetCenter()
		if x and ux then
			mm().hudPos = { floor(x - ux), floor(y - uy) }
		end
	end)
	local pos = mm().hudPos
	f:SetPoint("CENTER", UIParent, "CENTER",
		pos and pos[1] or 0, pos and pos[2] or 180)
	local bg = f:CreateTexture(nil, "BACKGROUND")
	bg:SetAllPoints()
	bg:SetColorTexture(0, 0, 0, 0.35)
	f.bg = bg
	local title = FS(f, 8, "textDim")
	title:SetPoint("TOPLEFT", 6, -3)
	f.title = title
	f.rows = {}
	for i = 1, H.MAX_ROWS do f.rows[i] = MakeRow(i, f) end
	f:Hide()
	hud = f
	H.frame = f
	return f
end

local function Hide()
	if hud then hud:Hide() end
end

local function MapShown()
	if not (WorldMapFrame and WorldMapFrame.IsShown) then return false end
	local ok, shown = pcall(WorldMapFrame.IsShown, WorldMapFrame)
	return ok and shown
end

function H.Paint()
	if not H.Enabled() or MapShown() then return Hide() end
	local G = GM.Gather
	H.CheckArrival()
	local rows = H.Rows()
	if not rows or not rows[1] then return Hide() end
	local f = Build()
	f:SetAlpha(H.Alpha())
	f.title:SetText(format("NODES · %d YD", H.Range()))
	local SA = GM.Widgets and GM.Widgets.MapStyle
		and GM.Widgets.MapStyle.A
	local dimA = SA and SA.depleted or 0.35
	for i, row in ipairs(f.rows) do
		local r = rows[i]
		if r then
			local col = G.KindCol(r.kind)
			row.nd, row.map, row.isTracked = r.nd, r.map, r.tracked
			row.bar:SetColorTexture(col[1], col[2], col[3], 1)
			local fid = G.NodeIconID and G.NodeIconID(r.nd)
			local tex = fid and GM.ItemIcon and GM.ItemIcon(fid)
			if tex then
				row.icon:SetTexture(tex)
				row.icon:SetVertexColor(1, 1, 1, 1)
			else
				-- the maps' fallback: kind-tinted disc
				row.icon:SetTexture(DISC)
				row.icon:SetVertexColor(col[1], col[2], col[3], 1)
			end
			row.tag:SetText(G.KindTag(r.kind))
			row.name:SetText(r.nd.name or G.KindLabel(r.kind))
			row.dist:SetText(format("%d yd %s", floor(r.dist + 0.5),
				H.Cardinal(r.brg)))
			PaintArrow(row.arrow, r.rel, col[1], col[2], col[3])
			if r.tracked then row.hl:Show() else row.hl:Hide() end
			-- the maps' depletion language: spawn down = dim
			row:SetAlpha(r.depleted and dimA or 1)
			row:Show()
		else
			row.nd = nil
			row:Hide()
		end
	end
	f:SetHeight(16 + #rows * ROW_H + 2)
	f:Show()
end

-- ======================== driver ========================
-- pcall'd tick: a throwing OnUpdate is an error storm — print each
-- distinct error once, clear on success (the navErr pattern)
local acc, hudErr = 0, nil
local driver = CreateFrame("Frame")
driver:SetScript("OnUpdate", function(_, dt)
	acc = acc + (dt or 0)
	if acc < TICK then return end
	acc = 0
	if not H.Enabled() then
		if hud and hud:IsShown() then hud:Hide() end
		if tracked then pcall(H.CheckArrival) end
		return
	end
	local ok, err = pcall(H.Paint)
	if ok then
		hudErr = nil
	elseif err ~= hudErr then
		hudErr = err
		GM.Print(GM.CC("err") .. "node hud: " .. tostring(err) .. "|r")
		Hide()
	end
end)
H._driver = driver

-- /goblin hud            toggle
-- /goblin hud <yards>    set range (and switch on)
GM.Cmd({ "hud", "gatherhud" }, function(arg)
	local v = tonumber(arg)
	if v then
		H.SetRange(v)
		H.SetEnabled(true)
	else
		H.SetEnabled(not H.Enabled())
	end
	GM.Print(format("node HUD %s · %d yd",
		H.Enabled() and "on" or "off", H.Range()))
	if not H.Enabled() then Hide() end
	GM.View.Refresh("settings")
end, { prefix = true,
	help = "toggle the floating node HUD (arg: range in yd)" })
