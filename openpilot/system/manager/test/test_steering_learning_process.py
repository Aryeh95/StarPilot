"""Auto Learn's switch stops parked analysis too, and the parked car is known before any drive since boot."""
from pathlib import Path
import tempfile
import unittest

from opendbc.car.structs import car
from openpilot.starpilot.lateral.learning_preferences import KEY, replace_preference
from openpilot.starpilot.schema_cache import put_cache
from openpilot.system.manager import process_config


class FakeParams:
  def __init__(self, root):
    self.root = Path(root)

  def get_param_path(self, key=''):
    return str(self.root / key)

  def put(self, key, value, block=False):
    (self.root / key).write_bytes(value if isinstance(value, bytes) else value.encode())


def ev6():
  cp = car.CarParams.new_message()
  cp.brand, cp.carFingerprint = 'hyundai', 'KIA_EV6'
  return cp


class SteeringLearningProcessTest(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.params = FakeParams(self.temp.name)
    process_config._saved_vehicle = (None, None)

  def choose(self, enabled):
    self.params.put(KEY, replace_preference(None, ev6(), enabled))

  def test_parked_and_driving_follow_the_switch(self):
    for enabled in (True, False):
      self.choose(enabled)
      for started in (False, True):
        with self.subTest(enabled=enabled, started=started):
          self.assertIs(process_config.steering_learning(started, self.params, ev6()), enabled)

  def test_default_is_on(self):
    self.assertTrue(process_config.steering_learning(False, self.params, ev6()))

  def test_before_any_drive_since_boot_the_saved_car_decides(self):
    empty = car.CarParams.new_message()
    self.choose(False)
    self.assertFalse(process_config.steering_learning(False, self.params, empty))  # nothing saved: nothing to analyze
    put_cache(self.params, 'CarParamsPersistent', ev6())
    self.assertFalse(process_config.steering_learning(False, self.params, empty))
    self.choose(True)
    self.assertTrue(process_config.steering_learning(False, self.params, empty))
    self.assertTrue(process_config.steering_learning(False, self.params, None))

  def test_an_unreadable_saved_car_or_choice_keeps_it_stopped(self):
    empty = car.CarParams.new_message()
    self.params.put('CarParamsPersistent', b'not a cache envelope')
    self.assertFalse(process_config.steering_learning(False, self.params, empty))
    self.params.put(KEY, b'{')
    self.assertFalse(process_config.steering_learning(False, self.params, ev6()))


if __name__ == '__main__':
  unittest.main()
