"""Deterministic check registry for the GoblinMind emit eval.

Each check receives (db, ctx) where db is the emitted GoblinMindDB
converted to plain dicts and ctx carries case metadata (scopes, the
resolved `started` time). Checks return (ok, detail).

Paths are dotted: `realms.<scope>.items.<iid>.<field>` walks the
scope's item rows; `items.<iid>.<field>` reads the flat top-level
mirror; bare segments (`version`, `dataAge`, `generated`) read the
DB root. All matching is by value, never by Lua identity.
"""
import math

_MISSING = object()


def _walk(db, path):
    node = db
    for seg in path.split('.'):
        if not isinstance(node, dict):
            return _MISSING
        if seg in node:
            node = node[seg]
        elif seg.lstrip('-').isdigit() and int(seg) in node:
            node = node[int(seg)]
        else:
            return _MISSING
    return node


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(v)


def _eq(db, ctx, path, expect):
    v = _walk(db, path)
    return (v == expect, f"{path} = {v!r} (expect {expect!r})")


def _band(db, ctx, path, expect, delta=1):
    v = _walk(db, path)
    if not _num(v):
        return (False, f"{path} = {v!r} (expect ~{expect}±{delta})")
    return (abs(v - expect) <= delta,
            f"{path} = {v} (expect ~{expect}±{delta})")


def _present(db, ctx, path):
    v = _walk(db, path)
    return (v is not _MISSING and v is not None,
            f"{path} {'present' if v is not _MISSING else 'missing'}: {v!r}")


def _absent(db, ctx, path):
    v = _walk(db, path)
    return (v is _MISSING or v is None,
            f"{path} {'absent' if v is _MISSING else '= ' + repr(v)}")


def _gte(db, ctx, path, value):
    v = _walk(db, path)
    ok = _num(v) and v >= value
    return (ok, f"{path} = {v!r} (expect >= {value})")


def _lte(db, ctx, path, value):
    v = _walk(db, path)
    ok = _num(v) and v <= value
    return (ok, f"{path} = {v!r} (expect <= {value})")


def _gt(db, ctx, path, value):
    v = _walk(db, path)
    ok = _num(v) and v > value
    return (ok, f"{path} = {v!r} (expect > {value})")


def _lt(db, ctx, path, value):
    v = _walk(db, path)
    ok = _num(v) and v < value
    return (ok, f"{path} = {v!r} (expect < {value})")


def _le_field(db, ctx, path, other, factor=1.0):
    """path <= other * factor — wall-cap style relations."""
    a, b = _walk(db, path), _walk(db, other)
    if not (_num(a) and _num(b)):
        return (False, f"{path} = {a!r}, {other} = {b!r} (need numbers)")
    return (a <= b * factor,
            f"{path} = {a} <= {other} = {b} x {factor}")


def _eq_str(db, ctx, path, expect):
    v = _walk(db, path)
    return (v == expect, f"{path} = {v!r} (expect '{expect}')")


def _bool(db, ctx, path, expect=True):
    v = _walk(db, path)
    return (v == expect, f"{path} = {v!r} (expect {expect})")


def _age_now(db, ctx, path, max_age):
    """DB timestamp field within max_age seconds of the emit's `started`."""
    v = _walk(db, path)
    if not _num(v):
        return (False, f"{path} = {v!r} (expect timestamp)")
    expect = ctx['started']
    return (abs(v - expect) <= max_age,
            f"{path} = {v} (expect ~{expect}±{max_age}s)")


CHECKS = {
    'eq': _eq,
    'band': _band,
    'present': _present,
    'absent': _absent,
    'gte': _gte,
    'lte': _lte,
    'gt': _gt,
    'lt': _lt,
    'le_field': _le_field,
    'eq_str': _eq_str,
    'bool': _bool,
    'age_now': _age_now,
}


def run_check(db, ctx, spec):
    fn = CHECKS[spec['check']]
    args = {k: v for k, v in spec.items() if k not in ('check', 'why')}
    ok, detail = fn(db, ctx, **args)
    if spec.get('why'):
        detail = f"{detail} — {spec['why']}"
    return ok, detail
