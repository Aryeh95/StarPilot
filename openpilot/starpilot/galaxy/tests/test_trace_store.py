"""Saved route-map traces: freshness against the logs they came from, pruning, and the drive-stats flow."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest import mock

from openpilot.starpilot.galaxy.drive_stats import DriveStatsOwner
from openpilot.starpilot.galaxy.gps_trace import encode
from openpilot.starpilot.galaxy.trace_store import TraceStore, current_identity
from openpilot.starpilot.galaxy.tests.test_drive_stats import NOW, History, analyzed

ROUTE = '00000042--abcdef1234'
POINTS = [(1_000_000_000 + i * 1_000_000_000, 41.1 + i * 0.0002, -74.1, 20.0, 2 if i > 3 else 0, i // 30) for i in range(60)]


def selection(root, numbers=(0, 1)):
  return {'routeId': ROUTE, 'segmentCount': len(numbers),
          'segments': [{'number': n, 'segmentName': f'{ROUTE}--{n}', 'files': {'qlog': True, 'rlog': True}} for n in numbers]}


def write_logs(root, numbers=(0, 1)):
  for n in numbers:
    segment = root / f'{ROUTE}--{n}'
    segment.mkdir(parents=True, exist_ok=True)
    (segment / 'qlog.zst').write_bytes(b'q' * (10 + n))
    (segment / 'rlog.zst').write_bytes(b'r' * (20 + n))


def manifest(root, numbers=(0, 1)):
  return {key: [*value, 0] for key, value in current_identity(root, [f'{ROUTE}--{n}' for n in numbers]).items()}


class TraceStoreTest(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name) / 'logs'
    write_logs(self.root)
    self.store = TraceStore(Path(self.temp.name) / 'state' / 'drive-traces')
    self.store.save(ROUTE, manifest(self.root), encode(POINTS))

  def test_round_trip_matches_the_live_encoding(self):
    self.assertEqual(self.store.load(self.root, selection(self.root)), encode(POINTS))
    saved = next(self.store.directory.iterdir())
    self.assertEqual(saved.name, ROUTE + '.json.zst')
    self.assertEqual(saved.stat().st_mode & 0o777, 0o600)

  def test_deleted_logs_and_ctime_changes_keep_it_valid(self):
    os.chmod(self.root / f'{ROUTE}--0' / 'qlog.zst', 0o600)  # ctime only, like upload attributes
    (self.root / f'{ROUTE}--1' / 'rlog.zst').unlink()       # space reclaimed
    self.assertIsNotNone(self.store.load(self.root, selection(self.root)))

  def test_new_or_rewritten_logs_invalidate_it(self):
    write_logs(self.root, (2,))
    self.assertIsNone(self.store.load(self.root, selection(self.root, (0, 1, 2))))  # still recording
    self.store.save(ROUTE, manifest(self.root, (0, 1, 2)), encode(POINTS),
                    segments=[f'{ROUTE}--0', f'{ROUTE}--1', f'{ROUTE}--2'])
    self.assertIsNotNone(self.store.load(self.root, selection(self.root, (0, 1, 2))))
    # a newly created trailing segment directory with an empty/open log also invalidates the saved trace
    (self.root / f'{ROUTE}--3').mkdir(parents=True, exist_ok=True)
    (self.root / f'{ROUTE}--3' / 'qlog.zst').write_bytes(b'')
    self.assertIsNone(self.store.load(self.root, selection(self.root, (0, 1, 2, 3))))
    (self.root / f'{ROUTE}--1' / 'qlog.zst').write_bytes(b'rewritten and longer')
    self.assertIsNone(self.store.load(self.root, selection(self.root, (0, 1, 2))))

  def test_missing_corrupt_and_mismatched_files_are_ignored(self):
    self.assertIsNone(self.store.load(self.root, {'routeId': '00000043--abcdef1234', 'segments': []}))
    self.assertIsNone(self.store.load(self.root, {'routeId': '../x', 'segments': []}))
    self.assertIsNone(self.store.load(self.root, None))
    (self.store.directory / (ROUTE + '.json.zst')).write_bytes(b'not zstd')
    self.assertIsNone(self.store.load(self.root, selection(self.root)))
    self.store.save('not a route', {}, encode(POINTS))
    self.store.save(ROUTE, manifest(self.root), {'points': []})
    self.assertEqual(sorted(p.name for p in self.store.directory.iterdir()), [ROUTE + '.json.zst'])

  def test_prune_removes_traces_of_deleted_routes_only(self):
    other = '00000043--abcdef1234'
    write_logs_other = self.root / f'{other}--0'
    write_logs_other.mkdir()
    (write_logs_other / 'qlog.zst').write_bytes(b'x')
    self.store.save(other, {f'{other}--0/qlog.zst': [1, 2, 3, 4, 5]}, encode(POINTS))
    for name in os.listdir(self.root / f'{ROUTE}--0'):
      (self.root / f'{ROUTE}--0' / name).unlink()
    self.assertEqual(self.store.prune(self.root), 0)  # a segment directory remains
    for n in (0, 1):
      for name in os.listdir(self.root / f'{ROUTE}--{n}'):
        (self.root / f'{ROUTE}--{n}' / name).unlink()
      (self.root / f'{ROUTE}--{n}').rmdir()
    self.assertEqual(self.store.prune(self.root), 1)
    self.assertEqual([p.name for p in self.store.directory.iterdir()], [other + '.json.zst'])


class DriveStatsTraceTest(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name) / 'logs'
    write_logs(self.root)
    self.history = History(self.root, [selection(self.root)])
    self.store = Path(self.temp.name) / 'state' / 'drive-stats.json'

  def run_scan(self, analyzer):
    owner = DriveStatsOwner(root=self.root, store=self.store, history=mock.Mock(wraps=self.history), analyzer=analyzer,
                            permitted=lambda: True, clock=lambda: NOW, monotonic=lambda: NOW)
    self.addCleanup(owner.close)
    owner._start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
      with owner._lock:
        worker = owner._worker
      if self.history.scans and worker and not worker.is_alive():
        return owner
      time.sleep(.01)
    self.fail('background scan did not finish')

  def test_analysis_saves_the_trace_and_the_map_reads_it(self):
    def with_trace(root, selected, permitted):
      return {**analyzed(root, selected, permitted), 'segmentCount': 2, 'tracePoints': POINTS,
              'endpoints': [41.1, -74.1, 41.1118, -74.1], 'model': 'Firehose'}
    owner = self.run_scan(with_trace)
    self.assertIn(ROUTE, owner._records)
    self.assertNotIn('tracePoints', owner._records[ROUTE])  # the trace stays out of the statistics file
    self.assertEqual(owner.stored_trace(selection(self.root)), encode(POINTS))
    metrics = owner.recording_metrics([ROUTE])[ROUTE]
    self.assertEqual(metrics['model'], 'Firehose')
    self.assertEqual(owner.recording_endpoints([ROUTE])[ROUTE], [41.1, -74.1, 41.1118, -74.1])

  def test_deleting_a_drive_forgets_where_it_went_but_keeps_its_totals(self):
    def with_trace(root, selected, permitted):
      return {**analyzed(root, selected, permitted), 'segmentCount': 2, 'tracePoints': POINTS,
              'endpoints': [41.1, -74.1, 41.1118, -74.1]}
    owner = self.run_scan(with_trace)
    totals = {key: value for key, value in owner._records[ROUTE].items() if key != 'endpoints'}
    for segment in self.root.iterdir():
      shutil.rmtree(segment)
    owner._forget_deleted_endpoints()
    self.assertNotIn(ROUTE, owner.recording_endpoints([ROUTE]))
    self.assertEqual(owner._records[ROUTE], totals)
    self.assertNotIn('endpoints', json.loads(self.store.read_text())['routes'][ROUTE])

  def test_incomplete_analysis_does_not_save_partial_trace_as_complete(self):
    def cancelled(root, selected, permitted):
      return {**analyzed(root, selected, permitted), 'complete': False, 'partial': False,
              'reason': 'Analysis cancelled', 'tracePoints': POINTS[:10]}
    owner = self.run_scan(cancelled)
    self.assertIsNone(owner.stored_trace(selection(self.root)))

  def test_failed_analysis_saves_nothing(self):
    def broken(root, selected, permitted):
      raise ValueError('unreadable')
    owner = self.run_scan(broken)
    self.assertIsNone(owner.stored_trace(selection(self.root)))
    self.assertFalse((self.store.parent / 'drive-traces').exists() and any((self.store.parent / 'drive-traces').iterdir()))


if __name__ == '__main__':
  unittest.main()
