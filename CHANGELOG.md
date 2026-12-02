# GoblinMind changelog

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
