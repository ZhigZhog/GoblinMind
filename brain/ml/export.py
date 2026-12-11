"""Trained weights -> the ml_models.json artifact the watcher loads.

    {"model_v": 3, "trained_t": <unix ts>, "metrics": {...},
     "weights": {"<model>": {...}}}

`model_v` is the contract version: bump it whenever the shape of
`weights` or a model's infer() input changes, so a watcher holding an
older or newer artifact refuses it and keeps the heuristics.
"""
import json
import os
import sys
import time

BRAIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BRAIN not in sys.path:
    sys.path.insert(0, BRAIN)

import goblin_brain as gb  # noqa: E402

MODEL_V = gb.ML_MODEL_V

# The artifact's codename — every trained bundle carries it at top
# level and in provenance; the watcher ignores unknown fields, so it
# is pure metadata for humans, the ledger, and the spec.
CODENAME = 'gallywix'


def artifact(weights, metrics, trained_t=None, provenance=None):
    art = {'model_v': MODEL_V,
           'trained_t': int(time.time() if trained_t is None else trained_t),
           'metrics': metrics, 'weights': weights,
           'codename': CODENAME}
    if provenance:
        art['provenance'] = provenance
    return art


def write(art, path):
    """Atomic write; float NaN/inf are rejected (the watcher's json
    parse must never see a non-standard token)."""
    path = os.fspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(art, fh, indent=1, allow_nan=False)
        fh.write('\n')
    if not gb._atomic_replace(tmp, path):
        raise OSError(f'could not replace {path}')
    return path
