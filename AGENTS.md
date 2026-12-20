# WoW Mods — agent notes

Workspace for **GoblinMind**: a standalone price-model + in-game
auction/crafting addon. Phase 1 rode TradeSkillMaster; **Part 14
cutover (done 2026-11-15) removed the hard dependency** — addon loads
with or without TSM. Fonts vendored in `addons\GoblinMind\Media\`
(Montserrat), LibStub/LibDeflate/LibSerialize vendored in `Libs\` for
group import/export. Guarded `TSMAPI_FOUR` calls remain as optional
fallbacks (`GM.TSMMarket`, `destroy` source) and go nil without TSM.
Primary data = the in-house book feed below.

## Session contract — automated contributors, read first

The `devin` label routes issues to Chief of Staff via its GitHub label
trigger; a failing PR gate spawns an autofix session on that branch.
`main` is protected:
PRs only (no direct pushes, no force-push), `test battery` +
`ship-boundary audit` required with strict (up-to-date) checks.

**Verify locally before opening the PR — the gates run exactly:**
- `pip install lupa numpy`, then every `brain/test_*.py` file
  (`test_writ_flood.py` with `--uses 2000`, not its 1M soak
  default). Battery runs ubuntu/py3.12 — Windows-only passes don't
  count.
- `python brain/eval/run_eval.py --require-green` whenever
  emit/book/`Data.lua` paths move.
- Ship boundary: a diff must never add `brain/feeds.json`,
  `brain/brain.log`, `*_history.json`, `api_state.json`, `*.bak`,
  SavedVariables/WTF paths, `.env`, Second-Brain absolute paths, or
  secret-shaped strings — the boundary audit fails the PR.
- `ml-checks` is required-but-skippable: it only runs when
  `brain/ml/`, `value_model.py`, `demand_model.py`, `solver.py`, or
  `nn_predict.py` move.

**Working rules**
- Branch off `main`; the PR links its issue (`Closes #N`).
- Spec-first: a real fork or a shared seam (registry shape, SV
  layout, wire format, emit fields) → post the plan, wait for
  confirmation. Otherwise implement.
- Mirror neighboring code. Lua sims run in lupa Lua 5.5 (`load`,
  not `loadstring`; integer-epoch `time()`; `lua.table_from` is
  shallow). Before touching Lua that touches `GM.*` surfaces read
  the **Sim-harness stub contract** bullet below — it is the #1
  test-rot class.
- `addons/GoblinMind_Data/Data.lua` merges keep the target-branch
  copy (`merge=ours`) — never hand-resolve; the watcher re-emits.
- Commit messages say **why**, in the repo's `area:` prefixes
  (`groups:`, `emit:`, `ci:`, `tests:`).
- A gate failing on `main` without your change → report it in the
  PR; don't fix unrelated code in a feature branch.

- **All notes live in `D:\Second Brain\Projects\GoblinMind\`** (moved
  out of `D:\WoW Mods\WoWVault\` 2026-12-03; the Second Brain is the
  source of truth — `WoWVault\` paths in code comments and below
  resolve there; frozen originals kept at
  `D:\Second Brain\Archive\WoWVault (2026-12-03)\`). Read
  `WoWVault\roadmap.md` for the current phase map + direction,
  then `WoWVault\phase-1-architecture.md` first for internals;
  `WoWVault\code-notes-alpha.md`
  is the complete v0.1 functional map; `WoWVault\tsm-subsumption-plan.md`
  is the 14-part path to full TSM replacement; `WoWVault\phase-1-implementation.md`
  is the Phase-1 (spine) megaplan; theme reference is
  `WoWVault\tsm-theme-palette.md`; `WoWVault\gm-api-reference.md`
  is the internal helper/widget API surface — CHECK SIGNATURES THERE
  before calling shared helpers (`GM.Label` does NOT exist; it's
  `GM.MakeFontString(parent, template, size, colorKey)`).
- Target client: `E:\Battle.net\World of Warcraft\_forever_`
  ("Forever" flavor, **interface `16001`** — 1.60.x; modern-era API set:
  AppData `NON_COMMODITY` tags confirm `C_AuctionHouse` exists).
- Live data source: `...\AddOns\TradeSkillMaster_AppHelper\AppData.lua`
  — line-per-chunk `LoadData(tag, scope, [[return {...}]])` format,
  base-32 encoded values (NOT 36 — see the decoder note below), **non-atomic writes** (debounce before parse).
- Brain sync: the **canonical watcher runs from the installed
  addon** — `E:\...\AddOns\GoblinMind\brain\goblin_brain.py watch
  self -v --feed book` — so `brain.log`, `book_history.json`, and
  `filed_bugs.json` live in the mod dir, not the dev tree. `watch
  self` derives every path from the script location (no feeds.json
  needed — the release never ships one). A bare `goblin_brain.py`
  run is dual-mode — the launcher role `goblin-watch.bat` played
  before CurseForge moderation banned .bat files in uploads
  (2026-11): inside `...\Interface\AddOns\` it runs `watch self`;
  anywhere else (dev tree) it falls back to `watch forever`.
  Autostart is opt-in — `goblin_brain.py register` calls
  `install.py --register` (the bare run used to self-register;
  silent Startup writes are a moderation flag, removed 2026-12). `watch forever` remains the dev feed —
  the in-house feed. It re-emits `GoblinMindDB` on
  BOTH triggers: SavedVariables flush (/reload, logout → newest book
  wins per item, ledger sums across chars) AND settled AppData
  writes (TSM desktop push → backend refresh folds into the merge —
  see TSM-merge rule below). `--feed tsm` switches back to the
  legacy AppData-only pipeline (20s settle on non-atomic writes).
  `python brain\goblin_brain.py emit <AppData.lua> <Data.lua>`
  remains as the manual TSM path.
- **Realm config**: each feed in `feeds.json` can pin
  `"realm": "Normal-Alliance"` — the TSM AppData scope to consume.
  `tsm_items(chunks, realm)` filters non-region chunks to that scope
  (cross-realm pollution guard); `Forever-US` region chunks always
  pass. Scope names DON'T match the addon's `GM.Scope()` — TSM
  normalizes realm names its own way (`Normal-Alliance` vs
  `CAMWOWUS1Realm5PvE-Alliance`); `cmd_book` folds the configured TSM
  scope into every book scope sharing its **faction suffix**, and a
  TSM scope with no same-faction book still emits under its own
  name (reachable via the flat top-level `items` mirror).
- **Reset signal is in-house** (`reset_signal` in goblin_brain.py):
  computed AFTER the merge + region aggregate from the merged row,
  for every item with an anchor — TSM's precomputed verdict is never
  consumed. `reset = {a, as, mb, sup, vel, veln[, below, gap]}`: `a` =
  pre-suppression anchor (`hist` > `recent` > `rhist` > `rmkt`, `as`
  names the winner), the rest are raw facts; `below`/`gap` appear only
  when `mb <= a * 0.85` (bargain listed; `gap` = `a*0.95 - mb` per
  unit — only the cheapest lot is known to sit at `mb`). A bargain is not a
  qualified reset — the client qualifies (ladder cost, veln, margin).
- **Reset planner** (Reset.lua model, ResetUI.lua section docked at the bottom of the AH window, `/goblin
  reset`): `Intel.AnalyzeLadder` hands every base-item ladder to
  `GM.Reset.OnLadder`, which qualifies (stackable, anchor `reset.a`,
  `PlanVelocity` veln floor, ladder-under-anchor cost <= headroom,
  margin after 5% cut + deposit >= minProfitMargin) or reads defense
  threats for tracked positions. Headroom = `riskBudget x gold` minus
  every tracked position's exposure (the live reset plan's unclicked buy legs + basis x
  unsold units). Positions persist in `GoblinMindHistory.resets`.
  Plans are `mode = "reset"` with `step.reset = itemID`: `PQ.Dequeue
  ("exec")` feeds `GM.Reset.OnStepDone`, reset posts reprice through
  `GM.Reset.RepriceStep` (hold while supply sits under target x (1 -
  resetDefendPct); unwind posts go to market-best minus undercut),
  RESCAN re-reads the ladder instead of re-solving. Target =
  max(anchor, basis x (1 + minProfitMargin)). Prefs `resetStaleDays`
  (3) / `resetDefendPct` (0.02) edit in the panel footer.
- **TSM-backend merge precedence** (per scope, inside `cmd_book`) —
  **the feed is demoted to coverage-filler** (2026-12-09): a book
  row is the market of record for every field it produces —
  `mbx`/`mbx2`/`n`/`mb`/`sup`/`p`/`mkt`/`vel`/`hist`/`recent`/
  `rsale`/`rsalep` all overlay the feed row unconditionally when
  non-nil; the feed survives only on fields the book didn't produce
  (`p10`/`p90` band) and whole rows for items the book never saw.
  `veln` rides only with OUR measured vel. The old freshness war
  (`latest_t >= realmAge`) let a stale feed overwrite live book
  values — gone. Book rows also bound `p`/`mkt`/`recent` at 3× the
  observed non-own wall via `_obs_wall` (`mbx2` preferred); `hist`
  stays uncapped (high-series + low-wall is also the dump/reversion
  shape reset signals need). History folds `mbx` (ex-own) — `mb`
  wrote the player's own posts into the series as "the market"
  (own-post poison). Scope `dataAge` = `max(book t, realmAge)`;
  `for_release` no longer requires AppData — missing/settling feed
  degrades to a book-only emit with a warning, it doesn't fail.
- **ML pipeline (`brain/ml/`)**: `ml-train` (train.py), `ml-sweep`
  (sweep.py), `proof.py` — dev-tree only, never on the watcher path
  (`_run_ml_train` lazy-imports; a test asserts the watcher stays
  stdlib). **Backends**: `--backend numpy` uses `ml/npnet.py`, the
  owned trainer reproducing torch's math (U(±1/√fan_in) init, Adam
  b1 .9/b2 .999, BCE-logits + sorted-pinball, masked MSE) — no torch
  dependency; `torch` remains the reference backend. Model `fit()`
  takes `hyper=` ({hidden, lr, epochs, batch, taus, drop, conformal})
  — `hidden` may be a list for sweep depth-probing but the artifact
  contract ships exactly two matrices (one hidden layer).
  **Artifact carries its conformal params**: `weights.value.conformal
  {rank,min,max,window}` — Predictor + backtest.evaluate honor them,
  absent = the module constants. **Provenance** (`ml/provenance.py`):
  every train stamps `art['provenance']` (code_rev+dirty, backend,
  device, data window). **The artifact is named Gallywix** —
  `export.CODENAME` rides `art['codename']`, `provenance.codename`,
  and every ledger entry (pure metadata; watcher ignores unknown
  fields). **Reports live in the Second Brain** —
  `reports_dir()` = `D:\Second Brain\Projects\GoblinMind\ml\` when
  the vault is mounted, else `brain/ml/`: report.md/proof.md/
  sweep.md + `proofs/` snapshots (`<stem>-<trained_t>.md`) and the
  append-only `ledger.jsonl`. The repo carries no report copies;
  `package-release.py` sources the latest from the vault.
  `train.run(..., record=False)` opts out (tests). Value fit data
  ends ~25% before the timeline (calibration reserve + held-out
  tail) — retrain decisions live on that boundary. Demand
  elasticity: within-item first-diff estimate `e_raw` records the
  raw slope (+0.235 on 12/10 data — composition confounding, not a
  demand curve) clipped to `(-4,0]` → 0 = honestly flat curve.
- **Second-market (neutral AH) side**: `GM.Venue` owns the goblin
  market layer — `V.Cut` (5% faction / 15% goblin), `V.Best`
  (venue verdict), `V.Spreads` (X-Scan mule routes), `V.Warn`
  (armed-step house-mismatch), `sellRef` (achievable sell = model
  capped at the non-own ask wall). **One pref owns the side**:
  `V.Enabled()` = `Pref("neutralAH") ~= false` (General tab
  toggle) — off means `GM.XEntry` returns nil (tooltip line,
  MarketUI sibling chips die at the source), `V.Spreads` returns
  {}, `V.Best` never verdicts the sibling. **Access gate**:
  `V.Access()` = `"self"|"mail"|nil` — the goblin houses need
  40+ or physical presence; below that a registered 40+ alt
  (`db.chars[ck].lvl`, stamped by `Budgets.StampChar`) opens the
  "mail" path: the alt works the neutral leg — routes keep only
  sell-at-neutral dirs (remote buys can't be driven from this
  seat), postage (30c/stack-slot) comes off the route total, and
  the plan's post legs become `mail` steps to the alt + a
  terminal note. `V.Spreads`' cache key folds enabled+access so a
  pref flip or level-up can't serve stale routes.
- **MapWise world-map overlays**: draw on `WorldMapFrame:GetCanvas()` in a host frame, but do NOT use a fixed `canvas+N` or a named layer — MapWise re-levels its terrain AND reveal siblings dynamically (past ~510). Chase the **topmost canvas child** (excluding our own host) every refresh; chasing `ForeverAtlasTerrainLayer`+1 lost the race to a re-leveled sibling — the "icons show on unexplored parchment, vanish on explored zones" inverse bug.
- **Forever navigation model** (`G.NavTo`/`NavDrawMarker`): `C_Navigation` only *projects* the one super-tracked target — it renders nothing. The world marker is our own UIParent frame anchored to `C_Navigation.GetFrame():GetCenter()` per tick (the MapWise ring trick). `GetTargetState()==0` is Forever's quirk ("Invalid even with a live projected target") — gate on `HasValidScreenPosition`+`GetCenter`, not the state. `GetUserWaypoint().position` is a **plain {x,y} table** here (not a GetXY vector — `NavWaypoint` handles both). `showInGameNavigation` cvar is absent (GetCVar→nil, don't error-handle it). **A `Line` endpoint may not anchor to the protected nav frame** (`SetEndPoint: Not allowed to depend on Frame`) — `SetPoint` to it is fine; absolute UIParent coords are the workaround for lines. OnUpdate draw code must be pcall'd — a throwing ticker is an error storm (`navErr`/`routeErr` print once per distinct error, clear on success).
- **Panel header collisions**: `ColPanel`/`Panel` put a `count`
  fontstring at TOPRIGHT — anything else anchored TOPRIGHT (paging
  buttons, a title repositioned to share a search row) sits ON it.
  Recipe/member/category stats belong on the panel's bottom hint
  line when the header is crowded; member titles get a width cap
  (`SetWidth` + `SetWordWrap(false)`) so long text clips instead of
  overrunning the count. CraftingUI recipe rows: name 18..186,
  profit 190..258, `can` 262..320, qbtn right-anchored — don't
  shrink these gaps.
- **Base Group = implicit container**: `GetOps` resolves ungrouped
  items through `Merged("Base Group")` (ops coverage is automatic —
  default Default ops apply to everything). The GroupsUI members
  panel lists ungrouped items under Base Group as VIEW-layer only —
  never write 7000 implicit members into the SV; `IterateItems`
  stays explicit-only (ExportString/Banking loops depend on it).
  Implicit member rows hide the x — removal = catalogue assign.
- **Ship boundary**: `brain/feeds.json`, `brain/brain.log`,
  `brain/filed_bugs.json`, `brain/book_history.json`,
  `brain/book_daily.json`, `brain/sale_events.json` are local-only
  (untracked + ignored). `feeds.example.json` is the template.
  SavedVariables live in WTF — never inside the addon folder — so
  personal groups/settings can't ship by construction.
  `addons/GoblinMind_Data/Data.lua` IS tracked on purpose: it's the
  generated data payload, not personal settings.
- **`GM.AH.BookLive()`** (AH.lua) is the in-game half of that rule:
  `BookAge() + 2 < DataAge()` — freshest source wins, with a 2s
  epsilon because the emit folds the book's own timestamp into
  `dataAge` (a strict `<` would let the book beat the emit that
  already contains it by one tick). Every "is the book fresh
  enough" decision gate goes through it (tooltip source labels,
  auctioning sync-scan fast paths, MyAuctions stale warning). Do
  NOT write `BookAge() < 300`-style fixed thresholds for source
  selection — a 40m backend beat a 7h book and the fixed gate
  still picked the book (the bug that prompted this). Dedup gates
  like `BookAge() < 30` ("don't rebuild a just-built book") are a
  different semantic — keep them fixed.
- **Query dispatcher + scan clock** (AH.lua, `GM.AH.Dispatch`):
  EVERY `C_AuctionHouse` endpoint call — `SendSearchQuery`,
  `SendBrowseQuery`, `ReplicateItems` — goes through the single
  FIFO queue, never direct. The server drops bursts silently (a
  dropped query delivers an empty collect that reads as "no asks"),
  so the pump enforces a 1.5s floor between calls AND waits on
  `IsThrottledMessageSystemReady` (the server's own verdict).
  Targeted scans serialize on `scanConsumed` — `scanItemID`/
  `onScanDone` are single-slot state, and a queued job's state setup
  must ride INSIDE the job fn or it clobbers an in-flight scan.
  Freshness is deltaTime-style: `GM.AH.QueryAge(kind)` /
  `GM.AH.ScanAge(itemID)` / `GM.AH.FreshSource(itemID)` answer
  "how long since X / where do I read this" — consumers must NOT
  keep their own `GetTime()`/`time()` freshness snapshots.
- **MVC layer contract** (2026-11-25 refactor): three singletons
  own the seams; every file belongs to exactly one layer.
  **Models** own data + the WoW API surface (AH, Inventory,
  Ledger, Budget, Pricing, Groups, Orders, Crafting, AH, Mesh,
  Banking, Sniper, History, Solver, Intel, Auctioning,
  Destroying, Vendoring, Shopping, Gather*, Drops, Import,
  Tradeskill — `GM.Trade` is the facet registry owning skill
  records incl. the gather-kind defs Gather.lua consumes;
  TradePlan — `GM.Trade.LevelPlan` profit-seeking skill-up
  solver, vmangos-stepped chance model on emitted skillBands).
  **Views** own frames and repaints (the `*UI.lua` files plus
  Overview, Dashboard, Shopping-as-window, Ticker, Tooltip,
  Settings, Onboarding, Minimap, PlanQueue's window half,
  GatherMap/GatherMinimap). **Controllers** route: `GM.Cmd`
  (slash commands), `GM.View` (window lifecycle), model-side
  event frames.
  - **`GM.Time`** (Time.lua, loads right after Libs/Theme): the
    singleton clock + scheduler. `Now/Since/Age/Fresh/After/
    Every/Stop/Debounce/Coalesced/Throttle/Warm/WarmDepth`. Every
    timed wait, debounce, repeat timer, and staleness check goes
    through it — no bare `C_Timer` calls in new code. `GM.After`
    survives as a delegating alias for console muscle memory.
    `T.Warm(stepFn)` = the first-load prewarm queue — step fns
    drain under a 12ms/tick OnUpdate budget; return truthy while
    a chunked task has work left. Views register login-time
    Prewarm()s (build hidden + stream item/map data) through it —
    see GatherUI.Prewarm for the pattern.
  - **`GM.View`** (ViewMgr.lua): the singleton view registry /
    window manager. Every window calls `GM.View.Register(key,
    {Show, Hide, Toggle, Refresh, IsShown, class})` at file end.
    Classes: `exclusive` (one-at-a-time tab set), `peer`
    (auctions/crafting/destroy/vendor — keep each other open,
    clear on non-peer switch), `contextual` (takeover windows
    bound to a native frame — ah/bank/gbank/mail/sniper/tasks;
    Switch never touches them), `mode` (tab keys flipping one
    window's mode — dash/plan on the planner). The planner is
    deliberately UNREGISTERED as a window — nothing can hide it.
    `View.Switch(key)` replaced Dashboard.Switch's hardcoded
    hide-lists; `View.Coalesced(key, fn)` replaced each view's
    hand-rolled evPending refresh-guard; `View.On/Off` is shared
    event dispatch. Slash commands and cross-view calls route
    `GM.View.Toggle("key")`, never `GM.XUI.Toggle()`.
    **`def.events`** = declarative "repaint on these events" —
    the registry wires shown-check + coalesced refresh itself
    (`def.evDelay` tunes the delay); a view with only refresh
    plumbing needs no event frame at all (bank/gbank/mail/
    vendor/crafting converted). **`def.Data()`** = the view's
    view-model producer: pure model reads + view state, no frame
    writes. `V.Refresh`/event repaints compute it once and call
    `def.Refresh(vm)` — Refresh is pure paint; `vm or Data()`
    fallback keeps direct callers working. Converted: tasks,
    bank, gbank, mail, vendor, crafting, auctions, destroy.
    **After any UI-string pass run `python
    scripts\extract-lkeys.py`** — `L()` **self-registers**
    first-sight keys (identity mapping into the locale table,
    deduped into `ctx._autoL`) so the lookup can never warn twice.
    `/goblin lkeys` dumps the session's auto-registered keys (merge
    into enUS.lua); `/goblin lstrict` re-enables warnings for dev.
    Literal sites still matter — they keep keys translatable and
    extractor-visible.
  - **`GM.Model`** (Model.lua): the view layer's data front door.
    `Item/Price/ItemName/Gold/Posted/Receivable/Mine/Bids/
    Wealth/WealthHist/Chars/CharKey/Accounts/TxFor` delegate to
    the canonical models; `Pref(key[, default])`/`SetPref` are
    the ONLY path for view-facing settings (search history,
    scan-groups, autoscan flags, tooltip opts, minimap pos,
    onboarding flags). **Views must not name `GM.db`,
    `GoblinMindSettings`, or `GoblinMindLedger`** — a missing
    accessor means extend the facade, never reach around it.
  - **`GM.Model.Gate(name)` + `GM.Model.GateCommit(g, prev,
    cand, opts)`**: the snapshot contract below as a reusable
    mechanism — new snapshot writers gate through it instead of
    hand-rolling `emptySince` timers.
- **Snapshot-gate contract** (Inventory.lua + everywhere an API
  snapshot becomes state): enumerate into a STAGING table, gate on
  the OUTCOME, then swap — never wipe-then-fill in place. A result
  that conflicts with committed state must SUSTAIN 15s before it
  may overwrite (empty owned-enum → `emptyArmed`, missing lot →
  `pendingLost.at`, vanished bid → `goneAt`). Completeness comes
  first: `HasFullOwnedAuctionResults` false or `infos < n` =
  don't commit, re-arm a retry, cap the stall at 10s. "Not loaded
  yet" is UNKNOWN, not zero — `Inventory.OwnedLoaded()` gates
  pre-PLAYER_LOGIN wealth samples. mailCache/guildCache swap
  only on successful scans; the bank snapshot waits 0.5s after
  BANKFRAME_OPENED. Vendor buys verify the slot's itemID before
  spending and chunk via `GM.MerchantBuy`
  (`GetMerchantItemMaxStack` cap).
- **Universal source pipeline** (Core.lua `GM.ItemEntry`): the
  emitted DB row is the base, but OBSERVATION fields `mb`/`mbx`/
  `sup`/`n` are overlaid per-item from the freshest of three
  sources — live book when `BookLive()`, mesh `M` beacons
  (`GM.Mesh.LatestMB`) when newer than both book and emit, emitted
  row otherwise. Book also supplies obs fields when the emit has
  no row for the item (stale provenance beats a blank). Model
  fields (`p`/`mkt`/`hist`/`vel`/region) stay emitted — pricing is
  the brain's job. Winners are tagged `_src`/`_srcT` on the
  returned row (`"book" | "mesh" | nil`=emit); tooltips and stat
  panels must read provenance from the tag, never re-decide
  freshness locally. ALL value lookups (`ef` in Pricing, tooltip
  lines, PlanQueue stats, Inventory undercut checks) already route
  through `ItemEntry` — do not bypass it with direct `GM.AH.book`
  reads for item values.
- **Mirror-state + projection rule** (2026-11-26, the
  "mismatch keeps recurring" fix): mirror Blizzard's STATE
  faithfully, name each semantic ONCE in a guarded accessor,
  and make every consumer a projection — consumers never call a
  raw API for meaning. In practice: (a) ONE function per semantic
  (`GM.VendorSellPrice` is THE field-11 read — nine open-coded
  `select(11, GetInfo)` sites each guessed separately and each
  failed separately; `V.Price` names each vendor movement's truth
  source); (b) raw stays next to derived — carry the API's
  provisional value alongside the pending truth and let the real
  value overwrite it (`ExpectBuy`: merchant price is provisional,
  the `PLAYER_MONEY` delta is the actual cost basis); (c) prefer
  STATE mirrors over text parsing — `PLAYER_MONEY` deltas catch
  every copper movement where `CHAT_MSG_MONEY` parsing silently
  matched nothing, and the buyback-list diff catches every sale
  where hooking our own sell functions missed Blizzard-UI paths;
  (d) never filter API rows at capture — `status ~= 0` rows we
  discarded turned out to be the receivable truth; (e) RECONCILE
  to whatever truth exists — `cash` snaps to `GetMoney()`,
  `rcbl` snaps to the owned enum's sold rows; a projection that
  can't re-snap to ground truth drifts until a user screenshots
  it. Boundary: Blizzard state can be ephemeral (buyback caps
  ~12 slots, merchant frame exists only while open — snapshot it)
  and purely-ours concepts (envelopes, paidQ, op prices) legitimately
  live in the overlay. When a mismatch DOES surface, the fix is
  an accessor/reconcile change, never a patch at the consumer.
- **Feed registry (`brain\feeds.json`)**: named feeds replace raw
  paths — `{"forever": {appdata, root, out[]}}`. Any command arg
  that resolves a feed name (`watch forever`, `book forever`,
  `bugs forever`, `emit forever`) expands to that client's AppData
  path, WTF SV glob, and output list; `python goblin_brain.py feeds`
  lists them. Raw paths still work (backward compat). Emitted DBs
  carry `feed="<name>"`. **Porting to another client/realm = one
  feeds.json entry + one bat line — no code change.** Each feed's
  watcher writes only its own outputs, so multiple watchers can run
  in parallel (one per install). **Auto-starts at login** via an HKCU
  `...\CurrentVersion\Run` value (`GoblinMind Brain` — Run-key,
  no script file; `goblin_brain.py register` writes it,
  `install.py --remove` deletes it) — launches the INSTALLED
  copy (`AddOns\GoblinMind\brain\`, `watch self`) in a titled
  minimized console; `pythonw` + `&`/`disown` also works for a
  session-local watcher. The watcher **self-restarts when
  `goblin_brain.py` changes on disk** (stats own mtime each poll,
  respawns via `subprocess.Popen` + `os._exit` — `execv`/`spawnv`
  split `C:\Program Files\` on Windows). Deploy = copy the file
  over; no manual restart needed.
- **Crowdsource backend (`brain\goblin_server.py`)**: persistent
  merged-book service on `127.0.0.1:8765`. Bind rule: explicit
  `goblin_server.json "bind"` wins; config file present without
  bind = `0.0.0.0` (a deliberately `--host`ed server — `install.py
  --host` pins it); NO config file = `127.0.0.1` so a solo
  install's watcher-spawned backend can never be joined. Optional
  `"allow": ["cidr"]` fences every request (register + reads).
  LAN hosts need a firewall rule for TCP 8765. Endpoints: `/v1/register`,
  `/v1/upload`, `/v1/book?scope=`, `/v1/health`, `/v1/scopes`.
  `/v1/health` also lists installs (name, **uuid**, attributed
  scopes, upload count, last-upload `t`, **`seen`** = last
  authed activity); `/v1/scopes` is the open scope list that
  `install.py` offers as numbered choices. SQLite beside the
  script in **WAL mode** (readers overlap the writer;
  `busy_timeout=5000`, `synchronous=NORMAL` per conn) —
  `init_db()` owns ALL DDL at startup + idempotent column
  migrations, `db()` is the bare per-request path (never put
  CREATE TABLE back in it). newest-upload-wins per item, 200
  uploads/install/scope, 10 uploads/10min rate limit, 7-day
  staleness cutoff + **hourly GC on a daemon thread**
  (`_gc_loop` — request handlers never GC; tests call
  `_gc(conn, force=True)` directly) + weekly VACUUM (fails
  safe under lock, retries next window), client-claimed `t`
  clamped at `now` (can't pin the book with a future date).
  **`/v1/book` serves a serialized per-scope cache**
  (`book_json`, invalidated on upload/GC, capped at 64 scopes
  — it's an unauthenticated endpoint so don't drop the cap);
  merge order is `ORDER BY t, id` = deterministic output. Auto-starts via the `GoblinMind Server`
  Run-key entry from the installed brain dir; **self-restarts on file change**
  like the watcher. **Watcher auto-spawns it too**: when the
  configured `backend.url` is loopback (`127.0.0.1`/`localhost`/
  `::1`) and a request hits ConnectionRefused, the watcher spawns
  the sibling `goblin_server.py` itself (120s throttle, gives up
  for the run if the port doesn't open). Never fires for remote
  URLs. This is what makes "run goblin_brain.py once" the whole
  manual story — found 2026-11-18 when onboarding told testers to
  start the watcher but never mentioned the server.
  **Spawned hidden + logged**: the spawn uses CREATE_NO_WINDOW
  with stdout→`brain/goblin_server.log`, NOT `cmd /k` — a clicked
  console window can freeze the process in QuickEdit select mode;
  the port stays bound but the server never answers (uploads time
  out rather than refuse, so no re-spawn fires — `_backend_fail_hint`
  flags that signature in brain.log). install.py's server bat +
  `start_server()` follow the same hidden+log pattern.
  **Single-instance**: `cmd_watch` byte-locks `brain/watcher.lock`
  (msvcrt LK_NBLCK / flock) — a second bat double-click or stray
  process exits after a 15s grace (the grace covers the
  self-restart handoff where the child starts before the parent
  dies). Two live watchers once raced emits and double-hit the
  backend rate limit. The watcher pulls on a 15m cadence (remote
  books marked `remote: True` — never re-uploaded) and uploads
  only genuinely newer local books. Peer upload → merge → pull →
  emitted DB verified end-to-end. Config: `feeds.json` `backend`
  block (`url`, `name`, `scopes`, `poll_minutes`, `upload`, `key`).
  **Trust model**: `goblin_server.json` beside the server holds
  `install_secret` — when set, `/v1/register` requires it as
  `key` in the body (constant-time compare, lazy-read so rotation
  needs no restart); absent = open registration (trusted LAN).
  Re-registering an existing name re-keys that row (no zombie
  installs on reinstall). The host hands the secret to trusted
  installs out-of-band; installer flag is `--key`. `--host`
  auto-generates the secret (writes `goblin_server.json` when
  missing) and prints the LAN URL + key to share.
  **Install identity** (2026-11-19, writ groundwork): the brain
  generates a persistent uuid4 (`api_state.install_uuid`,
  `_install_uuid()`) — the PUBLIC half of client identity; the
  bearer token stays the secret half and never leaves api_state.
  Register sends `uuid`; the server stores it (COALESCE keeps a
  stored uuid when a re-register doesn't send one) and echoes it.
  Installs predating uuids re-register ONCE on the next backend
  call (`api_state.backend_uuid_sent` flag) — a failed retry
  falls back to the still-valid token rather than breaking pulls.
  `GoblinMindDB.backend.install` carries the uuid into the game
  so the same anchor can key writ contracts in and out of game.
  The brain records the health install-count as
  `api_state.backend.peers` → `GoblinMindDB.backend.peers` →
  `/goblin status` shows "N installs". `install.py` probes
  `/v1/health`+`/v1/scopes` before writing config — bad IP or a
  closed firewall is caught at install, not at first pull.
  **Tests**: `python brain\test_server.py` — in-process server on an
  ephemeral port + temp DB; 117 checks over register/auth/cleaning/
  merge/cutoff/GC/rate-limit/key-gate/scopes/health-detail +
  the writ/relay surface. Known wart it documents:
  the rate bucket increments before payload validation, so
  malformed uploads still burn quota.
  **`python brain\test_mesh_sim.py`** — end-to-end mesh+writ sim:
  unmodified `Orders.lua`/`Mesh.lua` loaded per simulated client in
  `lupa` (Lua 5.5 — `load`, not `loadstring`) against
  `brain/sim/wow_stub.lua` (wire capture, `GM.After` scheduler,
  SV serializer, per-channel membership), real `goblin_server.py`
  + real watcher consumers (`process_orders`/`process_relay`/
  `process_board_reqs`/`process_board_refresh`/`boards_pull`)
  patched to per-client api_state/feeds/out paths. 96 checks:
  post→confirm, claim→accept→fill, cancel/reject, full relay
  tunnel, tag poison, item search, solo refresh, dedup, TTL/stat
  lifecycle (deny/force/release), ignore/board-ban/host-ban,
  contention, join/leave, plus the v2 block (channel split,
  offer→pull single-stream, coverage/offer/item suppression,
  peer cap, dead-bus queue drain). Sim gotchas:
  `time()` must be integer epoch (Lua `format('%d')` chokes on
  floats — `GetTime()` carries the sub-second precision), sim clock
  must be monotonic (a backward jump wedges Mesh `pumping` +
  sendQ), each client needs a distinct `name` or the server
  re-keys them all into one install row, `pump()` must drain the
  wire BEFORE advancing clocks and settle all clients to the
  global earliest task-due (out-of-order delivery/clock-skew
  fakes real races), and `fire_login` only advances 10s so the
  30s/40s beacon/D tasks fire after watcher+reload seeds boards.
  Tracker keys beyond 'a'/'b' map to hostname-case permutations
  (`url_for`) — urlHash is case-sensitive raw DJB2, every variant
  resolves to the sim server but tags differently. Op results live in
  `api_state.order_results` keyed by the staged rid (`OR.Op`
  returns it) — don't max-t pick, results share second-granularity
  timestamps. `orders` has `qty_held` between filled and remaining;
  any pool assertion must read it, `qty_filled==0` is vacuous.
  **`python brain\test_writ_flood.py --uses N --clients K
  --burst B --seed S`** — Monte-Carlo *use* flood over the same
  real stack (one "use" = one UI-action API call through the
  unmodified addon → watcher → real server → pull/emit/reload).
  Sim-only lifts (printed at start): `ORDER_RATE` (60/10m/install)
  + `ORDER_OPEN_CAP`/`WRIT_OPEN_CAP` (20/24→500) or 1M uses would
  be months of 429s — caps/rate still covered by early-run 429s.
  Keep-alive HTTP pool monkeypatched onto `gb._backend_*` (urllib's
  conn-per-op exhausts Windows ephemeral ports — WinError 10048).
  Ops stage to `orderQueue`/`writQueue` and flush next watcher pass
  — pace `uses` by staged count, not `order_ops` rows. Invariants:
  fill-bounds, orphan commits, writ state legality, self-addressed
  writs, unpriced agreed writs, terminal-state resurrection;
  writes `flood_report.json` (hist + state mix + violations).
  Bugs it found: rid same-second collision (now `<t>-<rand>-<seq>`)
  and `W.Op` nil-board concat crash (now guarded). Roughly
  100-300 uses/s — 1M ≈ hours, run it backgrounded.
  **`python brain\test_mesh_scale.py`** — scale model: Phase A
  measures real wire/dispatch constants in the harness, Phase B
  extrapolates. v1 protocol is FATAL ≳100k clients (167ms/frame
  at 1M); v2 as shipped is 2.45ms/frame degraded at 1M; v2 + 8
  cohorts is ok; +1024 cohorts trivial.
  **`python brain\sim\cluster\orchestrate.py --clients N`** —
  multi-PROCESS mesh sim (added 2026-12-17): the same unmodified
  addon files + real `goblin_server.py`, but every client is its
  own OS process so the sqlite/threading/race surface is real.
  Three process types: `realm_hub.py` plays the WoW chat server
  (clients POST wire records; hub broadcasts CHANNEL to joined
  members incl. self-echo, routes WHISPERs), `client_driver.py`
  boots one lupa runtime against `sim/wow_stub.lua` and exposes a
  control HTTP API (actions like `!upload`, join/fail chan,
  `advance`, `flush_wire`; `/health` returns the client `name`),
  `orchestrate.py` spawns everything on FREE ports and runs the
  scenario suite: boot/join, claim-race (K crafters, one pool,
  one instant — pool never over-allocates), fill-release race,
  upload-storm, writ lifecycle over real transport, invariant
  sweep. Docker: `docker compose -f
  brain/sim/cluster/docker-compose.yml up --scale client=N
  --abort-on-container-exit` (realm/server/client/sim services,
  sim exits 0 on GREEN). Gotchas: always bind free ports —
  orphaned servers from killed runs hold 8765 and silently 403
  admin calls; `/v1/admin/*` is loopback-only BY DESIGN so
  container/remote callers must derive install state from public
  `/v1/health` (`{ok, scopes, installs:[{name,uuid,...}]}`);
  client names are DISCOVERED via each control port's `/health`,
  never assumed (compose replicas are `client-$(hostname)`);
  server db/cfg paths are env-overridable via `GOBLIN_DB_PATH`/
  `GOBLIN_CFG_PATH` (defaults unchanged).
  **`python brain\test_charkey.py`** — char-key migration sim:
  Core+Ledger+Inventory in lupa, `_REALM` drives GetRealmName
  flakiness. 26 checks over bare→qualified key folds, live-bucket
  rekey, read-side self-matching, never-resolve sessions.
  `lua.table_from` is SHALLOW — nested dicts stay Python and
  KeyError on Lua-side indexing; `lt()` in the file recurses.
  **Sim-harness stub contract** (the #1 test-rot class, swept
  2026-12-12): `brain/sim/wow_stub.lua` builds a stub `GM` that
  must shadow every GM surface model files touch AT LOAD or in
  the exercised path — `Options.Register`, `ItemKey`, `Model`
  (Pref/SetPref/Receivable), `View.Refresh`, `PlanQueue.SetItem`,
  frame methods (`UnregisterAllEvents`). When a model gains a new
  `GM.X` dependency, add it to wow_stub AND to each test's own
  inline `GM = {...}`/`GM.Widgets = {...}` STUB (each test keeps
  its own — grep `GM.Widgets = {` / `GM = {` inside `test_*.py`;
  ~10 files). Sim-only lifts: `Codec.lua`/`EvSync.lua` load via
  `load_addon` like real files, never stub-copied (they'd drift).
  UI files need the `W.FitCount`/`W.RowButton`/`MakeFontString`
  mirror; use the recursive callable-mock table (index→mock,
  call→mock) for pooled-row factories, a flat `__index→fn`
  returns functions and dies on `row.icon:SetSize`. When a test's
  assertions drift from deliberate behavior changes (feed
  demotion, retired Shopping window), RE-BASELINE the test on the
  new contract or cull the dead probe — never add code to satisfy
  a stale expectation. Format-bearing `L("x %s")` keys DO register
  — `extract-lkeys.py` keeps %fmt for direct `L(`/`title=` args.
- **CI (`.github/workflows/`, added 2026-12-17)**: `pr-gates.yml`
  runs on every PR — `battery` (full `brain/test_*.py` suite under
  `ubuntu-latest` + py3.12 + `pip install lupa numpy`;
  `test_writ_flood` runs `--uses 2000` smoke, its 1M-use default is
  a soak), `boundary` (diff may not carry feeds.json/brain.log/
  *_history/api_state/SVs/.env/Second-Brain paths or secret-shaped
  content), `ml-checks` (ml suite only when brain/ml/, value_model,
  demand_model, solver.py, or nn_predict move), `autofix` (spawns a
  Devin session on the PR branch when a gate fails, deduped per SHA
  — needs the `DEVIN_API_KEY` repo secret). `issue-intake.yml`:
  `issues.opened` → `needs-triage` label + similar-issue links;
  Chief of Staff handles the `devin` label via its own GitHub label
  trigger, not through `issue-intake.yml`.
  CI gotchas learned: `secrets` can't sit in workflow-level `env`
  (move to job/step env + guard steps on `env.X != ''`); runner bash
  runs `-e` so `python` calls need `if !` guards; parity tests need
  `fetch-depth: 0` (they `git show origin/main:`); py3.12's LogRecord
  stamps `time.time()` — patch side_effects must be inexhaustible
  (3.13 uses `time.time_ns()`).
- **Emit eval (`brain/eval/`, added 2026-12-17)**: build-eval-style
  harness for the book→emit→Data.lua spine —
  `python brain\eval\run_eval.py` scores every case in
  `eval/cases/*.json` and diffs against `baseline.json`;
  `--update-baseline` reseeds, `--require-green` exits nonzero on
  any failure, `--case <substr>` + `-v` debugs one. Each case is a
  production-shaped fixture spec (SV `books` per account, `appdata`
  feed rows, `api_books`, `history`, `sales`) plus rubric checks —
  `eq`/`eq_str`/`band`/`present`/`absent`/`lt`/`gte`/`le_field`/
  `age_now` in `eval/graders.py`. Times are relative: `t`/
  `downloadTime` offsets resolve to now; `t_abs` pins absolute
  seconds (heal-boundary tests); history/sales record tuples lead
  with a `t` offset. `accounts` writes multiple SVs (newest-wins
  merge); `emit_fails: true` expects a refusal (clobber guard).
  The runner patches HIST/SALES/API/FILED paths + `ML_MODELS_PATH`
  onto a temp tree — never pass `models_path` (a missing explicit
  artifact hard-fails); model-free fixtures keep scores
  deterministic, ML-path cases must use `band` (the p-jitter
  lesson). Covered: own-post poison, api-book live-vs-release,
  coverage fill, heal boundary, multi-book newest-wins, scope
  separation, TSM precedence, spike trim, wall cap, reset bargain,
  veln merge, corrupt rows, release privacy, clobber guard.
- **Forever quirk — `GetRealmName()` is intermittently empty**:
  not just early login; it can stay empty mid-session and through
  PLAYER_LOGOUT teardown (found 2026-11-21 — the user's own char
  existed in SV as both `Zhig` and `Zhig-CAMWOW US1 Realm 5 PvE`,
  and `AltTotal` counted the player's own bags as an alt).
  `GM.CharKey()` keeps the name-only fallback for DISPLAY use, but
  anything PERSISTING a char key must go through
  `GM.CharKeyQualified()` (nil while unresolved) and skip the write.
  `GM.IsSelfCharKey(key)` treats same-name keys whose realm part
  can't be disproved as self — use it for every "is this me/other
  char" test, never `key ~= CharKey()`. `GM.MigrateCharKeys()`
  (Core) one-shot-folds bare keys into `Name-<realm>` across
  `inv`/`owned`/`byChar` once the realm answers — called at
  PLAYER_LOGIN and opportunistically from `Snapshot`/`AltTotal`.
  The Ledger's live bucket re-keys in place (`GM.Ledger._ck`) so
  facade refs and in-session txns survive.
- **Bug-report pipeline**: the watcher scans `WTF\Account\*\SavedVariables\GoblinMind.lua`
  each poll for staged bug reports (`gm-<ts>-<n>|<hex>` strings in
  `GoblinMindSettings.bugReports`), files them to GitHub issues
  (repo `ZhigZhog/GoblinMind`; token pulled from `git credential fill`
  — no stored secret), records ids in `brain\filed_bugs.json`, and
  re-emits so `GoblinMindDB.filedBugs` lets the addon clear them.
  Manual one-shot: `python brain\goblin_brain.py bugs <AppData> <out...>`.
  In-game entry: `/goblin bug` AND the settings BUG REPORT button
  both open the one window (`BugReport.lua` — diagnostics block +
  SELECT ALL / SCREENSHOT / FILE REPORT / ISSUES↗). FILE REPORT
  stages via `GM.StageReport` (exported from Settings.lua — hex `title|payload` into `GoblinMindSettings.bugReports`). There is
  no second dialog; keep it that way.
- **In-house feed (Part 15, live — the watcher default)**: `python
  brain\goblin_brain.py book <AppData-or-SV-path> <out...>` emits
  `GoblinMindDB` from OUR data, merging every `GoblinMind.lua` under
  `WTF\Account\*\SavedVariables\` when given the AppData path (or a
  single file when given `...\GoblinMind.lua`). Sources: persisted AH
  book (`GoblinMindSettings.book`, mb/mbx/sup/n) + ledger sells
  (`GoblinMindLedger.byChar`, sell txns → `vel` = units/day over 7d)
  + sale-delta events (`api_state.sales` — disappeared lot
  fingerprints between scans → market-wide `vel`/`rsale`/`rsalep`).
  **`lots` must survive browse clobbers**: `FinishBrowse` persists a
  browse book over the last replicate but keeps `bookLots`/`bookLotsT`
  (the fingerprint's own timestamp — `delta_record` reads `lotsT`,
  not book `t`). Wiping them starved the delta engine entirely —
  `api_state.sales` stayed empty and SALES/D showed only the 11
  personal-sell items. **`watch self` has no feeds.json realm**: the
  TSM→scope merge needs `tsm_faction` to fold regional stats into
  book scopes — `self_feed` reads a `realm` override from the
  installed feeds.json, and `cmd_book` auto-picks the TSM realm
  scope when exactly one exists (unmerged multi-realm = emit
  standalone, never guess). Found 2026-11-17: CAMWOW scope had 11
  vel while Normal-Alliance carried 6,144 it never absorbed.
  The brain owns the time series in `brain\book_history.json` (14d of
  snapshots, idempotent by book timestamp); `p`/`mkt` = weighted
  trimmed mean — outliers outside [med/3, 3·med] dropped, survivors
  recency-weighted (half-life ~4d), mean trimmed 10% each end.
  Emits `source="bookfeed"`, same schema, `vendorBuy` still scraped
  from TSM's VendorSell table. Honest-nil: no samples → no price.
  **Cross-source sanity bound (book merge)**: a book-computed
  `p`/`mkt` diverging >25x from the TSM feed's `mkt`/`hist` for
  the same item is treated as a poisoned/stale sample and
  dropped (TSM's number kept). Found when item 8120 emitted
  p=8e9 copper from a stale mean while mb/hist/recent were
  sane — divergence that large is a data bug, never a market.
  Same bound mirrored for `vel` (2026-11-19): TSM's
  `regionSoldPerDay` is a REGION figure — ammo emitted
  vel=22M/day vs ~30k/day realm-measured. When both exist and
  diverge >25x either direction, the measured vel wins and
  `veln` pairs with it.
- **Blizzard API realm resolution**: `api.realms[scope]=0` in
  feeds.json means "resolve lazily" against Blizzard's realm
  index — emulator realms aren't IN that index, so resolution
  can never succeed on scopes like `CAMWOWUS1Realm5PvE-Alliance`.
  Unresolvable realms record `api_state.realm_missing` (warned
  once per change, not per poll) and the watch loop marks
  `api_last.ok=false` with the reason — the emit's api block
  then shows `ok=false, error=` instead of a misleading
  `configured=true, ok=true` (2026-11-19).

- **Branch model** (2026-11-19): `main` = release/bugfix/nightly;
  `dev` = feature work (started with crafting writs), merges into
  main at release time. Hotfixes go on main, then `git merge main`
  on dev (or cherry-pick) to keep dev current. `Data.lua` merges
  keep the target branch's copy via `.gitattributes merge=ours` —
  requires the LOCAL driver `git config merge.ours.driver true`
  (once per clone/machine — not in the repo); the watcher re-emits
  it anyway. `recipe_sources.json` conflicts resolve by
  re-running `import_recipe_db.py` + `import_vmangos_db.py`.
  Switching branches with a dirty emitted `Data.lua` fails or
  carries over — commit it or `git checkout --` it first.
- Layout: `brain\` (Python emit/watch CLI) · `addons\GoblinMind\`
  (shim addon, scaffolded — TSM-styled UI) · `addons\GoblinMind_Data\`
  (generated-data addon — `GoblinMindDB` from `goblin_brain.py emit`) · `scripts\`
  (`sync-addons.bat` robocopy-deploys into the AddOns dir).
- **Release packaging**: always `python scripts\package-release.py
  <version>` → `dist\GoblinMind-<version>.zip`. The zip MUST ship the
  brain as `GoblinMind/brain/goblin_brain.py` (+ the BRAIN_FILES
  allowlist — NO .bat files, CurseForge moderation bans them; a bare
  goblin_brain.py run IS the launcher). An addons-only zip is
  broken — v0.2.0's first upload missed it. Release flow: merge → bump `## Version:` in both
  .tocs → package → `git tag -a v<version>` (ANNOTATED — a lightweight
  `git tag` is silently skipped by --follow-tags; v0.1.1-beta needed
  a manual `git push origin v0.1.1-beta` because of this) →
  `git push origin main --follow-tags` → create the GitHub release
  via REST with the zip attached (token via `git credential fill`;
  the MCP is read-only).
  **Branching** (2026-11-18, user directive): every new feature gets
  its own branch and merges to main only when the feature is fully
  working — no partial feature work on main. Versioning restarted
  at beta: `0.1.0-beta` was the first CurseForge-facing tag.
- UI rule: match TSM's default theme — palette + fonts in
  `addons\GoblinMind\Theme.lua`, fonts referenced from TSM's Media dir.
- Client quirks (verified 2026-11-11):
  - **No `SetBackdrop`** on frames — `GM.Panel` uses fill texture + 1px
    edge strips instead. Don't use backdrops anywhere.
  - **Junctions/symlinks not honored for .lua loading** — the addon list
    reads .toc through them but file loads fail silently. Deploy = copy
    (`scripts\sync-addons.bat`), never mklink.
  - **Deploy must never wipe brain runtime state** — `sync-addons.bat`
    mirrors the addon dirs with `/MIR /XD brain` and copies the brain's
    script files by explicit name (no purge). Before the `/XD brain`
    guard, every sync deleted the installed `brain/` contents that
    exist only on the machine: `feeds.json` (the in-game backend
    onboarding writes it!), `api_state.json`, `api_book.json`,
    `book_history.json`, `brain.log`, `filed_bugs.json`,
    `goblin_backend.db`. A wiped feeds.json emits `backend={}` → the
    onboarding popup reappears "unconfigured". Never reintroduce a
    bare `/MIR` or `/PURGE` over the brain dir. Same rule for
    `GoblinMind_Data\Data.lua` (`/XF` on the mirror): the installed
    copy is LIVE watcher output — the dev copy is a stale release
    artifact, and deploying it makes the client load a day-old DB
    (stale sync ages + phantom "not configured" popup since the old
    emit predates the backend block). Verified live 2026-11-17.
  - **Global hooks need re-entry guards** — wrapping
    `HandleModifiedItemClick`/`ChatEdit_InsertLink` without a
    re-entry flag overflows the C stack: the client impl (or a
    chained addon hook) can re-enter the global, and wrapper→orig→
    global→wrapper→orig loops forever. AHUI's wrappers return
    `false` for inner calls; `GM.ModifiedItemClick` bypasses the
    wrap entirely via `rawHMIC` captured at Core.lua load — it
    wants Blizzard's default chain, not every installed hook.
    Found 2026-11-19: C stack overflow on a crafting mat-row click.
  - **`GetStringWidth` under-measures** the vendored Montserrat fonts
    (~10-20%) — layout decisions made from measured widths can still
    overflow at render. Dashboard's `AddTabs` builds, then verifies the
    strip's real `GetRight` extent post-layout and rebuilds compact on
    overrun. Trust real extents, not the metric (found 2026-11-19: tab
    strip ran off the ledger window edge).
  - **FontStrings don't hard-clip** — overflowing text draws past the
    region bounds into neighbouring widgets. Bound the TEXT (compact
    `GM.MoneyShort`, `SetWordWrap(false)`, width discipline), not just
    the box — found on the ACCOUNTS row where "left … spent …" ran
    under the reset/del buttons.
  - **Hard per-script CPU budget** — a script that runs too long
    dies with "insecure scripts exceeded execution limit"
    (attribution shows the *handler's* file, `Settings.lua:-1`, not
    the offender). Render paths must never do O(items×mats×slots)
    work synchronously: `GM.BagCount` once scanned all ~120 bag
    slots per call and `C.List` called `Inventory.Count` per mat
    per recipe → ~150k API calls per render → repeated kills at
    12fps forever. **The O(1)-by-construction contract** (verified
    live 2026-11-17): all per-item helpers are bucket-memoized —
    `BagMap`/`BankMap` (250ms), `Inventory.Count`/`Owned` (250ms),
    `ItemEntry` (250ms — shared return table, read-only), `C.List`
    (3s TTL). New helpers that need a scan must memoize on the
    same `math.floor(GetTime() * 4)` bucket — never scan
    containers/auctionCache/transactions per call, and never write
    to memoized return tables.
  - **Frame API calls can return SECRET values** (`IsShown()`,
    `GetName()` on protected/Blizzard frames): a "secret boolean/
    string" throws on ANY boolean test or table-key use while
    execution is tainted — *including after a successful pcall'd
    read* (the call succeeds, the test outside it throws). Keep the
    ENTIRE probe (read + test + use) inside one pcall; a per-frame
    secret throw is itself an fps bomb. Found 2026-11-17 when the
    perf frame-walk died at `if okS and shown`.
  - **The client autosaves ALL SavedVariables ~every 90s**, not just
    on /reload/logout — and byte-identically when nothing changed.
    Any SV-mtime watcher must dedupe on CONTENT (sha1 of file bytes),
    never mtime: an mtime trigger fires an emit every ~90s forever.
    The watcher does this in `watch_self` (`sv_signature()`);
    book emits now only run when bytes actually changed. Verified
    live 2026-11-17 — ~11s CPU emit + 2.7MB write every ~70s
    before the fix.
  - **Fontstring bounding rule** (added 2026-11-17 after the
    194-group import overflow): every `GM.MakeFontString` that can
    carry dynamic text must be bounded — `SetWidth` + `SetWordWrap(false)`
    (hard clip) or `SetMaxLines(n)` (wrapped). `SetWidth` ALONE wraps
    vertically and bleeds into the next row — width without nowrap is
    not a bound. Shared buttons (`W.Btn`/`W.ActionBtn`/`W.Segment`)
    self-bound `b.text` to `w - 8`; one-off buttons still need it.
    Preserve the anchor's alignment: LEFT-anchored gets
    `SetJustifyH("LEFT")`, RIGHT-anchored gets `RIGHT`, CENTER-anchored
    needs no justify (width alone clips evenly). Dual-anchored
    (LEFT+RIGHT) fontstrings span-bound — nowrap only. Menus/lists
    sized by content (`4 + N*18`) cap at ~14 visible rows + mousewheel
    (PopupMenu convention) — never let content size a popup.
  - `/gm` appears shadowed/dead — primary commands are `/goblinmind`
    and `/goblin`.
  - Guard modern APIs: bare `GetItemInfo` is NOT a global — use
    `C_Item.GetItemInfo or GetItemInfo`; `C_Item.GetItemLink` takes an
    ItemLocation, not an ID (get links via `GetItemInfo` return 2);
    `C_Item.GetItemFamily` needs a LINK for items (raw IDs return 0).
    `TooltipDataProcessor` (HookScript fallback in
    Tooltip.lua), `C_Container` (legacy `GetContainerItemInfo` fallback
    in AH.lua), `C_Timer` (`GM.After` shim). `pcall` every
    `RegisterEvent` — an unknown event name kills the rest of a file's
    load.
  - **Chat links are nonstandard**: `|cnQ|Hitem:data…h[Name]|h|r` — quality-color
    prefix (`|cnQ`, not `|cff9d9d9d`) and no `|` before the `h[` name delimiter.
    Parse item IDs with `item:(%d+)` anywhere; extract post-link text via
    `%b[]` + strip trailing `|h|r` (see `Core.lua` price handler).
  - **Draw order is oldest-on-top within a layer**: textures created
    first draw OVER later ones on the same layer+sublevel. This buried
    the chrome's BACKGROUND slices under `GM.Panel`'s `_gmBg` fill —
    fixed with explicit `SetDrawLayer` sublevels (body -7, panel chrome
    -6, `_gmBg` tint -5). Never rely on creation order for z; set
    sublevels.
  - **`SetTexCoord` signature is (left, right, top, bottom)** — not
    (l,t,r,b). Transposing silently produces 1px-column stretches that
    look like solid bands.
  - **`C_TradeSkillUI.CraftRecipe` multicrafts — but ONLY the full
    6-arg call, ONLY from a hardware event** (verified live
    2026-11-16: `CraftRecipe(2657, 2, nil, nil, nil, nil)` from a
    slash context produced 2 Copper Bars; TSM passes the identical
    `(spellId, quantity, optionalMats, level, nil,
    applyConcentration)` shape on Forever). `CraftRecipe(id, n)`
    with just two args is silently ignored. Timer/event-callback
    calls (C_Timer, event handlers) no-op regardless — pcall
    succeeds, no cast, no error; **hardware-gating is real**, same
    as retail (why TSM is one-click-per-craft there). `/cast
    <recipe name>` does NOT work — recipes aren't spellbook spells.
    The one correct model: **one real click → one full-arg call →
    the engine auto-repeats internally for the whole batch**.
    OPEN→CRAFT is a two-click flow for the same reason — nothing
    may fire the follow-up craft for the user.
    Batch completion events: `UNIT_SPELLCAST_SUCCEEDED` fires
    PER ITEM for larger batches, separated by the real cast time
    (≈2.8s/item for Heavy Shot) — a short settle delay credits the
    batch after item #1 (the advance-after-one bug). Small batches
    may emit a single event for the whole run. Bookkeeping waits
    for engine idle (UnitCastingInfo/ChannelInfo clear + 1s since
    last event), then credits `min(bag-delta, n) − events-seen` —
    `C_Item.GetItemCount` before/after the call is ground truth;
    castGUID dedupes SUCCEEDED+CHANNEL_STOP pairs. Interrupted/
    failed clears only when the spellID matches the batch recipe
    (unrelated spell failures must not void bookkeeping).
    `C.pendingCast` + `C.WatchCast` (UNIT_SPELLCAST_START within
    0.6s) reports dead calls; `C.pendingOpenCraft` only carries the
    "click CRAFT" prompt now. **`C.LineOpenFor`/`C.LineClosedFor`
    treat EMPTY recipe enumerations as inconclusive, not "closed"**
    — `GetAllRecipeIDs`/`GetFilteredRecipeIDs` are partially
    stubbed and an empty table can't distinguish dead enumeration
    from a dead line; arming the OPEN overlay on a false negative
    made the cast toggle the live line shut (open/close loop).
    Evidence order (both directions): `C.recentOpen[recipeID]` stamp
    (survives a young <8s TRADE_SKILL_CLOSE — Forever can deliver
    SHOW(new) BEFORE CLOSE(old); lazy expiry 12s) → either enum
    proves presence, ONLY `GetAllRecipeIDs` proves absence
    (`GetFilteredRecipeIDs` honors the Blizzard frame's search
    filter — absence in a filtered subset is ambiguous) → tracked
    `C.lastProf` (Scan sets it, TRADE_SKILL_CLOSE clears; Mining↔
    Smelting alias via SpellName(2575)/SpellName(2656)) →
    `ProfessionsFrame:IsShown()` (a parked frame stays shown while
    the line is live). `CraftingUI`'s `OnHide` calls
    `CloseTradeSkill` ONLY on a deliberate close (`ui.closing` —
    X button / toggle-off); tab swaps and the UISpecialFrames ESC
    sweep must keep the session. Actual crafting progress is
    tracked by listening to `UNIT_SPELLCAST_SUCCEEDED`/
    `CHANNEL_STOP` (spellID == recipeID): each finished cast
    decrements `queue[spellID]` and ticks `step.crafted` on the
    active plan note step. `CraftEnchant`/`CraftSalvage`/
    `IsRecipeRepeating`/`RecraftRecipe` also exist in the
    namespace; classic `DoTradeSkill`/`DoCraft`/`GetCraftInfo`
    globals are all nil — the client is purely retail-shaped here.

    `AUCTION_CANCELED` fires once PER LISTING a
    `ReplicateItems` stream replaces — a full scan = thousands
    of events. Never surface it raw; gate on `GM.AH.Busy()` +
    `GM.AH.cancelMute` (8s tail set in both book-finish paths).
    `GetOwnedAuctionInfo` rows can include sold/history ghosts the
    `status` filter can't prove — bare fingerprint-count deltas
    ratchet up over a session and read as phantom ledger `post`s.
    Posts are only ledgered inside `GM.Inventory.ArmPost`'s window
    (armed by AH.Execute's post step + AUCTION_HOUSE_AUCTION_
    CREATED); vanished rows get a double-confirm (`pendingLost` —
    must stay gone one refresh) before sell/expire can ledger, so
    ghost flicker can't fake sales into the `vel` feed.
    `/goblin owndump` dumps raw rows for diagnosis.
    `GetTradeSkillLineForRecipe(recipeID)` exists (TSM marks it
    retail-only and never calls it on Forever) and returns
    `(skillLineID, "Profession Name", rootSkillLine)` — the
    authoritative per-recipe profession lookup; `GetTradeSkillLine`
    and `GetBaseProfessionInfo` are dead ends (absent / zero-table).
  - **No milling, no prospecting — not planned**: herbs and ores
    have no destroy/consume-to-mats action on Forever. Tooltip
    `P_Destroy`/`P_Convert` early-return on `GM.Gathering.IsHerb(id)`
    (herb id set in Gathering.lua); the `destroy` price source only
    consults TSM's per-item `destroy` (which encodes mill/prospect
    EV) when `DisenchantDrops(id)` is non-nil, and the tooltip line
    additionally requires `destroy > vendorSell` — mill-EV flickering
    in under the vendor price was the original bug.
  - **Item-load request/render loop (fixed 2026-11-17)**:
    `C_Item.RequestLoadItemDataByID` must be DEDUPED — every request
    produces a `GET_ITEM_INFO_RECEIVED` burst, bursts repaint
    `GM.OnItemInfoLoaded` subscribers, repaints re-render unresolved
    ids → self-sustaining request/render loop (severe fps drop until
    /reload once a window shows an id the client can't load — e.g.
    Forever's custom `25xxxx` items). `Core.lua` `ReqOnce` gates each
    id to one request per 60s; every `OnItemInfoLoaded` callback MUST
    gate its refresh on `IsShown` (the unguarded `PQ.Refresh` was the
    sink that kept the loop alive while the window was closed).
  - **TGA pipeline**: hand-written encoder in the unmatte script —
    uncompressed 32-bit, top-down rows + `0x28` descriptor (matches
    TSM/EllesmereUI convention; the client honors both `0x08`/`0x28`).
    **Minimap icon source is `D:\Second Brain\Projects\GoblinMind\GoblinMindIcon.png`** →
    regenerate `addons\GoblinMind\Media\chrome-gear.tga` (65×65,
    LANCZOS, RGBA→BGRA, same header spec) — referenced by
    `Minimap.lua`. Vault PNG lives outside the repo; the .tga is
    the tracked artifact.
  - **Recipe capture is event-driven**: `C_TradeSkillUI` only returns
    data for the *open* profession — `Scan()` hooks
    `TRADE_SKILL_LIST_UPDATE`/`TRADE_SKILL_SHOW`, so recipes appear as
    the player opens each tradeskill (the Blizzard "Professions" book
    counts). Profession naming on Forever (verified 2026-11-15):
    `GetBaseProfessionInfo` returns an all-zero table,
    `GetCategoryInfo` returns nothing, `GetTradeSkillLine` doesn't
    exist — but **`C_TradeSkillUI.GetTradeSkillLineForRecipe(id)`
    works** (TSM asserts it retail-only and never calls it here):
    returns `(skillLineID, displayName, rootSkillLine)` — name is
    return 2. `C.Prof(recipeID)` uses it.
  - **Item names/icons resolve asynchronously**: `GetItemInfo` returns
    nil for uncached items — use `GM.ItemName`/`GM.ItemIcon`
    (Core.lua) which call `RequestLoadItemDataByID`, and refresh via
    `GM.OnItemInfoLoaded(fn)` on `GET_ITEM_INFO_RECEIVED`.
    **Partial-tuple trap (verified 2026-11-16 via `/goblin deprobe`)**:
    uncached items return a name-only tuple — `name` populated,
    quality/ilvl/equipLoc/classID all nil — so position-destructured
    fields look "loaded" but silently gate-check false. Worse,
    `C_Item.GetItemInfoInstant` is ABSENT. The dedicated static-data
    APIs DO work: `C_Item.GetItemQualityByID`,
    `C_Item.GetDetailedItemLevelInfo`, and (pending verify)
    `C_Item.GetItemInventoryTypeByID` + global `IsEquippableItem`.
    `Destroying.DisenchantDrops` gates on that matrix — keep new
    equip-slot/class checks on it, not on tuple positions.
  - **AppData value encoding is BASE-32, not 36** (verified against
    TSM's own `UnpackData` — `tonumber(v,32)`, >6-char tokens split as
    `hi*2^30 + lo` since Lua's tonumber tops out at 32 bits). All
    non-itemString row fields decode this way, INCLUDING digit-only
    tokens ('13' = 35, not thirteen); `itemString` itself is decimal.
    `_atom` must keep `[0-9A-Z]+` tokens as strings — `float()` reads
    '6E8' as 6e8 scientific notation, which was the source of the
    billion-scale tooltip prices. `b32()` in the brain decodes; never
    reintroduce an int()/float() fast-path for bare tokens.
  - **Replicate time-left**: `C_AuctionHouse.GetReplicateItemTimeLeft`
    isn't trustworthy on Forever — `NormTl` (AH.lua) normalizes all
    shapes: small ints 0-4 are the bucket enum (Short/Medium/Long/
    VeryLong -> 30m/2h/12h/48h seconds), numbers past the 48h cap are
    misreads -> nil, tables get probed for `seconds`/`timeLeftSeconds`/
    `timeLeft`. Fallback: the tuple itself carries timeLeft at
    `buyIdx - 3` in both known layouts.
  - **The AH book persists** in `GoblinMindSettings.book` (aggregate
    mb/mbx/sup/n only; `math.huge` round-trips through -1). Rows stay
    session-only. `AH.RestoreBook` runs on `PLAYER_LOGIN`.
  - **AH price-field semantics are NON-RETAIL** (verified 2026-11-13):
    - `C_AuctionHouse.GetItemSearchResultInfo` returns `buyoutAmount`
      **per ITEM**, not the lot total (proof: qty=147 buyout=200 →
      2s/bag, not 200c for 147 bags). `unit = price`, `total = price*qty`.
      Retail/TSM convention divides by quantity — do NOT.
    - `C_AuctionHouse.GetReplicateItemInfo` has an **extra field early
      in the tuple**: buyoutPrice is index **11** (not 10), itemID 18
      (not 17). Detect via itemID position (`buyout = itemIDidx - 7`),
      don't hardcode. `GetNumReplicateItems` returns 0 when the AH is
      closed/snapshot expired — replicate only populated after
      `ReplicateItems` + the list-update event. Replicate buyout is
      also **per-item** (unit = buyout, no `/stackSize`) — same
      convention as item-search results and owned auctions
      (`GetOwnedAuctionInfo.buyout` per-item too). Replicate `bid`
      is inferred at `buyIdx+1` (same +1 shift) — number-typed
      guard drops it if the layout differs; `GetReplicateItemTimeLeft`
      is guarded (may not exist). Item-search asks carry
      `bid`/`minBid`/`tl` (`timeLeftSeconds`). `Execute kind="bid"`
      fires `PlaceBid(auctionID, lotBid)` — a buy is just
      bid-at-buyout. SniperUI: clicks defer 0.35s so a second tap
      upgrades to the +1c `BidHit` before protected calls fire;
      `h.wantBid` survives an in-flight BuyHit scan.
    - Owned-auction `buyout` is **per-item** (Inventory.auctions) —
      never divide by `a.qty`; the Dashboard undercut check and
      CancelScan compare it directly against per-item `mbx`/cheapest.
    - **`QueryOwnedAuctions` takes a sorts table** — TSM passes
      OWNER_SORTS_TABLE ({Name,Price} via Enum.AuctionHouseSortOrder),
      Syndicator passes {}. A BARE call inside pcall fails silently →
      OWNED_AUCTIONS_UPDATED never fires → "no auctions up". Same for
      `QueryBids(sorts)` → `BIDS_UPDATED`. Owned-auction info table:
      itemKey.itemID/auctionID/quantity/bidAmount/buyoutAmount/bidder
      (GUID)/status/timeLeftSeconds. `GetAuctionInfoByID(auctionID)`
      exists (Syndicator uses it post-PlaceBid). Bids results API
      (GetNumBids/GetBidInfo) is probed at runtime — unverified.
      `AUCTION_HOUSE_SHOW_FORMATTED_NOTIFICATION` delivers
      (notification, _, auctionID); Enum.AuctionHouseNotification has
      AuctionOutbid/AuctionWon/BidPlaced/AuctionRemoved/AuctionSold/
      AuctionExpired. Item-search `owners[]` sentinels: "player" = own
      listing, "" = redacted — translate (TSM: player→UnitName, ""→"?").
    - **Owned-auction identity is unstable**: `GetOwnedAuctionInfo`'s
      `auctionID` churns across enumerations and is sometimes absent —
      keying `auctionCache` by it logged one posted auction as ~17
      "post" txns (verified 2026-11-15 SV inspection). The cache keys
      by fingerprint `"itemID:qty:buyout"` instead (`n` counts identical
      twins); real aid/idx live on the entry for `CancelAuction`, and
      `GM.Inventory.OwnedByKey(key)` resolves fp/aid/idx. Ghost rows
      (same aid twice) are skipped, sold/history rows filtered only
      when some row reports `status==0`, and empty snapshots must
      repeat before vanish processing (mid-requery reads can be 0).
    - `GetCommoditySearchResultInfo` can return **polluted rows for
      non-commodity itemIDs** (cloth-shaped 2c lots for a bag). Only
      consume commodity results when the item search returns nothing.
    - **Protection blocks bypass `pcall`**: calling a secure Blizzard
      function (`LaunchURL`, `Screenshot`) from addon code trips
      `ADDON_ACTION_BLOCKED` + the disable/ignore dialog — not a Lua
      error. Gate with `type(f) == "function" and not
      issecurefunction(f)` before calling optional client functions.
    - **Mail flag/inbox snapshot only move on a server header push**:
      `HasNewMail` and the inbox stay stale for seconds after
      `AutoLootMailItem` loots — call `CheckInbox` ~0.7s after loots
      (debounced, one in flight) to drop the new-mail icon promptly,
      and again after `MAIL_SHOW` since pending mail lands late.
    - `GetMouseFocus` AND `GetMouseFoci` are both gone — drop
      resolution must hit-test panes with `IsMouseOver()` (geometric
      bounds check, always present) instead of the focus API.
    - `C_MerchantFrame.GetItemInfo(idx)` is namespaced and returns a
      table (`price`, `stackCount`, `numAvailable`, `hasExtendedCost`) —
      the global `GetMerchantItemInfo` doesn't exist. `GetItemInfo`
      isn't a global either — always `C_Item.GetItemInfo`.
    - `GetItemInfo`/`GetItemIcon` can return `""` (truthy!) instead
      of nil for unresolvable ids — `"" or fallback` yields the
      empty string and rows render blank. `GM.ItemName`/`ItemIcon`
      treat `""` as unresolved; check `v == ""` in new item-API
      wrappers. Item LINKS still carry display data the client DB
      lacks (`|Hitem:249425|h[Bauxite]|h`): `GM.LinkName`/
      `GM.LinkQuality` (`|cnIQN:` prefix) are the fallback for
      Forever customs — always carry `link` on browse/scan rows.
    - `a and f() or g()` truncates multi-returns to ONE value —
      `SetTextColor(id and NameColor(id) or RGB("text"))` passes a
      single arg. Pick the SOURCE with if/else, then call. And a
      per-row paint inside a feed must run in pcall — one
      unresolvable item must never blank the rows after it.
  - **Frame names must never equal a SavedVariable name**: SVs load at
    ADDON_LOADED (after files run) and OVERWRITE the frame global —
    `UISpecialFrames` then resolves to a plain table and Blizzard's
    `CloseSpecialWindows` crashes on `table:IsShown()`. Worse, opening
    the window re-clobbers `_G[SVname]` with the frame so the logout
    serializer can't write it = silent settings loss. (Was
    `GoblinMindSettings` frame ↔ SV; renamed frame to
    `GoblinMindSettingsFrame`. All frames get a `*Frame`/`UI` suffix.)
    `/goblin uidump` audits UISpecialFrames + UIPanelWindows for
    unresolvable entries — Forever ships ~29 retail-only names in
    `UIPanelWindows` (Garrison*/OrderHall*/Chromie*/etc.) that resolve
    NIL on this client; that's Blizzard-side noise, not ours.
  - **Container drops need a family check**: `PickupContainerItem` into a
  specialized bag (reagent bag, profession bags) fails with "That item
  doesn't go in that container". Check `ItemWillGoInBag`-style:
  `C_Item.GetItemFamily(itemID) & C_Item.GetItemFamily(equippedBagLink) > 0`,
  or `bagFamily == 0` (generic). TSM: `BagTracking.ItemWillGoInBag`.
  Bag IDs on Forever: bags 0..NUM_BAG_SLOTS+NumReagentBagSlots, bank
  bags follow for NumCharacterBankSlots, reagent bank = -3 (all via
  `Constants.InventoryConstants`, same as TSM's Container.lua).
- **Frame strata conventions** (audited across installed addons 2026-11-12):
    **windows → `HIGH` + `SetToplevel(true)`** — TSM's ApplicationFrame and
    EllesmereUI's skinned Blizzard panels both use `HIGH`; toplevel gives
    click-to-raise so windows stack with peers instead of pinning above or
    below. `MEDIUM` gets buried by the AH; `FULLSCREEN_DIALOG` (239 uses —
    options dialogs, overlays) pins above everything. `TOOLTIP` = TSM popups.
    Minimap buttons → `MEDIUM` + `SetFixedFrameStrata/SetFixedFrameLevel(true)`
    at level 8 (LibDBIcon, guarded). Child ordering = `SetFrameLevel(parent + N)`.
- **Blizzard-frame takeovers** (`FramePark.lua`, shared): never `Hide()`
  a native session frame (OnHide closes the tradeskill/merchant session
  the API calls need). `GM.FramePark.Park(pf)` collapses UIPanel attrs,
  pins at `100000,100000`, hooks `SetPoint` to re-park, and strips
  `UIPanelWindows`/`UISpecialFrames` so ESC can't reach it (a parked
  frame is still SHOWN and eats ESC). `FP.Restore` hands registrations
  + position back but never `Show()`s (session may be dead — popping a
  ghost window is a bug). Combat-locked frames defer to
  `PLAYER_REGEN_ENABLED` internally. Takeover windows each stamp a
  GOBLINMIND button on the native frame and carry a BLIZZARD UI button;
  closing ours (not wantDefault) unparks + `CloseTradeSkill`/
  `CloseMerchant` — close means close. Used by CraftingUI
  (ProfessionsFrame) and VendoringUI (MerchantFrame). Merchant API on
  Forever: `GetMerchantNumItems`/`GetMerchantItemLink` globals exist;
  `GetBuybackItemInfo(i)` → (_, _, price, qty); `BuyMerchantItem`,
  `BuybackItem`, `CanMerchantRepair`, `GetRepairAllCost`,
  `RepairAllItems(fromGuild)` all global (TSM LibTSMWoW/API/Merchant.lua).
  **`BuyMerchantItem(idx, n)` fails the whole call** ("Internal Bag
  Error") when n crosses the item's max stack — go through
  `GM.MerchantBuy(idx, n)`, which chunks into stack-sized buys
  (issue #21).
- **Hardware-gated APIs on Forever**: `C_TradeSkillUI.OpenTradeSkill`
  (and likely other action-class calls like `C_Map.SetUserWaypoint`)
  only run inside a hardware event — a `GM.After`/OnUpdate call
  fails AND still fires the "interface action failed because of an
  AddOn" banner; `pcall` catches the Lua error but NOT the banner.
  Never invoke them from timers — drive them from OnClick only, or
  skip the scripted path entirely (ProfPump was removed for this).
- **Group import/export** (`Groups.lua` + GroupsUI IMP/EXP buttons):
  - TSM group paths are **backtick-separated** (`Tailoring`Bags`);
    ```` is an escaped literal comma. Ours use `/` — convert at the
    boundary (`TsmToGmPath`/`GmToTsmPath`).
  - TSM v4 export wire format = LibSerialize (stable) →
    `C_EncodingUtil.CompressString` → LibDeflate `EncodeForPrint`.
    Decode via `LibStub("LibDeflate"/"LibSerialize")` — TSM embeds both
    (vendor them at de-TSM). `Deserialize` returns `(success, values…)` —
    index past the flag when pcall-wrapping.
  - Export emits the TSM-legacy comma format (`group:Path`Sub,i:id,…`)
    which TSM itself still imports — round-trips both directions.
  - Drag-drop: custom proxy pattern (OnMouseDown arms, >6px move arms
    the drag, OnUpdate resolves target via GetMouseFocus). OnClick fires
    BEFORE the drop-resolving OnUpdate — guard clicks on `ui.drag`, not
    just a timestamp.
- Hard rule: in-game actions are click-per-step only — one protected
  `C_AuctionHouse` call per hardware event. ToS boundary is documented
  in the design doc §8.
- Item targeting gesture is **Shift+click while the plan window is
  open** (`ItemInput.lua`). `HandleModifiedItemClick` is **REPLACED**
  (wrapped, original called through for unclaimed clicks) — the
  shared funnel Baganator, EllesmereUIBags, and Blizzard's handlers
  delegate to. Returning true is load-bearing: callers check it before
  native follow-through, so claimed clicks suppress Baganator's
  StackSplitFrame / Blizzard's split — a `hooksecurefunc` post-hook
  can't suppress, it runs after the dialog opens. Per-handler globals
  like `ContainerFrameItemButton_OnModifiedClick` don't reliably
  exist/fire on this client (Baganator replaces the bag buttons).
  `SetItemRef` is hooked separately for chat links (may not delegate
  to the funnel here). The IsShown gate keeps bare
  shift+click-for-linking from popping the planner.
- **In-game config → brain contract** (issues #15/#16, 2026-11-18;
  reworked per `WoWVault\Proposals\onboarding-ux-proposal.md`):
  onboarding is a multi-page wizard (`Onboarding.lua` `PAGES` —
  backend → api → import → app → options; CONNECT advances to api,
  SKIP also goes to api — the Blizzard feed is independent of the
  backend so solo players must still see it). Every config page
  stages a hex request in the SV (`backendReqs` `bm-`, `apiReqs`
  `api-` via `GM.StageApiReq`); the watcher's
  `process_backend_reqs`/`process_api_reqs` fold the newest into
  `feeds.json` (`api` block: client_id/secret/region/realms
  `{scope:0}`/poll 30m) and emit `backend.ack`/`api.ack` so the addon
  clears pending flags. `install.py` non-host path is register-only
  (no prompts — config is in-game); `--host` keeps the interactive
  server path + writes `backend-invite.txt` (durable URL+key share
  card beside the bat). **autostart is opt-in**: a bare `goblin_brain.py` run inside a WoW
  install just starts `watch self` and prints a one-line hint;
  `goblin_brain.py register` calls `install.py --register` (writes
  the per-user Startup bat only). `GM.EmitAge()` (secs since
  `GoblinMindDB.generated`) drives companion-app hints — >900s =
  silent. `GM.db.hideUnlearned` = spoiler-free crafting (RecipeRows
  skips unlearned rows); toggled on the OPTIONS page.
  **Emit surface for the wizard**: `GoblinMindDB.brain` = watcher
  absolute dir + bat path (the app page shows it in a selectable
  box — the addon can't resolve its own install dir);
  `backend.lastError`/`api.error` = last failed direction's err
  string (`_backend_health` records err on ok=False; `api_last`
  records poll ok/err in the watch loop) so a bad secret or dead
  host surfaces as "rejected"/"can't reach" instead of false
  "configured"; `backend.invite` = {url,key} emitted ONLY when
  `_local_server_secret` proves this machine hosts the server —
  the install secret must never ride the emit otherwise. BugReport
  `Collect()` must never include `GoblinMindDB.brain` (username in
  the path). `/goblin status` prints a queued-count line from
  `bugReports`+`backendReqs`+`apiReqs` lengths.
- **Sale-delta engine semantics** (2026-11-18, `delta_record`):
  disappeared lots are sale candidates ONLY after relist matching —
  per item, appeared lots in the new book cancel gone lots when
  they share a unit price (restack relist) or stack size (reprice
  relist); each new lot cancels at most one old. Cross-seller
  collisions suppress too (undercount > inflate). After matching,
  's'/'u' candidates priced >10x the item's MEDIAN listed unit (old
  snapshot, count-weighted) demote to 'i' — anchor walls cancelled
  and reposted under an identical fingerprint are invisible to
  matching and are the dominant fake-sale source (~30% of events
  on first live data). `book_t <= prev_t`
  snapshots are skipped (replay guard). Event shape is
  `[t, units, unit, gone, prev_item_lots, cls]` — e[4] is the item's
  TOTAL listed lots (not per-prefix) so `rsalep`'s denominator is
  honest; take `max(e[4])` across the window, never `sum`. cls:
  's' provable-time-left / 'i' inconclusive (excluded from stats) /
  'u' no-tl (counted). `delta_stats` also emits `veln` = event
  count — the confidence signal consumers need to judge vel.
  Regression coverage: `python brain\test_delta.py` (20 checks;
  stub api_state, synthetic lot snapshots).
- **Self-host backend auth** (2026-11-18): `_backend_token` falls
  back to `_local_server_secret` — a loopback `backend.url` with a
  `goblin_server.json` beside the script reuses its `install_secret`
  automatically. Self-hosters connect in-game with no key typing;
  remote servers still need the staged `key` field.
- **Full-scan stall fixes** (2026-11-18): the replicate poll gives
  up only on 20s of EMPTY buffer (40 polls) or a 4m absolute cap —
  never while the buffer still grows; `stable >= 8` (4s flat) marks
  stream end since this server trickles in bursts and 1s flat used
  to collect partial books. The Chunk watchdog (`Dog`) keeps
  rescheduling after a revive — an early `return` used to kill it,
  making a second stall permanent. Browse `b.tries` resets on every
  delivered page (three cumulative 4s pauses used to abort a
  healthy slow browse) and a hard stall now `FinishBrowse`s the
  partial book instead of discarding it.
- **Modified-click contract** (2026-11-18): any item row/icon
  handles modified clicks via `GM.ModifiedItemClick(id)` gated on
  `IsModifiedClick()` — NOT `IsShiftKeyDown()` (that silently drops
  ctrl+click dress-up and alt+click compare). Shared hooks:
  `W.ModifiedClick(row, idFn)` for rows with no own OnClick;
  dedicated icon-cover buttons (`detIconBtn`, `iconBtn`,
  `itP.iconBtn`, `m.hit`) carry their own gated OnClick since a
  child Button without one swallows the parent's handler.
  Intentional shift-only gates that stay: the qty-input box on
  vendoring buy buttons, `LinkHook`'s shift→search, `ItemInput`'s
  shift-capture, `Tooltip`'s shift-stack. Snipe/browse rows swallow
  ALL modified clicks unconditionally — a missed modifier must
  never fall through to a buy.
- **First-install/onboarding contract** (issues #5/#8, 2026-11-18):
  `Onboarding.MaybeShow` runs once per install off a persisted
  `GM.db.onboarded` flag — the in-game flow is the PRIMARY config
  path (install.py only registers the watcher + Blizzard API;
  `install.py --host` is the server-host path). Never gate the
  first-run prompt on `GoblinMindDB.backend` presence — the shipped
  Data.lua may not carry the block, which silently skipped
  onboarding for every fresh install.
  **Dismiss ≠ done** (2026-11-18): `obDone` is only set by the DONE
  button on the last page; every other hide (x / ESC / LATER)
  records `obDismissed`, and MaybeShow re-opens the wizard each
  login until DONE — configured/skipped/pending-req state does NOT
  suppress a dismissed wizard. `onboarded` still guards only the
  very first auto-show (crash-loop protection).
- **`/goblin bug` staging cadence**: FILE REPORT stages via
  `GM.StageReport` only — no forced reload (`GM.After(1.5, ReloadUI)`
  silently never fired on this client). The staged report rides the
  ~90s SV autosave to the watcher; the chat message tells the user
  to /reload if they want it sent now.
- **Recipe-acquisition data pipeline** (beta phase 1, 2026-11-18):
  `brain/import_recipe_db.py` streams the cmangos classic-db dump
  (`brain/data/classicdb.sql.gz` — gitignored, download once from
  cmangos/classic-db `Full_DB/`) → `brain/recipe_sources.json`
  (tracked, shipped via BRAIN_FILES) → `load_recipe_sources()`
  folds it into both emit paths as `GoblinMindDB.recipeSources`.
  Join graph: npc_trainer/_template, npc_vendor/_template,
  creature+reference loot, quest rewards → item_template class=9
  teach-spells (trigger is ON_USE=0 on cmangos, NOT 6); template
  ids resolve through creature_template Trainer/VendorTemplateId.
- **vmangos augmentation** (2026-11-19):
  `brain/import_vmangos_db.py` merges `brain/data/mangos.sqlite`
  (vmangos db-sqlite release — gitignored, download once) on top of
  the cmangos JSON; re-running enriches existing rows (dedupe by
  (kind,name) backfills missing zone/town/pos/req/cost/chance keys).
  Coverage 2,615→4,035 spells. Its joins differ: `skill_line_ability`
  (build=5875) covers the DBC-gated trainer spells cmangos lacks —
  learn_on_get_skill 0→"any <Prof> trainer" (generic, defers to named
  rows), 1→`auto` kind, 2=class spells (skipped). Learn-spell chain:
  item_template class=9 `spellid_N` → spell_template `effectN=36` /
  `effectTriggerSpellN` = craft spell. **Zone/town resolution** (the
  db has no creature→zone table): `creature` spawn (id..id5 columns)
  → `pos`; `taxi_nodes` (~105 rows, names like 'Stonard, Swamp of
  Sorrows' — the comma suffix IS the zone) → `zone` via nearest
  same-map node, `town` when <3000yd; `points_of_interest` (250
  subzone landmarks, NO map column — assigned by nearest spawn
  density) → `town` when <800yd, outranks taxi town; quest `zone`
  = `quest_template.ZoneOrSort` → `area_template.name` (exact, but
  only 24/136 quests have it). NPCs absent from spawns/templates get
  backfilled via a name→geo index (Kartosh case — his npc_trainer
  entry differs from his spawned entry). Uncomma'd taxi names
  ('Northshire Abbey', 'Moonglade') have no zone part → map_name
  fallback. Drops capped at top-6/spell by chance (87k raw → ~3k);
  imported `chance` is the emulator's static rate, not observed.
- **Centered single-line labels anchor, don't justify**
  (issue #9 follow-up, 2026-11-18): `SetAllPoints()` +
  `SetJustifyH("CENTER")` on a fontstring does NOT survive —
  `FixupFonts` re-runs `SetFont` on every fontstring at login
  (Core.lua) and on each window's first show (PlanQueue), and the
  justify doesn't persist through it on this client. Use
  `SetPoint("CENTER")` + `SetWordWrap(false)` instead — the
  `W.Btn`/`W.SwitchBtn` pattern; anchor-based centering is
  justify-independent. Applies to any single-line centered text.
- **Profession recipe pump** (`Crafting.lua` `ProfPump`, issue #7):
  recipes only enumerate under an OPEN tradeskill line on this
  client, so a fresh profile captures nothing until each prof is
  opened. PLAYER_LOGIN → 6s delay → for each `GetProfessionInfo`
  skillLine missing from `GoblinMindCrafting.recipes` (by prof NAME
  via `C.Prof`), `C_TradeSkillUI.OpenTradeSkill(line)` paced 1s,
  then `CloseTradeSkill`. `C._pumping` suppresses the
  `OnTradeSkillOpen` UI takeover so the window doesn't flash per
  line. Self-heals partial captures (new profession learned later
  pumps just that line).
- **Tooltip detail presets** (tooltip-ux R3, 2026-11-19): Simple /
  Trader / Everything live as fixed key→value maps in Tooltip.lua
  (`PRESET_SIMPLE`/`PRESET_TRADER`; Everything = every descriptor's
  richest non-"none" mode via `OnValue`). They write the SAME
  per-entry keys the grid toggles write — no second render path, no
  drift — and the control's shown state is derived:
  `TT.CurrentPreset()` compares every descriptor's current value
  (nil → registry `default`) against each map, so any hand-toggle
  reads "Custom". The "Tooltip detail" CycleBtn sits top-right of
  the TOOLTIP LINES panel; `S.Refresh` paints it and re-paints every
  grid row (`ui.ttRows` `ctl.paint`), so apply = instant grid
  update. Registry `default` fields now encode the SIMPLE set —
  fresh installs get the lean tooltip without a stored preset.
- **Tooltip typography (R4)**: side tip renders 11u — labels
  `GM.FONT` textDim, values `GM.FONT_MED` (weight separates value
  from label when colors collide), section heads `GM.FONT_BOLD`
  (=SemiBold) accent with +4u above, title 12u + 1px `outlineVar`
  rule, pitch 15. `LineW(text, font, size)` must be called with the
  SAME font+size the row renders at — it's the width oracle for
  both panel sizing and icon-mode clamping, so a typography change
  that doesn't update LineW calls silently clips. Rows re-anchor
  off accumulated `y` in PutLine (heading gaps make pitch
  non-uniform) — ClearAllPoints+SetPoint, not the creation anchor.
- **Tooltip settings grid (R7)**: `BuildTooltipRows` renders
  descriptors in REGISTRY order with visible `d.heading` group
  labels — never re-sort (the old alphabetical pass scattered
  related rows). Entries marked `hidden = true` in the registry
  stay registered for TSM import parity but draw no settings row
  (alt-realm ×4, `detailedMats`, `convert` — no-ops on this
  client). Each row's `gloss` shows on an invisible hover Button
  over the label (the only place glosses surface). Ledger `range`
  rows emit only when `TT.CurrentPreset() ~= "simple"` (R6).
- **Delta-engine pull rule** (2026-11-18, fifth layer): ≥3 distinct
  large lot shapes (qty ≥500/lot) vanishing in ONE window = a
  coordinated anchor pull, not N independent bulk buyers — demote
  the confident ones to 'i'. Same for ≥2 identical big lots inside
  one event (`e[3]>=2`). A singleton big lot stays 's' (a real bulk
  buy is possible). Retro-cleaned 23 events; the ammo-wall churn
  signature. Layer order: relist-match → tl window → off-market
  median → repeat fingerprint → coordinated pull.
- **Delta-engine repeat rule** (2026-11-18): a disappearance whose
  exact lot shape (qty-per-lot + unit price — qty recovered as
  `e[1]//e[3]`) already vanished in an earlier window demotes to
  `'i'`. Reappearance is proof of a repost — the ammo-wall pattern
  (post 9,928-stack, cancel, repost identical, cancel) double-counts
  without it. First occurrence keeps its class (could genuinely have
  sold); repeats demote. Side benefit: it dedups mesh+local records
  of the same physical disappearance. **veln↔vel pairing**: `veln`
  only emits when OUR vel won the TSM merge — feed-fresher merges
  that keep `regionSoldPerDay` must NOT carry our event count
  (TSM's number wearing our confidence badge — the 26M/day arrows
  bug). Retro-cleaned 285 repeat events in the installed store.
- **`_enc` string rule** (2026-11-18): emitted string VALUES must be
  escaped Lua literals — `\\`, `"`, `\n`, `\r`. Keys already were
  (`_enc_key`); values weren't until `brain.dir`'s `E:\Battle.net`
  shipped `invalid escape sequence` — strict lexers reject the whole
  Data.lua; lenient ones parse `\b`→0x08 and render mangled text
  (the empty onboarding path box). Any new emitted string field
  with user paths/URLs must round-trip through `_enc` untouched.
- **Gathering system** (`feature/gathering`): `Gather.lua` =
  data model (nodes/zones/journal/respawns, GPM route solver,
  riding-speed detect, saved routes); `GatherUI.lua` = window;
  `GatherMap.lua` = map pane (MapWise terrain or parchment);
  `GatherMinimap.lua` = minimap overlay engine; `GatherHUD.lua` =
  floating nearest-node HUD (pure view: full record walk only on a
  rescan trigger — DataV/continent/range/layer change or drift past
  half its slack — 10Hz paints re-measure the cached set; row click
  rides `G.PointAt`, `G.NavTarget`/`G.NavClear` expose the owned
  waypoint; keys `hud`/`hudRange`/`alphaHud` in `GoblinMindGather.mm`,
  `/goblin hud [yd]`). Harness:
  `python brain\test_gather.py` (139 checks; stub frames carry a
  Region surface — extend it when pane code calls new widget
  methods).
  - **`C_Map` projection returns TWO values** —
    `GetWorldPosFromMapPos`/`GetMapPosFromWorldPos` →
    `(uiMapID, position)`; the position is the SECOND return.
    Binding the first and indexing `.x` throws (index-number) —
    the "EK pane shows Kalimdor" bug. ALWAYS project via
    `GM.MapPos(worldID, n, w, mapID)` / `GM.WorldPos(mapID, x, y)`
    (Core.lua) — they bind the right return AND pcall the field
    reads (coords can be protected). Raw calls only when you
    need the uiMapID itself (GatherMap TerrainTiles calibration).
  - **Map-pane draw contract**: `SetData` wraps the draw in
    `xpcall` — `_drawing` (reentry guard) always resets; a
    failure stashes `pane._err` for the host to surface. Any
    exception inside a draw must never latch the flag — that
    freeze class produced stale-continent tiles.
  - **ScrollFrame = the only clip rect** for textures: overlay
    drawables that can bleed past a pane edge live on a scroll
    child. `SetMaskTexture` silently no-ops here — soft circles
    are vendored TGAs (`Media\disc.tga`, `ring.tga`) carrying
    their own alpha falloff.
  - **Minimap overlay axes** (GatherLite/HBD-Pins convention):
    `UnitPosition` → (north,west); north = +y screen, west = +x.
    `minimapZoom` cvar MATCHING `GetMinimapZoom()` = outdoor zoom
    table (mismatch = indoor — the check inverts easily).
  - **Forever custom items have no family entry** — itemID
    space ~249k (e.g., 249391 Pyrite, 249425 Bauxite). The loot
    window verdict can't require EVERY item to classify:
    unknowns ride the majority family (cloth/flesh still
    hard-veto), then `GM.Gathering.LearnCat` persists them to
    `GoblinMindGather.itemCats` so solo taps classify later.
    GatherLite import also learns families from the node's
    `type` tag. `ItemCat` order: static CAT_ID → learned →
    GetItemInfo subtype.
  - **MapWise terrain index** (`MapWiseAPI.TerrainIndex`):
    `maps[uiMapID] = {set, areaIx}` for ZONES only — continents
    (1414/1415) aren't keyed; resolve their set via the map's
    world instance (`GetWorldPosFromMapPos` wid: 0→"Azeroth"(EK),
    1→"Kalimdor") then `boxes[set][0]`, hardcoded ids as last
    fallback. Sets: `"Azeroth"`=EK, `"Kalimdor"`, `"2991"`;
    `files[set]["mapCC_RR"]` = WDT tile fileID on a 533.33yd
    grid, `valid[set]["CxR"]` = real-tile mask.
  - **Main-map overlays attach to `WorldMapFrame:GetCanvas()`**,
    not the frame itself: MapWise's "WoW map" view IS the native
    WorldMapFrame hosting MapWise's terrain layer at
    `canvas:GetFrameLevel()+2` — textures on the bare frame (or
    raw canvas) render UNDER it, invisibly. `GatherMap.M.Refresh`
    parents a dedicated host frame and re-levels it EVERY refresh
    above the TOPMOST canvas child (walk `canvas:GetChildren()`,
    exclude the host itself) — MapWise re-levels its terrain,
    Reveal-fog, and explored-tile frames dynamically past ~510, so
    chasing `ForeverAtlasTerrainLayer` by name loses the race:
    explored zones painted detail tiles over our icons while
    parchment showed them (the "inverse zones" bug). Do not go
    back to a named-layer or fixed-offset level.
    Continent/world mapIDs (`IsWorldy`: 947 or parent==947) get
    per-zone count discs projected through `GM.MapPos` — never
    child-zone geometry at continent scale.
  - **One place, several mapIDs**: Forever resolves the same spot
    to different mapIDs (a Riverglades beach reporting as Tanaris).
    Records store their own `map` frame; `x,y` is ONLY valid when
    `p.map == displayMap` — surfaces must iterate every record
    list and projection-filter (`MapXY(p, display)`: x,y same-map
    fast path → `n,w` project → `WorldPos` hop for foreign x,y),
    never `db.nodes[map]`/`G.ZoneList(map)` key-reads. Continent
    marks roll up by `M.MapUnder` = ancestor directly under the
    display map, then `M.ZoneMarks(display, rows)` (shared world
    map + pane) — one mark per zone slot, medal top-3 GPM.
  - **Solve cache/stream**: `G.SolveRoute` is a TSP — cached by
    `SolveKey` (map|kind|dataV|speedIx|contIx|respawn), 120s TTL.
    `dataV` bumps on record mutation (MergeNode/UpdateYield/
    coalesce/import wipe/ClearData); `SetTarget` deliberately
    doesn't (no solved row reads db.target). `Leaderboard` uses
    non-blocking `SolveCached` — misses queue a 1-job/frame pump,
    `G.OnRouteSolved` cbs repaint (4/s throttle + on drain);
    2-opt shares a 200ms per-solve deadline (degrades to NN).
  - **Kind registry**: one `G.RegisterKind` def drives casts,
    item-family verdicts (corpse/tailKill/keepArm), GatherLite
    import cats, node-vs-area, colors/labels, layer toggles, and
    route gating. `G.KindDefs[id].cats` feeds icon picks
    (`ProduceItem` = family item by drop hits — a vein icons as
    its ore, not a 1% gem; `StaticProduce` covers unlooted
    imports via Gathering.nodes).
- **GoblinUI layout: `"fill"` is a constraint, not a size**
  (Layout.lua:330 crash, 2026-11-25): `u:Adopt(frame, opts)` and
  `u:Canvas(parent, opts)` forward `opts.width/height` VERBATIM into
  the node's natural-size measure — `u:Adopt(host, {height="fill"})`
  reports a measured `"fill"` and `math.max(0, m)` crashes in
  arrange. `"fill"`/`"auto"`/numbers belong in the SECOND arg —
  `parent:Add(node, {height="fill"})`; Adopt/Canvas opts take only
  numeric measure hints. `u:Leaf(parent, opts)` ignores
  width/height entirely (measure-only via `opts.measure`). Leaf
  measure returns are now coerced (`tonumber(x) or 0`) so misuse
  degrades to 0-size instead of crashing — but don't rely on it.
- Not yet registered on the Codebase Map (project started 2026-11-11,
  post-closure).
