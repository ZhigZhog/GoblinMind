#!/usr/bin/env python3
"""Exercise the registered Bank view's coalesced refresh on both Lua runtimes."""

from lupa import lua51, luajit21

from sim.bench_closed_view_repaint import make_view, view_source


BANK = ("Bank", "bank", 100, "PLAYERBANKSLOTS_CHANGED", 4, 0.31)


def skips_closed_view(runtime):
    run = make_view(runtime, view_source(None), BANK)
    hidden, _, paints, _ = run(True)
    assert (hidden, paints) == (0, 0), (
        f"expected 0 hidden repaints after BANKFRAME_CLOSED, got {hidden}"
    )
    return "0 hidden repaints after BANKFRAME_CLOSED"


def coalesces_open_view(runtime):
    run = make_view(runtime, view_source(None), BANK)
    hidden, _, paints, text = run(False)
    assert (hidden, paints) == (0, 1), f"expected one shown repaint, got {paints}"
    assert any("100 stacks in bags · 100 in bank" == value for value in text.values())
    return "four slot events coalesced to one repaint with the expected Bank summary"


if __name__ == "__main__":
    failures = 0
    for name, runtime in (("Lua 5.1", lua51), ("LuaJIT 2.1", luajit21)):
        for check in (skips_closed_view, coalesces_open_view):
            try:
                result = check(runtime)
            except AssertionError as error:
                failures += 1
                print(f"{name} FAIL {check.__name__}: {error}")
            else:
                print(f"{name} PASS {check.__name__}: {result}")
    raise SystemExit(bool(failures))
