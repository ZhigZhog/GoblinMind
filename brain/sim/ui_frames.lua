-- Frame API subset for driving and inspecting GoblinUI layout in Lua.
local create = CreateFrame
local function noop() end
local methods = {}
for _, name in ipairs({
	"ClearFocus", "EnableKeyboard", "EnableMouse", "EnableMouseWheel",
	"RegisterForClicks", "RegisterForDrag", "SetAutoFocus", "SetAttribute",
	"SetClampedToScreen", "SetClipsChildren", "SetFrameStrata", "SetMaxLetters",
	"SetDesaturated", "SetMovable", "SetSpacing", "SetTextInsets", "SetToplevel", "SetWordWrap",
}) do methods[name] = noop end

function CreateFrame(kind, name, parent)
	local f = create(kind, name, parent)
	f.kind, f.name, f.children, f.points = kind, name, {}, {}
	setmetatable(f, { __index = methods })
	f:SetParent(parent)
	f.Hide, f.HookScript = nil, nil
	if name then _G[name] = f end
	return f
end

function methods:SetParent(parent)
	if self.parent == parent then return end
	if self.parent then
		for i, child in ipairs(self.parent.children) do
			if child == self then table.remove(self.parent.children, i) break end
		end
	end
	self.parent = parent
	if parent then table.insert(parent.children, self) end
end
function methods:GetParent() return self.parent end
function methods:CreateTexture(_, layer) return CreateFrame("Texture", nil, self) end
function methods:CreateFontString() return CreateFrame("Text", nil, self) end
function methods:SetFont(font, size) self.font, self.fontSize = font, size end
function methods:SetText(text) self.value = text end
function methods:GetText() return self.value or "" end
function methods:GetStringWidth()
	if measure_text then return measure_text(self) end
	return #tostring(self:GetText()) * (self.fontSize or 10) * 0.55
end
function methods:SetTextColor(...) self.color = {...} end
function methods:GetTextColor() local c = self.color or {} return c[1], c[2], c[3], c[4] end
function methods:SetColorTexture(...) self.color = {...} end
function methods:SetTexture(texture) self.texture = texture end
function methods:SetAlpha(alpha) self.alpha = alpha end
function methods:GetAlpha() return self.alpha ~= nil and self.alpha or 1 end
function methods:StartMoving() self._moving = true end
function methods:StopMovingOrSizing() self._moving = false end
function methods:SetJustifyH(justify) self.justify = justify end
function methods:SetFrameLevel(level) self.level = level end
function methods:GetFrameLevel() return self.level or 1 end
function methods:HasFocus() return false end
function methods:SetEnabled(enabled) self.enabled = enabled end
function methods:IsEnabled() return self.enabled ~= false end
function methods:SetSize(w, h)
	local changed = w ~= self.w or h ~= self.h
	self.w, self.h = w, h
	if changed and self._scripts.OnSizeChanged then self._scripts.OnSizeChanged(self, w, h) end
end
function methods:SetWidth(w) self:SetSize(w, self.h) end
function methods:SetHeight(h) self:SetSize(self.w, h) end
function methods:GetSize() return self:GetWidth(), self:GetHeight() end
function methods:GetWidth() return self.all and self.all:GetWidth() or self.w or 0 end
function methods:GetHeight() return self.all and self.all:GetHeight() or self.h or 0 end
function methods:SetScrollChild(child) self.scrollChild = child end
function methods:SetVerticalScroll(offset) self.scrollOffset = offset end
function methods:GetVerticalScroll() return self.scrollOffset or 0 end
function methods:ClearAllPoints() self.points, self.all = {}, nil end
function methods:SetAllPoints(peer) self.all = peer or self.parent end
function methods:SetPoint(point, peer, rel, x, y)
	if type(peer) ~= "table" then peer, rel, x, y = self.parent, point, peer, rel end
	local p = { point = point, peer = peer, rel = rel or point, x = x or 0, y = y or 0 }
	for i, old in ipairs(self.points) do
		if old.point == point then self.points[i] = p return end
	end
	table.insert(self.points, p)
end
function methods:GetPoint(index)
	local p = self.points and self.points[index or 1]
	if not p then return nil end
	return p.point, p.peer, p.rel, p.x, p.y
end
function methods:HookScript(event, fn)
	local prev = self._scripts[event]
	self:SetScript(event, prev and function(...)
		prev(...)
		fn(...)
	end or fn)
end
function methods:IsShown() return self.shown ~= false end
function methods:IsVisible()
	return self:IsShown() and (not self.parent or self.parent:IsVisible())
end
function methods:SetShown(shown)
	local changed = self:IsShown() ~= not not shown
	self.shown = not not shown
	local fn = self._scripts[shown and "OnShow" or "OnHide"]
	if changed and fn then fn(self) end
end
function methods:Show() self:SetShown(true) end
function methods:Hide() self:SetShown(false) end
function methods:Click()
	if self:IsVisible() and self:IsEnabled() then self._scripts.OnClick(self) end
end

UIParent = CreateFrame("Frame")
UIParent:SetSize(1920, 1080)
UISpecialFrames = {}

-- GameTooltip — real client always has it; the sim needs the frame
-- surface (Show/Hide/SetOwner/…) or any code path that touches it
-- errors. Content methods record so tests can assert on the last tip.
GameTooltip = CreateFrame("Frame")
GameTooltip.lines = {}
function GameTooltip:SetOwner() end
function GameTooltip:SetText(t) self.lines = { t } end
function GameTooltip:AddLine(t) self.lines[#self.lines + 1] = t end
function GameTooltip:NumLines() return #self.lines end
function GameTooltip:GetItem() return self.itemID end
function GameTooltip:SetItemByID(id) self.itemID = id end
function GameTooltip:SetHyperlink(l) self.link = l end
function GameTooltip:SetMerchantItem() end
function GameTooltip:SetBuybackItem() end
SlashCmdList = {}
C_Timer = { After = function(delay, fn)
	table.insert(_TASKS, { due = GetTime() + delay, fn = fn })
end }

function find_text(frame, value)
	if not frame:IsVisible() then return end
	if frame.value == value then return frame end
	for _, child in ipairs(frame.children) do
		local match = find_text(child, value)
		if match then return match end
	end
end

function ui_state(fn)
	for i = 1, math.huge do
		local name, value = debug.getupvalue(fn, i)
		if not name or name == "ui" then return value end
	end
end
