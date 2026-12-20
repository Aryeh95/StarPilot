"""Radar-tracked cars in the next lanes, drawn on the large layout like StarPilot's lead line (path_markers).

Each is a narrower strip on the road at the car, with a dark edge so it reads against gray asphalt and light concrete
alike, and the lead readout in smaller text; all of it follows the Lead Size. A strip that would touch the lead line is
left out, and a label goes below its strip, else above it, else not at all, so nothing drawn here overlaps the lead
line, its readout, the stop line or the other side's car.
"""
import math
from types import SimpleNamespace

import numpy as np

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.controls.radard import RADAR_TO_CAMERA
from openpilot.starpilot.ui.appearance_preferences import format_lead_info
from openpilot.starpilot.ui.path_markers import LEAD_OPACITY, MAX_DRAW_DISTANCE, LeadMarker, bounds
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.road_colors import lead_marker_color
from openpilot.selfdrive.ui.ui_state import UIStatus
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.shader_polygon import draw_polygon

SERVICE = 'starpilotRadarState'
# Shares of the lead line's size, at every Lead Size: at Standard a side line is 0.7 m half-width against the lead
# line's 0.9 m, capped at 18% of the screen against 30%, so side by side the three keep a gap.
WIDTH_SHARE = 0.78
CAP_SHARE = 0.6
TEXT_SHARE = 0.75
OPACITY = 0.85  # of the lead line's calm opacity
# A translucent white strip alone all but vanishes on gray asphalt, so each side line gets a dark edge just outside it.
EDGE_PX = 3.0
EDGE_SHARE = 1.2  # the edge's opacity as a share of the strip's own
MAX_AGE_S = 0.5  # older adjacent data is not drawn (radard stops sending it when the feature is off)
CLEAR = 4  # px kept between a side line or label and anything else drawn


def grown(strip, px: float) -> np.ndarray:
  """The strip's outline moved px outward on every side (a mitred offset), keeping its point order."""
  pts = np.asarray(strip, dtype=float)
  n = len(pts)
  area = 0.5 * float(np.sum(pts[:, 0] * np.roll(pts[:, 1], -1) - np.roll(pts[:, 0], -1) * pts[:, 1]))
  if n < 3 or abs(area) < 1e-9:
    return pts.copy()
  sign = 1.0 if area > 0 else -1.0
  out = pts.copy()
  for i in range(n):
    normals = []
    for a, b in ((pts[i - 1], pts[i]), (pts[i], pts[(i + 1) % n])):
      d = b - a
      length = math.hypot(d[0], d[1])
      if length > 1e-6:
        normals.append(sign * np.array([d[1], -d[0]]) / length)
    if not normals:
      continue
    miter = sum(normals)
    size = math.hypot(miter[0], miter[1])
    if size < 1e-6:
      continue
    miter /= size
    out[i] = pts[i] + miter * px / max(float(np.dot(miter, normals[0])), 0.5)
  return out


def draw_edge(strip, alpha: float) -> None:
  """A dark line just outside the strip, so its fill keeps its own color."""
  loop = [rl.Vector2(float(x), float(y)) for x, y in grown(strip, EDGE_PX / 2)]
  if len(loop) < 3:
    return
  loop.append(loop[0])
  rl.draw_spline_linear(loop, len(loop), EDGE_PX, rl.Color(0, 0, 0, int(255 * min(1.0, alpha * EDGE_SHARE))))


def _grow(r: rl.Rectangle, px: float) -> rl.Rectangle:
  return rl.Rectangle(r.x - px, r.y - px, r.width + 2 * px, r.height + 2 * px)


class SideCar:
  def __init__(self):
    self.lead = LeadMarker()  # the same glide along the road as the lead line
    self.y_filter = FirstOrderFilter(0.0, 0.2, 1 / gui_app.target_fps, initialized=False)
    self.strip = None
    self.box: rl.Rectangle | None = None

  def lose(self) -> None:
    self.lead.lose()
    self.y_filter.initialized = False
    self.strip = self.box = None


class AdjacentMarkers:
  """Mixed into the large model renderer before PathMarkers, whose road strip, sizes and readout layout it shares."""

  def _init_adjacent(self):
    self._sides = (SideCar(), SideCar())

  def _adjacent_candidates(self, sm):
    if SERVICE not in sm.data or not sm.valid.get(SERVICE, False):
      return None
    # in UI frames, which also hold in replay, where the receive clock isn't the wall clock
    if sm.frame - sm.recv_frame[SERVICE] > MAX_AGE_S * gui_app.target_fps:
      return None
    qa = sm[SERVICE].qualifiedAdjacent
    return qa.left, qa.right

  def _update_adjacent(self, sm):
    """Runs every frame after _update_markers, which it relies on for the lead line's box."""
    candidates = self._adjacent_candidates(sm) if self._marker_input().adjacent else None
    path = self._path.raw_points
    v_ego = float(sm['carState'].vEgo) if sm.valid['carState'] else None
    calm = LEAD_OPACITY[self._visual_status() == UIStatus.DISENGAGED][0] * OPACITY
    lead_half_width, lead_cap, _ = self._lead_size()
    half_width, cap = lead_half_width * WIDTH_SHARE, lead_cap * CAP_SHARE
    for side, candidate in zip(self._sides, candidates or (None, None), strict=True):
      shown = False
      if candidate is not None and candidate.present and len(path) > 1:
        d, lateral, speed = float(candidate.distanceM), float(candidate.lateralM), float(candidate.speedMps)
        if all(math.isfinite(x) for x in (d, lateral, speed)) and 0 < d and d + RADAR_TO_CAMERA < MAX_DRAW_DISTANCE:
          info = SimpleNamespace(present=True, dRel=d, vLead=max(speed, 0.0),
                                 vRel=speed - v_ego if v_ego is not None and math.isfinite(v_ego) else None)
          side.lead.follow(d + RADAR_TO_CAMERA, info)
          # radar lateral is to the left; the path's y is to the right
          if not side.y_filter.initialized:
            side.y_filter.x, side.y_filter.initialized = -lateral, True
          y = side.y_filter.update(-lateral)
          strip = self._road_strip(side.lead.d_filter.x, y - half_width, y + half_width, cap=cap, hold=True)
          if strip is not None:
            # off to the side the strip's depth runs mostly sideways toward the vanishing point, which would leave it a
            # few px tall; give it the lead line's minimum height on screen
            far, near, min_px = strip[[1, 2], 1].mean(), strip[[0, 3], 1].mean(), self.LINE_PX[0] * self._lead_size()[2]
            if near - far < min_px:
              strip[[0, 3], 1] = strip[[1, 2], 1] + min_px
            box = bounds(strip)
            lead_box = self._lead.box
            if lead_box is None or not rl.check_collision_recs(_grow(box, CLEAR), lead_box):
              side.strip, side.box, shown = strip, box, True
      if not shown:
        side.lose()
      side.lead.fade_filter.update(calm if shown else 0.0)
    # two side cars at the same spot on screen (a wide car read on both sides) would draw over each other
    left, right = self._sides
    if left.box is not None and right.box is not None and rl.check_collision_recs(_grow(left.box, CLEAR), right.box):
      far = left if left.lead.d_filter.x > right.lead.d_filter.x else right
      far.strip = far.box = None

  def _lead_label_box(self) -> rl.Rectangle | None:
    """Where _draw_markers put the lead line's readout, to keep the side labels off it."""
    lead = self._lead
    if lead.box is None or lead.info is None:
      return None
    markers = self._marker_input()
    text = format_lead_info(lead.info, markers.info_mode, markers.metric)
    if not text:
      return None
    scale = self._lead_size()[2]
    _, width, height, _ = self._lead_info_layout(lead.box, text, self.LEAD_INFO_FONT * scale, self.LEAD_INFO_MIN * scale)
    return self._lead_info_place(lead.box, width, height, self._stop_point.box)

  def _draw_adjacent(self):
    if not self._paint:
      return
    taken = [r for r in (self._lead.box, self._stop_point.box, self._lead_label_box()) if r is not None]
    markers = self._marker_input()
    drawn = [side for side in self._sides if side.strip is not None and side.box is not None and side.lead.fade_filter.x >= 0.01]
    taken += [side.box for side in drawn]
    rect, gap = self._rect, self.LINE_PX[1]
    scale = self._lead_size()[2] * TEXT_SHARE
    for side in drawn:
      alpha = side.lead.fade_filter.x
      color = lead_marker_color(self.road_style, alpha)
      draw_polygon(self._rect, side.strip, color if color is not None else rl.Color(255, 255, 255, int(255 * alpha)))
      draw_edge(side.strip, alpha)
      text = format_lead_info(side.lead.info, markers.info_mode, markers.metric) if side.lead.info is not None else ""
      if not text:
        continue
      lines, width, height, fade = self._lead_info_layout(side.box, text, self.LEAD_INFO_FONT * scale, self.LEAD_INFO_MIN * scale)
      text_alpha = min(1.0, alpha / LEAD_OPACITY[True][0]) * fade
      if text_alpha <= 0:
        continue
      others = [r for r in taken if r is not side.box]
      for above in (False, True):
        label = self._lead_info_rect(side.box, width, height, above)
        on_screen = rect.y + gap <= label.y and label.y + height <= rect.y + rect.height - gap
        if on_screen and not any(rl.check_collision_recs(_grow(label, CLEAR), r) for r in others):
          self._draw_info_lines(lines, label, text_alpha)
          taken.append(label)
          break
