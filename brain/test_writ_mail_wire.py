#!/usr/bin/env python3
"""Drive the real writ mail decoders on Lua 5.1 and LuaJIT."""

import argparse
import subprocess
from pathlib import Path

from lupa import lua51, luajit21

ROOT = Path(__file__).resolve().parent.parent
WRITS = 'addons/GoblinMind/Model/Writs.lua'
STUB = ROOT / 'brain/sim/wow_stub.lua'

CASES = (
    ('request round-trip', '''
        local subject, body = W.MailBody({
            wid = "wrt-1", ref = "k:1", name = "Lockpick",
            qty = 2, offer = 300, mats = "prepaid", deliver = "cod",
        })
        local row = W.MailParse(subject, body)
        return row.wid, row.ref, row.qty, row.offer, row.mats,
            row.deliver, row.fromChar
    ''', ('wrt-1', 'k:1', 2, 300, 'prepaid', 'cod', 'Buyer')),
    ('quote reply', r'''
        local row = W.MailParseReply("Counter-offer\nGMW1R;wrt-1;325;Smith")
        return row.verb, row.wid, row.price, row.fromChar
    ''', ('R', 'wrt-1', 325, 'Smith')),
    ('order mats inbox fallback', r'''
        GM.Orders = {
            Boards = function() return { "gob" } end,
            Board = function()
                return { orders = { { id = "order-1",
                    commits = { { id = "claim-1" } } } } }
            end,
        }
        function GetInboxNumItems() return 1 end
        function GetInboxHeaderInfo()
            return nil, nil, "Smith", "[GM Order] mats Lockpick",
                0, 0, nil, 1
        end
        function GetInboxText() return "Reagents\nGMO1M;order-1;claim-1" end
        local hit = W.ScanInbox(true)[1]
        return hit and hit.kind, hit and hit.ord.id, hit and hit.com.id
    ''', ('mats', 'order-1', 'claim-1')),
    ('mail reply checks the counterparty', r'''
        local buyerWrit = { state = "mailed", offer = 300,
            toChar = "Smith Surname", t = time() }
        local sellerWrit = { state = "quoted", offer = 300,
            sender = "Customer", wid = "incoming" }
        GM.db.writMail = { outgoing = buyerWrit }
        GM.db.writIn = { incoming = sellerWrit }
        local sender, line = "Smith-SimRealm", "GMW1R;outgoing;325;Smith"
        function GetInboxNumItems() return 1 end
        function GetInboxHeaderInfo()
            return nil, nil, sender, "Re: [GM Writ] fixture", 0, 0, nil, 0
        end
        function GetInboxText() return line end
        local sameChar, compared = GM.SameChar, false
        GM.SameChar = function(a, b)
            if a == sender and b == buyerWrit.toChar then compared = true end
            return sameChar(a, b)
        end
        local hit = W.ScanInbox(true)[1]
        GM.SameChar = sameChar
        assert(hit and hit.kind == "gmr" and buyerWrit.quote == 325)
        if not compared then return "counterparty not checked" end
        sender = "Other"
        assert(not W.ScanInbox(true)[1] and buyerWrit.quote == 325)
        line = "GMW1A;incoming;325;Customer"
        assert(not W.ScanInbox(true)[1] and sellerWrit.state == "quoted")
        sender = "Customer-SimRealm"
        assert(W.ScanInbox(true)[1] and sellerWrit.state == "agreed"
            and sellerWrit.price == 325)
        return "only counterparties route replies"
    ''', 'only counterparties route replies'),
    ('mail reply distinguishes surnames', r'''
        local row = { state = "mailed", toChar = "Smith Surname", t = time() }
        GM.db.writMail = { outgoing = row }
        local sender = "Smith Other-SimRealm"
        function GetInboxNumItems() return 1 end
        function GetInboxHeaderInfo()
            return nil, nil, sender, "Re: [GM Writ] fixture", 0, 0, nil, 0
        end
        function GetInboxText() return "GMW1R;outgoing;325;Smith" end
        assert(not W.ScanInbox(true)[1] and row.state == "mailed")
        sender = "sMiTh sUrNaMe-SimRealm"
        assert(W.ScanInbox(true)[1] and row.state == "quoted" and row.quote == 325)
        return "full names must match when both are available"
    ''', 'full names must match when both are available'),
)


def run(runtime, source):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    print(lua.lua_implementation)
    lua.execute(STUB.read_text(encoding='utf-8'))
    lua.execute('_NAME = "Buyer"; SlashCmdList = {}; print = function() end')
    addon = lua.globals().GM
    for fn in ('Core/Codec.lua', 'Core/EvSync.lua'):
        src = ROOT / f'addons/GoblinMind/{fn}'
        lua.execute(src.read_text(encoding='utf-8'), 'GoblinMind', addon, name=f'@{fn}')
    core = ROOT / 'addons/GoblinMind/Core/Core.lua'
    lua.execute(core.read_text(encoding='utf-8'), 'GoblinMind', addon, name='@Core.lua')
    lua.execute(source, 'GoblinMind', addon, name='@Writs.lua')
    failures = 0
    for label, chunk, expected in CASES:
        actual = lua.execute('local W = GM.Writs\n' + chunk)
        if actual == expected:
            print(f'  ok {label}: {actual}')
        else:
            print(f'FAIL {label}: {actual} != {expected}')
            failures += 1
    return failures


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', help='load Writs.lua from this Git ref')
    args = parser.parse_args()
    source = (subprocess.check_output(['git', 'show', f'{args.ref}:{WRITS}'],
                                      cwd=ROOT, encoding='utf-8')
              if args.ref else (ROOT / WRITS).read_text(encoding='utf-8'))
    raise SystemExit(bool(sum(run(rt, source) for rt in (lua51, luajit21))))
