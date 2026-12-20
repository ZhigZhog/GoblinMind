"""Check GoblinUI localization for literal calls and live widget lookups."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
UI = "addons/GoblinUI/"
MIND = "addons/GoblinMind/"
LUA_TOKEN = re.compile(
    r"--\[(?P<comment>=*)\[.*?\](?P=comment)\]|--[^\n]*"
    r"""|(?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'"""
    r"|\[(?P<long>=*)\[.*?\](?P=long)\])"
    r"|\w+|\S",
    re.DOTALL,
)

SETUP = """
local create = CreateFrame
function CreateFrame(...)
    local frame = create(...)
    local methods = getmetatable(frame).__index
    for _, name in ipairs({"SetJustifyV", "SetMaxLines", "SetMultiLine",
        "SetScrollChild", "SetVerticalScroll", "SetChecked"}) do
        methods[name] = methods[name] or function() end
    end
    methods.GetChecked = methods.GetChecked or function() return false end
    methods.GetStringHeight = methods.GetStringHeight or function(s) return s.fontSize or 10 end
    methods.GetRight = methods.GetRight or function(s) return s:GetWidth() end
    return frame
end
date = os.date
function GetLocale() return "enUS" end
function GetBuildInfo() return "1.60.0", "0", "", 16001 end
C_AddOns = { GetAddOnMetadata = function() return "test" end }
print = function() end
DEFAULT_CHAT_FRAME = { AddMessage = function(_, msg)
    local key = msg:match("unregistered L key '(.*)'$")
    if key then record_missing(key) end
end }
"""

SCENARIO = """
fire_event("ADDON_LOADED", "GoblinMind")
GM.AH.open = true
local views = GM.View.Keys()
table.sort(views)
for _, name in ipairs(views) do GM.View.Show(name) end

local settings = ui_state(GM.Settings.Refresh)
settings.tabs.btns.tuning:Click()
settings.tabs.btns.gather:Click()
for _, range in ipairs(GM.GatherHUD.RANGES) do
    assert(find_text(settings.frame, format("%d yd", range)), "missing HUD range button")
end
for _, row in ipairs(ui_state(GM.OpsUI.Refresh).typeRows) do row:Click() end
for _, prefix in ipairs({"FILTER:", "MINIMAP:"}) do
    for _, frame in ipairs(_FRAMES) do
        if frame.text and frame:IsVisible() and frame._scripts.OnClick
            and frame.text:GetText():sub(1, #prefix) == prefix then
            frame:Click()
            break
        end
    end
end
"""


def literal_calls(source):
    tokens = [m for m in LUA_TOKEN.finditer(source) if not m[0].startswith("--")]
    fallback = ["GM", ".", "L", "or", "function", "(", "s", ")", "return", "s", "end", ")", "("]
    for i, token in enumerate(tokens):
        if not token["string"] or i < 2 or tokens[i - 1][0] != "(":
            continue
        if tokens[i - 2][0] in {"L", "LT", "Format"} or (
            i >= len(fallback) and [t[0] for t in tokens[i - len(fallback):i]] == fallback
        ):
            if i + 1 < len(tokens) and tokens[i + 1][0] in {")", ","}:
                yield token["string"], source.count("\n", 0, token.start()) + 1


def read(path, ref=None):
    if ref:
        return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT).decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def run(runtime, label, sources):
    lua = runtime.LuaRuntime()
    for name in ("wow_stub.lua", "ui_frames.lua"):
        lua.execute(read(f"brain/sim/{name}"))
    missing = {}
    lua.globals().record_missing = lambda key: missing.setdefault(key, "")
    lua.execute(SETUP)
    for path, source in sources:
        args = ("GoblinMind", lua.globals().GM) if path.startswith(MIND) else ()
        lua.execute(source, *args, name=f"@{path}")
    lua.execute(SCENARIO)

    registry = lua.eval('LibStub("GoblinUI-1.0")._internal.locales')
    shared = registry["GoblinUI"]["enUS"]
    host = registry["GoblinMind"]["enUS"]
    for path, source in sources:
        if "/Libs/" not in path:
            for literal, line in literal_calls(source):
                key = lua.eval(literal)
                if shared[key] is None and (not path.startswith(MIND) or host[key] is None):
                    missing[key] = f" ({path}:{line})"

    if missing:
        print(f"FAIL {label}: {len(missing)} unregistered L keys: "
              + ", ".join(repr(key) + missing[key] for key in sorted(missing)))
        return False
    print(f"PASS {label}: no unregistered L keys in literal calls or exercised widgets")
    return True


def test_regeneration():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        script = root / "scripts/extract-lkeys.py"
        script.parent.mkdir()
        script.write_bytes((ROOT / "scripts/extract-lkeys.py").read_bytes())
        host = root / MIND / "Core/GoblinUIHost.lua"
        module = root / MIND / "Sample/module.lua"
        host.parent.mkdir(parents=True)
        module.parent.mkdir()
        host.write_text('local CORE_ENUS = {\n\n}\nL("alpha")\nL("ALPHA")\nL("Beta")\n', encoding="utf-8")
        module.write_text('L("sort")\nL("SORT")\nL("Tag")\nGM.Module.Register({\n})\n', encoding="utf-8")

        outputs = []
        for seed in ("0", "1"):
            subprocess.run(
                [sys.executable, "-X", "utf8", str(script)], check=True,
                env={**os.environ, "PYTHONHASHSEED": seed}, stdout=subprocess.DEVNULL,
            )
            outputs.append((host.read_bytes(), module.read_bytes()))
        assert outputs[0] == outputs[1], "locale regeneration changed between hash seeds"

        for data, keys in zip(outputs[0], (("ALPHA", "alpha", "Beta"), ("SORT", "sort", "Tag"))):
            entries = [line.strip() for line in data.decode("utf-8").splitlines()
                       if line.lstrip().startswith('["')]
            assert entries == [f'["{key}"] = "{key}",' for key in keys], entries
    print("PASS locale regeneration: byte-identical across hash seeds with all case variants")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="read addon sources from this git ref")
    ref = parser.parse_args().ref
    if not ref:
        test_regeneration()
    ui_files = re.findall(r'<Script file="([^"]+)"', read(UI + "embeds.xml", ref))
    mind_files = [line for line in read(MIND + "GoblinMind.toc", ref).splitlines()
                  if line.endswith(".lua")]
    paths = [UI + name.replace("\\", "/") for name in ui_files]
    paths += [MIND + name.replace("\\", "/") for name in mind_files]
    sources = [(path, read(path, ref)) for path in paths]
    results = [run(lua51, "Lua 5.1", sources), run(luajit21, "LuaJIT", sources)]
    raise SystemExit(not all(results))
