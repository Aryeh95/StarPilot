"""Radar-tracked cars in the next lanes, drawn on the large layout like StarPilot's lead line (path_markers).

Each is a narrower, dimmer strip on the road at the car, with the lead readout in smaller text. A strip that would
touch the lead line is left out, and a label goes below its strip, else above it, else not at all, so nothing drawn
here overlaps the lead line, its readout, the stop line or the other side's car.
"""
import math
from types import SimpleNamespace

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.controls.radard import RADAR_TO_CAMERA
from openpilot.starpilot.ui.appearance_preferences import format_lead_info
from openpilot.starpilot.ui.path_markers import LEAD_OPACITY, MAX_DRAW_DISTANCE, TEXT_MIN, LeadMarker, bounds
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.road_colors import lead_marker_color
from openpilot.selfdrive.ui.ui_state import UIStatus
from openpilot.system.ui.lib.application import FONT_SCALE, FontWeight, gui_app
from openpilot.system.ui.lib.shader_polygon import draw_polygon
from openpilot.system.ui.lib.text_measure import measure_text_cached

SERVICE = 'starpilotRadarState'
HALF_WIDTH = 0.7  # m; the lead line's is 0.9, so side by side the three keep a gap
WIDTH_CAP = 0.18  # a side line is never wider than this share of the screen (the lead line's cap is 0.3)
OPACITY = 0.6  # of the lead line's calm opacity
FONT_SCALE_SIDE = 0.75  # of the lead line's text size
MAX_AGE_S = 0.5  # older adjacent data is not drawn (radard stops sending it when the feature is off)
CLEAR = 4  # px kept between a side line or label and anything else drawn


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
  """Mixed into the large model renderer after PathMarkers, whose road strip, lead line and text sizes it shares."""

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
    for side, candidate in zip(self._sides, candidates or (None, None), strict=True):
      shown = False
      if candidate is not None and candidate.present and len(path) > 1:
        d, lateral, speed = float(candidate.distanceM), float(candidate.lateralM), float(candidate.speedMps)
        if all(math.isfinite(x) for x in (d, lateral, speed)) and 0 < d and d + RADAR_TO_CAMERA < MAX_DRAW_DISTANCE:
          info = SimpleNamespace(present=True, dRel=d, vLead=max(speed, 0.0),
                                 vRel=speed - v_ego if v_ego is not None and math.isfinite(v_ego) else None)
          side.lead.follow(d + RADAR_TO_CAMERA, info)
          # radar lateral is to the left; the path's y is to the right
          y = side.y_filter.update(-lateral) if side.y_filter.initialized else self._init_y(side, -lateral)
          strip = self._road_strip(side.lead.d_filter.x, y - HALF_WIDTH, y + HALF_WIDTH, cap=False, hold=True)
          if strip is not None:
            width = float(strip[:, 0].max() - strip[:, 0].min())
            if width > WIDTH_CAP * self._rect.width:
              mid = float(strip[:, 0].mean())
              strip[:, 0] = mid + (strip[:, 0] - mid) * (WIDTH_CAP * self._rect.width / width)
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

  @staticmethod
  def _init_y(side: SideCar, y: float) -> float:
    side.y_filter.x, side.y_filter.initialized = y, True
    return y

  def _label_layout(self, line: rl.Rectangle, text: str, cap: float, alpha: float):
    """Size and lines for a readout as PathMarkers._draw_lead_info lays it out; None when it would be faded out."""
    font = gui_app.font(FontWeight.SEMI_BOLD)
    number, _, unit = text.partition(" ")
    widest = max(measure_text_cached(font, number, round(cap)).x, measure_text_cached(font, unit, round(cap * self.UNIT_SCALE)).x)
    size = max(cap * min(1.0, line.width / widest), self.LEAD_INFO_MIN) if widest > 0 else 0.0
    alpha *= min(max((size - TEXT_MIN + 2) / 2, 0.0), 1.0)
    if alpha <= 0:
      return None
    lines = [(number, size, measure_text_cached(font, number, round(size)).x)]
    if unit:
      unit_size = size * self.UNIT_SCALE
      lines.append((unit, unit_size, measure_text_cached(font, unit, round(unit_size)).x))
    width, height = max(w for _, _, w in lines), sum(s for _, s, _ in lines) * FONT_SCALE
    return lines, width, height, alpha

  def _label_rect(self, line: rl.Rectangle, width: float, height: float, above: bool) -> rl.Rectangle:
    gap, rect = self.LINE_PX[1], self._rect
    center = min(max(line.x + line.width / 2, rect.x + gap + width / 2), rect.x + rect.width - gap - width / 2)
    y = line.y - gap - height if above else line.y + line.height + gap
    return rl.Rectangle(center - width / 2, y, width, height)

  def _lead_label_box(self) -> rl.Rectangle | None:
    """Where _draw_markers put the lead line's readout, to keep the side labels off it."""
    lead, stop = self._lead, self._stop_point
    if lead.box is None or lead.info is None:
      return None
    markers = self._marker_input()
    text = format_lead_info(lead.info, markers.info_mode, markers.metric)
    layout = self._label_layout(lead.box, text, self.LEAD_INFO_FONT, 1.0) if text else None
    if layout is None:
      return None
    _, width, height, _ = layout
    rect, gap = self._rect, self.LINE_PX[1]
    below = self._label_rect(lead.box, width, height, False)
    if below.y + height > rect.y + rect.height - gap or (stop.box is not None and rl.check_collision_recs(below, stop.box)):
      return self._label_rect(lead.box, width, height, True)
    return below

  def _draw_adjacent(self):
    if not self._paint:
      return
    taken = [r for r in (self._lead.box, self._stop_point.box, self._lead_label_box()) if r is not None]
    markers = self._marker_input()
    drawn = [side for side in self._sides if side.strip is not None and side.box is not None and side.lead.fade_filter.x >= 0.01]
    for side in drawn:
      taken.append(side.box)
    rect, gap = self._rect, self.LINE_PX[1]
    for side in drawn:
      alpha = side.lead.fade_filter.x
      color = lead_marker_color(self.road_style, alpha)
      draw_polygon(self._rect, side.strip, color if color is not None else rl.Color(255, 255, 255, int(255 * alpha)))
      text = format_lead_info(side.lead.info, markers.info_mode, markers.metric) if side.lead.info is not None else ""
      layout = self._label_layout(side.box, text, self.LEAD_INFO_FONT * FONT_SCALE_SIDE, min(1.0, alpha / LEAD_OPACITY[True][0])) \
        if text else None
      if layout is None:
        continue
      lines, width, height, text_alpha = layout
      others = [r for r in taken if r is not side.box]
      for above in (False, True):
        label = self._label_rect(side.box, width, height, above)
        on_screen = rect.y + gap <= label.y and label.y + height <= rect.y + rect.height - gap
        if on_screen and not any(rl.check_collision_recs(_grow(label, CLEAR), r) for r in others):
          self._draw_label(lines, label, text_alpha)
          taken.append(label)
          break

  @staticmethod
  def _draw_label(lines, label: rl.Rectangle, alpha: float):
    font = gui_app.font(FontWeight.SEMI_BOLD)
    a, center, y = int(255 * alpha), label.x + label.width / 2, label.y
    for text, size, text_width in lines:
      x, o = center - text_width / 2, max(1, round(size / 30))
      for dx, dy in ((-o, -o), (0, -o), (o, -o), (-o, 0), (o, 0), (-o, o), (0, o), (o, o)):
        rl.draw_text_ex(font, text, rl.Vector2(x + dx, y + dy), size, 0, rl.Color(0, 0, 0, a))
      rl.draw_text_ex(font, text, rl.Vector2(x, y), size, 0, rl.Color(255, 255, 255, a))
      y += size * FONT_SCALE
