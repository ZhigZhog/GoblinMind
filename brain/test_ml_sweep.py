"""Sweep report and provenance archive regressions."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ml import provenance, sweep


class SweepReportTests(unittest.TestCase):
    def test_formats_coverage_fractions_as_percentages(self):
        with tempfile.TemporaryDirectory() as td:
            result = {'label': 'dense', 'coverage': 0.7885,
                      'changed_coverage': 0.8012}
            body = sweep.report([result], Path(td) / 'sweep.md')
        self.assertIn('| 78.85% | 80.12% |', body)

    def test_same_second_sweeps_archive_distinct_reports(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / 'sweep.md'
            results = [[{'label': 'first'}], [{'label': 'second'}]]
            with (patch.object(provenance, 'reports_dir', return_value=td),
                  patch.object(sweep.time, 'time', return_value=1797191252),
                  patch.object(sweep, 'run', side_effect=results),
                  redirect_stdout(io.StringIO())):
                for _ in results:
                    sweep.main(['--data', td, '--out', str(out)])
                ledger = Path(provenance.ledger_path()).read_text(
                    encoding='utf-8')
            first, second = [json.loads(line) for line in ledger.splitlines()]
            self.assertEqual(first['t'], second['t'])
            self.assertNotEqual(first['out'], second['out'])
            self.assertIn('| first |', Path(first['out']).read_text(
                encoding='utf-8'))
            self.assertIn('| second |', Path(second['out']).read_text(
                encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
