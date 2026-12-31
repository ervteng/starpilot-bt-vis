"""Shared by the tests: loads the extension's files without StarPilot, and invented messages to feed them."""
import importlib.util
import json
import math
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace as Obj

sys.dont_write_bytecode = True                                    # ZeroG refuses to pack a module that holds __pycache__
ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "modules" / "adas-ble-stream" / "files" / "extension"
VECTORS = json.loads((Path(__file__).parent / "vectors.json").read_text())


def load(name):
  """One of the extension's modules, with its relative imports working."""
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


MS = 1_000_000


class Messages:
  """SubMaster's surface over invented messages. Everything arrived 10 ms ago unless a test says otherwise."""

  def __init__(self, now=100_000 * MS):
    self.now = now
    names = load("pack_spad").SERVICES
    self.data = {
      "modelV2": Obj(timestampEof=now - 60 * MS, position=Obj(x=[float(i) * 5 for i in range(17)], y=[.02 * i * i for i in range(17)]),
                     laneLines=[self.line(y) for y in (-5.1, -1.7, 1.7, 5.1)], laneLineProbs=[.6, .9, .8, .6],
                     roadEdges=[self.line(-6.), self.line(6.)], roadEdgeStds=[2., 2.], meta=Obj(laneChangeState="off")),
      "carState": Obj(vEgo=20., leftBlinker=False, rightBlinker=False, steeringPressed=False),
      "carControl": Obj(latActive=True),
      "selfdriveState": Obj(active=True),
      "radarState": Obj(leadOne=self.lead(33, 35.5), leadTwo=self.lead(-1, 0., present=False)),
      "radarTracks": Obj(points=[]),
      "mapdOut": Obj(tileLoaded=True, waySelectionType="current", lanes=4, directionalLanes=0, oneWay=False, distanceFromWayCenter=2.5, estimatedRoadWidth=14.),
      "deviceMotion": Obj(angularVelocityDevice=Obj(z=.02, valid=True)),
      "gpsLocationExternal": Obj(), "gpsLocation": Obj(), "starpilotCarState": Obj(), "starpilotNavigation": Obj(),
    }
    self.seen, self.valid, self.updated = dict.fromkeys(names, True), dict.fromkeys(names, True), dict.fromkeys(names, True)
    self.logMonoTime = dict.fromkeys(names, now - 10 * MS)

  def __getitem__(self, name):
    return self.data[name]

  @staticmethod
  def line(y):
    return Obj(x=[float(i) * 4 for i in range(25)], y=[y] * 25)

  @staticmethod
  def lead(track, d, y=.2, v=-1.5, present=True):
    return Obj(present=present, radarTrackId=track, dRel=d, yRel=y, vRel=v, modelProb=.98)

  @staticmethod
  def point(track, d, y=0., v=0.):
    return Obj(trackId=track, dRel=d, yRel=y, vRel=v)


def fix(sm, source="comma", age_ms=50, lat=12., lon=-98., heading=90.):
  """A select_source that always answers with this invented place at sea."""
  gps = Obj(latitude=lat, longitude=lon, bearingDeg=heading)
  return lambda messages, now: None if source is None else (source, (now - age_ms * MS, gps))


def bearing(gps):
  return gps.bearingDeg if gps.bearingDeg is not None and math.isfinite(gps.bearingDeg) else None


def unpack(data):
  pack = load("pack_spad")
  head = pack.HEAD.unpack_from(data)
  n = head[-1]
  tracks = [pack.TRACK.unpack_from(data, 67 + 10 * i) for i in range(n)]
  tail = pack.TRAILER.unpack_from(data, 67 + 10 * n)
  return Obj(magic=head[0], version=head[1], flags=head[2], seq=head[3], stamp=head[4], v=head[5], lat=head[6], lon=head[7], heading=head[8], path=head[9:17],
             probs=head[17:19], left=head[19:25], right=head[25:31], tracks=[Obj(id=t[0], kind=t[1], d=t[2], y=t[3], v=t[4], prob=t[5]) for t in tracks],
             path_len=tail[0], way_off=tail[1], lane_w=tail[2], lane_c=tail[3], ev_left=tail[4:10], ev_right=tail[10:16], steps=tail[16], map_lanes=tail[17],
             map_way=tail[18], yaw=tail[19])
