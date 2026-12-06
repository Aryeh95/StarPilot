"""Driving data of one closed segment, lined up with its camera footage, for Galaxy's footage view.

Reads the segment's qlog once, while the car is parked offroad (never the full rlog, which is many times larger), and
samples speed, steering, openpilot's commands and the lead car onto a fixed grid in seconds from the segment's start.
Each camera's encoder index says when every video frame was captured, so the page can find the sample for the frame
on screen even if the camera dropped frames. Results are cached by the log file's identity.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import math
from pathlib import Path
import threading

from openpilot.starpilot.flm.log_decode import LogDecodeError, decode_segment
from openpilot.starpilot.galaxy.drive_analysis import _closed_source, _Incomplete
from openpilot.starpilot.galaxy.gps_trace import START_KINDS, _state_code

SCHEMA_VERSION = 1
CACHE_SEGMENTS = 12
QLOG_HZ = 10
MAX_SECONDS = 90
MAX_FRAMES = 2400
MAX_ALERTS = 64
FRAME_CLOCK_SLACK_NS = 1_000_000_000
CAMERA_INDEX = {
  'qcamera': 'qNarrowRoadEncodeIdx',
  'fcamera': 'narrowRoadEncodeIdx',
  'ecamera': 'wideRoadEncodeIdx',
  'dcamera': 'cabinEncodeIdx',
}
RETAIN = frozenset(('carState', 'carControl', 'carOutput', 'controlsState', 'selfdriveState', 'radarState',
                    *CAMERA_INDEX.values()))
SERIES = ('speed', 'setSpeed', 'accel', 'gas', 'brake', 'steerAngle', 'driverTorque', 'steerPressed', 'torqueOutput',
          'desiredLatAccel', 'actualLatAccel', 'state', 'longActive', 'experimental', 'leadDistance', 'leadSpeed')


class SegmentTelemetryUnavailable(Exception):
  pass


class SegmentTelemetryWaiting(SegmentTelemetryUnavailable):
  """The segment can be read once the car is parked offroad."""


def _finite(value, digits: int):
  value = float(value)
  return round(value, digits) if math.isfinite(value) else None


def _set_speed(car_state):
  v_cruise = float(car_state.vCruise)  # km/h, 255 when openpilot has no set speed
  if math.isfinite(v_cruise) and 0 < v_cruise < 250:
    return round(v_cruise / 3.6, 2)
  cruise = float(car_state.cruiseState.speed)
  return round(cruise, 2) if math.isfinite(cruise) and cruise > 0 else None


def _samples(event, kind: str) -> dict:
  """The values one message carries; a series the message doesn't cover is left out (it keeps its last value)."""
  if kind == 'carState':
    cs = event.carState
    return {'speed': _finite(cs.vEgo, 2), 'setSpeed': _set_speed(cs), 'accel': _finite(cs.aEgo, 2),
            'gas': int(cs.gasPressed), 'brake': int(cs.brakePressed), 'steerAngle': _finite(cs.steeringAngleDeg, 1),
            'driverTorque': _finite(cs.steeringTorque, 1), 'steerPressed': int(cs.steeringPressed)}
  if kind == 'carControl':
    return {'_lat': bool(event.carControl.latActive), 'longActive': int(event.carControl.longActive)}
  if kind == 'carOutput':
    return {'torqueOutput': _finite(event.carOutput.actuatorsOutput.torque, 3)}
  if kind == 'controlsState':
    lateral = event.controlsState.lateralControlState
    if lateral.which() != 'torqueState':
      return {'desiredLatAccel': None, 'actualLatAccel': None}
    return {'desiredLatAccel': _finite(lateral.torqueState.desiredLateralAccel, 2),
            'actualLatAccel': _finite(lateral.torqueState.actualLateralAccel, 2)}
  if kind == 'selfdriveState':
    sd = event.selfdriveState
    return {'_enabled': bool(sd.enabled), 'experimental': int(sd.experimentalMode),
            '_alert': ' · '.join(text for text in (str(sd.alertText1).strip(), str(sd.alertText2).strip()) if text)[:120]}
  if kind == 'radarState':
    lead = event.radarState.leadOne
    if not lead.present:
      return {'leadDistance': None, 'leadSpeed': None}
    return {'leadDistance': _finite(lead.dRel, 1), 'leadSpeed': _finite(lead.vLead, 2)}
  return {}


def build(events, *, hz: int) -> dict:
  """Telemetry for one segment's decoded events: series on a `hz` grid from the segment start, alerts, frame times."""
  ordered = sorted(((int(event.logMonoTime), event.which(), event) for event in events
                    if int(event.logMonoTime) > 0 and getattr(event, 'valid', True)), key=lambda item: item[0])
  starts = [stamp for stamp, kind, _ in ordered if kind in START_KINDS]
  if not starts:
    raise SegmentTelemetryUnavailable('This segment has no driving data')
  start = min(starts)
  data = [(stamp, kind, event) for stamp, kind, event in ordered if kind not in CAMERA_INDEX.values() and stamp >= start]
  last = data[-1][0] if data else start
  count = min(MAX_SECONDS * hz, (last - start) * hz // 1_000_000_000 + 1)
  step = 1_000_000_000 // hz

  series: dict[str, list] = {name: [] for name in SERIES}
  current: dict[str, object] = dict.fromkeys(SERIES)
  enabled = steering = False
  alert, alert_start, alerts = '', 0.0, []
  first_tick: dict[str, int] = {}
  cursor = 0
  for tick in range(count):
    edge = start + tick * step
    while cursor < len(data) and data[cursor][0] <= edge:
      moment = round((data[cursor][0] - start) / 1e9, 2)
      for key, value in _samples(data[cursor][2], data[cursor][1]).items():
        first_tick.setdefault('state' if key in ('_lat', '_enabled') else key, tick)
        if key == '_lat':
          steering = value
        elif key == '_enabled':
          enabled = value
        elif key == '_alert':
          if value != alert:
            if alert and len(alerts) < MAX_ALERTS:
              alerts.append([alert_start, moment, alert])
            alert, alert_start = value, moment
        else:
          current[key] = value
      cursor += 1
    current['state'] = _state_code(enabled, steering)
    for name in SERIES:
      series[name].append(current[name])
  if alert and len(alerts) < MAX_ALERTS:
    alerts.append([alert_start, round((min(last, start + (count - 1) * step) - start) / 1e9, 2), alert])
  # the first ticks come before some services' first message; their first value stands in rather than a blank
  for name, tick in first_tick.items():
    if name in series and 0 < tick <= hz:
      series[name][:tick] = [series[name][tick]] * tick

  frames: dict[str, list] = {}
  for camera, kind in CAMERA_INDEX.items():
    times: list = []
    for stamp, which, event in ordered:
      if which != kind:
        continue
      index = getattr(event, kind)
      number = int(index.segmentId)
      if not 0 <= number < MAX_FRAMES:
        continue
      eof = int(index.timestampEof)
      captured = eof if abs(stamp - eof) <= FRAME_CLOCK_SLACK_NS else stamp
      if number >= len(times):
        times.extend([None] * (number + 1 - len(times)))
      times[number] = round((captured - start) / 1e9, 3)
    if times:
      frames[camera] = times
  return {'hz': hz, 'count': count, 'startNs': start, 'series': series, 'alerts': alerts, 'frames': frames}


class SegmentTelemetry:
  def __init__(self, root: Path, *, decode_allowed: Callable[[], bool]):
    self.root = root
    self.decode_allowed = decode_allowed
    self.lock = threading.Lock()
    self.decoding = threading.Lock()
    self.cache: OrderedDict[tuple, dict] = OrderedDict()

  def _cached(self, key):
    with self.lock:
      if key in self.cache:
        self.cache.move_to_end(key)
        return self.cache[key]
    return None

  def _read(self, name: str, files: dict) -> tuple[dict, str]:
    try:
      with _closed_source(self.root, name, files, lambda: True, inspect_only=True) as (_, _, _, evidence):
        key = (name, evidence[2], evidence[3])
      if not key[1].startswith('qlog.'):
        raise SegmentTelemetryUnavailable('Driving data needs the segment\'s qlog')
      found = self._cached(key)
      if found is not None:
        return found, key[1]
      if not self.decode_allowed():
        raise SegmentTelemetryWaiting('Driving data is read while the car is parked offroad')
      with self.decoding:
        found = self._cached(key)
        if found is not None:
          return found, key[1]
        with _closed_source(self.root, name, files, lambda: self.decode_allowed()) as (data, codec, current, evidence):
          key = (name, evidence[2], evidence[3])
          if not key[1].startswith('qlog.'):
            raise SegmentTelemetryUnavailable('Driving data needs the segment\'s qlog')
          events = decode_segment(data, codec, cancelled=lambda: not self.decode_allowed(), retain=RETAIN)
          result = build(events, hz=QLOG_HZ)
          if not current():
            raise SegmentTelemetryUnavailable('The segment changed while it was read')
      with self.lock:
        self.cache[key] = result
        self.cache.move_to_end(key)
        while len(self.cache) > CACHE_SEGMENTS:
          self.cache.popitem(last=False)
      return result, key[1]
    except _Incomplete as error:
      if not self.decode_allowed():
        raise SegmentTelemetryWaiting('Driving data is read while the car is parked offroad') from None
      raise SegmentTelemetryUnavailable(str(error) or 'This segment has no readable log') from None
    except LogDecodeError:
      raise SegmentTelemetryUnavailable('This segment\'s log could not be read') from None

  def telemetry(self, segment: dict, camera: str) -> dict:
    name, files = segment.get('segmentName') if isinstance(segment, dict) else None, segment.get('files') if isinstance(segment, dict) else None
    if camera not in CAMERA_INDEX or type(name) is not str or not isinstance(files, dict):
      raise ValueError('Invalid segment selection')
    if not files.get('qlog'):
      raise SegmentTelemetryUnavailable('Driving data needs the segment\'s qlog')
    found, _ = self._read(name, files)
    return {'schemaVersion': SCHEMA_VERSION, 'segmentName': name, 'source': 'qlog',
            'hz': found['hz'], 'count': found['count'], 'startNs': found['startNs'], 'series': found['series'], 'alerts': found['alerts'],
            'camera': camera, 'frameRate': 20, 'frames': found['frames'].get(camera)}
