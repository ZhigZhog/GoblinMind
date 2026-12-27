# GoblinMind

A standalone auction-house intelligence addon for **World of Warcraft:
Forever** (interface `16001`). Price model, execution planner, player
buy-order boards, crafting planner + profit-seeking level solver,
ledger, gathering routes + map overlays, group/operation system,
market terminal, buyout ladder, reset planner, neutral-market mule
routing, session takeovers —
TSM-styled dark UI with higher-contrast secondary and error text,
**no TSM required**.

**1.2.0 — Gallywix** — see [GitHub Releases](https://github.com/ZhigZhog/GoblinMind/releases)
for downloads and the [changelog](CHANGELOG.md) for what's new.
See the [roadmap](ROADMAP.md) for what's next.
Expect rough edges; see [Bug reports](#bug-reports) for reporting options.

## Requirements

- World of Warcraft: Forever client (1.60.x, interface `16001`)
- Python 3 on PATH — only for the optional **brain watcher**, which
  builds the modeled price and history database from SavedVariables
  and connects to optional external feeds. Live quotes update from
  auction scans and peer observations even without the watcher.

## Install

1. Extract the zip into `Interface/AddOns/` so it contains three sibling
   folders: `GoblinMind/`, `GoblinMind_Data/`, and `GoblinUI/`.
2. Enable all three addons at the character select screen.
3. On first login the guide walks through **backend** (CONNECT or SKIP
   both advance; LATER closes the guide), **Blizzard API** (optional
   credentials from develop.battle.net), **import**, **companion app**,
   and **options** (including spoiler-free crafting). Click DONE to
   finish, or replay the guide with `/goblin onboard`.
4. Open the auction house. GoblinMind attempts a full scan when your
   local book is missing or more than a day old. Use **FULL SCAN** in
   the AH window to request one yourself.
5. **Optional:** run `python Interface/AddOns/GoblinMind/brain/goblin_brain.py`
   and leave it running, or double-click the installed script if
   Python is associated with `.py` files. Autostart is opt-in:
   `python goblin_brain.py register` (or `install.py` bare) writes
   the Windows Startup entry — a bare run never touches it — and
   `python install.py --remove` removes the Startup entries.
   Use the in-game guide to configure optional feeds.
   `/reload` or log out to flush SavedVariables for the watcher, then
   reload after it writes the updated database to see it in-game.

Missing prices show `—` / `?`. The shipped database has a starter
snapshot for **CAMWOWUS1Realm5PvE-Alliance**. Live books are stored per
realm and faction; if the emitted database lacks your scope, it can
fall back to the starter data until a scoped snapshot is available.

To extend GoblinMind with a separate WoW addon, see the
[companion-addon guide and public API](docs/companion-addons.md).

## How prices work

Your own AH scans build a local **book** (min-buyout, supply, your own
cheapest listing) in SavedVariables. The brain watcher merges every
character's book and ledger into `GoblinMindDB` (`GoblinMind_Data`) and
builds price history and sale-velocity estimates. It can also fold in
the crowdsourced backend, Blizzard API feed, and TradeSkillMaster
AppHelper data if present. In-game, the emitted database supplies
modeled values; fresher local book or mesh observations can replace
observed min buyout and supply. Live quotes keep item variants distinct
where variant observations are available. Tooltips and stat lines
identify the source of those observations.

### Trained price and demand models

Since **1.0.0-rc3** the shipped brain carries a trained model set
(`brain/ml_models.json`), trained on real book history and sale
events. **1.1.0 ships Gallywix v5**, whose snapshot features count
real calendar days instead of raw scan counts — the model stays
accurate when a data feed suddenly starts reporting more often:

- **Value model** — a small neural net predicts where each item's
  price moves from its book features (momentum, supply, spread,
  listing cadence) and ships self-calibrating prediction intervals.
  If the artifact is missing or stale, the watcher falls back to the
  heuristic prices it replaced.
- **Demand model** — a per-item sale-velocity posterior updated from
  observed sales; honestly flat on items with no sale history yet.
- **Reset scoring + solver** — the reset planner prices each sweep
  with modeled expected value (demand sell-through over the hold
  window, discounted by undercut rate, net of cuts and deposits) and
  sequences opportunities into a plan bounded by your gold on hand,
  your risk-budget setting, and open-position exposure.

Is it a real model or a dressed-up heuristic? `brain/ml/proof.md`
(shipped in the zip) records the verification battery run on the
shipped artifact — ten objective checks, all passing:

- **It predicts better than the rules it replaced.** On price
  history the model never saw, its typical error is less than half
  the heuristic's (median error 3,942 vs 9,197 copper).
- **It wins where it matters.** Most price "changes" are tiny
  relists nobody can forecast — jitter under the auction house's
  5% cut. On moves bigger than that — the ones worth acting on —
  it beats "predict nothing changes" by ~7% and the heuristic
  by ~12%.
- **Its confidence bands are honest.** The "the price lands here
  80% of the time" range actually contains ~78% of real moves —
  and 99% of all readings.
- **It really reads its inputs.** Scrambling each input family
  makes predictions worse — by up to ~5% for the most important
  one.
- **The demand model learns from your sales.** Its per-item
  velocity estimate moves with observed sales and beats guessing
  the realm-average rate by ~37% on items it never saw.

The training toolkit lives in the repository (`brain/ml/`); the
release ships the trained weights plus the proof and report.
Retrain on your own history with `python brain/goblin_brain.py
ml-train --data <dir>` (needs `numpy`; `torch` optional for the
reference backend) and re-verify with
`python brain/ml/proof.py <data-dir>` (plain Python).

## Using GoblinMind

### Targeting an item

A few ways to set the planner's **target item**:

- `/goblin <link>` — shift-click a link into chat, or enter a numeric ID
  (for example, `/goblin 4238`)
- `/goblin plan` — uses the last item shown in a tooltip
- **Drag-and-drop** an item onto the plan window's target slot
- **Shift-click** an item while the plan window is open (bags, mail,
  anywhere item clicks work) — keeps its normal Blizzard meaning
  (chat links, stack splits) and also becomes the plan's target
- Click an item in a surface that supports targeting, such as a listing
  in the AH window's MINE tab

### Plan window (`/goblin`)

The command center. Top: target item + price/volume chart + market
stats (min buyout, market estimate, supply, velocity, provenance).
Below: the generated **plan** — buy cheap asks under your threshold,
post your stock at the target price, cancel undercut listings.
**EXECUTE advances the plan one step at a time.** Protected auction
actions require a hardware click; some steps are reminders or batch
actions where the client supports them. The HOME tab is the dashboard:
profitable crafts, restock candidates, undercut auctions, and account
balance at a glance.

### Shopping and your auctions

In the AH window, **SHOP** offers grouped ask books with unit and lot
prices, saved searches, and filters. Submitting a name search switches
back to SHOP even if you're on MINE or MARKET. Buy out individual lots,
or choose a quantity and confirm the quote where commodity buying is
supported.
**MINE** shows listings and active bids, with rebidding and undercut
checks. **POST SCAN** and **CANCEL SCAN** build operation-driven plans.
The scope label next to those buttons shows **All items** or the number
of groups selected under GROUPS. **SHOPPING SCAN** in the GROUPS menu
requires a selection; **FULL SCAN** isn't limited by that selection.

The main window's **SHOPPING** tab (**SHOP** in compact navigation),
or `/goblin shop`, opens a separate window with SHOP and CRAFT modes
and a Sniper shortcut. CRAFT uses captured profession recipes even
when the Auction House is closed. In SHOP, SCAN becomes available when
the AH is open and there's a target item in PLAN. `/goblin market`
still opens Shopping as a legacy alias. `/goblin auctions` opens My
Auctions, including a BAGS page to preview posting decisions and choose
which items POST SCAN should consider. My Auctions distinguishes live
listings from a saved snapshot and shows when it was last refreshed.

### Market terminal (MARKET tab in the AH window)

A trading-desk page for the targeted item: **price chart** (I-beam
candles over book history, fair-price marker, min-buyout bounds),
**depth chart** of the live ask ladder with your own market point,
and a **numbers grid** — velocity, spread, supply, sale stats. An
**intel pane** pools manipulation signals across scans: bait walls,
step-chains, one-seller dominance — and the same flags feed the
posting/undercut engine, which looks for a real ask to price against
instead of chasing flagged bait. **AUTO** refreshes the selected item
while the page is visible. A detachable **ticker tape** watchlist strip
(stock-strip sized, move/lock/dim/click-through in settings)
follows prices away from the AH. Use `/goblin ticker add <link or id>`
to pin an item.

The MARKET plan panel shows **Over budget −… · Confirm** when a step
would exceed its budget envelope and is waiting for your override.
Pending commodity quotes take precedence; an Ask Book quote is
confirmed in the Ask Book.

### Second market — the neutral AH (`/goblin xscan`)

Forever's goblin auction houses run a separate market with a 15%
cut. GoblinMind treats it as a second opinion everywhere: tooltips
and the market terminal show the neutral market's own prices, and
the plan chart draws its history as a faint second line.
**X-SCAN** ranks the items whose faction-vs-neutral spread beats
the margin and trip floors — routes flagged as manufactured
(laundering-suspect) prices are filtered out. Clicking a route
builds a real mule plan — buy here, post there — and the executor
warns when the house you're standing in isn't the one the route
needs. Below level 40 the goblin houses are out of reach, so a
registered 40+ alt opens a mail leg instead: the plan mails the
stock to the alt with a note to finish the post on that side. One
toggle in settings switches the whole side off.

### Buyout ladder (`/goblin ladder <price> [qty]`)

With the AH open, target an item in PLAN and run, for example,
`/goblin ladder 12g50s 40` to scan it and queue up to 40 units with a
ceiling of 12g50s per unit. Or shift-click **BUY** on a live row in the
MARKET Ask Book to use that row's unit price as the ceiling without
setting a quantity cap. The ladder starts with the cheapest eligible
asks, skips your own and bid-only lots, and is limited by available
gold and bag space. Non-commodity listings are bought as whole lots;
commodities require a quote confirmation, and quotes with an average
unit price over the ceiling are rejected. Execute the buy and
mail-collection steps yourself. Unlike a reset, a ladder doesn't
relist the stock or track a position.

### Reset planner (`/goblin reset`, with the AH open)

The panel at the bottom of the AH window looks for stackable markets
where clearing asks below a modeled price anchor passes sale-rate,
exposure, and profit checks, including fees and deposits. It needs an
emitted reset signal from the current watcher. Queue the buy-and-relist
steps, track the position, and choose whether to defend or unwind. The
dock opens automatically when opportunities or tracked positions exist;
otherwise use **EXPAND** or **COLLAPSE** to show or hide the details.

### Buy-order boards + the open shop (`/goblin writs`)

One WRITS window — **STOREFRONT** for goods and your own shop,
**SHOPS / MY WRITS** for services.

**Standing buy orders** for anything — including items you don't
own. Post a unit price and total quantity on a realm board;
crafters reserve part or all of it and mail their fill **C.O.D.**
Partial fills, delivery windows, partial or full cancel, and
per-crafter reliability ratings are built in. The storefront
spine groups your catalogue, cycles BUY/CRAFT/SELL/PREPAID
intents per item, and posts terms in one push. **BATCH** on a
group header applies one intent to the whole group: BUY/PREPAID
ask for confirmation first, CRAFT/SELL wait for **PUBLISH**.

**The open shop** — crafters publish curated **rosters** on
boards (such as enchants and lockpicks — services a buy
order can't express); customers send point-to-point **writs**:
`open → quoted → agreed → shipped → done`, with price
negotiation, meet-and-confirm for service trades, prepaid-mats
handshake, and a real **mail channel** — non-GM crafters get a
tagged letter that GM recipients parse back into a live writ.
The SHOPS tab also turns trade-channel yells into browsable
offers — enchanter barks parse into per-offer shop rows with
profession filter chips.

Shared boards need a reachable tracker. If you can't reach it
directly, orders can **relay peer-to-peer over the mesh** through
an install that can. Live board updates use a dedicated channel
(`goblinwritx`, separate from market diffs on `goblinmindx`).

### Sniper (`/goblin snip`)

Scan for AH deals ranked by percentage of market. GOLD, BID, and SOON
filter for affordable, biddable, and soon-expiring lots. A row click
selects the hit; right-click targets the item in PLAN. Use the row's
**Buy** or **Bid +1c** button to check the live listing before committing
with another click. A commodity purchase also has a quote-confirm step.
**Bid +1c** offers one copper above the current bid, or the minimum bid
if nobody has bid yet; it doesn't buy the lot outright. Enable AUTO to
refresh while the Sniper window is open.

### Crafting planner (`/goblin crafts`)

Replaces the professions frame. Left: professions + custom categories.
Middle: recipe list with profit, craftable count, and queue controls —
including **unlearned recipes within your level range** (grayed, with
acquisition info in the detail pane — trainer/vendor/drop/quest
sources with named NPCs, towns and zones; they can't be queued directly).
Settings can hide unlearned recipes. **CRAFTABLE ONLY** and **CAN LEARN**
are mutually exclusive; **HAS SKILL UP** can be combined with either.
**Clear filters** resets the search and filter toggles.
If no recipes have been captured, open a profession window to capture them.
Right: detail — material locations across bags/bank/mail/gbank/AH/alts,
full cost vs effective cost (mats you already own), profit vs buying
the mats. QUEUE builds a stock plan; the plan executes through the
tradeskill session with click-per-step crafts.

**Preview leveling plan** shows a profit-seeking path from your current
skill to the rank cap using material costs, output values, and modeled
skill-up odds. In the queue pane, review recipe quantities and skill
ranges, estimated cost, revenue and profit, and material shortfalls for
the full path. The preview marks steps that need unlearned recipes and
can suggest a better schematic and where to find it. **Add craftable
steps** queues learned recipes at exact quantities without stacking
the same plan on a repeat run. Then **Build execution plan** lays out the
steps in recipe order: fetch mats → buy → collect mail → craft →
**post the output**, with training reminders where needed.

### Gathering (`/goblin gather`)

Node and farm tracking that learns as you play. Herb, mine, and fish
nodes record as exact spawn points — fishing schools come pre-seeded
from 1,436 static spawn records, so catches near a school mint a
named node at the school's position (for example, Oily Blackmouth
School) instead of anonymous open water. Killing mobs builds
**farm zones** with observed drop rates, kill rates, and expected value per hour
(sustained GPM — spawn capacity and respawn bounds included, not just
raw yield). The leaderboard ranks camps by real money rate; click a
row to inspect, double-click to plant a waypoint.

For routeable spawns such as herbs, veins, and fish schools, **BUILD**
solves a loop for the selected zone and starts it immediately — an
in-world **marker** (pulse ring +
distance readout) chases you stop to stop, advancing as you arrive.
Routes save and load per zone and stay within the zone they were
recorded in. The map pane inside the window shows real
terrain (MapWise when installed, parchment + explored tiles
otherwise); world map and minimap overlays show node pins, camp
blobs, and the route loop, each on its own opacity channel in
settings. Shift-click or right-click a gathering leaderboard row
to share its map pin in chat. Double-click a route to start or stop it,
or double-click a farm camp to place a waypoint. Recipients can click the link to place
a waypoint; GoblinMind users also learn shared gathering spots.
`/goblin hud [yards]` toggles the nearby-node HUD or sets its range.
`/goblin gatherimport` pulls in GatherLite data.

### Groups & operations (`/goblin groups`, `/goblin ops`)

TSM-style group trees. Groups contain items; **operations** (auctioning,
shopping, destroying, warehousing, crafting, mailing, vendoring) attach
to groups and inherit down the tree — everything ungrouped falls under
Base Group with the Default ops. Bulk post scans skip protected groups;
other sell/post plan steps can ask for confirmation. Default protected
groups include crafting tools and adventuring supplies. Group strings can
be imported and exported; the importer also brings across supported TSM
groups, operations, custom sources, and shopping searches.
`/goblin price <item> <expr>` tests a price expression such as
`min(dbmarket, 120% crafting)`; use `/goblin price set <name> <expr>`
to create a reusable source.

### Ledger (`/goblin ledger`)

The **double-entry** journal tracks auction and merchant activity,
including bid escrow, listing deposits, and auction receivables before
payment arrives by mail. Named budget accounts show income and outflow
over time. The wealth chart includes gold, posted value, bought stock
held at cost, receivables, and deposits. The accounts pane shows combined
gold across your characters. `/goblin ledger N`
dumps the last N raw transactions to chat.

### Destroying (`/goblin destroy`)

Compares the better of a vendor quote and estimated disenchant value
against the market estimate and group threshold. Where available, TSM's
`destroy` price can supplement the built-in disenchant estimate.
SCAN → PLAN queues merchant sells and reminders to disenchant manually.

### Warehousing (`/goblin warehouse`)

Needs the bank frame open. Moves items between bags and bank to satisfy
each group's warehousing op (`keepQty`, `moveTo`) — emits one move
step per click into the plan queue.

### Task list (`/goblin tasks`)

Floating tracker for current work, including undercuts, outbids,
Sniper hits, reset alerts, the active plan, waiting mail, and crafts.
Each actionable row links to the relevant window.

### Session takeovers

GoblinMind surfaces attach to the merchant, mail, bank, guild bank, AH,
and professions frames — each with a BLIZZARD UI button to flip back.
Vendor buy/sell with a blacklist (`/goblin vendor blacklist <item>`),
OPEN ALL mail with COD protection, permission-aware bank/gbank
transfers, posting/cancelling with unit/lot prices and undercut checks.

### Tooltips

- **Items** — market estimate, min-buyout, supply, velocity, vendor
  price, disenchant drops with per-drop prices and EV, provenance
  labels. Side-tip or embedded mode in settings.
- **Gathering nodes** — mining/herb nodes show the drop table with AH
  prices, gem probabilities, and expected node value.
- **Fishing pools/schools** — catch table and zone-scaled values.
- **Skinnable corpses** — level-banded leather yields and family
  specials.
- **Item drop sources** — ranked sources from observed loot windows,
  with static data for sources that haven't been observed. The optional
  backend adds crowdsourced observations.

## The backend (optional)

The crowdsource server pools uploads from every opted-in install into
a realm book — fresher prices, longer history, cross-character and
cross-install coverage. `/goblin backend` opens the onboarding dialog
(server URL, callsign, key if the host uses one); CONNECT stages a
request through SavedVariables. The running watcher applies it after
the next flush; reload after it emits to see the update in-game.
`/goblin status` prints feed health, install count, both mesh
channels, board/peer state, and last upload/pull. Self-host:
`python install.py --host` from the installed brain folder on Windows,
then share the printed URL and install key with your players. The host
setup opens inbound TCP 8765 through Windows Firewall and may prompt
for elevation. `--host --open` allows registration without a shared key.
The watcher can also start a co-located server if its configured
loopback URL refuses the connection and the server script is beside it.
Local auctions, planning and market beacons don't require a backend;
shared board writes can relay through a peer with tracker access.

## Command reference

`/goblinmind` and `/goblin` both work (`/gm` is shadowed on some setups).

| Command | Opens / does |
|---|---|
| `/goblin` | toggle the plan window; the minimap button opens HOME |
| `/goblin <link\|id>` | target an item |
| `/goblin plan` | plan from the last item shown in a tooltip |
| `/goblin dash` / `home` / `budget` | dashboard home |
| `/goblin shop` (`/goblin market` still works) | Shopping window |
| `/goblin writs` / `orders` / `writ` | buy-order boards and open shop |
| `/goblin board <name>` | request to join a named board |
| `/goblin snip` | sniper |
| `/goblin ladder <price> [qty]` | scan the planner's target and queue a buyout up to a unit-price ceiling |
| `/goblin reset` | AH window with the reset planner |
| `/goblin autoscan [on\|off]` | toggle or set automatic book refresh while the AH is open |
| `/goblin crafts` | crafting planner |
| `/goblin xscan` / `arb` | cross-market spread list + mule routes |
| `/goblin gather` / `farm` | gathering leaderboard + route controls |
| `/goblin hud [yards]` / `gatherhud [yards]` | toggle the nearby-node HUD or set its range |
| `/goblin gatherimport` / `glimport` | import GatherLite node data |
| `/goblin groups` | group tree |
| `/goblin ops` / `operations` | operations |
| `/goblin ledger` / `overview` | accounts, charts, history |
| `/goblin ledger N` | last N raw transactions in chat |
| `/goblin auctions` / `myauctions` | my auctions |
| `/goblin destroy` | destroying candidates |
| `/goblin warehouse` | warehousing scan (bank open) |
| `/goblin tasks` | task list float |
| `/goblin bank` / `gbank` / `mail` / `vendor` / `ah` | session surfaces |
| `/goblin vendor blacklist <item>` | toggle vendoring blacklist |
| `/goblin price <item> <expr>` | evaluate an expression for an item without saving it |
| `/goblin price set <name> <expr>` / `price unset <name>` | save or remove a named custom source |
| `/goblin inv <item>` | inventory breakdown for an item |
| `/goblin backend` | backend onboarding / reconfigure |
| `/goblin api` | Blizzard API setup |
| `/goblin options` | onboarding options page |
| `/goblin onboard` | replay the first-run onboarding wizard |
| `/goblin import` | addon-settings import screen (TSM etc.) |
| `/goblin status` | feed, backend, and mesh health |
| `/goblin meshprobe [reset]` | live mesh counters: beacons, node trickle, presence, relay round trips |
| `/goblin perf` | 8s diagnostic sample (counters, frame walk) |
| `/goblin sett` | settings, profile import/export, bug reports |
| `/goblin ticker [on\|off]` / `tape [on\|off]` | toggle or set the watchlist strip |
| `/goblin bug` | bug report window |
| `/goblin minimap` | toggle the minimap button |
| `/goblin help` | list registered commands, including diagnostic commands |

## Bug reports

Settings → BUG REPORT (or `/goblin bug`) opens the report window —
diagnostics block + screenshot shortcut. FILE REPORT stages the report
in SavedVariables. After a flush, the running watcher can file it in
the **GitHub issue tracker** if Git has a github.com credential with
permission to file issues. The addon clears it after it reads the
watcher's acknowledgment. Without those credentials, report the issue
in the [CurseForge comments](https://www.curseforge.com/wow/addons/goblinmind/comments).

## Rules of the road

- **Protected auction actions require clicks** — scans can run
  automatically while the AH is open. GoblinMind doesn't buy, bid, post,
  or cancel unattended.
- **Live books are scoped by realm and faction** — the emitted database
  prefers a matching scope and can fall back to its primary snapshot.
- **Honest-nil** — no fabricated prices; fields stay `—`/`?` until real
  data exists.

## For hackers

```
addons/GoblinMind/        the in-game addon (Lua)
addons/GoblinMind_Data/   generated price database addon (Data.lua is emitted)
addons/GoblinUI/          shared UI toolkit (required)
brain/goblin_brain.py     SV watcher + book emitter + bug filer + backend client
brain/value_model.py      trained-model inference (value/demand) + solver.py plan
brain/goblin_server.py    crowdsource backend (optional, self-hostable)
brain/install.py          watcher/server Startup registration + --host setup
brain/ml/                 training toolkit: dataset, features, models, train,
                          backtest, proof — ships for local retraining
scripts/                  deploy helpers (sync-addons.bat, package-release.py)
AGENTS.md                 project conventions + client quirks
```

Watcher: `python brain\goblin_brain.py watch forever -v --feed book`
(feeds defined in `brain\feeds.json`; `watch self` inside an install).
See `AGENTS.md` for the client quirks list — no `SetBackdrop`, secret
strings under taint, non-retail price-field semantics, hard per-script
CPU budget (all render-path helpers are memoized — see
`GM.BucketCache`/`GM.BucketMemo`), and more.
