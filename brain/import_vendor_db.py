#!/usr/bin/env python3
"""Import vendor stock data from the vmangos world db into
vendor_inf.json — the set of item ids any vendor sells in UNLIMITED
quantity (npc_vendor(_template).maxcount = 0).

A reset needs a supply ceiling; an item a merchant restocks forever
has none — the client's reset qualification gates on this table.
Items sold only with maxcount > 0 are limited stock and stay
legitimate opportunities (a scarce vendor window is exactly what a
reset exploits).

    [ 159, 2512, 2515, ... ]  — sorted list of item ids

Filters: end-of-vanilla content window is not applied to vendor
tables — stock limits don't version the way loot does; every
unconditioned infinite row counts.

Usage: python import_vendor_db.py [mangos.sqlite] [vendor_inf.json]
       defaults: brain/data/mangos.sqlite -> brain/vendor_inf.json
"""
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = sys.argv[1] if len(sys.argv) > 1 else str(HERE / "data" / "mangos.sqlite")
OUT = sys.argv[2] if len(sys.argv) > 2 else str(HERE / "vendor_inf.json")

con = sqlite3.connect(SRC)
rows = con.execute(
    "select distinct item from npc_vendor where maxcount = 0"
    " and condition_id = 0"
    " union select distinct item from npc_vendor_template"
    " where maxcount = 0 and condition_id = 0").fetchall()
out = sorted(int(r[0]) for r in rows if r[0])
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(out, fh, separators=(",", ":"))
print(f"{len(out)} infinite-supply items -> {OUT}")
