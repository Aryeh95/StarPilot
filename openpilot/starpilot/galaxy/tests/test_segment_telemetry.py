"""Segment driving data for the footage view: sampling, alignment with camera frames, parked-only decoding, endpoint."""

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from openpilot.cereal import messaging
from openpilot.starpilot.galaxy.gps_trace import STATE_ENGAGED, STATE_MANUAL, STATE_STEERING
from openpilot.starpilot.galaxy.segment_telemetry import (SERIES, SegmentTelemetry, SegmentTelemetryUnavailable,
                                                          SegmentTelemetryWaiting, build)
from openpilot.starpilot.galaxy.tests.test_route_trace import ROUTE, route, write_segment

SECOND = 1_000_000_000
START = 5_000 * SECOND


def message(kind, stamp, **fields):
  event = messaging.new_message(kind, valid=True)
  event.logMonoTime = stamp
  body = getattr(event, kind)
  for path, value in fields.items():
    target = body
    *parents, leaf = path.split('__')
    for parent in parents:
      target = getattr(target, parent)
    setattr(target, leaf, value)
  return event


def frame(kind, stamp, number):
  return message(kind, stamp + 30_000_000, segmentId=number, frameId=1000 + number, timestampEof=stamp)


def drive(seconds=6):
  """carState at 10 Hz speeding up 1 m/s a second; openpilot engages at 1 s, steers from 2 s; a lead from 3 s."""
  events = [message('initData', 1 * SECOND)]  # repeats the logger's first timestamp, long before this segment
  for i in range(seconds * 10):
    stamp = START + i * SECOND // 10
    events.append(message('carState', stamp, vEgo=20.0 + i / 10, vCruise=108.0, steeringAngleDeg=-2.0 + i / 100,
                          steeringTorque=-40.0, steeringPressed=i < 5, gasPressed=False, brakePressed=i >= 50))
    events.append(message('carControl', stamp + 1, latActive=i >= 20, longActive=i >= 20))
    events.append(message('carOutput', stamp + 2, actuatorsOutput__torque=0.25 if i >= 20 else 0.0))
    events.append(message('selfdriveState', stamp + 3, enabled=i >= 10, alertText1='Steer Assist' if 30 <= i < 40 else ''))
  for i in range(seconds * 20):
    if i != 7:  # a dropped frame
      events.append(frame('qNarrowRoadEncodeIdx', START - 40_000_000 + i * SECOND // 20, i if i < 7 else i))
  events.append(message('radarState', START + 3 * SECOND, leadOne__present=True, leadOne__dRel=31.25, leadOne__vLead=24.0))
  return events


class BuildTest(unittest.TestCase):
  def setUp(self):
    self.result = build(drive(), hz=10)
    self.series = self.result['series']

  def test_grid_starts_at_the_segment_not_at_init_data(self):
    self.assertEqual(self.result['count'], 60)
    self.assertEqual(self.result['startNs'], START)  # Replay with UI places the segment on the log clock with it
    self.assertEqual(set(self.series), set(SERIES))
    self.assertEqual(self.series['speed'][0], 20.0)
    self.assertEqual(self.series['speed'][35], 23.5)
    self.assertEqual(self.series['torqueOutput'][0], 0.0)  # carOutput's first message comes just after the start
    self.assertIsNone(self.series['leadDistance'][0])  # radar's first message is 3 s in: not filled back
    self.assertEqual(self.series['setSpeed'][0], 30.0)  # 108 km/h

  def test_states_commands_lead_and_pedals(self):
    self.assertEqual(self.series['state'][5], STATE_MANUAL)
    self.assertEqual(self.series['state'][15], STATE_ENGAGED)
    self.assertEqual(self.series['state'][25], STATE_STEERING)
    self.assertEqual(self.series['torqueOutput'][25], 0.25)
    self.assertEqual(self.series['steerPressed'][:6], [1, 1, 1, 1, 1, 0])
    self.assertIsNone(self.series['leadDistance'][29])
    self.assertEqual(self.series['leadDistance'][30], 31.2)
    self.assertEqual(self.series['brake'][55], 1)

  def test_alerts_are_runs(self):
    self.assertEqual(self.result['alerts'], [[3.0, 4.0, 'Steer Assist']])  # from the messages, not the 0.1 s grid

  def test_frames_give_capture_time_from_the_segment_start_and_keep_drops(self):
    frames = self.result['frames']['qcamera']
    self.assertEqual(frames[0], -0.04)
    self.assertEqual(frames[1], 0.01)
    self.assertIsNone(frames[7])
    self.assertEqual(len(frames), 120)
    self.assertNotIn('fcamera', self.result['frames'])

  def test_no_driving_data(self):
    with self.assertRaises(SegmentTelemetryUnavailable):
      build([message('initData', SECOND)], hz=10)


class ReaderTest(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name)
    write_segment(self.root, 0, drive())
    self.segment = route(self.root, [0])['segments'][0]
    self.allowed = True
    self.reader = SegmentTelemetry(self.root, decode_allowed=lambda: self.allowed)

  def test_reads_once_and_serves_the_cache_while_driving(self):
    result = self.reader.telemetry(self.segment, 'qcamera')
    self.assertEqual((result['source'], result['hz'], result['count'], result['frameRate']), ('qlog', 10, 60, 20))
    self.assertEqual(len(result['frames']), 120)
    self.allowed = False
    self.assertEqual(self.reader.telemetry(self.segment, 'qcamera')['series'], result['series'])
    self.assertIsNone(self.reader.telemetry(self.segment, 'fcamera')['frames'])

  def test_waits_for_parked_before_the_first_read(self):
    self.allowed = False
    with self.assertRaises(SegmentTelemetryWaiting):
      self.reader.telemetry(self.segment, 'qcamera')

  def test_bad_selection(self):
    with self.assertRaises(ValueError):
      self.reader.telemetry(self.segment, 'thumbnail')
    with self.assertRaises(SegmentTelemetryUnavailable):
      self.reader.telemetry({**self.segment, 'files': {'qlog': False, 'rlog': False}}, 'qcamera')

  def test_a_full_rlog_alone_is_not_read(self):
    write_segment(self.root, 2, drive(), log='rlog.zst')
    with self.assertRaises(SegmentTelemetryUnavailable):
      self.reader.telemetry(route(self.root, [2], log='rlog')['segments'][0], 'qcamera')

  def test_open_segment_is_unavailable(self):
    write_segment(self.root, 1, drive(), lock=True)
    with self.assertRaises(SegmentTelemetryUnavailable):
      self.reader.telemetry(route(self.root, [1])['segments'][0], 'qcamera')


class TelemetryHttpTest(unittest.TestCase):
  def test_authenticated_telemetry_and_bad_selection(self):
    from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
    from openpilot.starpilot.galaxy.drive_history import DriveHistory
    from openpilot.starpilot.galaxy.server import make_server
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      recordings = root / 'recordings'
      write_segment(recordings, 0, drive())
      access = GalaxyAccessOwner(root / 'access')
      access.configure('password123', lambda: True)
      server = make_server(port=0, owner=access, recordings=DriveHistory(recordings),
                           segment_telemetry=SegmentTelemetry(recordings, decode_allowed=lambda: True))
      worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
      worker.start()

      def request(method, path, cookie=''):
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
        headers = {'Cookie': cookie} if cookie else {}
        if method == 'POST':
          headers.update({'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{server.server_port}'})
        try:
          conn.request(method, path, json.dumps({'password': 'password123'}) if method == 'POST' else None, headers)
          response = conn.getresponse()
          return response.status, response.read(), dict(response.getheaders())
        finally:
          conn.close()

      path = f'/api/recordings/segment-telemetry?routeId={ROUTE}&segment=0&camera=qcamera'
      try:
        self.assertEqual(request('GET', path)[0], 401)
        cookie = request('POST', '/api/auth/login')[2]['Set-Cookie'].split(';', 1)[0]
        status, body, _ = request('GET', path, cookie)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertEqual((result['schemaVersion'], result['segmentName'], result['camera']), (1, f'{ROUTE}--0', 'qcamera'))
        self.assertIn('isMetric', result)
        for bad in ('&other=x', '&segment=1'):
          self.assertEqual(request('GET', path + bad, cookie)[0], 400, bad)
        self.assertEqual(request('GET', path.replace('segment=0', 'segment=9'), cookie)[0], 400)
        self.assertEqual(request('GET', path.replace('segment=0', 'segment=-1'), cookie)[0], 400)
        self.assertEqual(request('GET', path.replace('qcamera', 'xcamera'), cookie)[0], 400)
      finally:
        server.shutdown()
        worker.join(2)
        server.server_close()


if __name__ == '__main__':
  unittest.main()
