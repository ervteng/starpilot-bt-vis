#!/usr/bin/env python3
"""Turns real rlog segments into a .spadlog the app's replay player can play.

  python3 tools/rlog_to_spad.py --starpilot ../StarPilot --out drive.spadlog SEGMENT.zst [NEXT.zst ...]

The output holds the drive's real locations. Keep it, and the logs, out of this repository (.gitignore covers them).
Needs: pip install pycapnp zstandard, and a checkout of StarPilot's testing branch for its message definitions.

It works strictly in log order: a packet uses only messages logged before it, through the same encoder as the worker.
Its send time is when modelV2 was logged. --until SECONDS cuts the log short; the packets up to there must come out identical.
Logs from StarPilot builds older than the brakeLights field don't hold the brake lights. --lamp ADDRESS:BIT reads them from the car's messages instead:
StarPilot's opendbc/car/brake_lights.py lists the message for each make. 916:11 is TCS13.BrakeLight. It is read from the car's first bus, and a report over 150 ms old counts as off, as in StarPilot.
File format: [dt_ms u16][len u16][SPAD v1 bytes], repeated, little-endian.
"""
import argparse
import bz2
import importlib.util
import struct
import sys
from pathlib import Path
from types import ModuleType

sys.dont_write_bytecode = True                                    # ZeroG refuses to pack a module that holds __pycache__
ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "modules" / "adas-ble-stream" / "files" / "extension"
MODEL_HZ = 20


def extension(name):
  if "adas_ext" not in sys.modules:
    package = ModuleType("adas_ext")
    package.__path__ = [str(EXTENSION)]
    sys.modules["adas_ext"] = package
  full = "adas_ext." + name
  if full not in sys.modules:
    spec = importlib.util.spec_from_file_location(full, EXTENSION / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[full] = module
    spec.loader.exec_module(module)
  return sys.modules[full]


class LogState:
  """The newest message of each service, with the parts of SubMaster that the encoder uses."""

  def __init__(self, services):
    self.data = {}
    self.seen, self.valid = dict.fromkeys(services, False), dict.fromkeys(services, False)
    self.logMonoTime, self.updated = dict.fromkeys(services, 0), dict.fromkeys(services, False)

  def __getitem__(self, name):
    return self.data[name]

  def take(self, name, event):
    self.updated = dict.fromkeys(self.updated, False)
    self.data[name] = getattr(event, name)
    self.seen[name] = self.updated[name] = True
    self.valid[name], self.logMonoTime[name] = event.valid, event.logMonoTime


def convert(events, services, builder, hz=MODEL_HZ, until=None):
  """events: (name, message) in log order. Yields (nanoseconds since the first packet's frame, SPAD bytes)."""
  state, due, start = LogState(services), 0., None
  for name, event in events:
    if start is not None and until is not None and (event.logMonoTime - start) * 1e-9 > until:
      return
    if name == "driverMonitoringState":                             # the worker reads the owner's setting instead. A log has only this
      builder.left_hand = bool(event.driverMonitoringState.isRHD)
    if name not in state.seen:
      continue
    state.take(name, event)
    if name != "modelV2":
      continue
    due += hz / MODEL_HZ
    send = due >= .999
    due -= send
    packet = builder.update(state, event.logMonoTime, send)
    if packet is not None:
      start = event.logMonoTime if start is None else start
      yield event.logMonoTime - start, packet


class CarState:
  """A logged starpilotCarState with the brake lights filled in. The message itself can't be changed."""

  def __init__(self, message, lit):
    self.message, self.brakeLights = message, lit

  def __getattr__(self, name):
    return getattr(self.message, name)


class Lamped:
  def __init__(self, event, lit):
    self.logMonoTime, self.valid, self.starpilotCarState = event.logMonoTime, event.valid, CarState(event.starpilotCarState, lit)


def with_lamp(events, address, bit, max_age=150_000_000):
  """Fills starpilotCarState.brakeLights from the newest report logged before it."""
  lit, at = False, None
  for name, event in events:
    if name == "can":
      for message in event.can:
        if message.src == 0 and message.address == address and len(message.dat) > bit // 8:
          lit, at = bool(message.dat[bit // 8] >> (bit % 8) & 1), event.logMonoTime
    elif name == "starpilotCarState":
      event = Lamped(event, lit and at is not None and event.logMonoTime - at <= max_age)
    yield name, event


def spadlog(packets):
  out, last = [], 0
  for at, packet in packets:
    ms = round(at * 1e-6)
    gap = min(65535, ms - last)
    last = ms
    out.append(struct.pack("<HH", gap, len(packet)) + packet)
  return b"".join(out)


def gpx(packets):
  points = []
  for _, packet in packets:
    flags, lat, lon = packet[5], *struct.unpack_from("<ii", packet, 14)
    if flags & 128:
      points.append(f'<trkpt lat="{lat / 1e7:.7f}" lon="{lon / 1e7:.7f}"/>')
  return '<?xml version="1.0"?><gpx version="1.1" creator="rlog_to_spad" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>' + "".join(points) + "</trkseg></trk></gpx>"


def read_segments(files, checkout):
  """Every message of the segments, one after another. The first messages of each repeat old ones, so what is already past is dropped."""
  import capnp
  capnp.remove_import_hook()
  cereal = checkout / "openpilot" / "cereal"
  log = capnp.load(str(cereal / "log.capnp"), imports=[str(cereal), str(checkout / "opendbc_repo" / "opendbc" / "car")])
  end = 0
  for file in files:
    raw = Path(file).read_bytes()
    if raw[:4] == b"\x28\xb5\x2f\xfd":
      import zstandard
      raw = zstandard.ZstdDecompressor().stream_reader(raw).read()
    elif raw[:3] == b"BZh":
      raw = bz2.decompress(raw)
    events = sorted(log.Event.read_multiple_bytes(raw), key=lambda e: e.logMonoTime)
    for event in events:
      if event.logMonoTime <= end:
        continue
      try:
        name = str(event.which())
      except Exception:                                             # a message newer than this checkout knows
        continue
      yield name, event
    end = max(end, events[-1].logMonoTime) if events else end


def make_builder(checkout, **options):
  sys.path.insert(0, str(checkout))
  from openpilot.starpilot.gps import source
  select = lambda sm, now: source.select_source(sm, now, mode="backup")
  return extension("pack_spad").FrameBuilder(extension("lane_evidence").LaneEvidence(), select, source.bearing, **options)


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("segments", nargs="+")
  parser.add_argument("--starpilot", type=Path, required=True, help="checkout of the testing branch")
  parser.add_argument("--out", type=Path, required=True)
  parser.add_argument("--gpx", type=Path, help="also write the positions, for Xcode's GPX playback")
  parser.add_argument("--hz", type=int, choices=(10, 15, 20), default=MODEL_HZ)
  parser.add_argument("--max-tracks", type=int, default=6)
  parser.add_argument("--until", type=float)
  parser.add_argument("--lamp", metavar="ADDRESS:BIT", type=lambda text: tuple(int(part, 0) for part in text.split(":", 1)), help="for older logs, see above")
  args = parser.parse_args()
  for path in (args.out, args.gpx):
    if path is not None and path.resolve().is_relative_to(ROOT) and path.suffix not in (".spadlog", ".gpx"):
      parser.error("Use .spadlog and .gpx names inside this repository, so that git ignores them")
  builder = make_builder(args.starpilot.resolve(), max_tracks=args.max_tracks)
  events = read_segments(args.segments, args.starpilot.resolve())
  if args.lamp:
    events = with_lamp(events, *args.lamp)
  packets = list(convert(events, extension("pack_spad").SERVICES, builder, args.hz, args.until))
  if not packets:
    sys.exit("No usable modelV2 messages")
  args.out.write_bytes(spadlog(packets))
  if args.gpx:
    args.gpx.write_text(gpx(packets))
  print(f"{len(packets)} packets over {packets[-1][0] * 1e-9:.1f} s. The file holds real locations.")


if __name__ == "__main__":
  main()
