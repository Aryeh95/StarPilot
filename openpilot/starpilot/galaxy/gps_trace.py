"""GPS trace of a drive: usable fixes from decoded log events, thinned for drawing.

Shared by the route map's live reader (route_trace) and the background drive analysis, which saves each drive's
trace so the map opens without decoding logs.
"""

from __future__ import annotations

from bisect import bisect_left
import math

TRACE_VERSION = 1
STATE_MANUAL, STATE_ENGAGED, STATE_STEERING = 0, 1, 2
MAX_ACCURACY_M = 50.0      # fixes worse than this are left out
MIN_SPACING_M = 8.0        # thinning: keep a point once the car has moved this far
GAP_S = 10.0               # a pause in fixes longer than this starts a new line
MAX_POINTS = 5000
STATE_BACKFILL_NS = 2_000_000_000
STATE_STARTUP_SLACK_NS = 250_000_000
EVENT_WINDOW_NS = 5_000_000_000
EVENT_COOLDOWN_NS = 5_000_000_000
MAX_EVENTS = 64
PLACE_RADIUS_M = 200.0
GPS_SOURCES = ('gpsLocation', 'gpsLocationExternal')
EVENT_KINDS = {
  'userBookmark': 'bookmark',
  'userBookmarkNotPaired': 'bookmark',
  'fcw': 'fcw',
  'stockFcw': 'fcw',
  'aeb': 'fcw',
  'stockAeb': 'fcw',
  'steerTempUnavailable': 'takeover',
  'driverDistracted2': 'attention',
  'driverDistracted3': 'attention',
  'driverUnresponsive2': 'attention',
  'driverUnresponsive3': 'attention',
}


def _state_code(enabled: bool, steering: bool) -> int:
  return STATE_STEERING if steering else STATE_ENGAGED if enabled else STATE_MANUAL


def segment_scan(events) -> dict:
  """Per-segment fixes by GPS source, engagement boundaries, and notable event transitions."""
  enabled: bool | None = None
  steering: bool | None = None
  first_state_ns: int | None = None
  startup_enabled: bool | None = None
  startup_steering: bool | None = None
  by_source: dict[str, list] = {'gpsLocation': [], 'gpsLocationExternal': []}
  event_frames: list[tuple[int, frozenset[str]]] = []
  for event in events:
    if not getattr(event, 'valid', True):
      continue
    stamp = int(event.logMonoTime)
    if stamp < 0:
      continue
    kind = event.which()
    if kind == 'selfdriveState':
      enabled = bool(event.selfdriveState.enabled)
      if first_state_ns is None:
        first_state_ns = stamp
      if startup_enabled is None and stamp - first_state_ns <= STATE_STARTUP_SLACK_NS:
        startup_enabled = enabled
    elif kind == 'carControl':
      steering = bool(event.carControl.latActive)
      if first_state_ns is None:
        first_state_ns = stamp
      if startup_steering is None and stamp - first_state_ns <= STATE_STARTUP_SLACK_NS:
        startup_steering = steering
    elif kind == 'onroadEvents':
      mapped = frozenset(EVENT_KINDS[name] for item in event.onroadEvents
                         if (name := str(item.name).split('.')[-1]) in EVENT_KINDS)
      if not event_frames or mapped != event_frames[-1][1]:
        event_frames.append((stamp, mapped))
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
      by_source[kind].append((stamp, latitude, longitude, speed if math.isfinite(speed) and speed >= 0 else None,
                              enabled, steering))
  return {
    'gpsLocation': by_source['gpsLocation'],
    'gpsLocationExternal': by_source['gpsLocationExternal'],
    'firstStateNs': first_state_ns,
    'startupEnabled': startup_enabled,
    'startupSteering': startup_steering,
    'endEnabled': enabled,
    'endSteering': steering,
    'events': event_frames,
  }


def resolve_segments(scans: list[tuple[int | None, dict | None]]) -> tuple[list[tuple], list[tuple]]:
  """Combine per-segment scans using one GPS receiver for the whole route, carrying state across contiguous segments."""
  source = max(GPS_SOURCES, key=lambda key: sum(len(scan[key]) for _, scan in scans if scan is not None))
  points: list[tuple] = []
  raw_events: list[tuple[int, str, int | None]] = []
  carry_enabled: bool | None = None
  carry_steering: bool | None = None
  active_events: frozenset[str] = frozenset()
  last_event_ns: dict[str, int] = {}
  previous_number: int | None = None
  for number, scan in scans:
    contiguous = (scan is not None and previous_number is not None and type(number) is int and number == previous_number + 1)
    if not contiguous:
      carry_enabled = carry_steering = None
      active_events = frozenset()
    previous_number = number if type(number) is int else None
    if scan is None:
      carry_enabled = carry_steering = None
      active_events = frozenset()
      continue
    first_ns = scan['firstStateNs']
    for stamp, latitude, longitude, speed, fix_enabled, fix_steering in scan[source]:
      en = fix_enabled if fix_enabled is not None else carry_enabled
      st = fix_steering if fix_steering is not None else carry_steering
      if first_ns is not None and stamp < first_ns and first_ns - stamp <= STATE_BACKFILL_NS:
        if en is None and scan['startupEnabled'] is not None:
          en = scan['startupEnabled']
        if st is None and scan['startupSteering'] is not None:
          st = scan['startupSteering']
      points.append((stamp, latitude, longitude, speed, _state_code(bool(en), bool(st)), number))
    if scan['endEnabled'] is not None:
      carry_enabled = scan['endEnabled']
    if scan['endSteering'] is not None:
      carry_steering = scan['endSteering']
    for stamp, mapped in scan['events']:
      for kind_key in sorted(mapped - active_events):
        if len(raw_events) < MAX_EVENTS and (kind_key not in last_event_ns or stamp - last_event_ns[kind_key] >= EVENT_COOLDOWN_NS):
          raw_events.append((stamp, kind_key, number))
          last_event_ns[kind_key] = stamp
      active_events = mapped

  if not points or not raw_events:
    return points, []
  ordered_points = sorted(points, key=lambda item: item[0])
  stamps = [item[0] for item in ordered_points]
  paired_events: list[tuple] = []
  for stamp, kind_key, number in raw_events:
    idx = bisect_left(stamps, stamp)
    candidates = []
    if idx < len(ordered_points):
      candidates.append(ordered_points[idx])
    if idx > 0:
      candidates.append(ordered_points[idx - 1])
    nearest = min(candidates, key=lambda item: abs(item[0] - stamp))
    if abs(nearest[0] - stamp) <= EVENT_WINDOW_NS:
      paired_events.append((stamp, nearest[1], nearest[2], kind_key, number if number is not None else nearest[5]))
  return points, paired_events


def segment_points(events) -> list[tuple[int, float, float, float | None, int]]:
  """(logMonoTime ns, latitude, longitude, speed m/s or None, state) for each usable fix, from one source."""
  points, _ = resolve_segments([(0, segment_scan(events))])
  return [point[:5] for point in points]


def _distance_m(a, b) -> float:
  north = (b[1] - a[1]) * 111_320.0
  east = (b[2] - a[2]) * 111_320.0 * math.cos(math.radians((a[1] + b[1]) / 2))
  return math.hypot(north, east)


def thin(points: list[tuple]) -> tuple[list[tuple], list[int]]:
  """Points kept for drawing and the indices where a new line starts (after a gap in received fixes)."""
  kept: list[tuple] = []
  breaks: list[int] = []
  pending_break = False
  for index, point in enumerate(points):
    if not kept:
      kept.append(point)
      continue
    if (point[0] - points[index - 1][0]) / 1e9 > GAP_S:
      pending_break = True
    last = kept[-1]
    if pending_break or point[4] != last[4] or _distance_m(last, point) >= MIN_SPACING_M or index == len(points) - 1:
      if pending_break:
        breaks.append(len(kept))
        pending_break = False
      kept.append(point)
  if len(kept) > MAX_POINTS:
    break_set = set(breaks)
    transitions = set()
    for i in range(1, len(kept)):
      if kept[i][4] != kept[i - 1][4]:
        transitions.add(i)
        if i not in break_set:
          transitions.add(i - 1)
    anchors = {0, len(kept) - 1, *breaks}
    must = anchors | transitions
    if len(must) >= MAX_POINTS:
      if len(anchors) >= MAX_POINTS:
        ordered_anchors = sorted(anchors)
        step = (len(ordered_anchors) - 1) / (MAX_POINTS - 1)
        keep = sorted({0, len(kept) - 1} | {ordered_anchors[round(i * step)] for i in range(MAX_POINTS)})[:MAX_POINTS]
      else:
        extra = sorted(transitions - anchors)
        slots = MAX_POINTS - len(anchors)
        step = len(extra) / slots
        keep = sorted(anchors | {extra[int(i * step)] for i in range(slots)})
    else:
      candidates = [i for i in range(len(kept)) if i not in must]
      slots = MAX_POINTS - len(must)
      step = len(candidates) / slots
      keep = sorted(must | {candidates[int(i * step)] for i in range(slots)})
    remapped: list[int] = []
    b_idx = 0
    for new_idx in range(1, len(keep)):
      prev_old, cur_old = keep[new_idx - 1], keep[new_idx]
      while b_idx < len(breaks) and breaks[b_idx] <= prev_old:
        b_idx += 1
      if b_idx < len(breaks) and breaks[b_idx] <= cur_old:
        remapped.append(new_idx)
    kept = [kept[i] for i in keep]
    breaks = remapped
  return kept, breaks


def encode(points: list[tuple], events: list[tuple] | tuple = ()) -> dict:
  """(logMonoTime ns, latitude, longitude, speed, state, segment number) tuples, any order, to the map's JSON."""
  kept, breaks = thin(sorted(points, key=lambda point: point[0]))
  start = kept[0][0] if kept else 0
  encoded_events = []
  if kept and events:
    for stamp, lat, lon, kind_key, seg in sorted(events, key=lambda item: item[0])[:MAX_EVENTS]:
      encoded_events.append([round(lat, 6), round(lon, 6), round(max(0.0, (stamp - start) / 1e9), 1), kind_key, seg])
  return {
    # [latitude, longitude, seconds from the first fix, speed m/s or null, state, segment number]
    'points': [[round(p[1], 6), round(p[2], 6), round((p[0] - start) / 1e9, 1),
                None if p[3] is None else round(p[3], 1), p[4], p[5]] for p in kept],
    'breaks': breaks,
    'events': encoded_events,
    'states': {'manual': STATE_MANUAL, 'engaged': STATE_ENGAGED, 'steering': STATE_STEERING},
  }


def place_label(endpoints, favorites, *, radius_m: float = PLACE_RADIUS_M) -> str | None:
  """Match [startLat, startLon, endLat, endLon] against saved Navigation favorites completely offline."""
  if not isinstance(endpoints, (list, tuple)) or len(endpoints) != 4 or not isinstance(favorites, list) or not favorites:
    return None
  places = []
  for item in favorites:
    if not isinstance(item, dict):
      continue
    lat, lon = item.get('latitude'), item.get('longitude')
    if type(lat) not in (int, float) or type(lon) not in (int, float) or not (math.isfinite(lat) and math.isfinite(lon)):
      continue
    label = item.get('label')
    name = 'Home' if label == 'home' else 'Work' if label == 'work' else str(item.get('name') or '').strip()
    if name:
      places.append((float(lat), float(lon), name))
  if not places:
    return None

  def nearest(lat, lon) -> str | None:
    if type(lat) not in (int, float) or type(lon) not in (int, float) or not (math.isfinite(lat) and math.isfinite(lon)):
      return None
    best_name, best_dist = None, radius_m
    for plat, plon, pname in places:
      dist = _distance_m((0, lat, lon), (0, plat, plon))
      if dist <= best_dist:
        best_dist = dist
        best_name = pname
    return best_name

  origin = nearest(endpoints[0], endpoints[1])
  destination = nearest(endpoints[2], endpoints[3])
  if origin and destination:
    return f'{origin} \u2192 {destination}'
  if origin:
    return f'From {origin}'
  if destination:
    return f'To {destination}'
  return None
