"""The Big layout's camera shade behind the HUD can be turned off; it stays on by default."""
import copy

import pytest

from openpilot.starpilot.ui.onroad_customization import default_document, validate_document


def test_shade_is_on_by_default_and_only_stored_when_off():
  document = default_document()
  assert 'cameraShade' not in document
  off = {**copy.deepcopy(document), 'cameraShade': False}
  assert validate_document(copy.deepcopy(off)) == off
  # On is the default, so it is not stored.
  assert 'cameraShade' not in validate_document({**copy.deepcopy(document), 'cameraShade': True})


@pytest.mark.parametrize('value', [0, 1, None, 'off', []])
def test_shade_preference_must_be_a_boolean(value):
  with pytest.raises(ValueError, match='camera shade'):
    validate_document({**default_document(), 'cameraShade': value})


def test_full_color_camera_is_off_by_default_and_only_stored_when_on():
  document = default_document()
  assert 'fullColorCamera' not in document
  on = {**copy.deepcopy(document), 'fullColorCamera': True}
  assert validate_document(copy.deepcopy(on)) == on
  assert 'fullColorCamera' not in validate_document({**copy.deepcopy(document), 'fullColorCamera': False})
  for value in (0, 1, None, 'on'):
    with pytest.raises(ValueError, match='full color'):
      validate_document({**copy.deepcopy(document), 'fullColorCamera': value})


def test_full_color_camera_keeps_disengaged_video_at_full_strength():
  from types import SimpleNamespace
  from openpilot.starpilot.ui.camera_color import road_color_strength, set_full_color
  parked = SimpleNamespace(started=False)
  try:
    assert road_color_strength(parked) == 0.2  # muted until engaged
    set_full_color(True)
    assert road_color_strength(parked) == 1.0
    set_full_color(False)
    assert road_color_strength(parked) == 0.2
  finally:
    set_full_color(False)


def test_quick_select_icon_is_shown_by_default_and_only_stored_when_hidden():
  document = default_document()
  assert 'quickSelectIcon' not in document
  hidden = {**copy.deepcopy(document), 'quickSelectIcon': False}
  assert validate_document(copy.deepcopy(hidden)) == hidden
  assert 'quickSelectIcon' not in validate_document({**copy.deepcopy(document), 'quickSelectIcon': True})
  with pytest.raises(ValueError, match='Quick Select icon'):
    validate_document({**copy.deepcopy(document), 'quickSelectIcon': 'off'})
