"""Parked permission is reused briefly so per-entry route scans don't keep a core busy while parked."""

from pathlib import Path
import tempfile
import unittest

from openpilot.starpilot.flm.offroad_daemon import PERMISSION_REUSE_S, ReusedPermission


class Clock:
  def __init__(self):
    self.now = 100.0

  def __call__(self):
    return self.now


class ReusedPermissionTest(unittest.TestCase):
  def setUp(self):
    self.clock = Clock()
    self.answers = []
    self.calls = 0

  def check(self):
    self.calls += 1
    return self.answers.pop(0) if self.answers else True

  def test_a_grant_is_reused_only_within_the_window(self):
    permitted = ReusedPermission(self.check, clock=self.clock)
    self.assertTrue(all(permitted() for _ in range(1000)))
    self.assertEqual(self.calls, 1)
    self.clock.now += PERMISSION_REUSE_S - .01
    self.assertTrue(permitted())
    self.assertEqual(self.calls, 1)
    self.clock.now += .02
    self.assertTrue(permitted())
    self.assertEqual(self.calls, 2)

  def test_a_refusal_is_never_reused_and_ends_the_grant(self):
    permitted = ReusedPermission(self.check, clock=self.clock)
    self.answers = [True, False, False, True]
    self.assertTrue(permitted())
    self.clock.now += 1
    self.assertFalse(permitted())
    self.assertFalse(permitted())  # checked again, not remembered
    self.assertTrue(permitted())
    self.assertEqual(self.calls, 4)

  def test_a_clock_step_backwards_checks_again(self):
    permitted = ReusedPermission(self.check, clock=self.clock)
    permitted()
    self.clock.now -= 5
    permitted()
    self.assertEqual(self.calls, 2)

  def test_a_route_scan_of_thousands_of_entries_checks_a_handful_of_times(self):
    from openpilot.starpilot.galaxy.drive_analysis import _route_names
    permitted = ReusedPermission(self.check, clock=self.clock)
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      for number in range(2000):
        (root / f'0000001a--947904a71f--{number}').mkdir()

      def ticking():
        self.clock.now += .0001  # 2000 entries take about 0.2 s
        return permitted()

      names = _route_names(root, '0000001a--947904a71f', ticking)
    self.assertEqual(len(names), 2000)
    self.assertLessEqual(self.calls, 2)


if __name__ == '__main__':
  unittest.main()
