local _, GM = ...

local function P_Drops(t, id)
	local src = GM.Drops and GM.Drops.TopSources
		and GM.Drops.TopSources(id, 3)
	if not src then return end
	local full = GM.Tooltip.Opts().dropSourceTooltipFormat == "full"
	local parts = {}
	for _, s in ipairs(src) do
		local nm = s.name or ("#" .. s.src:sub(2))
		local pct = format("%d%%", floor(s.rate * 100 + 0.5))
		if s.low then pct = "~" .. pct end
		tinsert(parts, nm .. " " .. pct
			.. (full and GM.CC("textDim")
				.. (s.static and " est" or " n=" .. s.n) .. "|r" or ""))
	end
	local line = "Drops: " .. table.concat(parts, " · ")
	if #line > 96 then line = line:sub(1, 93) .. "…" end
	t:AddTextLine(GM.CC("text") .. line .. "|r")
end

local function BuildGatherTab(f, ctx)
	local W = GM.Widgets
	local Refresh = ctx.Refresh
	local st = {}

	local gt = W.Panel(f, { w = 600, h = 96, title = "GATHERING · MINIMAP LAYERS" })
	st.mmLayers = {}
	if GM.GatherMinimap then
		for i, k in ipairs(GM.GatherMinimap.Layers()) do
			local col, r = (i - 1) % 4, floor((i - 1) / 4)
			W.FieldLabel(gt, GM.GatherMinimap.LABEL[k] or k,
				12 + col * 148, 26 + r * 24, 170)
			local seg = W.BoolSegments(gt, Refresh,
				function() return GM.GatherMinimap.Enabled(k) end,
				function(v) GM.GatherMinimap.Set(k, v) end)
			seg:SetPoint("TOPLEFT", 12 + col * 148 + 64, -24 - r * 24)
			st.mmLayers[i] = seg
		end
	end

	local hp = W.Panel(f, { w = 600, h = 100, title = "GATHERING · NODE HUD" })
	if GM.GatherHUD then
		local H = GM.GatherHUD
		W.FieldLabel(hp, "SHOW", 12, 26, 170)
		st.hudOn = W.BoolSegments(hp, Refresh, H.Enabled, H.SetEnabled)
		st.hudOn:SetPoint("TOPLEFT", 116, -24)
		local function hudSegs(label, y, steps, fmt, get, set)
			W.FieldLabel(hp, label, 12, y, 170)
			local segs = {}
			local function paint()
				local cur = get()
				for i, v in ipairs(steps) do
					W.PaintSeg(segs[i], math.abs(cur - v) < 0.01)
				end
			end
			for i, v in ipairs(steps) do
				local seg = W.Segment(hp, fmt(v), 52, 18, true)
				seg:SetPoint("TOPLEFT", 116 + (i - 1) * 56, -(y - 2))
				seg:SetAction(function() set(v) paint() end)
				segs[i] = seg
			end
			paint()
			segs.paint = paint
			return segs
		end
		st.hudRange = hudSegs("RANGE", 50, H.RANGES,
			function(v) return format("%d yd", v) end,
			H.Range, H.SetRange)
		st.hudAlpha = hudSegs("OPACITY", 74, { 0.25, 0.5, 0.75, 1 },
			function(v) return format("%d%%", v * 100) end,
			H.Alpha, H.SetAlpha)
		local hint = GM.MakeFontString(hp, GM.FONT, 9, "secondary")
		hint:SetPoint("TOPLEFT", 360, -28)
		hint:SetWidth(228)
		hint:SetJustifyH("LEFT")
		hint:SetText("nearest known nodes · click = waypoint, "
			.. "again = clear · right-click = share · /goblin hud")
	end

	local ov = W.Panel(f, { w = 600, h = 142, title = "GATHERING · MAP OVERLAY" })
	if GM.GatherMinimap and GM.Gather then
		local steps = { 0.25, 0.5, 0.75, 1 }
		local function segRow(label, y, get, set)
			W.FieldLabel(ov, label, 12, y, 170)
			local segs = {}
			local function paint()
				local cur = get()
				for i, s in ipairs(steps) do
					W.PaintSeg(segs[i], math.abs(cur - s) < 0.01)
				end
			end
			for i, s in ipairs(steps) do
				local seg = W.Segment(ov, format("%d%%", s * 100), 52, 18, true)
				seg:SetPoint("TOPLEFT", 116 + (i - 1) * 56, -(y - 2))
				seg:SetAction(function() set(s) paint() end)
				segs[i] = seg
			end
			paint()
			return segs
		end
		st.ovSegsZ = segRow("ZONES", 26,
			GM.GatherMinimap.AlphaZone, GM.GatherMinimap.SetAlphaZone)
		st.ovSegsN = segRow("NODES", 50,
			GM.GatherMinimap.AlphaNode, GM.GatherMinimap.SetAlphaNode)
		st.ovSegsI = segRow("ICONS", 74,
			GM.GatherMinimap.AlphaIcon, GM.GatherMinimap.SetAlphaIcon)

		W.FieldLabel(ov, "FILL COLORS", 12, 104, 170)
		st.ovSwatch = {}
		local kinds = GM.Gather.KINDS
		local function paintSwatch(k)
			local c = GM.Gather.KindCol(k)
			st.ovSwatch[k]._gmCustomBg = true
			st.ovSwatch[k]._gmBg:SetColorTexture(c[1], c[2], c[3])
		end
		local function pick(k)
			local cur = GM.Gather.KindCol(k)
			local function apply(r, g, b)
				GM.GatherMinimap.SetColor(k, r, g, b)
				paintSwatch(k)
			end
			local CPF = ColorPickerFrame
			if not CPF then return end
			if CPF.SetupColorPickerAndShow then
				CPF:SetupColorPickerAndShow({
					r = cur[1], g = cur[2], b = cur[3],
					swatchFunc = function() apply(CPF:GetColorRGB()) end,
					cancelFunc = function(prev) apply(prev.r, prev.g, prev.b) end,
				})
			else
				CPF.func = function() apply(CPF:GetColorRGB()) end
				CPF.cancelFunc = function(prev) apply(prev.r, prev.g, prev.b) end
				CPF.previousValues = { r = cur[1], g = cur[2], b = cur[3] }
				CPF:SetColorRGB(cur[1], cur[2], cur[3])
				CPF:Show()
			end
		end
		local pitch = #kinds > 6 and floor(470 / #kinds) or 82
		for i, k in ipairs(kinds) do
			local x = 116 + (i - 1) * pitch
			local sw = W.RowButton(ov, { w = 16, h = 16, fill = "contHigh",
				clicks = { "LeftButtonUp", "RightButtonUp" } })
			sw:SetPoint("TOPLEFT", x, -102)
			sw:SetAction(function(_, btn)
				if btn == "RightButton" then
					GM.GatherMinimap.SetColor(k)
					paintSwatch(k)
				else pick(k) end
			end)
			W.Tip(sw, function()
				return {
					(GM.Gather.KindLabel(k)) .. " fill",
					"click = pick a color",
					"right-click = default",
				}
			end)
			local lbl = GM.MakeFontString(ov, GM.FONT, 9, "textDim")
			lbl:SetPoint("TOPLEFT", x + 20, -106)
			lbl:SetText(GM.Gather.KindLabel(k))
			st.ovSwatch[k] = sw
			paintSwatch(k)
		end
	end

	ctx.StackPanel(gt, 96)
	ctx.StackPanel(hp, 100)
	ctx.StackPanel(ov, 142, true)
	return st
end

local function RefreshGatherTab(st)
	if not st then return end
	for _, seg in ipairs(st.mmLayers or {}) do seg.paint() end
	if st.hudOn then
		st.hudOn.paint()
		st.hudRange.paint()
		st.hudAlpha.paint()
	end
end

-- Package manifest: Gather
GM.Module.Register({
	id = "pkg:gather",
	package = "Gather",
	tab = false,
	views = { "gather" },
	options = {
		tuning = {
			{ key = "gather.merge.node", label = "Gather node merge radius (yards)",
				default = 14, min = 0, max = 100, group = "Gathering — Record merging" },
			{ key = "gather.merge.zone", label = "Farm camp merge radius (yards)",
				default = 150, min = 0, max = 800, group = "Gathering — Record merging" },
			{ key = "gather.merge.family", label = "Creature family merge radius (yards)",
				default = 300, min = 0, max = 800, group = "Gathering — Record merging" },
			{ key = "gather.merge.mob", label = "Shared creature merge radius (yards)",
				default = 500, min = 0, max = 800, group = "Gathering — Record merging" },
			{ key = "gather.merge.spawnTouch", label = "Touching spawn fields radius (yards)",
				default = 400, min = 0, max = 800, group = "Gathering — Record merging" },
			{ key = "gather.merge.pocket", label = "Creature spawn merge radius (yards)",
				default = 30, min = 0, max = 300, group = "Gathering — Record merging" },
			{ key = "gather.merge.import", label = "Imported node merge radius (yards)",
				default = 8, min = 0, max = 100, group = "Gathering — Record merging" },
			{ key = "gather.merge.pin", label = "Map pin merge radius (yards)",
				default = 25, min = 0, max = 100, group = "Gathering — Record merging" },
			{ key = "gather.merge.retype", label = "Pool reclassification radius (yards)",
				default = 15, min = 0, max = 100, group = "Gathering — Record merging" },
			{ key = "gather.merge.retypeStreak", label = "Pool reclassification confirmation count",
				default = 3, min = 1, max = 30, group = "Gathering — Record merging" },
			{ key = "gather.route.linkYards", label = "Route component link radius (yards)",
				default = 250, min = 1, max = 800, group = "Gathering — Rates and routes" },
			{ key = "gather.route.harvestSeconds", label = "Harvest time per stop (seconds)",
				default = 2.5, min = 0.1, max = 60, group = "Gathering — Rates and routes" },
			{ key = "gather.route.respawn", label = "Node respawn prior (seconds)",
				default = 900, min = 1, max = 86400, group = "Gathering — Rates and routes" },
			{ key = "gather.farm.respawn", label = "Creature respawn prior (seconds)",
				default = 180, min = 1, max = 86400, group = "Gathering — Rates and routes" },
			{ key = "gather.farm.killRate", label = "Kill rate prior (kills/minute)",
				default = 3, min = 0.01, max = 120, group = "Gathering — Rates and routes" },
			{ key = "gather.farm.activeGap", label = "Active farming gap (seconds)",
				default = 90, min = 1, max = 3600, group = "Gathering — Rates and routes" },
			{ key = "gather.farm.sessionGap", label = "Farm session break (seconds)",
				default = 600, min = 1, max = 14400, group = "Gathering — Rates and routes" },
			{ key = "gather.farm.respawnObserved", label = "Minimum credible respawn observation (seconds)",
				default = 45, min = 1, max = 3600, group = "Gathering — Rates and routes" },
			{ key = "gather.farm.emptyKills", label = "Empty kills before dropping a camp",
				default = 10, min = 1, max = 100, group = "Gathering — Rates and routes" },
			{ key = "gather.drops.displayFloor", label = "Drop source minimum observations",
				default = 20, min = 1, max = 1000, group = "Gathering — Drop sources" },
			{ key = "gather.drops.approxFloor", label = "Drop source approximate below observations",
				default = 50, min = 1, max = 1000, group = "Gathering — Drop sources" },
		},
		tab = {
			key = "gather", label = "GATHERING", order = 40,
			build = BuildGatherTab,
			refresh = RefreshGatherTab,
		},
	},
	tooltips = {
		entries = {
			{ section = "general", order = 40, key = "dropSourceTooltipFormat", set = "full",
				default = "simple", label = "Drop sources",
				gloss = "Mobs/objects you've actually looted this item from, with observed rates (sample counts shown).",
				fn = P_Drops },
			{ section = "general", order = 41, key = "dropSourceTooltipFormat", set = "simple",
				default = "simple", label = "Drop sources",
				gloss = "Mobs/objects you've actually looted this item from, with observed rates.",
				fn = P_Drops },
		},
	},
	commands = {
		{ { "gatherreset", "farmreset" }, function()
			local g = GoblinMindGather
			g.zones, g.yields, g.resp, g.nodes = {}, {}, {}, {}
			g.target = nil
			if GM.GatherMap then GM.GatherMap.Refresh() end
			GM.Print("gather data wiped — IMPORT to reload GatherLite nodes")
		end, { prefix = true, help = "wipe gather data" } },
		{ { "gatherimport", "glimport" }, function()
			local st, err = GM.Gather.ImportGatherLite()
			if st then
				GM.Print("gather import: " .. st.new .. " new, "
					.. st.merged .. " merged" .. (st.skipped > 0
						and (", " .. st.skipped .. " skipped") or ""))
			else
				GM.Print(err or "no GatherLite data found")
			end
		end, { prefix = true, help = "import GatherLite nodes" } },
		{ { "gatherlog", "farmlog" }, function(arg)
			if GM.Gather and GM.Gather.DumpLog then GM.Gather.DumpLog(arg) end
		end, true },
		{ "gatherdebug", function()
			if GM.Gather and GM.Gather.DebugProbe then GM.Gather.DebugProbe() end
		end, { help = "probe what object names a gather surfaces" } },
		{ "navdebug", function()
			local d = GM.Gather and GM.Gather.NavDiag and GM.Gather.NavDiag()
			if not d then
				GM.Print("navdebug: no diag yet")
				return
			end
			GM.Print("--- nav trace ---")
			local parts = {}
			for k, v in pairs(d.api) do
				parts[#parts + 1] = k .. "="
					.. tostring(v and 1 or 0)
			end
			table.sort(parts)
			GM.Print("api: " .. table.concat(parts, " "))
			GM.Print("cvar showInGameNavigation=" .. tostring(d.cvar)
				.. " tracking=" .. tostring(d.tracking)
				.. " quest=" .. tostring(d.questTracking)
				.. " navState=" .. tostring(d.navState)
				.. " navScreen=" .. tostring(d.navScreen))
			GM.Print("navFrame=" .. tostring(d.navFrame)
				.. " clamped=" .. tostring(d.navClamped)
				.. " navDist=" .. tostring(d.navDist))
			if d.navErr or d.routeErr then
				GM.Print("errors: nav=" .. tostring(d.navErr)
					.. " | route=" .. tostring(d.routeErr))
			end
			local wp = d.wp
			GM.Print("waypoint=" .. (type(wp) == "table"
				and format("%s @ %.4f,%.4f",
					tostring(wp.map), wp.x or -1, wp.y or -1)
				or tostring(wp)))
			GM.Print("ours=" .. tostring(d.ours)
				.. " cvarOwned=" .. tostring(d.cvarOwned)
				.. " running=" .. tostring(d.run))
		end, { help = "dump the navigation chain state" } },
		{ { "gather", "farm" }, function() GM.View.Toggle("gather") end,
			{ prefix = true, help = "gather window" } },
	},
	locale = {
		[" stops"] = " stops",
		["Active farming gap (seconds)"] = "Active farming gap (seconds)",
		["Browse resources and build gathering routes."] = "Browse resources and build gathering routes.",
		["BUILD"] = "BUILD",
		["CLEAR ROUTE"] = "CLEAR ROUTE",
		["Creature family merge radius (yards)"] = "Creature family merge radius (yards)",
		["Creature respawn prior (seconds)"] = "Creature respawn prior (seconds)",
		["Creature spawn merge radius (yards)"] = "Creature spawn merge radius (yards)",
		["CURRENT"] = "CURRENT",
		["Drop source approximate below observations"] = "Drop source approximate below observations",
		["Drop source minimum observations"] = "Drop source minimum observations",
		["Drop sources"] = "Drop sources",
		["Empty kills before dropping a camp"] = "Empty kills before dropping a camp",
		["Farm camp merge radius (yards)"] = "Farm camp merge radius (yards)",
		["Farm session break (seconds)"] = "Farm session break (seconds)",
		["FILTER: all"] = "FILTER: all",
		["GATHER"] = "GATHER",
		["gather"] = "gather",
		["Gather node merge radius (yards)"] = "Gather node merge radius (yards)",
		["GATHERING"] = "GATHERING",
		["GATHERING · MAP OVERLAY"] = "GATHERING · MAP OVERLAY",
		["GATHERING · MINIMAP LAYERS"] = "GATHERING · MINIMAP LAYERS",
		["GATHERING · NODE HUD"] = "GATHERING · NODE HUD",
		["Gathering — Drop sources"] = "Gathering — Drop sources",
		["Gathering — Rates and routes"] = "Gathering — Rates and routes",
		["Gathering — Record merging"] = "Gathering — Record merging",
		["Harvest time per stop (seconds)"] = "Harvest time per stop (seconds)",
		["Imported node merge radius (yards)"] = "Imported node merge radius (yards)",
		["item name, link or id..."] = "item name, link or id...",
		["Kill rate prior (kills/minute)"] = "Kill rate prior (kills/minute)",
		["LOAD"] = "LOAD",
		["Map pin merge radius (yards)"] = "Map pin merge radius (yards)",
		["MINIMAP:"] = "MINIMAP:",
		["Minimum credible respawn observation (seconds)"] = "Minimum credible respawn observation (seconds)",
		["no route here — BUILD first"] = "no route here — BUILD first",
		["Node respawn prior (seconds)"] = "Node respawn prior (seconds)",
		["or drop an item on me"] = "or drop an item on me",
		["Pool reclassification confirmation count"] = "Pool reclassification confirmation count",
		["Pool reclassification radius (yards)"] = "Pool reclassification radius (yards)",
		["RESET"] = "RESET",
		["ROUTE"] = "ROUTE",
		["Route component link radius (yards)"] = "Route component link radius (yards)",
		["Shared creature merge radius (yards)"] = "Shared creature merge radius (yards)",
		["Touching spawn fields radius (yards)"] = "Touching spawn fields radius (yards)",
		["zone map"] = "zone map",
		["ZONE:"] = "ZONE:",
	},
})
