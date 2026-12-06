"""GPS trace of one local route for Galaxy's route map.

Reads each closed segment's qlog (or full rlog when that is all there is) through drive_analysis's guarded reader and
keeps only GPS fixes and the engagement state. Segments never change once closed, so each one is decoded once and
cached by its file identity. Decoding only happens while the car is parked offroad; a route already read is served
any time. Open, missing or unreadable segments leave a gap instead of failing the route.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import math
from pathlib import Path
import threading
import time

from openpilot.starpilot.flm.log_decode import LogDecodeError, decode_segment
from openpilot.starpilot.galaxy.drive_analysis import _closed_source, _Incomplete

TRACE_VERSION = 1
STATE_MANUAL, STATE_ENGAGED, STATE_STEERING = 0, 1, 2
MAX_ACCURACY_M = 50.0      # fixes worse than this are left out
MIN_SPACING_M = 8.0        # thinning: keep a point once the car has moved this far
GAP_S = 10.0               # a pause in fixes longer than this starts a new line
MAX_POINTS = 5000
MAX_SEGMENTS = 512
CACHE_SEGMENTS = 2048
REQUEST_BUDGET_S = 6.0     # decoding per request; the page asks again for the rest
RETAIN = frozenset(('gpsLocation', 'gpsLocationExternal', 'carControl', 'selfdriveState'))


class RouteTraceUnavailable(Exception):
  pass


def segment_points(events) -> list[tuple[int, float, float, float | None, int]]:
  """(logMonoTime ns, latitude, longitude, speed m/s or None, state) for each usable fix, from one source."""
  enabled = steering = False
  by_source: dict[str, list] = {'gpsLocation': [], 'gpsLocationExternal': []}
  for event in events:
    kind = event.which()
    if kind == 'selfdriveState':
      enabled = bool(event.selfdriveState.enabled)
    elif kind == 'carControl':
      steering = bool(event.carControl.latActive)
    elif kind in by_source:
      fix = getattr(event, kind)
      if not fix.hasFix:
        continue
      latitude, longitude = float(fix.latitude), float(fix.longitude)
      if not (math.isfinite(latitude) and math.isfinite(longitude) and -90 <= latitude <= 90 and -180 <= longitude <= 180) or \
         (abs(latitude) < 1e-6 and abs(longitude) < 1e-6):
        continue
      accuracy = float(fix.horizontalAccuracy)
      if math.isfinite(accuracy) and accuracy > MAX_ACCURACY_M:
        continue
      speed = float(fix.speed)
      state = STATE_STEERING if steering else STATE_ENGAGED if enabled else STATE_MANUAL
      by_source[kind].append((int(event.logMonoTime), latitude, longitude, speed if math.isfinite(speed) and speed >= 0 else None, state))
  # one receiver's fixes only: mixing two would zigzag between their errors
  return max(by_source.values(), key=len)


def _distance_m(a, b) -> float:
  north = (b[1] - a[1]) * 111_320.0
  east = (b[2] - a[2]) * 111_320.0 * math.cos(math.radians((a[1] + b[1]) / 2))
  return math.hypot(north, east)


def thin(points: list[tuple]) -> tuple[list[tuple], list[int]]:
  """Points kept for drawing and the indices where a new line starts (after a gap)."""
  kept: list[tuple] = []
  breaks: list[int] = []
  for index, point in enumerate(points):
    if not kept:
      kept.append(point)
      continue
    last = kept[-1]
    gap = (point[0] - last[0]) / 1e9 > GAP_S
    if gap:
      breaks.append(len(kept))
    if gap or point[4] != last[4] or _distance_m(last, point) >= MIN_SPACING_M or index == len(points) - 1:
      kept.append(point)
  if len(kept) > MAX_POINTS:
    # keep line starts and state changes, stride the rest
    must = {0, len(kept) - 1, *breaks} | {i for i in range(1, len(kept)) if kept[i][4] != kept[i - 1][4]}
    stride = math.ceil(len(kept) / MAX_POINTS)
    keep = sorted(must | set(range(0, len(kept), stride)))
    position = {old: new for new, old in enumerate(keep)}
    kept = [kept[i] for i in keep]
    breaks = [position[b] for b in breaks if b in position]
  return kept, breaks


class RouteTrace:
  def __init__(self, root: Path, *, decode_allowed: Callable[[], bool], clock: Callable[[], float] = time.monotonic):
    self.root = root
    self.decode_allowed = decode_allowed
    self.clock = clock
    self.lock = threading.Lock()
    self.cache: OrderedDict[tuple, list] = OrderedDict()

  def _cached(self, key):
    with self.lock:
      if key in self.cache:
        self.cache.move_to_end(key)
        return self.cache[key]
    return None

  def _store(self, key, points):
    with self.lock:
      self.cache[key] = points
      self.cache.move_to_end(key)
      while len(self.cache) > CACHE_SEGMENTS:
        self.cache.popitem(last=False)

  def _segment(self, name: str, files: dict, *, may_decode: bool, deadline: float):
    """(points, False) when read; (None, True) when it can be read later; (None, False) when it never can (a gap)."""
    try:
      with _closed_source(self.root, name, files, lambda: True, inspect_only=True) as (_, _, _, evidence):
        key = (name, evidence[2], evidence[3])
      cached = self._cached(key)
      if cached is not None:
        return cached, False
      if not may_decode or self.clock() > deadline:
        return None, True
      with _closed_source(self.root, name, files, lambda: self.decode_allowed()) as (data, codec, current, evidence):
        key = (name, evidence[2], evidence[3])
        events = decode_segment(data, codec, cancelled=lambda: not self.decode_allowed(), retain=RETAIN)
        points = segment_points(events)
        if not current():
          return None, True
      self._store(key, points)
      return points, False
    except (_Incomplete, LogDecodeError):
      if not self.decode_allowed():
        return None, True
      return None, False  # open, missing or damaged: a gap

  def trace(self, route: dict) -> dict:
    route_id = route.get('routeId') if isinstance(route, dict) else None
    segments = route.get('segments') if isinstance(route, dict) else None
    if type(route_id) is not str or type(segments) is not list or len(segments) > MAX_SEGMENTS:
      raise RouteTraceUnavailable('Invalid route')
    may_decode = bool(self.decode_allowed())
    deadline = self.clock() + REQUEST_BUDGET_S
    points: list[tuple] = []
    pending = unavailable = 0
    for segment in sorted(segments, key=lambda item: item.get('number') or 0):
      name, files = segment.get('segmentName'), segment.get('files')
      if type(name) is not str or not isinstance(files, dict) or not (files.get('qlog') or files.get('rlog')):
        unavailable += 1
        continue
      found, later = self._segment(name, files, may_decode=may_decode, deadline=deadline)
      if found is None:
        pending += later
        unavailable += not later
      else:
        points.extend((*point, segment.get('number')) for point in found)
    points.sort(key=lambda point: point[0])
    kept, breaks = thin(points)
    start = kept[0][0] if kept else 0
    return {
      'schemaVersion': TRACE_VERSION, 'routeId': route_id,
      # [latitude, longitude, seconds from the first fix, speed m/s or null, state, segment number]
      'points': [[round(p[1], 6), round(p[2], 6), round((p[0] - start) / 1e9, 1),
                  None if p[3] is None else round(p[3], 1), p[4], p[5]] for p in kept],
      'breaks': breaks,
      'states': {'manual': STATE_MANUAL, 'engaged': STATE_ENGAGED, 'steering': STATE_STEERING},
      'segments': len(segments), 'pending': pending, 'unavailable': unavailable,
      'complete': pending == 0,
      'waitingForParked': pending > 0 and not may_decode,
    }
