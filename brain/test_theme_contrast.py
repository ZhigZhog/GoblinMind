#!/usr/bin/env python3
"""Check small GoblinMind text on the neutral panel, row, and control fills."""

import argparse
import subprocess
from pathlib import Path

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parents[1]
FILLS = ("surface", "surfaceVariant", "contLowest", "contLow", "contMedium",
         "contHigh", "contHighest")


def source(path, ref):
    if ref:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{path}"], cwd=ROOT, encoding="utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def luminance(hex_rgb):
    channels = [int(hex_rgb[i:i+2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in channels]
    return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def contrast(text, fill):
    low, high = sorted((luminance(text), luminance(fill)))
    return (high + 0.05) / (low + 0.05)


def check_button_states(runtime, ref):
    from test_lane4_ui import EXECUTE_PLAN, make_runtime

    lua = make_runtime(runtime, ref)
    _, _, ui = lua.execute(EXECUTE_PLAN)
    button = ui.exec
    assert button.text.GetText(button.text) == "EXPECTED LOSS · CONFIRM"

    def hex_color(color):
        return "".join(f"{round(color[i] * 255):02x}" for i in (1, 2, 3))

    def ratio():
        return contrast(hex_color(button.text.color), hex_color(button._gmBg.color))

    rest = ratio()
    button._scripts.OnEnter(button)
    hover = ratio()
    button._scripts.OnLeave(button)
    passed = min(rest, hover) >= 4.5 and ratio() == rest
    print(f"{runtime.__name__}: {'PASS' if passed else 'FAIL'} EXPECTED LOSS · CONFIRM "
          f"rest {rest:.2f}:1; hover {hover:.2f}:1 (minimum 4.50:1)")
    return passed


def check(runtime, ref):
    lua = runtime.LuaRuntime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    for path in ("Libs/LibStub", "Core/Core", "Core/Theme"):
        lua.execute(source(f"addons/GoblinUI/{path}.lua", ref))
    gm = lua.table()
    for name in ("Core/Theme", "Core/GoblinUIHost"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua", ref), "GoblinMind", gm)

    ok = True
    # every role that ever paints text. accentDark/onAccent are
    # fill-and-pair (onAccent rides accent fills at 10.39:1);
    # alliance/horde are chart-line data viz, not body text.
    for role in ("text", "textDim", "primary", "secondary", "accent",
                 "err", "pos", "warn"):
        ratios = {fill: contrast(gm.C[role], gm.C[fill]) for fill in FILLS}
        weakest = min(ratios, key=ratios.get)
        readable = ratios[weakest] >= 4.5
        parity = all(gm.ui.Hex(gm.ui, key) == gm.C[key] for key in (role, *FILLS))
        passed = readable and parity
        ok &= passed
        status = "PASS" if passed else "FAIL"
        print(f"{runtime.__name__}: {status} {role} {min(ratios.values()):.2f}"
              f"–{max(ratios.values()):.2f}:1 across {len(FILLS)} fills "
              f"(lowest on {weakest}; host palette {'matches' if parity else 'differs'})")
    hierarchical = luminance(gm.C.secondary) < luminance(gm.C.primary)
    if not hierarchical:
        print(f"{runtime.__name__}: FAIL secondary must be dimmer than primary")
    return ok and hierarchical


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args = parser.parse_args()
    results = [gate(runtime, args.ref)
               for runtime in (lua51, luajit21)
               for gate in (check, check_button_states)]
    raise SystemExit(0 if all(results) else 1)
