#!/usr/bin/env python3
"""extract-lkeys.py — rebuild GoblinMind's enUS locale table.

Scans every addon lua file for literals that reach the localizer:
  - L("x") / LT("x") / GM.L("x") / (GM.L or id)("x") calls
  - string args to the LT()-backed widget helpers (Btn, ActionBtn,
    MkBtn, Segment, EditBox, ColPanel, TitledPanel, ListPanel and
    the per-file local Panel wrappers — the title is always a
    string arg)
  - title=/hint=/label= option literals (Window, ItemSlot,
    PopupMenu entries)
  - {"key","LABEL"} / {"LABEL","key"} def-pairs: one pure-lowercase
    element marks the key, the other is taken as the label

Rewrites the RegisterLocale("GoblinMind", "enUS") block in
addons/GoblinMind/GoblinUIHost.lua from scratch, sorted
case-insensitively — extraction is the source of truth, so junk from
older runs self-heals. Filters drop code identifiers (camelCase,
SCREAMING_SNAKE, %format tokens, fragments with parens or ..),
style names, and colour-coded strings.

Run after adding UI strings:  python scripts\\extract-lkeys.py
Anything still missed prints "GoblinUI unregistered L key" in game —
add it here or register it by hand.
"""

import re
import glob
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "addons" / "GoblinMind"
HOST = ADDON / "Core" / "GoblinUIHost.lua"

# style/color names that legitimately appear inside helper calls —
# they are GM.Panel fills and GM.RGB keys, not display text
STYLE_WORDS = {
    "contHigh", "contLow", "contLowest", "contMedium", "contHighest",
    "accent", "outlineVar", "outline", "secondary", "textDim", "text",
    "warn", "pos", "err",
    # WoW API vocabulary swept in from code nested inside helper
    # args — anchors, draw layers, widget classes, layout keywords,
    # lua keywords. Never display text.
    "TOP", "TOPLEFT", "TOPRIGHT", "BOTTOM", "BOTTOMLEFT",
    "BOTTOMRIGHT", "LEFT", "RIGHT", "CENTER",
    "BACKGROUND", "BORDER", "ARTWORK", "OVERLAY", "HIGHLIGHT",
    "Frame", "Button", "EditBox", "Slider", "CheckButton",
    "FontString", "Texture", "ScrollFrame", "StatusBar", "Cooldown",
    "Model", "GameTooltip",
    "fill", "fit", "wrap", "auto", "grow",
    "function", "local", "return", "end", "self", "true", "false",
    "nil", "and", "or", "not",
    # URL fragments and pure-format strings
    "https://", "http://",
}

HELPER_RE = re.compile(
    r'(?:^|[^\w_])'
    r'(?:Btn|ActionBtn|MkBtn|Segment|ColPanel|TitledPanel|ListPanel|'
    r'Panel|FilterToggle|EditBox|HintEdit|MkEdit|PageTabs|VTabs|'
    r'MoneyEdit|Chrome)\s*\('
)


def helper_args(src):
    """Yield the arg-list text of every widget-helper call.

    A regex arg capture ([^)]*) truncates at the first ')' — which
    kills any title that CONTAINS parens ("REVENUE — RESALE
    (BUY→SELL MARGIN)" was silently unregistered for exactly this).
    Scan char-by-char instead: track quote state so parens inside
    string literals don't count, and stop at depth 0.
    """
    for m in HELPER_RE.finditer(src):
        i = m.end()
        depth, j, q = 1, i, None
        while j < len(src) and depth:
            c = src[j]
            if q:
                if c == "\\":
                    j += 1
                elif c == q:
                    q = None
            elif c == '"' or c == "'":
                q = c
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            j += 1
        yield src[i:j - 1]
DIRECT_L = re.compile(r'(?:\bL|\bLT|GM\.L)\s*\(\s*"((?:[^"\\]|\\.)*)"')
OR_LIT = re.compile(r'\bend\)\s*\(\s*"((?:[^"\\]|\\.)*)"')
KV_OPT = re.compile(r'(?:title|hint|label)\s*=\s*"((?:[^"\\]|\\.)*)"')
TUNING_GROUP = re.compile(r'\bgroup\s*=\s*"((?:[^"\\]|\\.)*)"')
PAIR = re.compile(r'\{\s*"((?:[^"\\]|\\.)*)",\s*"((?:[^"\\]|\\.)*)"')
TAB_SPEC = re.compile(r'\{\s*"([a-z]+)",\s*"[A-Z][^"]*",\s*\d+\s*\}')
OPT_TAB = re.compile(r'\btab\s*=\s*\{\s*key\s*=\s*"([a-z]+)"')
ANY_LIT = re.compile(r'"((?:[^"\\]|\\.)*)"')
LOWKEY = re.compile(r'^[a-z]+$')

# code smells — never display text:
#   \.\.\s*\w   concat fragment ("foo" .. bar)
#   [\w]+\.[\w]+ dotted identifier (table.concat, GM.Foo) — note the
#               real-hint form "id…" never has word chars BOTH sides
#   _           identifier/event names (AUCTION_HOUSE_SHOW, commits_filled)
#   %[a-zA-Z%]  format tokens (%s, %d, %MKT) — a bare trailing % is fine
CODE = re.compile(r'\.\.\s*\w|[\w]+\.[\w]+|_|%[a-zA-Z%]')
# one-token mixed-case identifiers: matsOnly, qtyTotal, IsNPCCrafting
CAMEL = re.compile(r'^[A-Za-z]*(?:[a-z][A-Z]|[A-Z][a-z]+[A-Z])\w*$')


def plausible(s, direct=False):
    # direct = the literal is an actual L()/title= call arg, so %fmt
    # tokens are real display templates — the lkeys gate requires
    # them registered. Helper-arg/pair sweeps still drop them: a %
    # string in a widget arg is format() boilerplate, not a label.
    return (
        len(s) > 1
        and re.search(r'[a-zA-Z]', s)
        and '|' not in s
        and '\\' not in s
        and (direct or not CODE.search(s))
        and s not in STYLE_WORDS
        and not s.startswith(")")  # concat fragment, not a label
        and not re.fullmatch(r'[\d.,:%/\-+ ]+', s)
        and not (' ' not in s and CAMEL.match(s))
    )


def package_dirs():
    """Return sorted package names (top-level addon folders with module.lua)."""
    return sorted(
        p.parent.name for p in ADDON.glob("*/module.lua")
    )


LOCALE_BLOCK_RE = re.compile(
    r'(\tlocale\s*=\s*\{\n)(.*?)(\n\t\},?)', re.S
)
CORE_ENUS_RE = re.compile(
    r'(local CORE_ENUS = \{\n)(.*?)(\n\})', re.S
)


def strip_locale_tables(src):
    """Remove generated locale tables before scanning so runs are idempotent."""
    src = CORE_ENUS_RE.sub("", src)
    src = LOCALE_BLOCK_RE.sub("", src)
    return src


def collect_by_bucket():
    pkgs = set(package_dirs())
    by_key = {}  # key -> set of buckets ("Core" or package name)
    for path in sorted(ADDON.rglob("*.lua")):
        rel = path.relative_to(ADDON)
        if "Libs" in rel.parts:
            continue
        bucket = rel.parts[0] if len(rel.parts) > 1 and rel.parts[0] in pkgs else "Core"
        src = strip_locale_tables(path.read_text(encoding="utf-8"))
        keys = set()
        direct = set()
        for rx in (DIRECT_L, OR_LIT, KV_OPT):
            direct.update(m.group(1) for m in rx.finditer(src))
        if path.name == "module.lua":
            direct.update(m.group(1) for m in TUNING_GROUP.finditer(src))
        for m in PAIR.finditer(src):
            a, b = m.groups()
            if LOWKEY.match(a) and re.search(r'[A-Z]', b):
                keys.add(b)
            elif LOWKEY.match(b) and re.search(r'[A-Z]', a):
                keys.add(a)
        for rx in (TAB_SPEC, OPT_TAB):
            keys.update(m.group(1) for m in rx.finditer(src))
        for args in helper_args(src):
            keys.update(x.group(1) for x in ANY_LIT.finditer(args))
        found = ({k for k in keys if plausible(k)}
                 | {k for k in direct if plausible(k, direct=True)})
        for k in found:
            by_key.setdefault(k, set()).add(bucket)

    buckets = {"Core": []}
    for p in sorted(pkgs):
        buckets[p] = []
    for k, owners in by_key.items():
        if len(owners) == 1:
            owner = next(iter(owners))
            buckets[owner].append(k)
        else:
            buckets["Core"].append(k)
    for b in buckets:
        buckets[b].sort(key=lambda k: (k.lower(), k))
    return buckets


def format_entries(keys, indent):
    esc = lambda k: k.replace('\\', '\\\\').replace('"', '\\"')
    return ''.join(f'{indent}["{esc(k)}"] = "{esc(k)}",\n' for k in keys)


def write_package_locale(pkg, keys):
    mod = ADDON / pkg / "module.lua"
    src = mod.read_text(encoding="utf-8")
    m = LOCALE_BLOCK_RE.search(src)
    if keys:
        body = format_entries(keys, "\t\t")
        block = f"\tlocale = {{\n{body}\t}},"
        if m:
            new_src = src[:m.start()] + block + src[m.end():]
        else:
            idx = src.rfind("\n})")
            if idx == -1:
                sys.exit(f"GM.Module.Register closing '}})' not found in {mod}")
            new_src = src[:idx] + "\n" + block + src[idx:]
    else:
        if m:
            new_src = src[:m.start()] + src[m.end():].lstrip("\n")
        else:
            new_src = src
    if new_src != src:
        mod.write_text(new_src, encoding="utf-8")


def main():
    buckets = collect_by_bucket()
    core_keys = buckets["Core"]
    src = HOST.read_text(encoding="utf-8")
    m = CORE_ENUS_RE.search(src)
    if not m:
        sys.exit("CORE_ENUS block not found in GoblinUIHost.lua")
    old = set(re.findall(r'\t\["([^"]+)"\]', m.group(2)))
    body = format_entries(core_keys, "\t")
    HOST.write_text(src[:m.start(2)] + body + src[m.end(2):], encoding="utf-8")

    total = len(core_keys)
    for pkg in package_dirs():
        pkeys = buckets[pkg]
        total += len(pkeys)
        write_package_locale(pkg, pkeys)

    all_new = {k for ks in buckets.values() for k in ks}
    print(f"{total} keys total — Core: {len(core_keys)}, "
          + ", ".join(f"{p}: {len(buckets[p])}" for p in package_dirs()))
    if len(all_new - old) or len(old - all_new):
        print(f"  vs previous Core table: +{len(all_new - old)} / -{len(old - all_new)}")


if __name__ == "__main__":
    main()
