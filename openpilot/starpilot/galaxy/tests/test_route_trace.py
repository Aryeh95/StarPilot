"""Route GPS trace: real serialized qlogs, parked-only decoding, caching, gaps and the authenticated endpoint."""

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

import zstandard as zstd

from openpilot.cereal import messaging
from openpilot.starpilot.galaxy import gps_trace, route_trace
from openpilot.starpilot.galaxy.gps_trace import place_label, resolve_segments, segment_scan
from openpilot.starpilot.galaxy.route_trace import (STATE_ENGAGED, STATE_MANUAL, STATE_STEERING, RouteTrace,
                                                    RouteTraceUnavailable, segment_points, thin)

ROUTE = '00000042--abcdef1234'
SECOND = 1_000_000_000


def gps(stamp, latitude, longitude, *, speed=20.0, accuracy=4.0, fix=True, kind='gpsLocation'):
  event = messaging.new_message(kind, valid=True)
  event.logMonoTime = stamp
  fix_ = getattr(event, kind)
  fix_.hasFix, fix_.latitude, fix_.longitude = fix, latitude, longitude
  fix_.speed, fix_.horizontalAccuracy = speed, accuracy
  return event


def control(stamp, lat):
  event = messaging.new_message('carControl', valid=True)
  event.logMonoTime = stamp
  event.carControl.latActive = lat
  return event


def selfdrive(stamp, enabled):
  event = messaging.new_message('selfdriveState', valid=True)
  event.logMonoTime = stamp
  event.selfdriveState.enabled = enabled
  return event


def drive(start_s, seconds, *, latitude=41.10, longitude=-74.10, lat_from=None):
  """One fix a second heading north at ~20 m/s; openpilot steers from `lat_from` seconds if given."""
  events = [selfdrive(start_s * SECOND, lat_from is not None)]
  for i in range(seconds):
    stamp = (start_s + i) * SECOND
    events.append(control(stamp, lat_from is not None and i >= lat_from))
    events.append(gps(stamp + 1, latitude + i * 0.00018, longitude))
  return events


def write_segment(root: Path, number: int, events, *, log='qlog.zst', lock=False):
  segment = root / f'{ROUTE}--{number}'
  segment.mkdir(parents=True, exist_ok=True)
  (segment / log).write_bytes(zstd.compress(b''.join(event.to_bytes() for event in events)))
  if lock:
    (segment / f'{log}.lock').write_bytes(b'')
  return segment


def route(root: Path, numbers, *, log='qlog'):
  return {'routeId': ROUTE, 'segments': [
    {'segmentName': f'{ROUTE}--{n}', 'number': n, 'files': {'qlog': log == 'qlog', 'rlog': log == 'rlog'}} for n in numbers]}


class SegmentPointsTest(unittest.TestCase):
  def test_state_follows_engagement_and_steering(self):
    events = [selfdrive(0, False), gps(1, 41.0, -74.0), selfdrive(2, True), gps(3, 41.001, -74.0),
              control(4, True), gps(5, 41.002, -74.0)]
    self.assertEqual([p[4] for p in segment_points(events)], [STATE_MANUAL, STATE_ENGAGED, STATE_STEERING])

  def test_bad_fixes_are_left_out(self):
    events = [gps(1, 41.0, -74.0, fix=False), gps(2, 0.0, 0.0), gps(3, 91.0, -74.0), gps(4, 41.0, -74.0, accuracy=80.0),
              gps(5, 41.0, -74.0, speed=float('nan')), gps(6, float('nan'), -74.0)]
    points = segment_points(events)
    self.assertEqual(len(points), 1)
    self.assertIsNone(points[0][3])

  def test_one_receiver_only(self):
    events = [gps(1, 41.0, -74.0), gps(2, 41.001, -74.0, kind='gpsLocationExternal'),
              gps(3, 41.002, -74.0, kind='gpsLocationExternal')]
    self.assertEqual([p[0] for p in segment_points(events)], [2, 3])


class ThinTest(unittest.TestCase):
  def point(self, t, north_m, state=STATE_MANUAL):
    return (t * SECOND, 41.0 + north_m / 111_320.0, -74.0, 10.0, state, 0)

  def test_spacing_state_changes_and_last_point_are_kept(self):
    points = [self.point(i, i * 1.0) for i in range(30)] + [self.point(30, 30.5, STATE_STEERING)]
    kept, breaks = thin(points)
    self.assertEqual(breaks, [])
    self.assertEqual(kept[0], points[0])
    self.assertEqual(kept[-1], points[-1])
    self.assertTrue(all(b[0] > a[0] for a, b in zip(kept, kept[1:], strict=False)))
    self.assertLess(len(kept), 8)  # one every ~8 m over 30 m, plus the state change

  def test_gap_starts_a_new_line(self):
    kept, breaks = thin([self.point(0, 0), self.point(1, 20), self.point(30, 40), self.point(31, 60)])
    self.assertEqual(breaks, [2])

  def test_stationary_red_light_stop_thins_without_breaking_the_line(self):
    moving_in = [self.point(0, 0), self.point(1, 12)]
    stopped = [self.point(t, 12.5) for t in range(2, 50)]  # 48 s stopped with continuous 1 Hz GPS fixes
    moving_out = [self.point(50, 25), self.point(51, 40)]
    kept, breaks = thin(moving_in + stopped + moving_out)
    self.assertEqual(breaks, [])
    self.assertLessEqual(len(kept), 5)

  def test_cap_keeps_breaks_and_state_changes_within_max_points(self):
    times = [*range(6000), *range(6100, 12100)]  # a 100 s gap after 6000 s
    points = [self.point(t, t * 10.0, STATE_STEERING if 4000 <= t < 4010 else STATE_MANUAL) for t in times]
    kept, breaks = thin(points)
    self.assertLessEqual(len(kept), route_trace.MAX_POINTS)
    self.assertEqual(len(breaks), 1)
    self.assertEqual(sum(1 for a, b in zip(kept, kept[1:], strict=False) if a[4] != b[4]), 2)
    # many state transitions still stay strictly within MAX_POINTS
    dense_transitions = [self.point(t, t * 10.0, t % 3) for t in range(6000)]
    capped, _ = thin(dense_transitions)
    self.assertLessEqual(len(capped), route_trace.MAX_POINTS)

  def test_cross_segment_state_carry_single_receiver_and_place_labels(self):
    seg0 = [selfdrive(0, True), control(0, True), gps(1 * SECOND, 41.0, -74.0, kind='gpsLocationExternal'),
            gps(2 * SECOND, 41.001, -74.0, kind='gpsLocationExternal')]
    # segment 1 starts with a GPS fix before selfdriveState/carControl and also has noisy internal GPS
    seg1 = [gps(60 * SECOND + 100_000_000, 41.01, -74.0, kind='gpsLocationExternal'),
            gps(60 * SECOND + 100_000_000, 41.05, -74.05, kind='gpsLocation'),
            gps(61 * SECOND, 41.051, -74.05, kind='gpsLocation'),
            selfdrive(60 * SECOND + 400_000_000, True), control(60 * SECOND + 400_000_000, True),
            gps(62 * SECOND, 41.011, -74.0, kind='gpsLocationExternal')]
    points, _ = resolve_segments([(0, segment_scan(seg0)), (1, segment_scan(seg1))])
    self.assertEqual(len(points), 4)  # all 4 external fixes, never switching to internal GPS in segment 1
    self.assertEqual([p[4] for p in points], [STATE_STEERING] * 4)

    favorites = [
      {'id': 'h', 'name': '123 Main', 'latitude': 41.0, 'longitude': -74.0, 'label': 'home'},
      {'id': 'w', 'name': '456 Corp', 'latitude': 41.011, 'longitude': -74.0, 'label': 'work'},
    ]
    self.assertEqual(place_label([41.0005, -74.0, 41.0108, -74.0], favorites), 'Home \u2192 Work')
    self.assertEqual(place_label([41.0005, -74.0, None, None], favorites), 'From Home')
    self.assertIsNone(place_label([42.0, -75.0, 42.1, -75.1], favorites))


class RouteTraceTest(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.root = Path(self.directory.name)

  def tearDown(self):
    self.directory.cleanup()

  def test_reads_segments_in_order_with_segment_numbers(self):
    write_segment(self.root, 0, drive(0, 60, lat_from=20))
    write_segment(self.root, 1, drive(60, 60, latitude=41.1108, lat_from=0))
    result = RouteTrace(self.root, decode_allowed=lambda: True).trace(route(self.root, [0, 1]))
    self.assertTrue(result['complete'])
    self.assertEqual((result['segments'], result['pending'], result['unavailable']), (2, 0, 0))
    points = result['points']
    self.assertEqual(points[0][2], 0.0)
    self.assertEqual({p[5] for p in points}, {0, 1})
    self.assertEqual([p[2] for p in points], sorted(p[2] for p in points))
    self.assertEqual(points[0][4], STATE_ENGAGED)
    self.assertEqual(points[-1][4], STATE_STEERING)
    self.assertEqual(result['breaks'], [])
    json.dumps(result)

  def test_only_decodes_parked_but_serves_what_it_has(self):
    write_segment(self.root, 0, drive(0, 30))
    write_segment(self.root, 1, drive(30, 30, latitude=41.1054))
    parked = [False]
    trace = RouteTrace(self.root, decode_allowed=lambda: parked[0])
    waiting = trace.trace(route(self.root, [0, 1]))
    self.assertEqual((waiting['points'], waiting['pending'], waiting['complete'], waiting['waitingForParked']), ([], 2, False, True))
    parked[0] = True
    first = trace.trace(route(self.root, [0, 1]))
    self.assertTrue(first['complete'])
    parked[0] = False
    self.assertEqual(trace.trace(route(self.root, [0, 1]))['points'], first['points'])  # from the cache

  def test_budget_returns_partial_and_continues(self):
    for n in range(3):
      write_segment(self.root, n, drive(n * 30, 30, latitude=41.1 + n * 0.0054))
    ticks = iter([0.0] + [0.0, 100.0] * 10)
    trace = RouteTrace(self.root, decode_allowed=lambda: True, clock=lambda: next(ticks))
    partial = trace.trace(route(self.root, [0, 1, 2]))
    self.assertFalse(partial['complete'])
    self.assertGreater(partial['pending'], 0)
    trace.clock = lambda: 0.0
    self.assertTrue(trace.trace(route(self.root, [0, 1, 2]))['complete'])

  def test_open_missing_and_damaged_segments_leave_gaps(self):
    write_segment(self.root, 0, drive(0, 30))
    write_segment(self.root, 1, drive(30, 30), lock=True)
    damaged = self.root / f'{ROUTE}--2'
    damaged.mkdir()
    (damaged / 'qlog.zst').write_bytes(b'not a log')
    write_segment(self.root, 3, drive(120, 30, latitude=41.12))
    result = RouteTrace(self.root, decode_allowed=lambda: True).trace(route(self.root, [0, 1, 2, 3]))
    self.assertTrue(result['complete'])
    self.assertEqual(result['unavailable'], 2)
    self.assertEqual({p[5] for p in result['points']}, {0, 3})
    self.assertEqual(len(result['breaks']), 1)

  def test_rlog_only_segments_are_read(self):
    write_segment(self.root, 0, drive(0, 20), log='rlog.zst')
    result = RouteTrace(self.root, decode_allowed=lambda: True).trace(route(self.root, [0], log='rlog'))
    self.assertTrue(result['points'])

  def test_invalid_route(self):
    trace = RouteTrace(self.root, decode_allowed=lambda: True)
    for bad in (None, {'routeId': 3, 'segments': []}, {'routeId': ROUTE, 'segments': 'x'}):
      with self.assertRaises(RouteTraceUnavailable):
        trace.trace(bad)


class RouteTraceHttpTest(unittest.TestCase):
  def test_authenticated_trace_and_bad_selection(self):
    from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
    from openpilot.starpilot.galaxy.drive_history import DriveHistory
    from openpilot.starpilot.galaxy.server import make_server
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      recordings = root / 'recordings'
      write_segment(recordings, 0, drive(0, 30, lat_from=5))
      access = GalaxyAccessOwner(root / 'access')
      access.configure('password123', lambda: True)
      server = make_server(port=0, owner=access, recordings=DriveHistory(recordings),
                           route_trace=RouteTrace(recordings, decode_allowed=lambda: True))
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

      route_id = ROUTE
      path = f'/api/recordings/route-trace?routeId={route_id}'
      try:
        self.assertEqual(request('GET', path)[0], 401)
        cookie = request('POST', '/api/auth/login')[2]['Set-Cookie'].split(';', 1)[0]
        status, body, _ = request('GET', path, cookie)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertTrue(result['complete'])
        self.assertEqual(result['routeId'], route_id)
        self.assertIn('isMetric', result)
        self.assertEqual({p[4] for p in result['points']}, {STATE_ENGAGED, STATE_STEERING})
        self.assertEqual(request('GET', path + '&other=x', cookie)[0], 400)
        self.assertIn(request('GET', '/api/recordings/route-trace?routeId=../x', cookie)[0], (400, 409))
      finally:
        server.shutdown()
        worker.join(2)
        server.server_close()


class SavedTraceHttpTest(unittest.TestCase):
  def test_saved_trace_is_served_without_reading_logs(self):
    from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
    from openpilot.starpilot.galaxy.drive_history import DriveHistory
    from openpilot.starpilot.galaxy.gps_trace import encode
    from openpilot.starpilot.galaxy.server import make_server
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      recordings = root / 'recordings'
      write_segment(recordings, 0, drive(0, 30))
      access = GalaxyAccessOwner(root / 'access')
      access.configure('password123', lambda: True)
      saved = encode([(i * SECOND, 41.2 + i * 1e-4, -74.2, 15.0, 2, 0) for i in range(20)])

      class Stats:
        def stored_trace(self, detail):
          return saved if detail['routeId'] == ROUTE else None

        def recording_dates(self, route_ids):
          return {ROUTE: 1_700_000_000.0}

        def recording_metrics(self, route_ids):
          return {ROUTE: {'distanceMeters': 1900.0, 'durationSeconds': 120.0, 'movingSeconds': 100.0,
                          'maxSpeedMps': 24.0, 'engagedPercent': 90.0, 'aolPercent': None,
                          'model': 'Firehose', 'partial': False}}

        def recording_endpoints(self, route_ids):
          return {ROUTE: [41.2, -74.2, 41.2019, -74.2]}

      class Nav:
        def read(self):
          return {'favorites': [
            {'id': 'h', 'name': '1 Main', 'latitude': 41.2, 'longitude': -74.2, 'label': 'home'},
            {'id': 'w', 'name': '2 Corp', 'latitude': 41.202, 'longitude': -74.2, 'label': 'work'},
          ]}

      class NoDecoding(RouteTrace):
        def trace(self, route):
          raise AssertionError('logs were read although a saved trace exists')

      server = make_server(port=0, owner=access, recordings=DriveHistory(recordings), drive_stats=Stats(),
                           navigation=Nav(), route_trace=NoDecoding(recordings, decode_allowed=lambda: True))
      worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
      worker.start()
      try:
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
        cookie = request('POST', '/api/auth/login')[2]['Set-Cookie'].split(';', 1)[0]
        status, body, _ = request('GET', f'/api/recordings/route-trace?routeId={ROUTE}', cookie)
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertEqual((result['source'], result['complete'], result['routeId']), ('saved', True, ROUTE))
        self.assertEqual(result['points'], saved['points'])
        # local list and detail both attach offline placeLabel and model without cloud calls
        local_status, local_body, _ = request('GET', '/api/recordings/local', cookie)
        self.assertEqual(local_status, 200, local_body)
        local_route = json.loads(local_body)['routes'][0]
        self.assertEqual(local_route['stats']['placeLabel'], 'Home \u2192 Work')
        self.assertEqual(local_route['stats']['model'], 'Firehose')
        detail_status, detail_body, _ = request('GET', f'/api/recordings/detail?routeId={ROUTE}', cookie)
        self.assertEqual(detail_status, 200, detail_body)
        detail_route = json.loads(detail_body)['route']
        self.assertEqual(detail_route['stats']['placeLabel'], 'Home \u2192 Work')
        self.assertEqual(detail_route['stats']['model'], 'Firehose')
      finally:
        server.shutdown()
        worker.join(2)
        server.server_close()


if __name__ == '__main__':
  unittest.main()


class SegmentTimingAndLimitsTest(unittest.TestCase):
  @staticmethod
  def init_data(stamp):
    event = messaging.new_message('initData', valid=True)
    event.logMonoTime = stamp
    return event

  @staticmethod
  def onroad(stamp, names):
    event = messaging.new_message('onroadEvents', len(names), valid=True)
    event.logMonoTime = stamp
    for item, name in zip(event.onroadEvents, names, strict=True):
      item.name = name
    return event

  def test_offsets_count_from_the_segment_start_and_wall_time_from_gps(self):
    start = 2_000 * SECOND
    events = [self.init_data(1 * SECOND),  # repeats the logger's first timestamp, ~33 min earlier
              control(start, False), selfdrive(start, False)]
    for i in range(5):
      fix = gps(start + (20 + i) * SECOND, 41.1 + i * 1e-4, -74.1)  # GPS first fixes 20 s into the segment
      fix.gpsLocation.unixTimestampMillis = 1_796_000_000_000 + (20 + i) * 1000
      events.append(fix)
    scans = [(7, segment_scan(events))]
    points, _ = resolve_segments(scans)
    self.assertEqual([p[6] for p in points], [20.0, 21.0, 22.0, 23.0, 24.0])
    encoded = gps_trace.encode(points, (), gps_trace.wall_offset_ns(scans))
    self.assertEqual(encoded['points'][0][2], 0.0)       # the trace's own clock starts at its first fix
    self.assertEqual(encoded['points'][0][6], 20.0)      # but the footage seek is 20 s into segment 7
    self.assertEqual(encoded['startWallMs'], 1_796_000_020_000)

  def test_takeovers_cannot_crowd_out_collision_warnings(self):
    start = 1_000 * SECOND
    events = [control(start, True), selfdrive(start, True)]
    for i in range(40):  # a nudge every 10 s
      events += [self.onroad(start + i * 10 * SECOND, ['steerTempUnavailable']), self.onroad(start + (i * 10 + 1) * SECOND, [])]
      events.append(gps(start + i * 10 * SECOND, 41.1 + i * 1e-3, -74.1))
    events += [self.onroad(start + 401 * SECOND, ['fcw']), gps(start + 401 * SECOND, 41.2, -74.1)]
    _, paired = resolve_segments([(0, segment_scan(events))])
    kinds = [event[3] for event in paired]
    self.assertEqual(kinds.count('takeover'), gps_trace.EVENT_LIMITS['takeover'])
    self.assertIn('fcw', kinds)
    self.assertEqual(sum(gps_trace.EVENT_LIMITS.values()), gps_trace.MAX_EVENTS)
    self.assertTrue(all(event[5] is not None for event in paired))
