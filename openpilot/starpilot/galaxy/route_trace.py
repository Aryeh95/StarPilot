"""GPS trace of one local route for Galaxy's route map.

Reads each closed segment's qlog (or full rlog when that is all there is) through drive_analysis's guarded reader and
keeps only GPS fixes and the engagement state. Segments never change once closed, so each one is decoded once and
cached by its file identity. Decoding only happens while the car is parked offroad; a route already read is served
any time. Open, missing or unreadable segments leave a gap instead of failing the route.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
import threading
import time

from openpilot.starpilot.flm.log_decode import LogDecodeError, decode_segment
from openpilot.starpilot.galaxy.drive_analysis import _closed_source, _Incomplete
from openpilot.starpilot.galaxy.gps_trace import (MAX_POINTS, STATE_ENGAGED, STATE_MANUAL, STATE_STEERING,  # noqa: F401
                                                  TRACE_VERSION, encode, resolve_segments, segment_points,
                                                  segment_scan, thin, wall_offset_ns)  # re-exported for callers

MAX_SEGMENTS = 512
CACHE_SEGMENTS = 2048
REQUEST_BUDGET_S = 6.0     # decoding per request; the page asks again for the rest
RETAIN = frozenset(('gpsLocation', 'gpsLocationExternal', 'carControl', 'selfdriveState', 'onroadEvents'))


class RouteTraceUnavailable(Exception):
  pass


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
        scan = segment_scan(events)
        if not current():
          return None, True
      self._store(key, scan)
      return scan, False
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
    scans: list[tuple[int | None, dict | None]] = []
    pending = unavailable = 0
    for segment in sorted(segments, key=lambda item: item.get('number') or 0):
      number = segment.get('number')
      name, files = segment.get('segmentName'), segment.get('files')
      if type(name) is not str or not isinstance(files, dict) or not (files.get('qlog') or files.get('rlog')):
        unavailable += 1
        scans.append((number, None))
        continue
      found, later = self._segment(name, files, may_decode=may_decode, deadline=deadline)
      if found is None:
        pending += later
        unavailable += not later
      scans.append((number, found))
    points, events = resolve_segments(scans)
    return {
      'schemaVersion': TRACE_VERSION, 'routeId': route_id, **encode(points, events, wall_offset_ns(scans)), 'source': 'live',
      'segments': len(segments), 'pending': pending, 'unavailable': unavailable,
      'complete': pending == 0,
      'waitingForParked': pending > 0 and not may_decode,
    }
