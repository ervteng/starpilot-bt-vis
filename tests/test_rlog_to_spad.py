"""The converter on invented messages: it uses the past only, and says so byte for byte."""
import importlib.util
import math
import unittest
from types import SimpleNamespace as Obj

from support import MS, ROOT, Messages, bearing, load, unpack

spec = importlib.util.spec_from_file_location("rlog_to_spad", ROOT / "tools" / "rlog_to_spad.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
pack = load("pack_spad")


def drive(seconds):
  """An invented drive in log order: each service at its own rate, with a frame's messages out of step the way a real log has them."""
  events, now = [], 50_000 * MS
  for i in range(int(seconds * 100)):
    t, at = i / 100, now + i * 10 * MS
    sm = Messages(at)
    sm["carState"].vEgo = 12 + 6 * math.sin(t / 3)
    sm["radarTracks"].points = [sm.point(k, 10 + 7 * k + 3 * math.sin(t + k), 3.6 * (k % 3 - 1), -math.sin(t)) for k in range(5)]
    sm["modelV2"].position.y = [.03 * math.sin(t / 5) * k * k for k in range(17)]
    sm["radarState"].leadOne = sm.lead(33, 30 + 8 * math.sin(t / 2))
    sm.data["gpsLocationExternal"] = Obj(latitude=12 + t * 1e-5, longitude=-98., bearingDeg=(90 + 20 * math.sin(t / 4)) % 360)
    for name, every, shift in (("carState", 1, 0), ("selfdriveState", 1, 0), ("carControl", 1, 0), ("radarTracks", 5, 1), ("radarState", 5, 2), ("mapdOut", 5, 3),
                               ("deviceMotion", 5, 4), ("gpsLocationExternal", 10, 6), ("modelV2", 5, 4)):
      if i % every == shift:
        events.append((name, Obj(logMonoTime=at + shift, valid=True, **{name: sm[name]})))
  return events


def newest_fix(state, now):
  return ("comma", (state.logMonoTime["gpsLocationExternal"], state["gpsLocationExternal"])) if state.seen["gpsLocationExternal"] else None


def convert(events, **options):
  builder = pack.FrameBuilder(load("lane_evidence").LaneEvidence(), newest_fix, bearing)
  return list(tool.convert(events, pack.SERVICES, builder, **options))


class Converter(unittest.TestCase):
  def test_nothing_looks_ahead(self):
    events = drive(12)
    whole = convert(events)
    self.assertGreater(len(whole), 200)
    for until in (.5, 2.2, 3.7, 5.1, 6.6, 8., 9.3, 11.):
      cut = convert(events, until=until)
      self.assertGreater(len(cut), 5)
      self.assertEqual(cut, whole[:len(cut)], until)

  def test_rates(self):
    events = drive(8)
    full = len(convert(events))
    self.assertAlmostEqual(len(convert(events, hz=15)) / full, .75, delta=.02)
    self.assertAlmostEqual(len(convert(events, hz=10)) / full, .5, delta=.02)

  def test_lamp_from_the_cars_messages(self):
    ms, frame = 1_000_000, lambda byte, src=0, address=916: Obj(address=address, src=src, dat=bytes([0, byte, 0, 0]))
    can = lambda at, *messages: ("can", Obj(logMonoTime=at * ms, valid=True, can=messages))
    state = lambda at: ("starpilotCarState", Obj(logMonoTime=at * ms, valid=True, starpilotCarState=Obj(gps="kept")))
    events = [state(0), can(10, frame(8)), state(20), can(30, frame(8 ^ 255)), state(40), can(50, frame(8), frame(0, src=1), frame(0, address=917)),
              state(200), state(201), can(210, frame(255)), state(220)]
    out = [event.starpilotCarState for name, event in tool.with_lamp(events, 916, 11) if name == "starpilotCarState"]
    self.assertEqual([message.brakeLights for message in out], [False, True, False, True, False, True])
    self.assertEqual({message.gps for message in out}, {"kept"})
    self.assertEqual([name for name, _ in tool.with_lamp(events, 916, 11)], [name for name, _ in events])

  def test_invented_drive(self):
    spec = importlib.util.spec_from_file_location("invented_drive", ROOT / "tools" / "invented_drive.py")
    invented = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(invented)
    packets = [unpack(data) for _, data in invented.drive()]
    self.assertEqual(len(packets), 1200)
    self.assertTrue(all(abs(p.lat - 10_000_000) < 200_000 and abs(p.lon - 10_000_000) < 200_000 for p in packets), "at sea")
    self.assertTrue(all(abs(b.lat - a.lat) < 100 and abs(b.lon - a.lon) < 100 for a, b in zip(packets, packets[1:])), "no jumps")
    self.assertEqual(sum((b.map_way & 128) > (a.map_way & 128) for a, b in zip(packets, packets[1:])), 1)
    self.assertEqual(invented.drive(), invented.drive())

  def test_file(self):
    packets = convert(drive(2))
    data, at, out = tool.spadlog(packets), 0, []
    while at < len(data):
      size = int.from_bytes(data[at + 2:at + 4], "little")
      out.append(data[at + 4:at + 4 + size])
      at += 4 + size
    self.assertEqual(out, [p for _, p in packets])
    self.assertEqual(tool.gpx(packets).count("<trkpt"), len(packets) - 1)      # the first frame comes before the first fix


if __name__ == "__main__":
  unittest.main()
