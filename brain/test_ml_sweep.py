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

    def test_overlapping_sweeps_archive_their_own_report_bodies(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / 'sweep.md'
            args = ['--data', td, '--out', str(out)]
            results = [[{'label': 'h4', 'p50_mae': 1.}],
                       [{'label': 'h8', 'p50_mae': 2.}]]
            report = sweep.report
            bodies = {}

            def interleave(rows, path):
                body = report(rows, path)
                label = rows[0]['label']
                bodies[label] = body
                if label == 'h4':
                    sweep.main(args)
                return body

            with (patch.object(provenance, 'reports_dir', return_value=td),
                  patch.object(sweep.time, 'time', return_value=1797191252),
                  patch.object(sweep, 'run', side_effect=results),
                  patch.object(sweep, 'report', side_effect=interleave),
                  redirect_stdout(io.StringIO())):
                sweep.main(args)
                ledger = Path(provenance.ledger_path()).read_text(
                    encoding='utf-8')

            entries = [json.loads(line) for line in ledger.splitlines()]
            self.assertEqual([e['best']['label'] for e in entries],
                             ['h8', 'h4'])
            self.assertNotEqual(entries[0]['out'], entries[1]['out'])
            for entry in entries:
                self.assertEqual(Path(entry['out']).read_text(
                    encoding='utf-8'), bodies[entry['best']['label']])
            self.assertEqual(out.read_text(encoding='utf-8'), bodies['h8'])


if __name__ == '__main__':
    unittest.main()
