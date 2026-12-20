local GM = _G.GoblinMind
local API_VERSION = 1
if not (GM and GM.Module and GM.Module.API_VERSION) then
	if GM and GM.Print then GM.Print("The GoblinMind companion example requires module API version 1.") end
	return
end

local ID = "goblinmind.example"
local TUNING_KEY = ID .. ".sample"
local TITLE = "Companion Example"
local SHORT = "EX"
local HELP = "Open the companion example."
local GROUP = "Companion example"
local OPTION = "Example value"
local VALUE = "Example value: %s"
local L = GM.L
local frame, valueText

local function Show()
	if not frame then
		frame = GM.Widgets.Window({
			name = "GoblinMindCompanionExampleFrame", title = TITLE, w = 320, h = 112,
		})
		valueText = GM.Widgets.FieldLabel(frame, "", 12, 48, 280)
		valueText:SetWordWrap(false)
	end
	valueText:SetText(string.format(L(VALUE), tostring(GM.Options.TuningValue(TUNING_KEY))))
	frame:Show()
end

GM.Module.Register({
	apiVersion = API_VERSION,
	id = ID, label = TITLE, short = SHORT, hint = HELP,
	class = "exclusive",
	view = {
		Show = Show,
		Hide = function() if frame then frame:Hide() end end,
		IsShown = function() return frame and frame:IsShown() end,
	},
	commands = {
		{ "companionexample", function() GM.View.Switch(ID) end, { help = HELP } },
	},
	options = {
		tuning = {
			{ key = TUNING_KEY, group = GROUP, label = OPTION, min = 1, default = 3, max = 10 },
		},
	},
	locale = {
		[TITLE] = TITLE, [SHORT] = SHORT, [HELP] = HELP, [GROUP] = GROUP,
		[OPTION] = OPTION, [VALUE] = VALUE,
	},
})
