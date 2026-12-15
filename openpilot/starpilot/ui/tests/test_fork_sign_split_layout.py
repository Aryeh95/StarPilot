"""Layouts saved by this fork's earlier SET/sign split still load after taking upstream's own split."""
import copy
import json

from openpilot.starpilot.ui.onroad_customization import decode_document, default_document, validate_document


def fork_split(document=None, *, sign_enabled=True):
  """This fork's version 20: a large speed_limit widget beside cruise_limits, which held SET."""
  old = copy.deepcopy(document or default_document())
  old['version'] = 20
  large = old['layouts']['large']
  large['cruise_limits'] = {'x': 30, 'y': 42, 'enabled': True}
  large['speed_limit'] = {'x': 260, 'y': 42, 'enabled': sign_enabled}
  old['widgetColors']['large']['speed_limit'] = {'cardFill': '#112233FF'}
  order = [key for key in large if key != 'speed_limit']
  order.insert(order.index('cruise_limits') + 1, 'speed_limit')
  old['widgetOrder'] = {'large': order}
  return old


def test_fork_split_layout_loads_as_the_one_card_layout_it_came_from():
  old = fork_split()
  before = copy.deepcopy(old)
  as_v19 = copy.deepcopy(old)
  as_v19['version'] = 19
  del as_v19['layouts']['large']['speed_limit']
  del as_v19['widgetColors']['large']['speed_limit']
  as_v19['widgetOrder']['large'].remove('speed_limit')
  migrated = validate_document(old)
  assert old == before
  assert migrated == validate_document(as_v19)
  assert 'speed_limit' not in migrated['layouts']['large'] and migrated['version'] == default_document()['version']
  assert validate_document(copy.deepcopy(migrated)) == migrated
  assert decode_document(json.dumps(old)) == migrated


def test_a_hidden_fork_sign_stays_hidden():
  migrated = validate_document(fork_split(sign_enabled=False))
  assert migrated['layouts']['large']['cruise_limits']['enabled'] is False
  assert migrated['layouts']['large']['current_speed']['enabled'] is True


def test_fork_switches_survive_the_conversion():
  old = fork_split()
  old.update(cameraShade=False, fullColorCamera=True, quickSelectIcon=False)
  migrated = validate_document(old)
  assert (migrated['cameraShade'], migrated['quickSelectIcon']) == (False, False)
  assert 'fullColorCamera' not in migrated
