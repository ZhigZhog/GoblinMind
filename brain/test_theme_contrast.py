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


def check_palette(runtime, label, gm):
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
        print(f"{runtime.__name__} [{label}]: {status} {role} {min(ratios.values()):.2f}"
              f"–{max(ratios.values()):.2f}:1 across {len(FILLS)} fills "
              f"(lowest on {weakest}; host palette {'matches' if parity else 'differs'})")
    hierarchical = luminance(gm.C.secondary) < luminance(gm.C.primary)
    if not hierarchical:
        print(f"{runtime.__name__} [{label}]: FAIL secondary must be dimmer than primary")
    on_accent = contrast(gm.C.onAccent, gm.C.accent)
    if on_accent < 4.5:
        print(f"{runtime.__name__} [{label}]: FAIL onAccent on accent {on_accent:.2f}:1 (< 4.50:1)")
    accent_on_dark = contrast(gm.C.accent, gm.C.accentDark)
    if accent_on_dark < 4.5:
        print(f"{runtime.__name__} [{label}]: FAIL accent on accentDark {accent_on_dark:.2f}:1 (< 4.50:1)")
    return ok and hierarchical and on_accent >= 4.5 and accent_on_dark >= 4.5


def check(runtime, ref):
    lua = runtime.LuaRuntime()
    lua.execute(source("brain/sim/wow_stub.lua", ref))
    for path in ("Libs/LibStub", "Core/Core", "Core/Theme"):
        lua.execute(source(f"addons/GoblinUI/{path}.lua", ref))
    gm = lua.table()
    for name in ("Core/Theme", "Core/GoblinUIHost"):
        lua.execute(source(f"addons/GoblinMind/{name}.lua", ref), "GoblinMind", gm)
    return check_palette(runtime, "stock", gm)


EUI_PROFILES = (
    ("eui-dark-teal", """
        EllesmereUI = {
            GetAccentColor = function() return 0.15, 0.72, 0.85 end,
            GetDarkModeBg = function() return 0.05, 0.06, 0.09 end,
            GetDarkModeFill = function() return 0.16, 0.18, 0.23 end,
            DarkenColor = function(r, g, b, f) return r * (f or 0.45), g * (f or 0.45), b * (f or 0.45) end,
        }
    """),
    ("eui-low-contrast-navy", """
        EllesmereUI = {
            GetAccentColor = function() return 0.05, 0.10, 0.35 end,
            GetDarkModeBg = function() return 0.08, 0.08, 0.12 end,
            GetDarkModeFill = function() return 0.28, 0.28, 0.32 end,
        }
    """),
    ("eui-light-tinted", """
        EllesmereUI = {
            IsDarkMode = function() return false end,
            GetAccentColor = function() return 0.20, 0.05, 0.25 end,
            GetDarkModeBg = function() return 0.85, 0.82, 0.78 end,
        }
    """),
    ("eui-bright-white-accent", """
        EllesmereUI = {
            GetAccentColor = function() return 1.0, 1.0, 1.0 end,
            GetDarkModeBg = function() return 0.04, 0.04, 0.06 end,
            GetDarkModeFill = function() return 0.18, 0.18, 0.22 end,
        }
    """),
    ("eui-all-black", """
        EllesmereUI = {
            GetAccentColor = function() return 0.0, 0.0, 0.0 end,
            GetDarkModeBg = function() return 0.0, 0.0, 0.0 end,
            GetDarkModeFill = function() return 0.0, 0.0, 0.0 end,
        }
    """),
)


def check_eui_palettes(runtime, ref):
    if ref:
        try:
            source("addons/GoblinMind/Core/EUI.lua", ref)
        except subprocess.CalledProcessError:
            return True
    ok = True
    for label, setup in EUI_PROFILES:
        lua = runtime.LuaRuntime()
        lua.execute(source("brain/sim/wow_stub.lua", ref))
        for path in ("Libs/LibStub", "Core/Core", "Core/Theme", "Text/Text"):
            lua.execute(source(f"addons/GoblinUI/{path}.lua", ref))
        lua.execute(setup)
        gm = lua.table()
        for name in ("Core/Theme", "Core/EUI", "Core/GoblinUIHost"):
            lua.execute(source(f"addons/GoblinMind/{name}.lua", ref), "GoblinMind", gm)
        assert gm.EUI.Apply() is True, f"{label}: EUI.Apply() did not apply"
        ok &= check_palette(runtime, label, gm)
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="Read the addon and stub from this Git ref")
    args = parser.parse_args()
    results = [gate(runtime, args.ref)
               for runtime in (lua51, luajit21)
               for gate in (check, check_eui_palettes, check_button_states)]
    raise SystemExit(0 if all(results) else 1)
