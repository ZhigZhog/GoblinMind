#!/usr/bin/env python3
"""Parity and frame-slicing regression tests for GM.History.Snapshot.

Run from the repo root:
    python -X utf8 brain/test_history_snapshot.py [--ref origin/main]
"""

import argparse
from pathlib import Path
import subprocess
import sys
import unittest

from lupa import lua51, luajit21


ROOT = Path(__file__).resolve().parents[1]
ADDON = Path("addons/GoblinMind")
STUB = (ROOT / "brain/sim/wow_stub.lua").read_text(encoding="utf-8")
FILES = ("Core/Time.lua", "Core/Core.lua", "Model/Pricing.lua", "Model/History.lua")
BASE_REF = "origin/main"
TARGET_REF = None

SETUP = """
SlashCmdList = {}
function GetNormalizedRealmName() return "Normal" end
function UnitFactionGroup() return "Alliance" end

_FAKE_MS = 0
function debugprofilestop() return _FAKE_MS end

_Q = {}
C_Timer = {
    After = function(delay, fn)
        _Q[#_Q + 1] = { delay = delay, fn = fn }
    end,
}

function DrainQueue()
    local runs = 0
    while #_Q > 0 do
        local task = table.remove(_Q, 1)
        if task.delay == 0 then
            runs = runs + 1
            task.fn()
        end
    end
    return runs
end

function CanonicalHistory()
    local db = GoblinMindHistory
    local parts = {}
    for k, v in pairs(db.items) do
        parts[#parts + 1] = type(k):sub(1, 1) .. tostring(k) .. "=" .. tostring(v)
    end
    table.sort(parts)
    return tostring(db.lastT) .. "|" .. #parts .. "|" .. table.concat(parts, ";")
end
"""


def read_source(rel: Path, ref: str | None) -> str:
    if ref is None:
        return (ROOT / rel).read_text(encoding="utf-8")
    try:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{rel.as_posix()}"],
            cwd=ROOT,
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return subprocess.check_output(
            ["git", "show", f"{ref}:{(ADDON / rel.name).as_posix()}"],
            cwd=ROOT,
            text=True,
            encoding="utf-8",
        )


def make_session(runtime, history_ref: str | None = None):
    lua = runtime.LuaRuntime()
    lua.execute(STUB)
    lua.globals().print = lambda *args: None
    lua.execute(SETUP)
    for fname in FILES:
        ref = history_ref if fname == "Model/History.lua" else None
        lua.execute(read_source(ADDON / fname, ref),
                    "GoblinMind", lua.globals().GM, name=f"@{fname}")
    return lua


class HistorySnapshotTests(unittest.TestCase):
    def test_parity_with_base_ref(self):
        seed = """
        local now = time()
        local items = {}
        local hist = {}
        local book = {}

        -- Build a mix of empty, legacy "t.p", full 56-point, over-cap,
        -- expired (>8d), missing-price, book-backed, and variant-keyed items.
        local pts56 = {}
        for j = 1, 56 do
            local tail = (j % 3 == 0) and "" or ".4.1"
            pts56[j] = (now - (57 - j) * 10800) .. "." .. (1000 + j * 10) .. tail
        end
        local ptsOver = {}
        for j = 1, 60 do
            local age = (j <= 2) and (9 * 86400) or ((61 - j) * 10800)
            ptsOver[j] = (now - age) .. "." .. (2000 + j * 5) .. ".2.1"
        end
        local ptsAllExpired = (now - 10 * 86400) .. ".500," .. (now - 9 * 86400) .. ".600.1.1"

        for id = 1, 200 do
            if id % 10 == 0 then
                items[id] = { mb = 500 + id } -- no mkt -> nil dbmarket
            else
                items[id] = { mkt = 1000 + id * 7 + 0.9, mb = 900 + id }
            end
            if id % 5 == 1 then
                hist[id] = table.concat(pts56, ",")
            elseif id % 5 == 2 then
                hist[id] = table.concat(ptsOver, ",")
            elseif id % 5 == 3 then
                hist[id] = ptsAllExpired
            elseif id % 5 == 4 then
                hist[id] = (now - 14400) .. ".777"
            end
            if id % 3 == 0 then
                book[id] = { sup = id, n = (id % 5) + 1 }
            elseif id % 7 == 0 then
                book[id] = {} -- nil sup/n -> .0.0
            end
        end
        items["v9001:12:45"] = { mkt = 4321.5 }
        book["v9001:12:45"] = { sup = 8, n = 2 }
        -- Removed items (absent from emitted items): one expired, one still within MAX_AGE.
        hist[99901] = (now - 9 * 86400) .. ".100.1.1"
        hist[99902] = (now - 2 * 86400) .. ".200.1.1"

        GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
        GoblinMindHistory = { items = hist, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = book, BookLive = function() return false end }

        local origPrice = GM.Price
        GM.Price = function(k, id)
            _FAKE_MS = _FAKE_MS + 0.5
            return origPrice(k, id)
        end
        GM.History.Snapshot()
        DrainQueue()
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                base_lua = make_session(runtime, history_ref=BASE_REF)
                base_lua.execute(seed)
                branch_lua = make_session(runtime, history_ref=TARGET_REF)
                branch_lua.execute(seed)
                self.assertEqual(
                    branch_lua.globals().CanonicalHistory(),
                    base_lua.globals().CanonicalHistory(),
                )

    def test_spreads_across_frames_under_budget(self):
        script = """
        local now = time()
        local items = {}
        for id = 1, 200 do
            items[id] = { mkt = 1000 + id }
        end
        GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
        GoblinMindHistory = { items = {}, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = {}, BookLive = function() return false end }

        local sliceItems = 0
        local maxSliceItems = 0
        local origPrice = GM.Price
        GM.Price = function(k, id)
            _FAKE_MS = _FAKE_MS + 0.5 -- 16 items = 8ms > SLICE_MS
            sliceItems = sliceItems + 1
            return origPrice(k, id)
        end

        GM.History.Snapshot()
        maxSliceItems = math.max(maxSliceItems, sliceItems)
        local pendingAfterFirst = #_Q
        local extraSlices = 0
        while #_Q > 0 do
            local task = table.remove(_Q, 1)
            if task.delay == 0 then
                sliceItems = 0
                extraSlices = extraSlices + 1
                task.fn()
                maxSliceItems = math.max(maxSliceItems, sliceItems)
            end
        end
        local written = 0
        for _ in pairs(GoblinMindHistory.items) do written = written + 1 end
        return pendingAfterFirst, extraSlices, maxSliceItems, written
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                pending, extra_slices, max_slice_items, written = lua.execute(script)
                self.assertGreater(pending, 0, "expected Snapshot to yield to next frame")
                self.assertGreater(extra_slices, 1, "expected multiple continuation slices")
                self.assertLessEqual(max_slice_items, 32, "each slice should stay bounded")
                self.assertEqual(written, 200)

    def test_timestamp_and_book_consistent_across_frames(self):
        script = """
        local startT = time()
        local items = {}
        local book1, book2 = {}, {}
        for id = 1, 80 do
            items[id] = { mkt = 500 + id }
            book1[id] = { sup = 10, n = 2 }
            book2[id] = { sup = 99, n = 9 }
        end
        GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
        GoblinMindHistory = { items = {}, lastT = startT - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = book1, BookLive = function() return false end }

        local origPrice = GM.Price
        GM.Price = function(k, id)
            _FAKE_MS = _FAKE_MS + 0.5
            return origPrice(k, id)
        end

        GM.History.Snapshot()
        assert(#_Q > 0, "expected Snapshot to yield")
        -- Advance wall clock and swap AH book before resuming slices.
        _NOW.t = startT + 120
        GM.AH.book = book2
        DrainQueue()

        local badT, badBook = 0, 0
        for id = 1, 80 do
            local pts = GM.History.Points(id)
            if #pts ~= 1 or pts[1].t ~= startT then badT = badT + 1 end
            if #pts ~= 1 or pts[1].s ~= 10 or pts[1].n ~= 2 then badBook = badBook + 1 end
        end
        return badT, badBook, GoblinMindHistory.lastT == startT
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                bad_t, bad_book, last_t_ok = lua.execute(script)
                self.assertEqual(bad_t, 0)
                self.assertEqual(bad_book, 0)
                self.assertTrue(last_t_ok)

    def test_reinit_cancels_stale_slices(self):
        script = """
        local now = time()
        local items = {}
        for id = 1, 80 do
            items[id] = { mkt = 500 + id }
        end
        GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
        GoblinMindHistory = { items = {}, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = {}, BookLive = function() return false end }

        local origPrice = GM.Price
        GM.Price = function(k, id)
            _FAKE_MS = _FAKE_MS + 0.5
            return origPrice(k, id)
        end

        GM.History.Snapshot()
        local staleTask = table.remove(_Q, 1)
        assert(staleTask and staleTask.delay == 0, "expected stale slice queued")

        -- Re-initialize with a fresh DB and recent lastT so Init does not snapshot.
        GoblinMindHistory = { items = {}, lastT = now }
        GM.History.Init()
        staleTask.fn() -- must be ignored

        local count = 0
        for _ in pairs(GoblinMindHistory.items) do count = count + 1 end
        return count
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                self.assertEqual(lua.execute(script), 0)

    def test_sync_time_after_fallback_completes_without_recursion(self):
        script = """
        C_Timer = nil -- forces GM.Time.After synchronous fallback
        local now = time()
        local items = {}
        for id = 1, 600 do
            items[id] = { mkt = 100 + id }
        end
        GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
        GoblinMindHistory = { items = {}, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = {}, BookLive = function() return false end }

        local origPrice = GM.Price
        GM.Price = function(k, id)
            _FAKE_MS = _FAKE_MS + 1.0 -- would yield ~37 times if async
            return origPrice(k, id)
        end

        GM.History.Snapshot()
        local written = 0
        for _ in pairs(GoblinMindHistory.items) do written = written + 1 end
        return written
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                self.assertEqual(lua.execute(script), 600)

    def test_prune_removed_runs_once_across_slices(self):
        script = """
        local now = time()
        local items = {}
        for id = 1, 80 do
            items[id] = { mkt = 500 + id }
        end
        local hist = {
            [99901] = (now - 9 * 86400) .. ".100.1.1",
            [99902] = (now - 2 * 86400) .. ".200.1.1",
        }
        GoblinMindDB = { realms = { ["Normal-Alliance"] = { items = items } } }
        GoblinMindHistory = { items = hist, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = {}, BookLive = function() return false end }

        local origPrice = GM.Price
        GM.Price = function(k, id)
            _FAKE_MS = _FAKE_MS + 0.5
            return origPrice(k, id)
        end

        GM.History.Snapshot()
        assert(#_Q > 0, "expected Snapshot to yield")
        local prunedBeforeResume = (GoblinMindHistory.items[99901] == nil)
        local keptBeforeResume = (GoblinMindHistory.items[99902] ~= nil)
        -- Sentinel expired entry added between slices: would only be deleted
        -- if PruneRemoved mistakenly ran again on a continuation slice.
        GoblinMindHistory.items[99903] = (now - 9 * 86400) .. ".300.1.1"
        local extraSlices = DrainQueue()
        return prunedBeforeResume, keptBeforeResume,
            GoblinMindHistory.items[99903] ~= nil, extraSlices
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                pruned, kept, sentinel_untouched, extra_slices = lua.execute(script)
                self.assertTrue(pruned)
                self.assertTrue(kept)
                self.assertTrue(sentinel_untouched)
                self.assertGreater(extra_slices, 0)

    def test_young_market_wall_seeds_series(self):
        # A young scope emits wall-only rows (mb/mbx, no p/mkt). The
        # series must still sample — otherwise a fresh market's chart
        # can never bootstrap. (-1 mbx is the no-rung sentinel.)
        script = """
        local now = time()
        GoblinMindDB = { realms = {
            ["Normal-Alliance"] = { items = {
                [2] = { n = 1 },   -- model-less: wall falls to book
                [3] = { n = 1 },   -- mb-only book row
                [4] = { n = 1 },   -- -1 mbx sentinel -> mb
            } },
            ["Normal-Neutral"] = { items = {
                [7] = { mbx = 250, mb = 240, n = 3 },  -- wall-only emit row
                [8] = { n = 2 },                       -- no read at all
            } },
        } }
        GoblinMindHistory = { items = {}, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = {
            [2] = { mbx = 88 },
            [3] = { mb = 77 },
            [4] = { mbx = -1, mb = 66 },
        }, BookLive = function() return false end }
        GM.db = GM.db or {}
        GM.db.books = { ["Normal-Neutral"] = { items = {} } }

        GM.History.Snapshot()
        DrainQueue()
        local own2 = GM.History.Points(2)[1]
        local own3 = GM.History.Points(3)[1]
        local own4 = GM.History.Points(4)[1]
        local n7 = GM.History.PointsFor("Normal-Neutral", 7)[1]
        local n8 = GM.History.PointsFor("Normal-Neutral", 8)
        return own2 and own2.p, own3 and own3.p, own4 and own4.p,
            n7 and n7.p, #n8
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                own2, own3, own4, n7, n8 = lua.execute(script)
                self.assertEqual(own2, 88)
                self.assertEqual(own3, 77)
                self.assertEqual(own4, 66)
                self.assertEqual(n7, 250)
                self.assertEqual(n8, 0)

    def test_small_snapshot_finishes_synchronously_and_respects_min_gap(self):
        script = """
        local now = time()
        GoblinMindDB = { realms = { ["Normal-Alliance"] = {
            items = { [1] = { mkt = 100 }, [2] = { mkt = 200 } }
        } } }
        GoblinMindHistory = { items = {}, lastT = now - 4 * 3600 }
        GM.History.db = GoblinMindHistory
        GM.AH = { book = {}, BookLive = function() return false end }

        GM.History.Snapshot()
        local q1 = #_Q
        local p1 = GM.History.Points(1)[1].p
        -- Immediate re-call within MIN_GAP is a no-op.
        GM.History.Snapshot()
        local q2 = #_Q
        local nPts = #GM.History.Points(1)
        return q1, q2, p1, nPts
        """
        for runtime in (lua51, luajit21):
            with self.subTest(runtime=runtime.__name__):
                lua = make_session(runtime, history_ref=TARGET_REF)
                q1, q2, p1, n_pts = lua.execute(script)
                self.assertEqual(q1, 0)
                self.assertEqual(q2, 0)
                self.assertEqual(p1, 100)
                self.assertEqual(n_pts, 1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref", default=None,
                        help="Test History.lua from a git ref instead of the working tree")
    parser.add_argument("--base", default="origin/main",
                        help="Base git ref for parity comparison")
    args, remaining = parser.parse_known_args()
    global BASE_REF, TARGET_REF
    BASE_REF = args.base
    TARGET_REF = args.ref
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)


if __name__ == "__main__":
    main()
