"""An uploaded drive is the same drive: the uploader's mark must not make Auto Learn analyze it again."""

import os
from pathlib import Path
import tempfile
import time
import unittest

from openpilot.starpilot.flm.offroad_route import source_revisions

ROUTE = '0000002a--abcdef1234'


class UploadMarkTest(unittest.TestCase):
  def test_ctime_only_changes_keep_the_fingerprint_and_content_changes_do_not(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      segment = root / f'{ROUTE}--0'
      segment.mkdir()
      rlog = segment / 'rlog.zst'
      rlog.write_bytes(b'recorded drive')
      route = {'routeId': ROUTE, 'segments': [{'segmentName': segment.name}]}
      before = source_revisions(root, route)
      ctime = rlog.stat().st_ctime_ns
      time.sleep(.01)
      os.chmod(rlog, rlog.stat().st_mode)  # like the uploader's upload mark: ctime moves, the log does not
      os.chmod(segment, segment.stat().st_mode)
      self.assertNotEqual(rlog.stat().st_ctime_ns, ctime)
      self.assertEqual(source_revisions(root, route), before)
      rlog.write_bytes(b'repaired or damaged drive')
      self.assertNotEqual(source_revisions(root, route), before)


if __name__ == '__main__':
  unittest.main()
