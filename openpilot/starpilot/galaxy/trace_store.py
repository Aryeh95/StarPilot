"""Saved GPS traces of analyzed drives, so the route map opens without decoding logs.

One compressed file per route next to Galaxy's drive statistics, written by the background analysis. A trace is
served only while the route's log files are the ones it was made from (device, inode, size and mtime; ctime is left
out because upload status attributes change it without changing the log). A route whose logs are all gone has its
trace deleted, though its drive statistics are kept: those are totals, a trace is where the car went.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading

import zstandard as zstd

from openpilot.starpilot.galaxy.drive_history import SEGMENT_NAME

STORE_VERSION = 1
LOGS = ('rlog.zst', 'rlog.bz2', 'qlog.zst', 'qlog.bz2')
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_EXPANDED_BYTES = 16 * 1024 * 1024
SUFFIX = '.json.zst'


def _filename(route_id: str) -> str | None:
  local = route_id.replace('|', '_') if type(route_id) is str else ''
  matched = SEGMENT_NAME.fullmatch(local + '--0') if 0 < len(local) <= 180 else None
  return local + SUFFIX if matched is not None else None


def _identity(manifest: dict) -> dict[str, list[int]]:
  """name/file -> [dev, ino, size, mtime_ns] for the log files in a drive_stats source manifest."""
  identity = {}
  for key, revision in (manifest or {}).items():
    if type(key) is str and key.rsplit('/', 1)[-1] in LOGS and isinstance(revision, (list, tuple)) and len(revision) >= 4:
      identity[key] = [int(part) for part in revision[:4]]
  return identity


def current_identity(root: Path, segment_names) -> dict[str, list[int]]:
  identity = {}
  for name in segment_names:
    for filename in LOGS:
      try:
        info = (root / name / filename).stat(follow_symlinks=False)
      except OSError:
        continue
      if info.st_size > 0:
        identity[f'{name}/{filename}'] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
  return identity


def present_routes(root: Path) -> set[str] | None:
  """Route directory prefixes ('_' for '|') that still have a segment directory, or None if the folder can't be read."""
  try:
    return {matched.group('route') for entry in os.scandir(root) if (matched := SEGMENT_NAME.fullmatch(entry.name)) is not None}
  except OSError:
    return None


def route_present(route_id: str, present: set[str]) -> bool:
  return type(route_id) is str and route_id.replace('|', '_') in present


class TraceStore:
  def __init__(self, directory: Path):
    self.directory = Path(directory)
    self.lock = threading.Lock()

  def save(self, route_id: str, manifest: dict, trace: dict, *, segments: list[str] | None = None) -> None:
    filename = _filename(route_id)
    if filename is None or not isinstance(trace, dict) or not trace.get('points'):
      return
    payload: dict[str, object] = {'version': STORE_VERSION, 'routeId': route_id, 'sources': _identity(manifest), 'trace': trace}
    if segments is not None:
      payload['segments'] = [str(name) for name in segments]
    body = json.dumps(payload, separators=(',', ':'), allow_nan=False).encode()
    data = zstd.ZstdCompressor(level=9).compress(body)
    if len(data) > MAX_FILE_BYTES:
      return
    with self.lock:
      self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
      target = self.directory / filename
      temporary = self.directory / f'.{filename}.{os.getpid()}.{threading.get_ident()}.tmp'
      try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
          stream.write(data)
          stream.flush()
          os.fsync(stream.fileno())
        os.replace(temporary, target)
      finally:
        try:
          temporary.unlink()
        except FileNotFoundError:
          pass

  def load(self, root: Path, route: dict) -> dict | None:
    """The saved trace if the route's logs are still the ones it came from (some may have been deleted since)."""
    route_id = route.get('routeId') if isinstance(route, dict) else None
    filename = _filename(route_id)
    segments = route.get('segments') if isinstance(route, dict) else None
    if filename is None or type(segments) is not list:
      return None
    try:
      with self.lock:
        data = (self.directory / filename).read_bytes()
      if len(data) > MAX_FILE_BYTES:
        return None
      saved = json.loads(zstd.ZstdDecompressor().decompress(data, max_output_size=MAX_EXPANDED_BYTES))
    except (OSError, ValueError, zstd.ZstdError):
      return None
    if not isinstance(saved, dict) or saved.get('version') != STORE_VERSION or saved.get('routeId') != route_id or \
       not isinstance(saved.get('sources'), dict) or not isinstance(saved.get('trace'), dict):
      return None
    names = [segment.get('segmentName') for segment in segments if isinstance(segment, dict) and type(segment.get('segmentName')) is str]
    saved_segments = saved.get('segments')
    if saved_segments is not None and (not isinstance(saved_segments, list) or not set(names) <= set(saved_segments)):
      return None
    now = current_identity(root, names)
    # deletions are fine; a new or rewritten log (a drive still recording, a repaired segment) is not
    if not now or any(saved['sources'].get(key) != value for key, value in now.items()):
      return None
    return saved['trace']

  def prune(self, root: Path) -> int:
    """Delete traces of routes that have no segment directories left. Returns how many were removed."""
    present = present_routes(root)
    try:
      saved = [entry.name for entry in os.scandir(self.directory) if entry.name.endswith(SUFFIX)]
    except OSError:
      return 0
    if present is None:
      return 0
    removed = 0
    with self.lock:
      for name in saved:
        if name[:-len(SUFFIX)] not in present:
          try:
            (self.directory / name).unlink()
            removed += 1
          except OSError:
            pass
    return removed
