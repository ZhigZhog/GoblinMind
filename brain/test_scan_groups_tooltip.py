#!/usr/bin/env python
"""Check the AH GROUPS tooltip against what SHOPPING SCAN does with nothing checked."""

import argparse
from pathlib import Path
import re
import subprocess

from lupa import lua51, luajit21

from test_window_polish import window_runtime

ROOT = Path(__file__).resolve().parents[1]
AUCTIONING = "addons/GoblinMind/Model/Auctioning.lua"

HOVER = r"""
GM.AHUI.Show()
local ah = ui_state(GM.AHUI.Refresh)
ah.grpBtn._scripts.OnEnter(ah.grpBtn)
local lines = {}
for _, fs in ipairs(GoblinMindHint.lines) do
    if fs:IsShown() then lines[#lines + 1] = fs:GetText() end
end
return lines
"""

SHOP_STUB = r"""
local function noop() end
statuses, started = {}, nil
GM.Time = { After = noop }
GM.Print = noop
GM.CC = function() return "" end
GM.AH = { open = true }
GM.db = {}
GM.PlanQueue = {
    Show = noop,
    ScanStart = function(kind) started = kind end,
    ScanStatus = function(text) statuses[#statuses + 1] = text end,
}
"""


def source(path, ref):
    if ref:
        return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT).decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def tooltip(runtime, ref):
    lua = window_runtime(runtime, ref)
    return [plain(line) for line in lua.execute(HOVER).values()]


def shopping_scan_unchecked(runtime, ref):
    lua = runtime.LuaRuntime()
    lua.execute((ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8"))
    lua.execute("GM = {}")
    lua.execute(SHOP_STUB)
    lua.execute(source(AUCTIONING, ref), "GoblinMind", lua.globals().GM)
    lua.execute("GM.Auctioning.ShoppingScan()")
    g = lua.globals()
    return g.started, [plain(s) for s in g.statuses.values()]


def plain(text):
    return re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", text)


def run(runtime, label, ref):
    started, statuses = shopping_scan_unchecked(runtime, ref)
    lines = tooltip(runtime, ref)
    text = " ".join(lines[1:])
    print(f"{label}: SHOPPING SCAN with nothing checked -> started={started}, status={statuses}")
    print(f"{label}: GROUPS tooltip -> {lines}")
    checks = {
        "SHOPPING SCAN refuses to run with nothing checked":
            started is None and any("pick groups first" in s for s in statuses),
        "tooltip says SHOPPING SCAN needs a checked group":
            "SHOPPING SCAN needs at least one checked group" in text,
        "tooltip keeps POST and CANCEL scanning everything when unchecked":
            "nothing checked, POST and CANCEL scan everything" in text,
        "tooltip no longer says nothing checked scans everything":
            "Nothing checked = scan everything" not in text,
    }
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'} {label}: {name}")
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="load production Lua from a Git ref")
    args = parser.parse_args()
    results = [run(lua51, "Lua 5.1", args.ref), run(luajit21, "LuaJIT 2.1", args.ref)]
    raise SystemExit(0 if all(results) else 1)
