local _, GM = ...

-- ========================= map manager =========================
-- Singleton registry for the three map surfaces — world-map
-- overlay, Gather-window pane, minimap radar — so every map
-- OBJECT (hunt zone, node cluster, route loop, continent mark)
-- renders through one draw implementation per kind on all three.
-- Consistency lives in two places: the shared W.MapStyle contract
-- (colors/alphas/sizes) and the shared draw logic here.
--
-- A VIEW is an adapter: it owns its surface's host, texture pool,
-- and projection, and answers the contract below in TOPLEFT px —
-- the same space W.MapLayer primitives consume:
--
--   view.L                  MapLayer-compatible primitive set
--   view:proj(rec)          record -> x, y (px) | nil if unprojectable
--   view:ptsRel(zn)         pocket pts, ANCHOR-RELATIVE px, for the fit
--   view:rPx(yd)            yards -> px at this view's scale
--   view:cull(x, y, slack)  true when the point is beyond drawable+slack
--   view:rim(x, y)          -> x, y, pinned (flat views pass through)
--   view:fade(x, y)         distance alpha factor (flat views return 1)
--   view:iconSz(n)          cluster icon px for this surface (S1 scale)
--   view:routeSeg(...)      one route chord (dots on flat views, a
--                           clipped rotated seg on the radar)
--   view:routeStop(x, y, a) one route stop dot
--   view:clusters(nodes)    -> { {nodes, n, x, y}, ... } in view px
--   view.feats              { tag=bool, hot=bool } capability flags
--   view.fit                weak-keyed per-record fit cache table
--   view.fitScale           number folded into the fit signature
--
-- The ZONE outline (ring band + dim interior) is the canonical
-- camp treatment on every surface — it is the readable version.

local MM = {}
GM.MapMgr = MM
MM.Views = {}

function MM.RegisterView(id, view)
	MM.Views[id] = view
end
function MM.View(id) return MM.Views[id] end

local min, max, sqrt, floor = math.min, math.max,
	math.sqrt, math.floor
local cos, sin = math.cos, math.sin
local abs, tremove = math.abs, table.remove

-- tag clustering: glance labels are wide (~140px) one-liners —
-- same-spot camps of different kinds share a stacked column
-- instead of overdrawing each other
local TAG_BOX_W, TAG_BOX_H, TAG_LINE_H = 140, 26, 11

local G -- GM.Gather, resolved lazily (file order)

-- ======================= shared zone fit =======================
-- One fit path for every view: anchor-relative points in view px
-- through the support-function fit, cached per record keyed by a
-- content+scale signature. Anchor-relative means the cached poly
-- survives player movement — only new pockets/kills/radius or a
-- view-scale change (zoom, canvas resize) rebuilds it.
function MM.ZoneFit(view, zn)
	local Z = GM.GatherMap
	local sig = (zn.kills or 0) .. ":" .. (zn.r or 0) .. ":"
		.. #(zn.pockets or {}) .. ":" .. (view.fitScale or 0)
	local fit = view.fit[zn]
	if fit and fit.sig == sig then
		return fit.poly, fit.cx, fit.cy, fit.reach
	end
	local pts = view:ptsRel(zn)
	if #pts < 3 then
		-- records that predate pockets: fabricate a span-sized
		-- scatter so they blob instead of falling back to a disc
		local r0 = max(20,
			view:rPx(Z.DispR(zn) - Z.POCKET_PAD_YD))
		local skew = (zn.kills or 1) * 0.7
		pts = {}
		for i = 0, 5 do
			local a = skew + i / 6 * 6.2831853
			pts[#pts + 1] = { x = cos(a) * r0,
				y = sin(a) * r0 }
		end
	end
	-- reach = farthest pocket px + pad — the blob's true extent,
	-- which DispR's 220yd cap under-reports for wide camps. The
	-- cull slack needs it: a pocket reaching the radar draws even
	-- with the anchor past the edge
	local reach = 0
	for _, p in ipairs(pts) do
		local d = p.x * p.x + p.y * p.y
		if d > reach then reach = d end
	end
	reach = sqrt(reach) + view:rPx(Z.POCKET_PAD_YD)
	local poly, cx, cy = Z.ZonePoly(pts,
		view:rPx(Z.POCKET_PAD_YD), view:rPx(Z.ZONE_MIN_YD),
		view:rPx(Z.ZONE_DRAW_MAX_YD))
	fit = { sig = sig, poly = poly, cx = cx, cy = cy,
		reach = reach }
	view.fit[zn] = fit
	return poly, cx, cy, reach
end

-- ======================= object draws ========================
-- Each object kind holds its views here: one implementation
-- dispatched with whichever registered view it's handed.

MM.Draw = {}

-- shift-click share: one closure factory every mark kind uses —
-- the record carries its own map where the schema stores it
-- (zones/pins); older node rows lack it, and the display map is
-- the right fallback (NodeList is keyed by own map)
local function ShareFn(rec, name, fbMap)
	if not (GM.Gather and GM.Gather.ShareSpot
		and rec) then return nil end
	return function()
		GM.Gather.ShareSpot(rec.map or fbMap, rec, name)
	end
end

-- group label: same-spot camps of different kinds each carry a
-- glance tag — drawn naively they overdraw into mush. Paint
-- clusters their anchors into one column; the first member to
-- draw emits every member's line stacked (member st re-resolves
-- so a filtered-out kind drops its own line). tags = { byZone,
-- st = ctx.zoneSt }; nil tags = unclustered paint
local function ZoneTag(view, tags, zn, st, x, y)
	local grp = tags and tags.byZone[zn]
	if not grp then
		view.L:tag(x, y, st.tag, st.iconA)
		return
	end
	if grp.drawn then return end
	local i = 0
	for _, m in ipairs(grp.zns) do
		local ok, mst = pcall(tags.st, m)
		if ok and mst and mst.tag then
			view.L:tag(x, y + i * TAG_LINE_H, mst.tag,
				mst.iconA or st.iconA)
			i = i + 1
		end
	end
	if i > 0 then grp.drawn = true end
end

-- hunt zone: fitted outline blob + centered farm icon, tag and
-- hover tip where the surface supports them. st = { col, fillA,
-- ringA, ringPx, sel, iconID, iconA, iconSz, tag, tagDY, tip,
-- mapID }
function MM.Draw.zone(view, zn, st, tags)
	local ax, ay = view:proj(zn)
	if not ax then return end
	local Z = GM.GatherMap
	local col = st.col
	local poly, pcx, pcy, reach = MM.ZoneFit(view, zn)
	-- extent-aware cull on the blob's TRUE reach: a pocket reaching
	-- the view draws even with the anchor off the edge. Beyond the
	-- reach the radar rim-pins the icon like a node cluster — the
	-- camp keeps pointing at itself instead of vanishing
	if view:cull(ax, ay, reach or view:rPx(Z.DispR(zn))) then
		if not (view.feats.rim and st.iconID) then return end
		ax, ay = view:rim(ax, ay)
		local sz = (st.iconSz or GM.Widgets.MapStyle.ZONE_ICON)
			* 0.7
		view.L:icon(ax, ay, sz, GM.ItemIcon(st.iconID),
			col[1], col[2], col[3],
			(st.iconA or 1) * view:fade(ax, ay))
		if view.feats.click then
			view:Click(ax, ay, ShareFn(zn, GM.Gather.ZoneMobs
				and GM.Gather.ZoneMobs(zn), st.mapID))
		end
		return ax, ay
	end
	local cx, cy = ax, ay
	if poly then
		local spoly = {}
		for i, p in ipairs(poly) do
			spoly[i] = { x = ax + p.x, y = ay + p.y }
		end
		cx, cy = ax + pcx, ay + pcy
		view.L:blob(spoly, cx, cy, col[1], col[2], col[3],
			st.fillA, st.ringA, st.ringPx, st.sel)
	else
		-- disc pair reads as the same rim+interior treatment
		local rPx = max(10, view:rPx(Z.DispR(zn)))
		view.L:disc(ax, ay, rPx, col[1], col[2], col[3], st.ringA)
		view.L:disc(ax, ay, max(4, rPx - (st.ringPx or 3)),
			col[1], col[2], col[3], st.fillA)
	end
	if st.iconID then
		local sz = st.iconSz or GM.Widgets.MapStyle.ZONE_ICON
		view.L:icon(cx, cy, sz, GM.ItemIcon(st.iconID),
			col[1], col[2], col[3], st.iconA or 1)
		if view.feats.hot and st.tip ~= false then
			view.L:hot(cx, cy, sz + 6, sz + 6,
				GM.GatherMap.ZoneTip(zn, st.mapID),
				ShareFn(zn, GM.Gather.ZoneMobs
					and GM.Gather.ZoneMobs(zn), st.mapID))
		end
		if view.feats.tag and st.tag then
			ZoneTag(view, tags, zn, st,
				cx, cy + (st.tagDY or sz / 2 + 8))
		end
	elseif view.feats.tag and st.tag then
		ZoneTag(view, tags, zn, st, cx, cy + (st.tagDY or 14))
	end
	if view.feats.click then
		view:Click(cx, cy, ShareFn(zn, GM.Gather.ZoneMobs
			and GM.Gather.ZoneMobs(zn), st.mapID))
	end
	return cx, cy
end

-- node cluster: best-drop item art sized by group with a count
-- badge. The alpha contract is shared (S3): states only lower
-- alpha — min() of depleted/nonMatch, times the node channel and
-- the view's distance fade. st = { tid, mapID, oa, tip }
function MM.Draw.cluster(view, c, st)
	G = G or GM.Gather
	local S = GM.Widgets.MapStyle.A
	local x, y, pinned = view:rim(c.x, c.y)
	-- off-canvas clusters draw nothing: no icon, badge, or hot, and
	-- the per-node depletion/target scan below never runs. Views
	-- that rim-pin clamp x,y inside their own cull first, so pins
	-- still reach the draw
	local sz = view:iconSz(c.n)
	if view:cull(x, y, sz / 2 + 12) then return end
	local dimAll, tHit = true, nil
	for _, nd in ipairs(c.nodes) do
		if not G.NodeDepleted(nd, st.mapID) then dimAll = false end
		if st.tid and G.NodeTargets
			and G.NodeTargets(nd, st.tid) then
			tHit = true
		end
	end
	local match = not st.tid or tHit
	local a = min(dimAll and S.depleted or S.full,
		match and S.full or S.nonMatch) * (st.oa or 1)
		* view:fade(x, y)
	local rep = c.nodes[1]
	local col = G.KindCol(rep.kind)
	local best
	for _, nd in ipairs(c.nodes) do
		best = best or (G.NodeIconID and G.NodeIconID(nd))
		if st.tid and G.NodeTargets
			and G.NodeTargets(nd, st.tid) then
			best = st.tid
		end
	end
	if not match then
		sz = min(sz, GM.Widgets.MapStyle.SHRINK_CAP)
	end
	if pinned then sz = sz * 0.7 end
	view.L:icon(x, y, sz, GM.ItemIcon(best),
		col[1], col[2], col[3], a)
	if c.n > 1 and not pinned then
		view.L:badge(x, y + sz / 2 + 6, tostring(c.n),
			col[1], col[2], col[3], a)
	end
	if view.feats.hot and st.tip ~= false then
		view.L:hot(x, y, sz + 6, sz + 6,
			GM.GatherMap.ClusterTip(c, st.mapID),
			ShareFn(rep, rep.name, st.mapID))
	end
	if view.feats.click then
		view:Click(x, y, ShareFn(rep, rep.name, st.mapID))
	end
end

-- shared-spot pin: gold ring + center dot — the mark a clicked
-- worldmap link leaves on your own maps. st = { oa }
function MM.Draw.pin(view, p, st)
	local x, y = view:proj(p)
	if not x then return end
	x, y = view:rim(x, y)
	if view:cull(x, y, 8) then return end
	local a = (st.oa or 1) * view:fade(x, y)
	view.L:disc(x, y, 7, 1, .82, .1, .55 * a)
	view.L:disc(x, y, 2.5, 1, .82, .1, a)
	if view.feats.hot then
		view.L:hot(x, y, 18, 18, function(tip)
			tip:AddLine("shared spot")
			tip:AddLine("shift-click: link it", .8, .8, .8)
			tip:Show()
		end, ShareFn(p, "shared spot"))
	end
	if view.feats.click then
		view:Click(x, y, ShareFn(p, "shared spot"))
	end
end

-- learn pulse: the just-pinned spot rings bright for a few
-- seconds so a clicked link visibly lands — a second ring read
-- over the pin itself. fl = { map, n, w, c, t }
function MM.Draw.flash(view, fl)
	if not (fl and GetTime
		and (GetTime() - (fl.t or 0)) < 5) then return end
	local rec = { map = fl.map, n = fl.n, w = fl.w,
		c = fl.c }
	local x, y = view:proj(rec)
	if not x or view:cull(x, y, 20) then return end
	local p = GetTime() - fl.t
	-- expanding ring, alpha decaying over the window
	local r = 8 + 26 * min(1, p / 5)
	local a = 0.9 * (1 - p / 5)
	view.L:disc(x, y, r, 1, .82, .1, a)
	view.L:disc(x, y, r - 3, 1, .82, .1, a)
end

-- route loop: one chord per leg through the view's route
-- primitive, stop dots where the view allows them, the running
-- route's next stop pinned. st = { a, active, tipFn }
function MM.Draw.route(view, rt, st)
	local S = GM.Widgets.MapStyle.A
	local a = st.a or S.route
	for i = 1, #rt.stops do
		local p, q = rt.stops[i], rt.stops[i % #rt.stops + 1]
		local ax, ay = view:proj(p)
		local bx, by = view:proj(q)
		if ax and bx then
			view:routeSeg(ax, ay, bx, by, a)
			if view.feats.hot and st.tipFn then
				local len = sqrt((bx - ax) ^ 2 + (by - ay) ^ 2)
				local n = max(1, floor(len
					/ GM.Widgets.MapStyle.ROUTE_HOT_SPACING))
				for j = 0, n - 1 do
					view.L:hot(
						ax + (bx - ax) * (j + 0.5) / n,
						ay + (by - ay) * (j + 0.5) / n,
						20, 20, st.tipFn)
				end
			end
		end
		if ax and not view:cull(ax, ay, 0) then
			view:routeStop(ax, ay, a)
		end
	end
	if st.active then
		local x, y = view:proj(st.active)
		if x and not view:cull(x, y, 0) then
			view.L:pin(x, y, 8, 0.4, 0.85, 1.0,
				S.full * (st.oa or 1))
		end
	end
end

-- continent summary mark: count disc + medal ring (worldy maps
-- only — the view never receives these on the radar)
function MM.Draw.mark(view, m, st)
	local x, y = view:proj(m)
	if not x or view:cull(x, y, 0) then return end
	local S = GM.Widgets.MapStyle
	local mc = m.medal and S.MEDAL[m.medal] or S.MEDAL_OFF
	view.L:mark(x, y, m.count, mc[1], mc[2], mc[3], m.medal)
end

-- ======================= composition =========================
-- Shared paint pass for every view: marks on continent maps, else
-- zones under, node clusters mid, the route loop on top — one
-- order and one state resolution on all three surfaces. Each
-- object's draw is isolated so one bad record can't kill the pass.
--
-- ctx = {
--   mapID        display map the view is painting
--   zones, nodes record lists already filtered to this view
--   route        { stops, active=stop, tipFn } | nil
--   marks        continent mark list | nil (worldy views)
--   tid          target itemID for producer dimming | nil
--   filter       category filter for the zone path | nil
--   oa           { z=.., n=.., i=.. } opacity channels
--   pins         shared-spot pin list | nil
--   zoneSt(zn)   -> st for Draw.zone (sel/match/tag state)
-- }

-- stream = { zones = N, clusters = N } caps the synchronous pass —
-- a first paint creating ~1000 regions at once is the multi-second
-- open stall. Overflow comes back as a continuation: step(n) draws
-- n more cost-units per call (a zone blob counts 5 — PolyFill
-- scanlines are ~40 regions where a cluster icon is 1-3). Objects
-- draw biggest-first under the cap so the landmark content lands in
-- frame one and the specks stream in behind it.
function MM.Paint(view, ctx, stream)
	G = G or GM.Gather
	local S = GM.Widgets.MapStyle.A
	local oa = ctx.oa or {}

	-- continent/world view: summary marks replace camps entirely
	if ctx.marks then
		for _, m in ipairs(ctx.marks) do
			pcall(MM.Draw.mark, view, m, {})
		end
		for _, p in ipairs(ctx.pins or {}) do
			pcall(MM.Draw.pin, view, p, { oa = oa.n or 1 })
		end
		MM.Draw.flash(view, GM.Gather and GM.Gather.pinFlash)
		return
	end

	local zcap = stream and stream.zones
	local zlist = ctx.zones or {}
	if zcap and #zlist > zcap then
		local srt = {}
		for _, zn in ipairs(zlist) do srt[#srt + 1] = zn end
		table.sort(srt, function(a, b)
			return (a.r or 0) > (b.r or 0)
		end)
		zlist = srt
	end
	-- cluster tag anchors in screen space: camps of different kinds
	-- at one spot draw one stacked column, not an overlapping pile.
	-- Biggest zone leads; members inside the label's text box join.
	-- Covers ALL zones (streamed members trigger their group late)
	local tags
	if view.feats.tag and ctx.zoneSt and #zlist > 1 then
		local pts = {}
		for _, zn in ipairs(zlist) do
			local x, y = view:proj(zn)
			if x then
				pts[#pts + 1] = { zn = zn, x = x, y = y }
			end
		end
		table.sort(pts, function(a, b)
			return (a.zn.r or 0) > (b.zn.r or 0)
		end)
		tags = { byZone = setmetatable({}, { __mode = "k" }),
			st = ctx.zoneSt }
		local groups = {}
		for _, p in ipairs(pts) do
			local g
			for _, cand in ipairs(groups) do
				if abs(p.x - cand.x) <= TAG_BOX_W
					and abs(p.y - cand.y) <= TAG_BOX_H then
					g = cand break
				end
			end
			if not g then
				g = { x = p.x, y = p.y, zns = {} }
				groups[#groups + 1] = g
			end
			g.zns[#g.zns + 1] = p.zn
			tags.byZone[p.zn] = g
		end
		-- singletons fall back to the plain one-tag path
		for i = #groups, 1, -1 do
			if #groups[i].zns < 2 then
				tags.byZone[groups[i].zns[1]] = nil
				tremove(groups, i)
			end
		end
	end
	-- zone draw with a pre-cull: an off-canvas camp needs no state
	-- resolve at all — zoneSt runs ZoneCat/ZoneTargets/ZoneIconID
	-- per zone, and Draw.zone would bail only after paying for all
	-- of it. Tag groups still emit a culled member's line off the
	-- first visible member's anchor, so nothing is lost on screen
	local function drawZone(zn)
		local ax, ay = view:proj(zn)
		if not ax then return end
		local _, _, _, reach = MM.ZoneFit(view, zn)
		if view:cull(ax, ay, reach or view:rPx(
				GM.GatherMap.DispR(zn)))
				and not view.feats.rim then return end
		local ok, st = pcall(function()
			if ctx.zoneSt then return ctx.zoneSt(zn) end
			return {}
		end)
		-- nil st = the surface's own filter dropped this object
		if ok and st then
			pcall(MM.Draw.zone, view, zn, st, tags)
		end
	end
	local zrest
	for i, zn in ipairs(zlist) do
		if zcap and i > zcap then
			zrest = zrest or {}
			zrest[#zrest + 1] = zn
		else
			drawZone(zn)
		end
	end

	-- shared-spot pins sit above camps but under node clusters —
	-- they mark intent, not data
	for _, p in ipairs(ctx.pins or {}) do
		pcall(MM.Draw.pin, view, p, { oa = oa.n or 1 })
	end

	local cst = { tid = ctx.tid, mapID = ctx.mapID,
		oa = oa.n or 1 }
	local cls = view:clusters(ctx.nodes or {})
	local ccap = stream and stream.clusters
	if ccap and #cls > ccap then
		-- biggest groups first — the capped set is the informative
		-- one; the singleton specks fill in behind it
		table.sort(cls, function(a, b) return a.n > b.n end)
	end
	local crest
	for i, c in ipairs(cls) do
		if ccap and i > ccap then
			crest = crest or {}
			crest[#crest + 1] = c
		else
			pcall(MM.Draw.cluster, view, c, cst)
		end
	end

	if ctx.route and ctx.route.stops
		and #ctx.route.stops > 1 then
		ctx.route.oa = oa.n or 1
		MM.Draw.route(view, ctx.route, ctx.route)
	end

	-- the learn pulse rides on top of everything — a clicked
	-- link's spot rings bright for a few seconds
	MM.Draw.flash(view, GM.Gather and GM.Gather.pinFlash)

	if not (zrest or crest) then return end
	local zi, ci = 1, 1
	-- step(n): draw n cost-units of remainder, truthy while more
	-- remain. zoneSt re-resolves at draw time so a target/filter
	-- flip mid-stream doesn't paint stale state
	return function(n)
		n = n or 30
		while n > 0 do
			if zrest and zrest[zi] then
				local zn = zrest[zi]
				zi = zi + 1
				drawZone(zn)
				n = n - 5
			elseif crest and crest[ci] then
				local c = crest[ci]
				ci = ci + 1
				pcall(MM.Draw.cluster, view, c, cst)
				n = n - 1
			else
				return
			end
		end
		return true
	end
end
