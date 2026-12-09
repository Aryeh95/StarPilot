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
