#!/usr/bin/env python3
"""Check relay registration sender binding on Lua 5.1 and LuaJIT."""

import argparse
import subprocess
from pathlib import Path

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parent.parent
ORDERS = 'addons/GoblinMind/Orders.lua'


def run(runtime, source):
    lua = runtime.LuaRuntime()
    print(lua.lua_implementation)
    lua.execute((ROOT / 'brain/sim/wow_stub.lua').read_text(encoding='utf-8'))
    lua.execute('_NAME = "Buyer"')
    lua.execute(source, 'GoblinMind', lua.globals().GM, name='@Orders.lua')
    status = lua.execute("""
        local OR, sent = GM.Orders, {}
        GM.Mesh = {
            Whisper = function(peer) sent[#sent + 1] = peer end,
        }
        OR.RelayQueueOp("gob", "claim", {})
        OR.RelayRegister("gob")
        assert(#sent == 0)
        OR.RelayPeer("gob", "Relay")
        assert(sent[1] == "Relay")
        local reg = OR.relay.reg.gob
        if type(reg) ~= "table" or reg.peer ~= sent[1] then
            return "FAIL registration does not bind the dispatched peer"
        end
        local flushed = 0
        OR.Op = function() flushed = flushed + 1 end
        OR.RelayCredsSet("gob", 1, "fixture", "test-token", "Other")
        assert(not OR.RelayCreds("gob") and flushed == 0)
        OR.MeshWhisper("Y", "gob;1;fixture;test-token", "Relay")
        local creds = OR.RelayCreds("gob")
        assert(creds and creds.k == "test-token" and flushed == 1)
        assert(not OR.relay.reg.gob)
        OR.RelayCredsSet("gob", 1, "fixture", "test-token", "Relay")
        assert(OR.RelayCreds("gob") == creds and flushed == 1)
        return "ok registration binds the sent peer and accepts its reply once"
    """)
    print(status)
    return status.startswith('ok ')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', help='load Orders.lua from this Git ref')
    args = parser.parse_args()
    source = (subprocess.check_output(['git', 'show', f'{args.ref}:{ORDERS}'],
                                      cwd=ROOT, encoding='utf-8')
              if args.ref else (ROOT / ORDERS).read_text(encoding='utf-8'))
    raise SystemExit(not all([run(rt, source) for rt in (lua51, luajit21)]))
