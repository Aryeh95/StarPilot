"""Large SET and its speed-limit sign are separate widgets; layouts saved as one card keep the sign where it was."""
import copy
import json

import pytest

from openpilot.starpilot.ui.large_speed_geometry import LIMIT_RECTS, SET_WIDTH, SIGN_DX, WIDTH, confirmation_bounds, sources_row_x
from openpilot.starpilot.ui.onroad_customization import (DEFAULT_WIDGET_ORDER, PROFILES, customization_metadata, decode_document,
                                                         default_document, offset, validate_document, widget_size)


def one_card(document=None, **card):
  """A version 19 document: no large sign widget, SET and the sign placed together by cruise_limits."""
  old = copy.deepcopy(document or default_document())
  old['version'] = 19
  del old['layouts']['large']['speed_limit']
  old['layouts']['large']['cruise_limits'].update(card)
  return old


def test_new_layouts_have_separate_set_speed_and_sign_widgets():
  widgets = PROFILES['large']['widgets']
  assert widgets['cruise_limits']['label'] == 'Set speed' and widgets['cruise_limits']['width'] == SET_WIDTH
  assert widgets['speed_limit']['label'] == 'Speed limit'
  assert (widgets['speed_limit']['width'], widgets['speed_limit']['height']) == tuple(LIMIT_RECTS['large'][2:])
  # The prompt hangs from the sign on both screens; SET has none.
  assert 'confirmation' in widgets['speed_limit'] and 'confirmation' not in widgets['cruise_limits']
  document = default_document()
  assert document['version'] == 20
  assert document['layouts']['large']['speed_limit'] == {'x': LIMIT_RECTS['large'][0], 'y': LIMIT_RECTS['large'][1], 'enabled': True}
  assert offset(document, 'large', 'speed_limit') == (0, 0)
  order = DEFAULT_WIDGET_ORDER['large']
  assert order.index('speed_limit') == order.index('cruise_limits') + 1
  metadata = customization_metadata()['profiles']['large']['widgets']
  assert 'sourcesExtent' in metadata['speed_limit'] and 'sourcesExtent' not in metadata['cruise_limits']


def test_the_default_sign_and_prompt_are_where_the_one_card_drew_them():
  card_x, card_y = PROFILES['large']['widgets']['cruise_limits']['default']['x'], 75
  assert LIMIT_RECTS['large'][0] == card_x + SIGN_DX
  # The prompt started 218 px right of the old card; it starts 12 px left of the sign now.
  for opened in (False, True):
    assert confirmation_bounds('large', card_x + SIGN_DX, card_y, opened=opened)[0] == card_x + 218


@pytest.mark.parametrize('enabled', [True, False])
def test_one_card_layout_migrates_with_the_sign_where_it_was_drawn(enabled):
  old = one_card(x=30, y=42, enabled=enabled)
  old['widgetColors']['large']['cruise_limits'] = {'cardFill': '#112233FF', 'cardBorder': '#445566FF', 'text': '#ABCDEFFF'}
  old['widgetOrder'] = {'large': [key for key in DEFAULT_WIDGET_ORDER['large'] if key != 'speed_limit']}
  before = copy.deepcopy(old)
  new = validate_document(old)
  assert old == before
  large = new['layouts']['large']
  assert large['cruise_limits'] == {'x': 30, 'y': 42, 'enabled': enabled}
  assert large['speed_limit'] == {'x': 30 + SIGN_DX, 'y': 42, 'enabled': enabled}
  # SET keeps its colors; the sign's source card takes the card colors it used to share.
  assert new['widgetColors']['large']['cruise_limits'] == before['widgetColors']['large']['cruise_limits']
  assert new['widgetColors']['large']['speed_limit'] == {'cardFill': '#112233FF', 'cardBorder': '#445566FF'}
  order = new['widgetOrder']['large']
  assert order.index('speed_limit') == order.index('cruise_limits') + 1
  assert new['version'] == 20
  assert validate_document(copy.deepcopy(new)) == new
  assert decode_document(json.dumps(new)) == new


def test_one_card_layout_with_sources_keeps_room_for_them():
  old = one_card()
  old['speedSources'] = old['speedSourcesCard'] = True
  new = validate_document(old)
  assert new['layouts']['large']['speed_limit'] == {'x': 88 + SIGN_DX, 'y': 75, 'enabled': True}
  assert widget_size(new, 'large', 'speed_limit')[1] > PROFILES['large']['widgets']['speed_limit']['height']
  assert widget_size(new, 'large', 'cruise_limits') == (SET_WIDTH, PROFILES['large']['widgets']['cruise_limits']['height'])


def test_the_oldest_layouts_place_the_sign_beside_their_migrated_set_speed():
  v1 = {'version': 1, 'palette': default_document()['palette'],
        'layouts': {profile: {key: dict(widget['default']) for key, widget in data['widgets'].items()
                              if key in ({'current_speed', 'cruise_limits', 'steering_wheel', 'following_distance'} if profile == 'large'
                                         else {'max_speed', 'speed_limit', 'steering_wheel'})}
                    for profile, data in PROFILES.items()}}
  large = validate_document(v1)['layouts']['large']
  assert large['speed_limit'] == {'x': large['cruise_limits']['x'] + SIGN_DX, 'y': large['cruise_limits']['y'], 'enabled': True}


def test_sign_and_set_speed_move_independently():
  document = default_document()
  document['layouts']['large']['speed_limit'].update(x=1300, y=75)
  document['layouts']['large']['cruise_limits'].update(x=600, y=500)
  assert validate_document(copy.deepcopy(document)) == document
  assert offset(document, 'large', 'speed_limit') == (1300 - LIMIT_RECTS['large'][0], 0)
  # SET no longer needs room for the prompt: it may sit where the prompt could not.
  document['layouts']['large']['cruise_limits']['y'] = 550
  assert validate_document(copy.deepcopy(document)) == document
  document['layouts']['large']['speed_limit']['y'] = 550
  with pytest.raises(ValueError, match='confirmation'):
    validate_document(document)


def test_either_widget_can_be_hidden_on_its_own():
  for key in ('cruise_limits', 'speed_limit'):
    document = default_document()
    document['layouts']['large'][key]['enabled'] = False
    validated = validate_document(copy.deepcopy(document))
    assert validated['layouts']['large'][key]['enabled'] is False
    other = 'speed_limit' if key == 'cruise_limits' else 'cruise_limits'
    assert validated['layouts']['large'][other]['enabled'] is True


def test_source_row_is_centered_under_the_sign_and_kept_on_screen():
  sign_width = LIMIT_RECTS['large'][2]
  assert sources_row_x(1000, 30, 2130) == 1000 + sign_width / 2 - WIDTH / 2
  assert sources_row_x(30, 30, 2130) == 30
  assert sources_row_x(2130 - sign_width, 30, 2130) == 2130 - WIDTH
