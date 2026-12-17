#!/usr/bin/env python3
"""GoblinMind emit eval — build-eval-style harness.

Each case in brain/eval/cases/*.json describes a production-shaped
fixture (SavedVariables books, optional AppData/api books/history)
plus rubric checks against the emitted GoblinMindDB. The runner
executes a real `cmd_book` emit per case in an isolated tree, parses
Data.lua through lupa, scores the checks, and diffs against
baseline.json.

    python brain/eval/run_eval.py                 # score + baseline diff
    python brain/eval/run_eval.py --case own-post # one case, verbose
    python brain/eval/run_eval.py --update-baseline
    python brain/eval/run_eval.py --require-green # any failure exits 1

Model note: fixture trees carry no ml_models.json, so the value-model
overlay never fires — scores are deterministic. ML-path cases must
assert with `band` checks, not `eq`.
"""
import argparse
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
BRAIN = EVAL_DIR.parent
sys.path.insert(0, str(BRAIN))

import graders  # noqa: E402


def to_lua(v):
    """Python value -> Lua literal."""
    if v is None:
        return 'nil'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, (list, tuple)):
        return '{' + ','.join(to_lua(x) for x in v) + '}'
    if isinstance(v, dict):
        parts = []
        for k, x in v.items():
            if isinstance(k, str) and k.isidentifier():
                parts.append(f'{k}={to_lua(x)}')
            elif isinstance(k, str):
                parts.append(f'["{k}"]={to_lua(x)}')
            else:
                parts.append(f'[{k}]={to_lua(x)}')
        return '{' + ','.join(parts) + '}'
    raise TypeError(f'unhandled fixture value {v!r}')


def _resolve_times(obj, started):
    """Offsets ({\"t\": -60}) resolve to started+offset; t_abs keys are
    absolute seconds that replace the sibling 't' value."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == 't_abs':
                out['t'] = int(v)
            elif k in ('t', 'downloadTime', 'mtime') and isinstance(v, (int, float)):
                out[k] = started + int(v)
            else:
                out[k] = _resolve_times(v, started)
        return out
    if isinstance(obj, list):
        return [_resolve_times(x, started) for x in obj]
    return obj


def _resolve_records(series, started):
    """{scope: {iid: [[t_off, ...], ...]}} -> absolute-second records."""
    out = {}
    for scope, items in series.items():
        out[scope] = {
            iid: [[rec[0] + started] + rec[1:] for rec in recs]
            for iid, recs in items.items()
        }
    return out


def build_case(case, started):
    root = Path(tempfile.mkdtemp(prefix='gmeval-'))
    brain = root / 'brain'
    brain.mkdir()
    wow = root / 'wow'

    spec = _resolve_times(case, started)

    # one SV per account dir — cmd_book globs WTF/Account/*/SavedVariables
    accounts = spec.get('accounts') or {'1': spec.get('books', {})}
    sv = None
    for acct, books in accounts.items():
        s = (wow / 'WTF' / 'Account' / str(acct) / 'SavedVariables'
             / 'GoblinMind.lua')
        s.parent.mkdir(parents=True)
        s.write_text('GoblinMindSettings = {books=' + to_lua(books) + '}',
                     encoding='utf-8')
        sv = sv or s

    appdata = None
    if spec.get('appdata'):
        a = spec['appdata']
        appdata = (wow / 'Interface' / 'AddOns'
                   / 'TradeSkillMaster_AppHelper' / 'AppData.lua')
        appdata.parent.mkdir(parents=True)
        rows = ','.join(to_lua(r) for r in a['data'])
        appdata.write_text(
            'select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY",'
            f'"{a["scope"]}",'
            '[[return {'
            f'downloadTime={a.get("downloadTime", started - 60)},'
            f'fields={to_lua(a.get("fields", []))},'
            f'data={{{rows}}}}}]])\n')
        st = time.time() - 120
        os.utime(appdata, (st, st))

    if spec.get('api_books'):
        (brain / 'api_book.json').write_text(
            json.dumps({'books': spec['api_books']}))
    # history/sales record tuples lead with a t offset that resolves
    # against started like the named-time keys do
    if spec.get('history'):
        (brain / 'book_history.json').write_text(
            json.dumps(_resolve_records(spec['history'], started)))
    if spec.get('sales'):
        (brain / 'sale_events.json').write_text(
            json.dumps(_resolve_records(spec['sales'], started)))
    (brain / 'api_state.json').write_text(
        '{"backend":{"up":{"ok":false,"err":"eval"}}}')

    return root, brain, wow, sv, appdata


def run_case(case, verbose=False):
    started = int(time.time())
    root, brain, wow, sv, appdata = build_case(case, started)

    import goblin_brain as gb
    gb = importlib.reload(gb)
    gb.FEEDS_PATH = str(brain / 'feeds.json')
    gb.API_BOOK_PATH = str(brain / 'api_book.json')
    gb.API_STATE_PATH = str(brain / 'api_state.json')
    gb.HIST_PATH = str(brain / 'book_history.json')
    gb.HIST_DAILY_PATH = str(brain / 'book_daily.json')
    gb.SALES_PATH = str(brain / 'sale_events.json')
    gb.FILED_PATH = str(brain / 'filed_bugs.json')
    # a path that never exists keeps the ML overlay off without tripping
    # the explicit-artifact refusal in cmd_book
    gb.ML_MODELS_PATH = str(brain / 'ml_models.json')
    gb._backend_cfg = lambda: {}

    dest = root / 'Data.lua'
    feed = case.get('feed', 'forever')
    realm = case.get('realm')
    if realm is None and case.get('appdata'):
        realm = case['appdata']['scope']
    # sv_arg rides on the AppData path shape so _book_sv_paths globs
    # every account's GoblinMind.lua under the fixture WTF tree
    sv_arg = str(wow / 'Interface' / 'AddOns'
                 / 'TradeSkillMaster_AppHelper' / 'AppData.lua')
    try:
        gb.cmd_book(sv_arg, [str(dest)], str(wow), feed, realm,
                    for_release=case.get('release', True))
    except Exception as exc:
        if case.get('emit_fails'):
            return started, None, [(True, f'emit refused as expected: {exc}')]
        raise
    if case.get('emit_fails'):
        return started, db_or_none(dest), [
            (False, 'emit succeeded — case expected a refusal')]

    if not dest.exists():
        return started, None, [(False, 'emit produced no Data.lua')]

    db = db_or_none(dest)
    ctx = {'started': started, 'case': case['name']}
    results = [graders.run_check(db, ctx, c) for c in case['checks']]
    return started, db, results


def db_or_none(dest):
    if not Path(dest).exists():
        return None
    runtime = os.environ.get('GOBLIN_SIM_LUA', 'lua51')
    lua = importlib.import_module(f'lupa.{runtime}').LuaRuntime()
    lua.execute(Path(dest).read_text(encoding='utf-8'))
    raw = lua.globals().GoblinMindDB

    def todict(o):
        if hasattr(o, 'items') and not isinstance(o, (str, bytes, dict)):
            return {k: todict(v) for k, v in o.items()}
        return o

    return todict(raw)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--case', help='run a single case (name substring)')
    ap.add_argument('--verbose', '-v', action='store_true',
                    help='print every check result')
    ap.add_argument('--update-baseline', action='store_true',
                    help='write baseline.json from this run')
    ap.add_argument('--require-green', action='store_true',
                    help='exit 1 when any check fails')
    args = ap.parse_args()

    cases = []
    for f in sorted(EVAL_DIR.glob('cases/*.json')):
        case = json.loads(f.read_text(encoding='utf-8'))
        case.setdefault('name', f.stem)
        if args.case and args.case not in case['name']:
            continue
        cases.append(case)
    if not cases:
        print('no cases matched')
        return 2

    base_path = EVAL_DIR / 'baseline.json'
    baseline = (json.loads(base_path.read_text())
                if base_path.exists() else {})

    out, total_passed, total_checks, regressions = {}, 0, 0, []
    for case in cases:
        try:
            _, db, results = run_case(case, args.verbose)
        except Exception as exc:  # noqa: BLE001 — an eval must report, not die
            results = [(False, f'case raised {type(exc).__name__}: {exc}')]
        passed = sum(1 for ok, _ in results if ok)
        score = f'{passed}/{len(results)}'
        out[case['name']] = {'passed': passed, 'total': len(results)}
        total_passed += passed
        total_checks += len(results)
        prior = baseline.get(case['name'])
        state = 'PASS' if passed == len(results) else 'fail'
        if prior and passed < prior['passed']:
            state = 'REGRESSED'
            regressions.append(case['name'])
        print(f"{state:9s} {case['name']:32s} {score}  {case.get('desc', '')}")
        if args.verbose or state != 'PASS':
            for ok, detail in results:
                if args.verbose or not ok:
                    print(f"          {'ok ' if ok else 'FAIL'} {detail}")

    print(f'\nscore: {total_passed}/{total_checks} checks across '
          f'{len(cases)} cases')
    if args.update_baseline:
        base_path.write_text(json.dumps(out, indent=2) + '\n')
        print(f'baseline written: {base_path}')
    if regressions:
        print('regressed vs baseline:', ', '.join(regressions))
        return 1
    if args.require_green and total_passed < total_checks:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
