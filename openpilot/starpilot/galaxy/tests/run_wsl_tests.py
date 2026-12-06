#!/usr/bin/env python3
"""Lightweight Linux / WSL test runner for StarPilot Galaxy Python & HTTP suites.

Runs Galaxy unit and HTTP server tests without openpilot's compiled C++ / Cython / pycapnp extensions:
  wsl python3 openpilot/starpilot/galaxy/tests/run_wsl_tests.py [test.module.or.Class ...]

Needs Python 3.11+ with `pip install zstandard cryptography` (zstandard is optional on Python 3.14+,
which ships compression.zstd; cryptography is needed by the HTTP server tests).

Without pycapnp, logs are stood in for by JSON lines and Params by a small file-backed store. A pass
here checks Galaxy's logic quickly; it does not prove real log decoding or the typed Params behavior,
so run the full tests in a real openpilot environment before relying on a change.
"""

from __future__ import annotations

import atexit
import importlib.machinery
import json
import logging
import math
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest

REPO_ROOT = Path(__file__).resolve().parents[4]
OPENDBC_REPO = REPO_ROOT / 'opendbc_repo'
for entry in (str(REPO_ROOT), str(OPENDBC_REPO)):
  if entry not in sys.path:
    sys.path.insert(0, entry)

_TEMP_ROOT = Path(tempfile.mkdtemp(prefix='starpilot-wsl-tests-'))
atexit.register(lambda: shutil.rmtree(_TEMP_ROOT, ignore_errors=True))

# 1. Use real `zstandard` when installed; otherwise bridge Python 3.14+ stdlib `compression.zstd`.
try:
  import zstandard as _zstd_installed  # noqa: F401
except ImportError:
  import compression.zstd as _zstd

  zstd_mod = types.ModuleType('zstandard')
  zstd_mod.ZstdError = _zstd.ZstdError
  zstd_mod.compress = _zstd.compress
  zstd_mod.decompress = _zstd.decompress

  class ZstdCompressor:
    def __init__(self, level: int = 3):
      self.level = level

    def compress(self, data: bytes) -> bytes:
      return _zstd.compress(data, level=self.level)

  class ZstdDecompressor:
    def decompress(self, data: bytes, max_output_size: int = 16 * 1024 * 1024) -> bytes:
      dec = _zstd.ZstdDecompressor()
      out = dec.decompress(data, max_length=max_output_size + 1)
      if len(out) > max_output_size or not dec.eof:
        raise _zstd.ZstdError('Output exceeds max_output_size')
      return out

    def stream_reader(self, source):
      return _zstd.ZstdFile(source, mode='rb')

  zstd_mod.ZstdCompressor = ZstdCompressor
  zstd_mod.ZstdDecompressor = ZstdDecompressor
  sys.modules['zstandard'] = zstd_mod

# 2. Fallbacks for optional native/heavy packages when running in bare WSL Python.
try:
  import numpy as _np_installed  # noqa: F401
except ImportError:
  np_mod = types.ModuleType('numpy')
  np_mod.pi = math.pi
  np_mod.nan = float('nan')
  np_mod.inf = float('inf')
  np_mod.deg2rad = math.radians
  np_mod.rad2deg = math.degrees
  np_mod.isfinite = math.isfinite
  np_mod.isnan = math.isnan
  np_mod.clip = lambda x, a, b: max(a, min(b, x))
  np_mod.ndarray = list
  np_mod.float32 = float
  np_mod.float64 = float
  np_mod.int32 = int
  np_mod.int64 = int
  np_mod.uint8 = int
  np_mod.array = lambda x, *a, **kw: list(x) if isinstance(x, (list, tuple)) else [x]
  np_mod.linspace = lambda a, b, n: [a + (b - a) * i / max(1, n - 1) for i in range(n)]
  sys.modules['numpy'] = np_mod


class _DummyAttr:
  def __getattr__(self, name: str):
    return _DummyAttr()

  def __getitem__(self, key):
    return _DummyAttr()

  def __call__(self, *args, **kwargs):
    return _DummyAttr()

  def __iter__(self):
    return iter(())

  def __or__(self, other):
    return _DummyAttr()

  def __and__(self, other):
    return _DummyAttr()

  def __int__(self) -> int:
    return 0


class _StubModule(types.ModuleType):
  ACCEL_MIN = -3.5
  ACCEL_MAX = 2.0
  INCLUDE_PATH = str(OPENDBC_REPO)
  __path__: list[str] = []

  def __getattr__(self, name: str):
    return _DummyAttr()


STUB_TOP_MODULES = frozenset((
  'opendbc', 'capnp', 'casadi', 'cv2', 'av', 'pyopencl', 'tinygrad',
  'PIL', 'qrcode', 'jwt', 'yaml', 'raylib_nb', 'pyray', 'jeepney',
  'aiohttp', 'websockets',
))


class _FallbackFinder:
  def find_spec(self, fullname: str, path=None, target=None):
    if fullname == 'opendbc.bluepilot_lateral':
      return importlib.machinery.PathFinder.find_spec(fullname, [str(OPENDBC_REPO / 'opendbc')])
    top = fullname.split('.', 1)[0]
    if top in STUB_TOP_MODULES or fullname.endswith(('acados_ocp_solver_pyx', '_raylib_extra')):
      spec = importlib.machinery.ModuleSpec(fullname, self, is_package=True)
      spec.submodule_search_locations = [str(OPENDBC_REPO / fullname.replace('.', '/'))] if top == 'opendbc' else []
      return spec
    return None

  def create_module(self, spec):
    mod = _StubModule(spec.name)
    if spec.submodule_search_locations is not None:
      mod.__path__ = list(spec.submodule_search_locations)
    return mod

  def exec_module(self, module):
    pass


try:
  import capnp as _capnp_installed  # noqa: F401
except ImportError:
  swaglog_mod = types.ModuleType('openpilot.common.swaglog')
  swaglog_mod.cloudlog = logging.getLogger('cloudlog')
  swaglog_mod.cloudlog.bind = lambda **kw: None
  swaglog_mod.cloudlog.event = lambda *a, **kw: None
  sys.modules['openpilot.common.swaglog'] = swaglog_mod

  capnp_mod = _StubModule('capnp')
  capnp_mod.KjException = Exception
  sys.modules['capnp'] = capnp_mod

  spt_mod = types.ModuleType('setproctitle')
  spt_mod.getproctitle = lambda: 'python'
  spt_mod.setproctitle = lambda s: None
  sys.modules.setdefault('setproctitle', spt_mod)

  for optional in ('psutil', 'requests', 'smbus2', 'usb1', 'spidev', 'serial'):
    try:
      __import__(optional)
    except ImportError:
      sys.modules[optional] = _StubModule(optional)

  long_mpc_mod = _StubModule('openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc')
  long_mpc_mod.COMFORT_BRAKE = -2.0
  sys.modules['openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc'] = long_mpc_mod

  sys.meta_path.insert(0, _FallbackFinder())

  hw_pkg = _StubModule('openpilot.common.hardware')
  hw_mod = _StubModule('openpilot.common.hardware.hw')

  class Paths:
    @staticmethod
    def log_root() -> str:
      return str(_TEMP_ROOT / 'logs')

    @staticmethod
    def persist_root() -> str:
      return str(_TEMP_ROOT / 'persist')

    @staticmethod
    def stats_root() -> str:
      return str(_TEMP_ROOT / 'stats')

    @staticmethod
    def download_cache_root() -> str:
      return str(_TEMP_ROOT / 'cache')

    @staticmethod
    def comma_home() -> str:
      return str(_TEMP_ROOT / 'comma-home')

  hw_mod.Paths = Paths
  hw_pkg.PC = True
  hw_pkg.TICI = False
  hw_pkg.COMMA_HARDWARE = False
  hw_pkg.HARDWARE = _DummyAttr()
  hw_pkg.Paths = Paths
  sys.modules['openpilot.common.hardware'] = hw_pkg
  sys.modules['openpilot.common.hardware.hw'] = hw_mod

  params_mod = types.ModuleType('openpilot.common.params')

  class UnknownKeyName(Exception):
    pass

  def _param_bytes(val) -> bytes:
    if isinstance(val, bool):
      return b'1' if val else b'0'
    if isinstance(val, bytes):
      return val
    if isinstance(val, (dict, list)):
      return json.dumps(val).encode()
    if hasattr(val, 'isoformat'):
      return val.isoformat().encode()
    return str(val).encode()

  class _Params:
    """Returns what a test stored (real Params decodes by key type) and mirrors every value to its file,
    so code that reads params files directly (read_saved) sees the same value."""

    def __init__(self, d: str | None = None):
      self._dir = Path(d or (_TEMP_ROOT / 'params')) / 'd'
      self._dir.mkdir(parents=True, exist_ok=True)
      self._store: dict[str, object] = {}

    def get_param_path(self, key: str | None = None) -> str:
      return str(self._dir / key) if key else str(self._dir)

    def _file(self, key: str):
      try:
        return (self._dir / key).read_bytes()
      except OSError:
        return None

    def get(self, key: str, encoding: str | None = None, block: bool = False, **_kwargs):
      val = self._store[key] if key in self._store else self._file(key)
      if val is None or encoding is None:
        return val
      return val.decode(encoding) if isinstance(val, bytes) else str(val)

    def get_bool(self, key: str, block: bool = False, **_kwargs) -> bool:
      val = self._store[key] if key in self._store else self._file(key)
      if isinstance(val, bool):
        return val
      if isinstance(val, (bytes, str)):
        return _param_bytes(val) == b'1'  # like real Params: only "1" is true
      return bool(val)

    def put(self, key: str, val, block: bool = False, **_kwargs) -> None:
      self._store[key] = val
      (self._dir / key).write_bytes(_param_bytes(val))

    def put_bool(self, key: str, val: bool, block: bool = False, **_kwargs) -> None:
      self.put(key, bool(val))

    def put_nonblocking(self, key: str, val) -> None:
      self.put(key, val)

    def put_bool_nonblocking(self, key: str, val: bool) -> None:
      self.put(key, bool(val))

    def remove(self, key: str, block: bool = False, **_kwargs) -> None:
      self._store.pop(key, None)
      (self._dir / key).unlink(missing_ok=True)

    def check_key(self, key: str) -> bool:
      return True

  params_mod.Params = _Params
  params_mod.UnknownKeyName = UnknownKeyName
  params_mod.ParamKeyFlag = _DummyAttr()
  params_mod.ParamKeyType = _DummyAttr()
  sys.modules['openpilot.common.params'] = params_mod

  cereal_pkg = types.ModuleType('openpilot.cereal')
  cereal_pkg.__path__ = [str(REPO_ROOT / 'openpilot' / 'cereal')]
  messaging_mod = types.ModuleType('openpilot.cereal.messaging')

  class _Struct:
    def __init__(self, data: dict | None = None):
      if data:
        for k, v in data.items():
          setattr(self, k, _Struct(v) if isinstance(v, dict) else v)

    def to_dict(self) -> dict:
      out = {}
      for k, v in self.__dict__.items():
        if isinstance(v, _Struct):
          out[k] = v.to_dict()
        elif isinstance(v, list):
          out[k] = [x.to_dict() if isinstance(x, _Struct) else x for x in v]
        else:
          out[k] = v
      return out

  class _Event:
    def __init__(self, kind: str, valid: bool = True, logMonoTime: int = 0, payload=None):
      self._kind = kind
      self.valid = valid
      self.logMonoTime = logMonoTime
      if isinstance(payload, list) or kind == 'onroadEvents':
        setattr(self, kind, [_Struct(x) for x in (payload or [])])
      else:
        setattr(self, kind, _Struct(payload or {
          'enabled': False, 'latActive': False, 'hasFix': False,
          'latitude': 0.0, 'longitude': 0.0, 'speed': 0.0, 'horizontalAccuracy': 0.0,
          'unixTimestampMillis': 0, 'vEgo': 0.0,
        }))

    def which(self) -> str:
      return self._kind

    def to_bytes(self) -> bytes:
      raw_payload = getattr(self, self._kind)
      serialized = [x.to_dict() for x in raw_payload] if isinstance(raw_payload, list) else raw_payload.to_dict()
      return (json.dumps({'k': self._kind, 'v': self.valid, 't': self.logMonoTime, 'p': serialized}) + '\n').encode()

  def new_message(kind=None, size=None, *, valid=False, **_kwargs):
    # like cereal: an optional list size as the second argument, and valid False unless asked
    return _Event(kind, valid=valid, payload=[{} for _ in range(size)] if size is not None else None)

  messaging_mod.new_message = new_message
  messaging_mod.SubMaster = _DummyAttr()
  messaging_mod.PubMaster = _DummyAttr()
  cereal_pkg.messaging = messaging_mod
  cereal_pkg.log = _DummyAttr()
  cereal_pkg.car = _DummyAttr()
  sys.modules['openpilot.cereal'] = cereal_pkg
  sys.modules['openpilot.cereal.messaging'] = messaging_mod

  log_decode_mod = types.ModuleType('openpilot.starpilot.flm.log_decode')

  class LogDecodeError(Exception):
    pass

  class LogDecodeCancelled(LogDecodeError):
    pass

  def decode_segment(data: bytes, codec: str, *, cancelled=lambda: False, retain=None):
    import zstandard as _z
    try:
      raw = _z.decompress(data) if codec == 'zst' else data
      lines = raw.decode('utf-8').splitlines()
    except Exception as exc:
      raise LogDecodeError(str(exc)) from exc
    events = []
    for line in lines:
      if cancelled():
        raise LogDecodeCancelled('cancelled')
      try:
        obj = json.loads(line)
      except Exception as exc:
        raise LogDecodeError(str(exc)) from exc
      if retain is not None and obj['k'] not in retain:
        continue
      events.append(_Event(obj['k'], valid=obj['v'], logMonoTime=obj['t'], payload=obj['p']))
    return events

  log_decode_mod.LogDecodeError = LogDecodeError
  log_decode_mod.LogDecodeCancelled = LogDecodeCancelled
  log_decode_mod.decode_segment = decode_segment
  sys.modules['openpilot.starpilot.flm.log_decode'] = log_decode_mod


DEFAULT_MODULES = (
  'openpilot.starpilot.galaxy.tests.test_web_assets',
  'openpilot.starpilot.galaxy.tests.test_drive_stats',
  'openpilot.starpilot.galaxy.tests.test_trace_store',
  'openpilot.starpilot.galaxy.tests.test_drive_history_http',
  'openpilot.starpilot.galaxy.tests.test_route_trace',
)


def main(argv: list[str] | None = None) -> int:
  targets = argv if argv else list(DEFAULT_MODULES)
  suite = unittest.defaultTestLoader.loadTestsFromNames(targets)
  result = unittest.TextTestRunner(verbosity=2).run(suite)
  return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
  raise SystemExit(main(sys.argv[1:]))
