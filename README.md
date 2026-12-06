# GoblinMind

A standalone auction-house intelligence addon for **World of Warcraft:
Forever** (interface `16001`). Price model, execution planner, player
buy-order boards, crafting planner + profit-seeking level solver,
ledger, gathering routes + map overlays, group/operation system,
market terminal, session takeovers — TSM-styled dark UI, **no TSM required**.

**0.4.0-beta** — see [GitHub Releases](https://github.com/ZhigZhog/GoblinMind/releases)
for downloads and the [changelog](CHANGELOG.md) for what's new.
See the [roadmap](ROADMAP.md) for what's next.
Expect rough edges; bug reports file themselves to the issue
tracker (see Bug reports).

## Requirements

- World of Warcraft: Forever client (1.60.x, interface `16001`)
- Python 3.x on PATH — only for the companion **brain watcher**, which
  turns your SavedVariables into the emitted price DB and connects the
  optional crowdsource backend. The addon runs without it, but prices
  stay frozen at whatever shipped in the zip until the watcher emits.

## Install

1. Extract the zip into `Interface/AddOns/` so it contains three sibling
   folders: `GoblinMind/`, `GoblinMind_Data/`, and `GoblinUI/`.
2. Enable all three addons at the character select screen.
3. **Start the brain** — double-click
   `Interface/AddOns/GoblinMind/brain/goblin_brain.py` once while
   you play (needs Python 3.x). On first run it self-registers to
   start with Windows, then keeps prices and bug reports moving on
   its own — **zero prompts, zero configuration**. Everything
   configurable (backend, Blizzard API, scopes) is staged by the
   in-game wizard and the watcher folds it into `feeds.json` itself.
   Point it at a backend on the same PC and it starts the server for
   you, too.
   - `python install.py` does the same registration
     non-interactively; `--remove` undoes it.
   - To **host** the shared backend on your machine, run
     `python install.py --host` (starts `goblin_server.py` now and
     opens TCP 8765 through Windows Firewall — one UAC prompt), then
     hand players the URL + install key it prints.
4. `/reload` (or relog). First login walks the onboarding wizard:
   **backend** (CONNECT → next page; SKIP → import; LATER re-asks —
   re-open with `/goblin backend`), **Blizzard API** (free creds from
   develop.battle.net — re-open with `/goblin api`), **import**
   (TSM and similar — per-row IMPORT; `/goblin import`), **app**
   (the watcher folder + status — copy it if it isn't running),
   **options** (spoiler-free crafting toggle; `/goblin options`).
   Closing the wizard before the last page re-opens it next login —
   DONE on the final page is the only way out.
5. Open the auction house once and hit **FULL SCAN** in the GoblinMind
   AH surface — that builds the first price book. The watcher folds it
   into the emitted DB on the next SavedVariables flush (`/reload`).

Until the first scan lands, price fields show `—` / `?` — that's
normal. The shipped `GoblinMind_Data` carries a starter book for
**CAMWOWUS1Realm5PvE-Alliance**; other scopes build their own book —
books are stored per realm+faction and never mix.

## How prices work

Your own AH scans build a local **book** (min-buyout, supply, your own
cheapest listing) in SavedVariables. The brain watcher merges every
character's book + ledger into `GoblinMindDB` (`GoblinMind_Data`), adds
long-term price history and velocity, and — if you opted in — folds in
the **crowdsourced backend book** (other installs' uploads, newest
wins) and the Blizzard API feed. In-game, every price read goes through
one merged entry per item: live book when fresh, backend/mesh data when
fresher, emitted DB as the floor. Provenance tags (`book`/`mesh`/emit)
drive the source labels on tooltips and stat lines.

## Using GoblinMind

### Targeting an item

Almost every surface works off a **target item**. Five ways to set one:

- `/goblin <link>` — shift-click a link into chat, or `/goblin 4238`,
  `/goblin i:4238`, `/goblin [Kingsblood]`
- `/goblin plan` — uses whatever item you're currently hovering
- **Drag-and-drop** an item onto the plan window's target slot
- **Shift-click** an item while the plan window is open (bags, mail,
  anywhere item clicks work) — keeps its normal Blizzard meaning
  (chat links, stack splits) and also becomes the plan's target
- Click a row anywhere in GoblinMind (Shopping hits, Ledger rows,
  Crafting list) — plain click targets that item

### Plan window (`/goblin`)

The command center. Top: target item + price/volume chart + market
stats (min buyout, market estimate, supply, velocity, provenance).
Below: the generated **plan** — buy cheap asks under your threshold,
post your stock at the target price, cancel undercut listings.
**EXECUTE performs exactly one action per click** — buy the cheapest
hit, post one stack, cancel one listing. Nothing is automated; that's
a ToS boundary held on purpose. The HOME tab on this window is the
dashboard: profitable crafts, restock candidates, undercut auctions,
and account balance at a glance.

### Market (`/goblin market` or `/goblin shop`)

Two pages. **SHOP** — per-item ask books: pick an item, see every
listed stack sorted by unit price, buy with one click per stack
(commodity multi-quantity where the AH supports it). **MY AUCTIONS** —
your active listings with undercut flags (sorted undercut-first), plus
a BAGS page that previews the post decision for every bag item using
the shared book — no scan needed. POST SCAN walks checked items.

### Market terminal (MARKET tab in the AH window)

A trading-desk page for the targeted item: **price chart** (I-beam
candles over book history, fair-price marker, min-buyout bounds),
**depth chart** of the live ask ladder with your own market point,
and a **numbers grid** — velocity, spread, supply, sale stats. An
**intel pane** pools manipulation signals across scans: bait walls,
step-chains, one-seller dominance — and the same flags feed the
posting/undercut engine so plans never undercut a bait step into
the wall trap. **AUTO** runs an item-scoped market scan on a
visible cadence. A detachable **ticker tape** watchlist strip
(stock-strip sized, move/lock/dim/click-through in settings)
follows prices on whatever you're watching.

### Buy-order boards + the open shop (`/goblin writs`)

One CRAFT window — **ORDERS / FIND ITEM / SEARCH** for goods,
**SHOPS / MY WRITS** for services.

**Standing buy orders** for anything — including items you don't
own. Post a unit price and total quantity on a realm board;
crafters reserve part or all of it and mail their fill **C.O.D.**
Partial fills, delivery windows, partial or full cancel, and
per-crafter reliability ratings are built in. The storefront
spine groups your catalogue, cycles BUY/CRAFT/SELL/PREPAID
intents per item, and posts terms in one push.

**The open shop** — crafters publish curated **rosters** on
boards (enchants, lockpicks, portal scrolls — services a buy
order can't express); customers send point-to-point **writs**:
`open → quoted → agreed → shipped → done`, with price
negotiation, meet-and-confirm for service trades, prepaid-mats
handshake, and a real **mail channel** — non-GM crafters get a
tagged letter that GM recipients parse back into a live writ.
The SHOPS tab also turns trade-channel yells into browsable
offers — enchanter barks parse into per-offer shop rows with
profession filter chips.

Boards live on the server when you're connected — and keep
working when you're not: orders **relay peer-to-peer over the
mesh** through installs that can reach it, and live board
updates stream from a nearby peer over a second dedicated
channel (`goblinwritx`, separate from market diffs so heavy
boards never starve your prices).

### Sniper (`/goblin snipe`)

One-click AH-tail snapshots. Hits are ranked by %-of-market; click a
hit to open its ask book in Shopping, buy per click. Designed for
fast in-and-out camping without a continuous scan running.

### Crafting planner (`/goblin crafts`)

Replaces the professions frame. Left: professions + custom categories.
Middle: recipe list with profit, craftable count, and queue controls —
including **unlearned recipes within your level range** (grayed, with
acquisition info in the detail pane — trainer/vendor/drop/quest
sources with named NPCs, towns and zones; they can never be queued).
Right: detail — material locations across bags/bank/mail/gbank/AH/alts,
full cost vs effective cost (mats you already own), profit vs buying
the mats. QUEUE builds a stock plan; the plan executes through the
tradeskill session with click-per-step crafts.

**LEVEL PLAN** (the ▲ PLAN button on a profession) solves the
profit-seeking path from your current skill to the rank cap — a
per-level argmax over every recipe you know, priced against live
mat costs, output values, and the real skill-up chance curve
(orange/yellow/green). Unlearned recipes are gap-fill: when a
world schematic would materially beat your known path (1.5× bar),
the totals line names it and where it comes from — trainer, vendor,
or drop source. QUEUE PLAN writes exact quantities (re-runnable,
never stacking), and EMIT produces the full economic loop per
recipe in crafting order: fetch mats → buy → collect mail →
craft → **post the output** → next recipe, with TRAIN errands
positioned where the path needs a new schematic.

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

**BUILD** solves the most profitable loop in the scoped zone and
starts running it immediately — an in-world **marker** (pulse ring +
distance readout) chases you stop to stop, advancing as you arrive.
Routes save and load per zone and stay within the zone they were
recorded in. The map pane inside the window shows real
terrain (MapWise when installed, parchment + explored tiles
otherwise); world map and minimap overlays show node pins, camp
blobs, and the route loop, each on its own opacity channel in
settings. Shift-click or right-click a gathering leaderboard row
to share its map pin in chat. Recipients can click the link to place
a waypoint; GoblinMind users also learn shared gathering spots.
`/goblin gatherimport` pulls in GatherLite data.

### Groups & operations (`/goblin groups`, `/goblin ops`)

TSM-style group trees. Groups contain items; **operations** (auctioning,
shopping, destroying, warehousing, crafting, mailing, vendoring) attach
to groups and inherit down the tree — everything ungrouped falls under
Base Group with the Default ops. Protected groups warn before
selling/posting their contents. TSM4 import/export strings supported.
`/goblin price <item> <expr>` sets a per-item custom price source —
TSM-compatible expressions like `min(dbmarket, 120% crafting)`.

### Ledger (`/goblin ledger`)

Every buy/sell/cancel GoblinMind performs is recorded **double-entry**,
per character and per account — including a receivable account for
auctions sold but not yet paid, and mail-invoice records when the
payment lands. The accounts pane shows combined gold across all your
characters (crest + class colors); the wealth chart tracks gold on
hand plus the value of everything listed; the journal view is a
columnar transaction history. `/goblin ledger N`
dumps the last N raw transactions to chat.

### Destroying (`/goblin destroy`)

Ranks bag items worth destroying instead of vendoring — disenchant EV
computed from the bracket drop tables times live mat prices, minus
market value. SCAN → PLAN pushes the picks into the plan queue.
Forever has no milling/prospecting, so herbs/ores only ever compare
disenchant vs vendor.

### Warehousing (`/goblin warehouse`)

Needs the bank frame open. Moves items between bags and bank to satisfy
each group's warehousing op (`keepQty`, `moveTo`) — emits one move
step per click into the plan queue.

### Task list (`/goblin tasks`)

Floating tracker — restock items, craft reminders, plan leftovers.
Survives reloads per character.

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

## The backend (optional)

The crowdsource server pools uploads from every opted-in install into
a realm book — fresher prices, longer history, cross-character and
cross-install coverage. `/goblin backend` opens the onboarding dialog
(server URL, callsign, key if the host uses one); CONNECT stages a
request through SavedVariables and the watcher applies it — no restart.
`/goblin status` prints feed health, install count, both mesh
channels, board/peer state, and last upload/pull. Self-host:
`install.py --host` on the server machine, then hand the printed
URL + key to your installs. Everything works without the backend —
your own scans and the mesh are sufficient; even writ boards relay
over the mesh when the backend is unreachable.

## Command reference

`/goblinmind` and `/goblin` both work (`/gm` is shadowed on some setups).

| Command | Opens / does |
|---|---|
| `/goblin` | plan window (also the minimap button) |
| `/goblin <link\|i:id\|[name]\|id>` | target an item |
| `/goblin plan` | plan from the hovered item |
| `/goblin dash` / `home` / `budget` | dashboard home |
| `/goblin market` / `shop` | shopping + my auctions |
| `/goblin writs` / `orders` | buy-order boards + your orders |
| `/goblin snipe` | sniper |
| `/goblin crafts` | crafting planner |
| `/goblin gather` / `farm` | gathering leaderboard + route controls |
| `/goblin gatherimport` / `glimport` | import GatherLite node data |
| `/goblin groups` | group tree |
| `/goblin ops` | operations |
| `/goblin ledger` | accounts, charts, history |
| `/goblin ledger N` | last N raw transactions in chat |
| `/goblin auctions` / `myauctions` | my auctions |
| `/goblin destroy` | destroying candidates |
| `/goblin warehouse` | warehousing scan (bank open) |
| `/goblin tasks` | task list float |
| `/goblin bank` / `gbank` / `mail` / `vendor` / `ah` | session surfaces |
| `/goblin vendor blacklist <item>` | toggle vendoring blacklist |
| `/goblin price <item> <expr>` | per-item custom price source |
| `/goblin inv <item>` | inventory breakdown for an item |
| `/goblin backend` | backend onboarding / reconfigure |
| `/goblin onboard` | replay the first-run onboarding wizard |
| `/goblin import` | addon-settings import screen (TSM etc.) |
| `/goblin status` | feed, backend, and mesh health |
| `/goblin meshprobe [reset]` | live mesh counters: beacons, node trickle, presence, relay round trips |
| `/goblin perf` | 8s diagnostic sample (counters, frame walk) |
| `/goblin settings` / `options` | profiles, import/export, bug reports |
| `/goblin bug` | bug report window |
| `/goblin minimap` | toggle the minimap button |

## Bug reports

Settings → BUG REPORT (or `/goblin bug`) opens the report window —
diagnostics block + screenshot shortcut. FILE REPORT stages the report
in SavedVariables; the watcher files it to the **GitHub issue
tracker** on the next flush and the addon clears it once filed.

## Rules of the road

- **Click-per-step only** — every protected Blizzard API call is bound
  to a hardware click. No automation, no afk loops.
- **Books are per realm+faction** — another scope's data never leaks
  into your prices.
- **Honest-nil** — no fabricated prices; fields stay `—`/`?` until real
  data exists.

## For hackers

```
addons/GoblinMind/        the in-game addon (Lua)
addons/GoblinMind_Data/   generated price database addon (Data.lua is emitted)
addons/GoblinUI/          shared UI toolkit (required)
brain/goblin_brain.py     SV watcher + book emitter + bug filer + backend client
brain/goblin_server.py    crowdsource backend (optional, self-hostable)
brain/install.py          watcher/server Startup registration + --host setup
scripts/                  deploy helpers (sync-addons.bat, package-release.py)
AGENTS.md                 project conventions + client quirks
```

Watcher: `python brain\goblin_brain.py watch forever -v --feed book`
(feeds defined in `brain\feeds.json`; `watch self` inside an install).
See `AGENTS.md` for the client quirks list — no `SetBackdrop`, secret
strings under taint, non-retail price-field semantics, hard per-script
CPU budget (all render-path helpers are memoized — see
`GM.BucketCache`/`GM.BucketMemo`), and more.
