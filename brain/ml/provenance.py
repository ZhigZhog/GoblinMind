"""Artifact provenance + versioned proof records.

The artifact is a scientific deliverable, not just weights: every
train stamps a provenance block (code revision, backend, data
window, hyperparameters) and every run snapshots its report into
brain/ml/proofs/ with a ledger.jsonl line, so any ml_models.json
can be traced back to the exact code, data, and gate that produced
it. proof.md/report.md/sweep.md remain the "latest" copies for
readers. All of it lives in the Second Brain
(Projects/GoblinMind/ml/) when the vault is mounted —
reports_dir() — so the scientific record isn't repo content.
"""
import io
from itertools import count
import json
import os
import shutil
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))       # repo root

# Reports + proof history live in the Second Brain when the vault
# is mounted — the scientific record isn't repo content. On a
# machine without it the repo's ml/ dir is the fallback so the
# pipeline still works.
VAULT = os.path.join('D:' + os.sep, 'Second Brain', 'Projects',
                     'GoblinMind', 'ml')


def reports_dir():
    return VAULT if os.path.isdir(VAULT) else HERE


def proofs_dir():
    return os.path.join(reports_dir(), 'proofs')


def ledger_path():
    return os.path.join(proofs_dir(), 'ledger.jsonl')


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
    from ml import export
    rev, dirty = code_rev()
    return {'code_rev': rev, 'code_dirty': dirty,
            'trained_at': int(time.time()),
            'codename': export.CODENAME,
            'backend': backend_by_model,
            'device': device, 'data': data}


def snapshot(src, tag, out_dir=None, *, text=None):
    """Archive a report without overwriting an earlier run of the same tag."""
    if not src or (text is None and not os.path.isfile(src)):
        return None
    out_dir = out_dir or proofs_dir()
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.join(out_dir, '%s-%s' % (
        os.path.splitext(os.path.basename(src))[0], tag))
    source = (open(src, 'rb') if text is None else
              io.BytesIO(text.replace('\n', os.linesep).encode('utf-8')))
    with source:
        for i in count():
            dst = (stem if i == 0 else f'{stem}-{i}') + '.md'
            try:
                target = open(dst, 'xb')
            except FileExistsError:
                continue
            with target:
                shutil.copyfileobj(source, target)
            return dst


def record(entry, ledger=None):
    """Append one ledger line — train runs, proof runs, sweeps."""
    ledger = ledger or ledger_path()
    os.makedirs(os.path.dirname(ledger), exist_ok=True)
    with open(ledger, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(entry, sort_keys=True) + '\n')
