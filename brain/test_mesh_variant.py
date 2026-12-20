#!/usr/bin/env python3
"""Exercise the live Mesh beacon overlay on Lua 5.1 and LuaJIT."""

from pathlib import Path

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parent
ADDON = ROOT.parent / 'addons' / 'GoblinMind'
STUB = ROOT / 'sim' / 'wow_stub.lua'


def run(runtime):
    lua = runtime.LuaRuntime()
    print(lua.lua_implementation, flush=True)
    lua.execute(STUB.read_text(encoding='utf-8'))
    lua.execute('''
        SlashCmdList = {}
        function strsplit(delim, text)
            local fields = {}
            for field in (text .. delim):gmatch("(.-)" .. delim) do
                fields[#fields + 1] = field
            end
            return unpack(fields)
        end
    ''')
    for name in ('Core/Core.lua', 'Model/AH.lua', 'Model/Mesh.lua'):
        lua.execute((ADDON / name).read_text(encoding='utf-8'),
                    'GoblinMind', lua.globals().GM, name='@' + name)

    lua.execute('''
        local now = time()
        fire_event("ADDON_LOADED", "GoblinMind")
        GoblinMindDB = {
            generated = now - 20, dataAge = now - 30,
            items = {
                [123] = { mb = 60, mbx = 55, sup = 9, n = 2, p = 100 },
                ["v123:1:60"] = { mb = 500, mbx = 480, sup = 20, n = 4 },
                ["v123:5:60"] = { mkt = 99 },
            },
        }
        GM.AH.bookT = now - 10
        GM.AH.book = {
            ["v123:2:60"] = { mb = 450, mbx = 430, sup = 18, n = 3 },
        }
        fire_event("CHAT_MSG_ADDON", "GoblinMind",
            "1|M|" .. GM.Scope() .. "|123:42:7", "CHANNEL", "Peer")
        assert(GM.Mesh.LatestMB(123).m == 42, "wire beacon not staged")

        function read_observation(suffix)
            local key = suffix and {
                itemID = 123, itemSuffix = suffix, itemLevel = 60,
            }
            local e = GM.ItemEntry(123, key)
            return e.mb, e.mbx, e.sup, e.n, e.p, e._src or "emit"
        end
    ''')
    read = lua.globals().read_observation
    cases = (
        ('base', None, (42, 42, 7, 2, 100, 'mesh')),
        ('emitted variant', 1, (500, 480, 20, 4, 100, 'emit')),
        ('live-book variant', 2, (450, 430, 18, 3, 100, 'book')),
        ('unobserved variant', 3, (42, 42, 7, 2, 100, 'mesh')),
        ('variant with model fields only', 5, (42, 42, 7, 2, 100, 'mesh')),
    )
    failures = 0
    for label, suffix, expected in cases:
        actual = read(suffix)
        passed = actual == expected
        failures += not passed
        print(f'  {"ok" if passed else "FAIL"} {label}: {actual}'
              + ('' if passed else f' (expected {expected})'))

    # Move to a new memo bucket; the old variant scan no longer supplies
    # the observation when there is an emitted base row.
    lua.execute('_NOW.t = _NOW.t + 1; GM.AH.bookT = time() - 60')
    actual = read(2)
    expected = (42, 42, 7, 2, 100, 'mesh')
    passed = actual == expected
    print(f'  {"ok" if passed else "FAIL"} stale-book variant: {actual}'
          + ('' if passed else f' (expected {expected})'))
    return failures + (not passed)


if __name__ == '__main__':
    failures = sum(run(runtime) for runtime in (lua51, luajit21))
    raise SystemExit(bool(failures))
