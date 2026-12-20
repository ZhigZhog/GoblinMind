#!/usr/bin/env python
"""Stored-book heal (RestoreBook, pre-fix lot-total poison): a book
written before BOOK_HEAL_T whose lots map carries qty>1 fingerprints
recorded lot totals as per-unit prices — those item rows + fps must
drop. qty-1-only items were recorded correctly and stay; post-fix
books (t >= BOOK_HEAL_T) are untouched even with stacked fps."""

from pathlib import Path

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
AH = (ROOT / "addons/GoblinMind/Model/AH.lua").read_text(encoding="utf-8")

OLD_T = 1700000000   # predates BOOK_HEAL_T (1797303600)
NEW_T = 1799999999   # a post-fix scan

FIXTURE = r'''
GM.CanonicalizeScopes = function(t, pick) return t end
GM.Print = function() end
return function(t, bookspec)
	-- bookspec: "item:mbx|item:mbx,..." items; lots fps appended "!<fp,fp>"
	GM.db = { books = { ["Sim-Realm-A"] = { t = t, items = {},
		lots = {} } } }
	local s = GM.db.books["Sim-Realm-A"]
	local items_part, lots_part = bookspec:match("([^!]+)!?(.*)")
	for id, mbx in items_part:gmatch("(%w+):(%d+)") do
		s["items"][tonumber(id) or id] = { mb = mbx, mbx = mbx }
	end
	for fp in lots_part:gmatch("[^,]+") do
		s.lots[fp] = 1
	end
	GM.AH.RestoreBook()
	return s
end
'''

def run_brain_side():
    """_heal_book_rows: same rules on the merge-side book dicts."""
    import goblin_brain as gb
    book = {'t': OLD_T, 'items': {
                10512: {'mbx': 1600}, 9999: {'mbx': 7},
                'v5:4:60': {'mbx': 900}},
            'lots': {'10512:200:1600:2': 1, '10512:1:5:2': 1,
                     '9999:1:7:2': 1, 'v5:4:60:3:900:2': 1}}
    gb._heal_book_rows(book)
    assert 10512 not in book['items'], 'stacked row survived'
    assert 'v5:4:60' not in book['items'], 'variant stacked row survived'
    assert book['items'][9999]['mbx'] == 7, 'qty-1 row dropped'
    assert '10512:200:1600:2' not in book['lots'], 'stacked fp survived'
    assert '10512:1:5:2' not in book['lots'], 'killed-iid fp survived'
    assert book['lots']['9999:1:7:2'] == 1, 'clean fp dropped'
    fresh = {'t': NEW_T, 'items': {10512: {'mbx': 8}},
             'lots': {'10512:200:1600:2': 1}}
    gb._heal_book_rows(fresh)
    assert 10512 in fresh['items'], 'post-fix book healed'
    return 'items+fps dropped for stacked iids (plain+variant)'


RUNTIMES = (("Lua 5.1", lua51), ("LuaJIT", luajit21))


def make(runtime):
    lua = runtime.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUB)
    lua.globals().GM.Cmd = lua.eval("function() end")
    lua.execute(AH, "GoblinMind", lua.globals().GM)
    return lua.execute(FIXTURE)


def run_all(label, runtime):
    restore = make(runtime)

    # stacked lot (qty 200) -> poisoned row + fps drop; qty-1 fps stay
    s = restore(OLD_T, "10512:1600!10512:200:1600:2,10512:1:5:2")
    assert s["items"][10512] is None, \
        f"{label}: stacked row survived heal: {s["items"][10512]}"
    assert s.lots["10512:200:1600:2"] is None, \
        f"{label}: stacked fp survived"
    assert s.lots["10512:1:5:2"] is None, \
        f"{label}: qty-1 fp for killed item should drop too"

    # qty-1-only stackable -> recorded correctly, kept whole
    s = restore(OLD_T, "9999:7!9999:1:7:2")
    assert s["items"][9999] is not None, \
        f"{label}: qty-1-only row wrongly dropped"
    assert s.lots["9999:1:7:2"] is not None, f"{label}: clean fp dropped"

    # post-fix book: stacked fps are legit per-unit -> untouched
    s = restore(NEW_T, "10512:8!10512:200:1600:2")
    assert s["items"][10512] is not None, \
        f"{label}: post-fix stacked row dropped"
    assert s.lots["10512:200:1600:2"] is not None, \
        f"{label}: post-fix fp dropped"

    # no lots map at all -> no proof of stacking -> untouched
    s = restore(OLD_T, "10512:1600!")
    assert s["items"][10512] is not None, \
        f"{label}: lot-less row dropped"

    return "old stacked dropped, qty-1 kept, post-fix kept, lot-less kept"


def main():
    for label, runtime in RUNTIMES:
        print(f"{label} PASS book heal:", run_all(label, runtime))
    print("brain-side PASS heal:", run_brain_side())


if __name__ == "__main__":
    main()
