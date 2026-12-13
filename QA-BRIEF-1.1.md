# QA Brief — GoblinMind 1.1 release

Repo: `ZhigZhog/GoblinMind` (public). Addon: `addons/GoblinMind/`.
Brain tooling: `brain/`. Sim harness: `brain/sim/wow_stub.lua` +
`brain/test_*.py` (run from repo root; most suites run on both
`lupa.lua51` and `luajit21` runtimes).

Authority doc: `AGENTS.md` (root) — the MVC layer contract, GM.Time,
GM.View, query-dispatcher and BookLive rules below are normative;
treat any violation as a finding.

## What shipped this week (merged)

| PR | Area | Notes |
|----|------|-------|
| 181–194 | ML/proof pipeline, api feed, neutral-house detection | book emit, `nn_predict` scaffold, probe captures |
| 195–201 | X-scan cross-faction arbs (`GM.Venue`, `GM.XEntry`, XSCAN window) | second-market model end-to-end |
| 202–205 | l10n fixes (transform cache, GetText shadow, exempt menus) | `extract-lkeys.py` also regenerated |
| 206–209 | UI polish (page segs vs close X, ITEMS/OPS toggle removal) | |
| 210 | gather: split camps, node-kind tags | |
| 211 | core: taint-blame dedupe | |
| 212–214 | AHUI row-pool fit, punct-blind search, PlanQueue column slack | |
| 215 | packager `--lean` release variant | |
| 216 | AH MINE bids — mail countdown on won | |
| 217 | groups+auctioning: multi-group membership, postCap counts live listings | |
| 218 | P0: shared wire `Codec.lua` + `GM.ItemKey` normalizer | |
| 219 | P1: `brain/nn_predict.py` frozen-NN scaffold | |
| 220 | P2–P6: `W.FitCount` sweep, `EvSync.lua` merge (Orders/Writs pending-ev lifecycle, `>=` semantics), widget audit (dead `W.Chrome`/`W.RowAt` removed), contrast gate + width caps, emit-test re-baseline + suite rot sweep, reset sweep `postCap` guard | |

## Open

| PR | Branch | Commits |
|----|--------|---------|
| 221 | `devin/rcbl-claim` | `f9ca795` rcbl claim gate (`RcblLive`), `6d7de99` test-drift heals, `72ca58b` mail-take settle |

PR 221's model: the replayed journal `rcbl` is a **claim**, not a
fact — `_rcblClaim` snapshots it at ledger bind; `_rcblTrusted` is
flipped only by the owned-auction enum. `RcblLive(charKey)` =
`max(0, bal − claim)` until trusted. `SeedMoney` now routes its cash
snap through `Gold` so unseen inflow settles `rcbl` before `ext`,
and `TakeInboxMoney`/`AutoLootMailItem` hooks nudge `FlushMoney`
(0.35s/1.2s) since Forever doesn't reliably fire `PLAYER_MONEY` on
proceeds takes.

## QA lane 1 — boundaries

Verify, don't just trust:

- **MVC**: models never build frames; views never write SV tables
  or call WoW data APIs directly; controllers route only.
- **Timing**: no bare `C_Timer.*` outside `GM.Time`
  (`grep -n "C_Timer" addons/`).
- **AH queries**: no direct `C_AuctionHouse` search/browse calls
  outside `GM.AH.Dispatch`'s FIFO pump.
- **Freshness**: source-selection gates use `GM.AH.BookLive()`, not
  fixed `BookAge()` thresholds (dedup gates may stay fixed).
- **Money**: `PLAYER_MONEY` handling lives in `Ledger.lua`'s `mf`
  frame only; positive deltas settle `rcbl` via `Gold` — check no
  other writer bypasses it (`grep "Adjust(.*cash"` should hit only
  legitimate reconcile paths).
- **Receivable reads**: presentation sites use `RcblLive`; only
  journal-internal math (`Gold` settle, `Audit`, `Adjust`) may read
  raw `Accounts().rcbl` (`grep -n "rcbl" addons/`).
- **Print**: `GM.Print` + `GM.CC`, not raw `print`.
- **L10n**: new `L()` format keys register via `extract-lkeys.py`;
  `brain/test_lkeys.py` clean.
- **Ship boundary**: no references to `feeds.json`/`brain.log`/
  `book_history.json` in shipping addon code paths.

## QA lane 2 — duplication

Known near-duplicate surfaces to re-audit:

- `Widgets.lua` (`W.*`) vs the GoblinUI backend — `W` IS the
  backend; any new parallel constructor is a finding. Recently
  removed dead exports: `W.Chrome`, `W.RowAt` — confirm nothing
  reintroduced equivalents.
- `FitCount` mirrors in sim stubs — must stay signature-parity
  with `Widgets.lua` (panel-arg `type` guard added this week).
- `EvSync.lua` now owns the pending-ev lifecycle shared by
  `Orders.lua`/`Writs.lua` — confirm no third copy exists and both
  delegate (Writs keeps its `onReject` wpost-shadow hook).
- Palette: `primary` ≈ `textDim` (b9bfbf/b8bfbf) — an intentional
  lib theme alias, not drift; verify no third near-dup crept in.
- Per-char ledger buckets vs shared `GM.ItemKey`/`Codec` helpers —
  any file-local key-normalizer is a finding.
- Craft-queue emit legs: wave-chunked `FETCH/acquire → CRAFT →
  post` (commit `fd864f5`) — buy legs may repeat per wave but
  **totals must equal consolidated need**; watch for double-buys.

## QA lane 3 — regression sweep

- Full `brain/test_*.py` run from repo root. Known-non-test issues
  to NOT flag: `test_watch` (conflicts with a live watcher lock),
  `test_gather` requires cwd=repo root.
- `wow_stub.strsplit` was fixed this week (multi-value return +
  `maxSplits`) — check every caller of `strsplit` on composite
  `scope|id|bk` keys still reads fields correctly; callers wanting
  only field 1 are unaffected.
- `SeedMoney` now calls `Gold` — verify no recursion
  (`Gold`→`ConsumeOutflow`→`pendingBuy`→`Ledger.Add`—none may call
  back into `SeedMoney`) and `GM.Ledger.db` is bound before first
  `PLAYER_MONEY`.
- `MailTake` hooks: `hooksecurefunc` on `TakeInboxMoney`/
  `AutoLootMailItem` — confirm no protected-call taint path and
  no double-journal when the real event also fires.
- Char-key migration: `MigrateCharKeys` re-snapshots `_rcblClaim`
  only when `not _rcblTrusted` — verify a qualified-key claim can't
  leak through a bare-key bind.

## UI pass for 1.1

Sweep every converted pane for:

- **Contrast**: all 8 text roles ≥ 4.5:1 on their panel fills
  (gate lives in `brain/test_theme_contrast.py` — run it).
- **Width caps**: row-internal dynamic text needs `SetWidth` +
  `SetWordWrap(false)` — convention from `AHUI` row maker.
  Previously-fixed sites: AHUI ask/mine rows, `OrdersUI` `r.sec`
  (600), WritsUI rows. Check CraftingUI recipe row columns
  (18..186/190..258/262..320 gaps must hold).
- **Chrome collisions**: panel TOPRIGHT `count` fontstring vs
  anything else anchored TOPRIGHT; page segs vs close X (#206
  fixed one — look for siblings).
- **States**: empty panes, dark-window (no realm data), error
  text, long names, oversized stacks — each must render legibly.
- **Windows**: Overview wealth chart, AH (SHOP/MINE/bids),
  planner/PlanQueue, Groups, Crafting, Writs, Orders, Mail,
  Dashboard, Settings, Minimap, XSCAN, Gather map overlays, Reset
  pane, Vendor/Destroy panes.

## Verification commands

```
cd <repo root>
python brain/test_theme_contrast.py
python brain/test_mesh_sim.py        # 151 checks — slowest suite
python brain/test_lkeys.py
for %t in (test_bid_escrow test_txfor_default_char test_buyback_eviction
           test_wealth_sample test_vendor_approved_stack
           test_vendor_reagent_route test_subcraft_surplus
           test_history_snapshot test_destroying_item_reads) do
    python brain/%t.py
```

## Paste-ready run prompts

**Boundary + duplication audit:**
> Clone ZhigZhog/GoblinMind, read AGENTS.md and QA-BRIEF-1.1.md.
> Audit the diff `git log 2026-12-06..HEAD` for MVC-layer,
> GM.Time/C_Timer, AH-dispatch, BookLive, RcblLive-vs-raw-rcbl,
> GM.Print, and ship-boundary violations listed in the brief's QA
> lane 1, then run lane 2's duplication sweep. Report findings as
> file:line + severity; do not fix, do not flag items the brief
> marks as intentional.

**Regression sweep:**
> Clone ZhigZhog/GoblinMind. Run every brain/test_*.py from repo
> root on this machine's Python+lupa (skip test_watch — lock
> conflict). For each failure: check it at `git checkout <merge-base
> of PR 181>` before reporting — only regressions vs that baseline
> are findings.

**UI pass:**
> Read addons/GoblinMind/Theme.lua + QA-BRIEF-1.1.md UI section.
> Static-review every *UI.lua pane for the contrast, width-cap,
> chrome-collision, and state-legibility items listed. Run
> brain/test_theme_contrast.py and brain/test_lkeys.py. Report
> per-pane findings with file:line; include screenshots/descriptions
> of any layout math that can't hold at the pane's minimum size.
