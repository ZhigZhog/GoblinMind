local _, GM = ...

-- Hand-rolled minimap button (no LibDBIcon dependency): drag around the
-- ring to reposition, left-click toggles the plan window. Angle and
-- visibility persist in GoblinMindSettings.
GM.minimapBtn = nil

local RADIUS = 80
local atan2 = atan2 or function(y, x) return math.atan(y, x) end

local function Place()
	local a = GM.Model.Pref("minimapAngle") or -0.785
	GM.minimapBtn:ClearAllPoints()
	GM.minimapBtn:SetPoint("CENTER", Minimap, "CENTER", cos(a) * RADIUS, sin(a) * RADIUS)
end

local function UpdatePositionFromCursor()
	local mx, my = Minimap:GetCenter()
	local cx, cy = GetCursorPosition()
	local s = Minimap:GetEffectiveScale()
	cx, cy = cx / s, cy / s
	GM.Model.SetPref("minimapAngle", atan2(cy - my, cx - mx))
	Place()
end

function GM.MinimapInit()
	if GM.minimapBtn or not Minimap then return end
	local b = CreateFrame("Button", "GoblinMindMinimapButton", Minimap)
	b:SetSize(31, 31)
	-- LibDBIcon convention: pin strata+level so other UI can't bury it
	b:SetFrameStrata("MEDIUM")
	if b.SetFixedFrameStrata then b:SetFixedFrameStrata(true) end
	b:SetFrameLevel(8)
	if b.SetFixedFrameLevel then b:SetFixedFrameLevel(true) end
	b:RegisterForClicks("LeftButtonUp")
	b:RegisterForDrag("LeftButton")

	b.icon = b:CreateTexture(nil, "BACKGROUND")
	b.icon:SetTexture("Interface\\AddOns\\GoblinMind\\Media\\chrome-gear.tga")
	b.icon:SetSize(24, 24)
	b.icon:SetPoint("CENTER")

	b.border = b:CreateTexture(nil, "OVERLAY")
	b.border:SetTexture("Interface\\Minimap\\MiniMap-TrackingBorder")
	b.border:SetSize(53, 53)
	b.border:SetPoint("TOPLEFT", -11, 11)

	b.hl = b:CreateTexture(nil, "HIGHLIGHT")
	b.hl:SetTexture("Interface\\Minimap\\UI-Minimap-ZoomButton-Highlight")
	b.hl:SetBlendMode("ADD")
	b.hl:SetAllPoints()

	b:SetScript("OnClick", function(_, btn)
		if btn == "LeftButton" then
			if GM.PlanQueue.IsShown and GM.PlanQueue.IsShown() then
				GM.PlanQueue.Hide()
			else
				GM.PlanQueue.SetHome(true)
				GM.PlanQueue.Show()
			end
		end
	end)
	b:SetScript("OnDragStart", function(self)
		-- the hint follows the button around the ring while the cursor
		-- is "over" it; LibDBIcon kills the tooltip at drag start
		if GM.Widgets then GM.Widgets.HintHide() end
		self:SetScript("OnUpdate", UpdatePositionFromCursor)
	end)
	b:SetScript("OnDragStop", function(self)
		self:SetScript("OnUpdate", nil)
	end)
	GM.Widgets.Tooltip(b, {
		show = function(self)
			GM.Widgets.HintShow(self, {
				GM.CC("accent") .. "GoblinMind|r",
				"Left-click: GoblinMind home",
				"Drag: move around the minimap",
				"/goblin minimap — show/hide this button",
			})
		end,
		hide = GM.Widgets.HintHide,
	})

	GM.minimapBtn = b
	b:SetShown(not GM.Model.Pref("minimapHide"))
	Place()
end

-- ============ options ============
GM.Options.Register("general", {
	label = "Minimap button", kind = "bool", col = 2, order = 1,
	get = function() return not GM.Model.Pref("minimapHide") end,
	set = function(v)
		GM.Model.SetPref("minimapHide", not v)
		if GM.minimapBtn then GM.minimapBtn:SetShown(v) end
	end,
})
