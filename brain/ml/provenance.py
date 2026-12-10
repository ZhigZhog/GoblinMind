"""Artifact provenance + versioned proof records.

The artifact is a scientific deliverable, not just weights: every
train stamps a provenance block (code revision, backend, data
window, hyperparameters) and every run snapshots its report into
brain/ml/proofs/ with a ledger.jsonl line, so any ml_models.json
can be traced back to the exact code, data, and gate that produced
it. proof.md/report.md remain the "latest" copies for readers.
"""
import json
import os
import shutil
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))       # repo root
PROOFS = os.path.join(HERE, 'proofs')
LEDGER = os.path.join(PROOFS, 'ledger.jsonl')


def code_rev(root=ROOT):
    """('abc123', dirty?) — (None, None) outside a checkout."""
    try:
        rev = subprocess.run(('git', '-C', root, 'rev-parse', 'HEAD'),
                             capture_output=True, text=True, timeout=5)
        if rev.returncode != 0:
            return None, None
        dirty = subprocess.run(
            ('git', '-C', root, 'status', '--porcelain'),
            capture_output=True, text=True, timeout=5)
        return rev.stdout.strip(), bool(dirty.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None, None


def collect(backend_by_model, data, device):
    """The provenance block stamped on one artifact."""
    rev, dirty = code_rev()
    return {'code_rev': rev, 'code_dirty': dirty,
            'trained_at': int(time.time()),
            'backend': backend_by_model,
            'device': device, 'data': data}


def snapshot(src, tag, out_dir=PROOFS):
    """proofs/<stem>-<tag>.md — an immutable copy of a run's output."""
    if not src or not os.path.isfile(src):
        return None
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, '%s-%s.md' % (
        os.path.splitext(os.path.basename(src))[0], tag))
    shutil.copyfile(src, dst)
    return dst


def record(entry, ledger=LEDGER):
    """Append one ledger line — train runs, proof runs, sweeps."""
    os.makedirs(os.path.dirname(ledger), exist_ok=True)
    with open(ledger, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(entry, sort_keys=True) + '\n')
