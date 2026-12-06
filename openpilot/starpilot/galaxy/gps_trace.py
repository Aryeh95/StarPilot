"""GPS trace of a drive: usable fixes from decoded log events, thinned for drawing.

Shared by the route map's live reader (route_trace) and the background drive analysis, which saves each drive's
trace so the map opens without decoding logs.
"""

from __future__ import annotations

import math

TRACE_VERSION = 1
STATE_MANUAL, STATE_ENGAGED, STATE_STEERING = 0, 1, 2
MAX_ACCURACY_M = 50.0      # fixes worse than this are left out
MIN_SPACING_M = 8.0        # thinning: keep a point once the car has moved this far
GAP_S = 10.0               # a pause in fixes longer than this starts a new line
MAX_POINTS = 5000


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


def encode(points: list[tuple]) -> dict:
  """(logMonoTime ns, latitude, longitude, speed, state, segment number) tuples, any order, to the map's JSON."""
  kept, breaks = thin(sorted(points, key=lambda point: point[0]))
  start = kept[0][0] if kept else 0
  return {
    # [latitude, longitude, seconds from the first fix, speed m/s or null, state, segment number]
    'points': [[round(p[1], 6), round(p[2], 6), round((p[0] - start) / 1e9, 1),
                None if p[3] is None else round(p[3], 1), p[4], p[5]] for p in kept],
    'breaks': breaks,
    'states': {'manual': STATE_MANUAL, 'engaged': STATE_ENGAGED, 'steering': STATE_STEERING},
  }
