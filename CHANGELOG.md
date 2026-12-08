# GoblinMind changelog

## 1.0.0-rc3 — 2026-12-08

### Trained price and demand models

- The emitted database prices items with a **trained value model** —
  a small neural net that learns where each item's price moves from
  its own book history, with self-calibrating prediction intervals.
  Missing or stale model data falls back to the heuristic prices from
  earlier releases.
- A **demand model** keeps a per-item sale-velocity posterior updated
  from observed sale events — honestly flat on items with no sales
  yet.
- The reset planner prices each sweep with **modeled expected value**:
  demand sell-through over the hold window, discounted by the item's
  own undercut rate, net of cut and deposit fees, shown in the dock.
- Reset opportunities arrive **pre-ranked by a portfolio solver** — a
  plan bounded by your gold on hand, your risk-budget setting, and
  your open-position exposure, badged `#1`, `#2`, … in the dock.
- The watcher keeps **14 days of full-resolution book history plus 90
  days of daily medians** — the longer tail is what the models train
  on — and records confirmed sales in a dedicated event log the demand
  model reads.
- The `brain/ml/` training toolkit ships in the release so you can
  verify the model yourself. `ml/proof.md` records the battery run on
  the shipped weights: held-out median error ~6x lower than the old
  heuristic (1,544 vs 9,471), ~16% better than predict-nothing-moves
  on the labels that actually moved, and the 80% prediction band
  covering ~80% of moved labels on replay. Retrain on your own history
  with `python brain/goblin_brain.py ml-train --data <dir>` (needs
  numpy + torch) and re-verify with `python brain/ml/proof.py <dir>`.

### Interface

- The whole interface moved onto the shared GoblinUI widget layer —
  panels, list rows, buttons, edit boxes, menus, selectors,
  checkboxes, popovers, progress bars, and chart labels now come from
  one toolkit, so controls stay consistent everywhere. Layouts are
  unchanged.
- Onboarding, import, and diagnostics windows use the same window
  chrome as the rest of the UI.
- The vendor window keeps its filter selection and hover ink on the
  right buttons.
- Shopping and sibling lists clamp their scroll bounds — no more
  scrolling past the end.

### Data and backend

- The price watcher folds empty-realm book scopes into the canonical
  realm scope and resolves market aliases across every known scope,
  so books from oddly-named realms no longer fragment the history.
- Sale events are a first-class feed, per-sale ledger rows are
  exposed for model training, and the reset planner excludes items
  vendors sell in unlimited quantities.
- Release databases are built through the canonical watcher emit —
  no more stale or unrelated-market rows in shipped price data, and
  the packager rejects a build whose data source is being rewritten
  mid-package.

### Fixes

- Nine bug fixes across the emit path: a demand-training holdout
  leak, a numeric overflow on degenerate model weights, the private
  plan budget leaking into release data, variant-item fingerprint
  parsing in reset scoring, and type guards for malformed
  book-history rows and settings values.
- Model calibration tolerates multi-day gaps in book history (for
  example after days offline) instead of starving.
- Book history is culled only after the daily rollup is safely saved,
  and lot checkpoints survive a failed sale-log write.

## 1.0.0-rc2 — 2026-12-07

### Auctions and market resets

- The release includes unlimited merchant stock data, so the reset planner can rule out items vendors sell in unlimited quantities even if you haven't visited those vendors. (#154)

### Interface

- Fix missing-label warnings for the Gathering HUD's range buttons and some banking, crafting, and operations controls. (#157)

## 1.0.0-rc1 — 2026-12-07

### Auctions and market resets

- Spot potential resets using GoblinMind's own price history, current asks, and sales data rather than TSM's reset verdict. (#122)
- Plan a market reset with `/goblin reset`: review opportunities against your budget and profit floor, then buy and relist one click at a time. Track sales and choose whether to defend or unwind. (#123)
- Run resets directly in the Auction House. Sweeps fit your bag space, skipped buys release reserved gold, and aborting clears queued buys and cancels all tracked listings. (#124)
- Aborting still records a buy you already confirmed. Rescans require an open Auction House and unblock relisting when cheaper stock is gone. (#125)
- Refresh the reset panel without repeated item lookups or looking up names for rows you can't see. (#126)
- Keep fresh reset opportunities through `/reload`, show why candidates didn't qualify, and warn at login if your price data lacks reset signals. The price watcher keeps the last good data and recovers from stale locks. (#128)
- Hide expired or below-margin reset opportunities and prevent their buys. An unrelated Linux process no longer blocks the price watcher from starting. (#129)
- Confirm or cancel commodity purchases in the Market Ask Book, with the quoted total shown before you commit. The embedded Market Plan also refreshes when its quote arrives. (#134)
- Buy out an ask ladder without starting a reset: shift-click **BUY** in the Market Ask Book, or run `/goblin ladder <price> [qty]`, to buy the cheapest lots up to your price and quantity limits, within your gold and bag space. (#138)
- Sniper rows have separate **Buy** and **Bid +1c** buttons. Clicking the row only selects it. (#141)
- See whether **POST SCAN** and **CANCEL SCAN** cover all items or selected groups before you run them. (#143)
- The Auction House **GROUPS** tooltip now explains that **SHOPPING SCAN** needs at least one checked group. With none checked, **POST SCAN** and **CANCEL SCAN** still scan all items. (#148)
- See how much a buy exceeds its budget in the Market plan before confirming the override. (#144)
- The Reset panel collapses when empty, Shopping explains why **SCAN** is unavailable, and My Auctions keeps a steady height and shows when its data was refreshed. (#145)

### Tradeskill leveling and crafting

- Count owned materials only once across crafting batches, buy the true shortfall, and collect mail after the purchase that sends it. (#113)
- Keep crafted-output posting steps open until all stacks are listed, skipping bound copies. (#114)
- Keep a one-off bulk sale from making slow-selling recipes look more profitable in **LEVEL PLAN**. (#116)
- Set leveling-plan auction prices when you click to post, using current prices and your posting rules without undercutting your own auctions. (#117)
- **Craftable Only** and **Can Learn** no longer cancel each other out. Clear filters in one click and see when no recipes match. (#140)
- Preview skipped recipes and missing materials before adding craftable steps. Clearer button labels distinguish previewing, adding steps, and building the execution plan. (#142)

### Gathering, fishing, and loot

- Use `/goblin hud` to see the nearest known gathering spots, with distance and direction. Click a spot to navigate without interrupting an active route. (#120)
- Correct fishing-school and floating-wreckage labels from what you catch at that spot. (#118)
- Record loot from later corpses while a group roll is pending, count won items once, and keep quest items out of the ledger. (#115)

### Writs, orders, and sharing

- Use **PLAN** on the board to queue a craft without claiming the order. Use **UPDATE** to change price or quantity on a live order without canceling claims or changing their agreed price. (#131)
- Use `/goblin meshprobe` to check whether gathering shares and writ-board messages are getting through. (#121)
- Fix shared gathering spots, peer discovery, board updates, and writ mail being misread by the game client. (#130)
- Accept remote-board sign-in replies only from the player contacted for registration, and resume pending registrations after `/reload`. (#132)
- Accept writ replies only from the other player on the writ, distinguishing same-first-name characters when both surnames are known. (#133)

### Interface

- The main-window **Market** tab is now **Shopping**, separate from the Auction House's **Market**. Compact tabs show full names on hover, and submitting an Auction House search opens **Shop**. (#137)
- Secondary labels and errors are easier to read against dark panels and buttons. (#139)

## 0.4.0-beta — 2026-12-01

### Tradeskill leveling and fishing

- **LEVEL PLAN** finds a profit-seeking path from your current skill to the rank cap using material costs, output prices, and skill-up chances. It prioritizes known recipes and calls out worthwhile schematics and where to learn them.
- **QUEUE PLAN** sets exact quantities, so rerunning a plan does not add duplicate work. **EMIT** lays out each recipe's fetch, buy, collect-mail, craft, and post steps in order, with training reminders where needed.
- **Fishing schools** start with 1,436 known spawn points. Nearby catches record a named school instead of open water, and opening loot containers from your bags no longer plants false chest nodes.

### Gathering

- Share map pins in chat and learn shared gathering spots by clicking them. Map overlays handle busy zones more smoothly, and route planning accounts for transport legs where applicable. (#28, #32, #77)
- Saved gathering routes load only in their recorded zone. (#111)

### Auctions, prices, and data

- Keep item variants distinct in Market, shared books, and mesh prices. Preserve auction scan rows even with missing expiry estimates, expire stale books, and avoid treating repriced or relisted lots as sales. (#34, #35, #42, #44–46, #52, #54, #73, #80)
- Sniper ranks alerts after filtering, keeps counts stable, and bids on the selected lot without accidentally buying it out. Buyout plans skip bid-only lots, and the ledger records escrow only for accepted bids. (#43, #47–51)
- The watcher catches SavedVariables writes during pulls. Shared drop stats include all accounts in a scope and only mark uploads received when the server stored them. (#36, #40, #56, #61–62)
- Posting tooltips keep available prices when one is missing, Simple tooltips show the Shift hint, and Shops and Destroying use more reliable reagent and vendor quotes. (#90–91, #93, #102)

### Crafting and trade

- Preserve surplus from subcrafts for later recipes, look beyond missing Auction House material quotes, send vendor-only reagents to merchants, and keep the crafter attached to chat profession links. (#53, #57, #59, #99)
- Keep open writs visible past completed history, release expired request slots and filled-order claims, preserve prepaid materials in board listings, and keep partial cancellations partial even after a hold expires. (#75, #85, #89, #100, #105)
- Fix custom shop offers and show the actual number of FIND ITEM matches. (#38, #97)

### Inventory, groups, and ledger

- Keep combined gold and wealth samples attributed to the right character and retain auction receivables until payment arrives. Budget envelopes preserve balances on rename, reject duplicate names, and display the correct class. (#65, #70, #101, #106–108)
- Count identical owned auctions correctly, avoid logging buyback-list evictions as purchases, and record full quantities for stacked merchant sales. (#66–67, #83)
- Wait for vendor purchases to land before advancing, sell only approved quantities, respect late blacklist changes, include eligible junk, and show Repair when quoted. Group mailing leaves unrelated drafts alone; warehousing and guild bank transfers respect quantities and available slots, and guild bank tabs show their icons. (#63–64, #81–82, #84, #86, #88, #92, #94, #96)
- Keep imported TSM operation bindings valid and fix group rename, delete, catalogue counts, and variant export behavior. The Catalogue and History agree on Base Group scope, and price history for removed items expires. Gold inputs preserve typed zero and reject negative amounts. (#29, #55, #68, #72, #74, #78–79, #87, #109)

### Performance

- Spread full auction scan completion and price-history snapshots across frames. Reduce repeated work in the watcher, pricing and tooltip lookups, inventory counts, wealth sampling, and recipe planning. Closed views no longer do unnecessary repaint or item lookup work. (#30–31, #33, #37, #39–40, #58, #60, #69, #71, #76, #95, #103)
