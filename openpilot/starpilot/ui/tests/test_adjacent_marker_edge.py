"""Side-lane cars get a dark edge just outside their strip, so they stay visible on gray asphalt."""
from types import SimpleNamespace

import numpy as np
import pytest

import openpilot.starpilot.ui.adjacent_markers as am


class FakeRl:
  def __init__(self):
    self.splines = []
    self.Vector2 = lambda x, y: (x, y)
    self.Color = lambda r, g, b, a: SimpleNamespace(r=r, g=g, b=b, a=a)
    self.Rectangle = lambda x, y, w, h: SimpleNamespace(x=x, y=y, width=w, height=h)
    self.check_collision_recs = lambda a, b: False

  def draw_spline_linear(self, points, count, thick, color):
    self.splines.append((list(points), count, thick, color))


SQUARE = np.array([(0., 0.), (10., 0.), (10., 10.), (0., 10.)])


@pytest.mark.parametrize('points', (SQUARE, SQUARE[::-1]))
def test_grown_moves_every_side_out_by_the_same_amount_in_either_winding(points):
  out = am.grown(points, 2.)
  assert out.min(axis=0) == pytest.approx((-2., -2.)) and out.max(axis=0) == pytest.approx((12., 12.))
  assert len(out) == len(points)


def test_grown_keeps_a_thin_road_strip_with_repeated_points_finite_and_around_the_original():
  # a side line as the renderer builds it: wide and thin, the far edge shorter, a repeated point on each chain
  strip = np.array([(100., 500.), (100., 500.), (300., 500.), (280., 492.), (120., 492.), (120., 492.)])
  out = am.grown(strip, 1.5)
  assert np.isfinite(out).all()
  assert out[:, 1].max() > strip[:, 1].max() and out[:, 1].min() < strip[:, 1].min()
  assert out[:, 0].max() > strip[:, 0].max() and out[:, 0].min() < strip[:, 0].min()


def test_edge_is_a_closed_dark_loop_scaled_by_the_strip_opacity(monkeypatch):
  fake = FakeRl()
  monkeypatch.setattr(am, 'rl', fake)
  am.draw_edge(SQUARE, 0.5)
  (points, count, thick, color), = fake.splines
  assert points[0] == points[-1] and count == len(points) == 5
  assert thick == am.EDGE_PX
  assert (color.r, color.g, color.b, color.a) == (0, 0, 0, int(255 * 0.5 * am.EDGE_SHARE))
  # the loop runs just outside the strip, so the strip's own fill keeps its color
  assert min(p[0] for p in points) == pytest.approx(-am.EDGE_PX / 2)


def test_every_drawn_side_car_gets_its_fill_then_its_edge(monkeypatch):
  fake = FakeRl()
  fills = []
  monkeypatch.setattr(am, 'rl', fake)
  monkeypatch.setattr(am, 'draw_polygon', lambda rect, strip, color: fills.append((strip, color)))
  side = SimpleNamespace(strip=SQUARE, box=fake.Rectangle(0, 0, 10, 10), lead=SimpleNamespace(fade_filter=SimpleNamespace(x=.6), info=None))
  hidden = SimpleNamespace(strip=None, box=None, lead=SimpleNamespace(fade_filter=SimpleNamespace(x=.6), info=None))
  renderer = SimpleNamespace(
    _paint=True, _lead=SimpleNamespace(box=None), _stop_point=SimpleNamespace(box=None), _lead_label_box=lambda: None,
    _marker_input=lambda: SimpleNamespace(info_mode=0, metric=True), _sides=(side, hidden), _rect=fake.Rectangle(0, 0, 100, 100),
    LINE_PX=(4, 16), _lead_size=lambda: (0.9, 0.3, 1.0), road_style={})
  am.AdjacentMarkers._draw_adjacent(renderer)
  assert len(fills) == 1 and fills[0][1].a == int(255 * .6)
  assert len(fake.splines) == 1 and fake.splines[0][3].a == int(255 * min(1., .6 * am.EDGE_SHARE))


def test_side_lines_are_brighter_than_before():
  # engaged side lines were 42% white, disengaged 21%: nearly invisible on gray asphalt
  assert am.LEAD_OPACITY[False][0] * am.OPACITY > 0.55 and am.LEAD_OPACITY[True][0] * am.OPACITY > 0.28
