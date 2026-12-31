"""SPAD v1 packets: what the overlay needs from one camera frame. See PLAN.md sections 2.1 and 2.2.

Left is positive on the wire. No numpy, because the worker has 96 MiB to live in.
FrameBuilder reads messages the way SubMaster offers them, so the worker and the rlog converter share it.
"""
import math
import struct

PATH_X = (0, 5, 10, 18, 28, 40, 55, 75)
LANE_X = (0, 8, 16, 28, 44, 65)
HEAD = struct.Struct("<4sBBHIhiiH8hBB6h6hB")
TRACK = struct.Struct("<BBhhhBB")
TRAILER = struct.Struct("<HhBb6B6BBBBh")
MAX_TRACKS = 6
MAX_LEN = HEAD.size + MAX_TRACKS * TRACK.size + TRAILER.size

ENGAGED, LEFT_BLINKER, RIGHT_BLINKER, LANE_CHANGE, LANES_VALID, STEERING, WAY_VALID, POSITION_VALID = (1 << i for i in range(8))
ONE_WAY, LEFT_HAND, DRIVER_STEERS, BRAKE_LIGHTS = 16, 32, 64, 128    # in map_way, above the lane count
NO_ID = 255                                                         # a camera-only lead has no radar track
NO_YAW = -32768

SERVICES = ("modelV2", "radarState", "radarTracks", "carState", "carControl", "selfdriveState", "mapdOut",
            "deviceMotion", "gpsLocationExternal", "gpsLocation", "starpilotCarState", "starpilotNavigation")

STALE_NS = 300_000_000
LAMP_STALE_NS = 200_000_000                                         # as StarPilot's own screen reads it
GPS_AGE_NS = 90_000_000                                             # how old the comma's position is when published
RADAR_RANGE, RADAR_SIDE = 60., 9.
SAME_CAR = 2.5, 1.2                                                 # metres ahead, metres sideways


def number(value, low, high):
  value = float(value)
  return 0 if math.isnan(value) else int(min(high, max(low, round(value) if math.isfinite(value) else value)))


def i16(value):
  return number(value, -32768, 32767)


def u8(value):
  return number(value, 0, 255)


def interp(x, xs, ys):
  """Linear interpolation. Past either end it repeats the end value."""
  if x <= xs[0]:
    return ys[0]
  for i in range(1, len(xs)):
    if x <= xs[i]:
      step = xs[i] - xs[i - 1]
      return ys[i] if step <= 0 else ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / step
  return ys[-1]


def track_byte(track_id):
  return NO_ID if track_id < 0 else track_id % 255


def pack(seq, stamp_ms, flags, v_ego, lat, lon, heading, path, probs, left, right, tracks, path_len=0., way_off=0., lane=(0., 0., (), (), 0),
         map_lanes=0, map_way=0, yaw=None):
  """One packet. tracks: (id, kind, d_rel, y_rel, v_rel, prob) with the id already in a byte.
  lane: what LaneEvidence.update returned. yaw: radians a second to the right, or None."""
  tracks = tracks[:MAX_TRACKS]
  data = HEAD.pack(b"SPAD", 1, flags, seq & 0xffff, int(stamp_ms) & 0xffffffff, i16(v_ego * 100),
                   number(lat * 1e7, -900_000_000, 900_000_000), number(lon * 1e7, -1_800_000_000, 1_800_000_000), number(heading * 100, 0, 1 << 30) % 36000,
                   *(i16(y * 100) for y in path), *(int(min(1., max(0., p)) * 255) for p in probs),
                   *(i16(y * 100) for y in left), *(i16(y * 100) for y in right), len(tracks))
  for track_id, kind, d_rel, y_rel, v_rel, prob in tracks:
    data += TRACK.pack(track_id, kind, i16(d_rel * 100), i16(y_rel * 100), i16(v_rel * 100), int(min(1., max(0., prob)) * 255), 0)
  width, centre, ev_left, ev_right, steps = lane
  six = lambda scores: [u8(-s * 20) for s in (*scores, *(0.,) * 6)[:6]]
  return data + TRAILER.pack(number(path_len * 100, 0, 65535), i16(way_off * 100), u8(width * 50), number(centre * 50, -128, 127),
                             *six(ev_left), *six(ev_right), steps & 255, u8(map_lanes), map_way & 255,
                             NO_YAW if yaw is None or not math.isfinite(yaw) else number(math.degrees(yaw) * 100, -32767, 32767))


def same_car(a, b):
  return (a[0] >= 0 and a[0] == b[0]) or (abs(a[2] - b[2]) < SAME_CAR[0] and abs(a[3] - b[3]) < SAME_CAR[1])


def pick_tracks(radar_state, points, limit):
  """Leads first, then the nearest radar cars. Each real car once. Ids are still the raw ones here."""
  out = []
  if radar_state is not None:
    for kind, lead in enumerate((radar_state.leadOne, radar_state.leadTwo)):
      if lead.present:
        car = (lead.radarTrackId, kind, lead.dRel, lead.yRel, lead.vRel, lead.modelProb)
        if not any(same_car(car, seen) for seen in out):
          out.append(car)
  for point in sorted((p for p in points if 0 <= p.dRel < RADAR_RANGE and abs(p.yRel) < RADAR_SIDE), key=lambda p: p.dRel):
    if len(out) >= limit:
      break
    car = (point.trackId, 2, point.dRel, point.yRel, point.vRel, 1.)
    if not any(same_car(car, seen) for seen in out):
      out.append(car)
  return [(track_byte(car[0]), *car[1:]) for car in out[:limit]]


class FrameBuilder:
  """Turns the newest messages into packets. Call update() after every sm.update(), also when no packet is wanted, so lane evidence sees every frame.

  sm: SubMaster, or anything with sm[name], sm.valid, sm.updated, sm.seen and sm.logMonoTime.
  select_source, bearing: from openpilot.starpilot.gps.source."""

  def __init__(self, evidence, select_source, bearing, *, max_tracks=MAX_TRACKS, include_lanes=True, include_position=True):
    self.evidence, self.select_source, self.bearing = evidence, select_source, bearing
    self.max_tracks = max(0, min(MAX_TRACKS, int(max_tracks)))
    self.include_lanes, self.include_position = include_lanes, include_position
    self.left_hand = False                                          # traffic keeps left. The owner's right-hand-drive setting, kept up to date by the caller
    self.seq = 0
    self.lane = (0., 0., [0.] * 6, [0.] * 6, 0)
    self.lane_at = None
    self.heading = None

  def fresh(self, sm, name, now):
    return bool(sm.seen[name]) and now - sm.logMonoTime[name] <= STALE_NS

  def brake_lights(self, sm, now):
    """The car's own report of its lamps, and nothing else: not the pedal, brake pressure or what openpilot asked for.
    StarPilot builds from before the field, and makes it can't read, leave the lights off."""
    name = "starpilotCarState"
    return bool(sm.seen[name] and sm.valid[name]) and now - sm.logMonoTime[name] <= LAMP_STALE_NS and getattr(sm[name], "brakeLights", False) is True

  def update(self, sm, now_ns, send=True):
    """A packet, or None when there is nothing new or nothing usable."""
    if not sm.updated["modelV2"] or not self.fresh(sm, "carState", now_ns):
      return None
    model, car = sm["modelV2"], sm["carState"]
    fresh = lambda name: self.fresh(sm, name, now_ns)
    points = list(sm["radarTracks"].points) if fresh("radarTracks") else []
    left_hand = self.left_hand
    motion = sm["deviceMotion"].angularVelocityDevice if fresh("deviceMotion") and sm.valid["deviceMotion"] else None
    yaw = float(motion.z) if motion is not None and motion.valid else None
    self.lane_update(model, car, points, left_hand, yaw, sm.logMonoTime["modelV2"])
    if not send:
      return None

    px, py = list(model.position.x), list(model.position.y)
    if len(px) < 2 or len(px) != len(py):
      return None
    path = [-interp(x, px, py) for x in PATH_X]
    probs, left, right = (0., 0.), [0.] * 6, [0.] * 6
    flags = 0
    if self.include_lanes and len(model.laneLines) >= 4 and len(model.laneLineProbs) >= 4:
      flags |= LANES_VALID
      probs = model.laneLineProbs[1], model.laneLineProbs[2]
      left, right = ([-interp(x, xs, ys) for x in LANE_X] for xs, ys in ((list(line.x), list(line.y)) for line in (model.laneLines[1], model.laneLines[2])))
    flags |= ENGAGED * bool(fresh("selfdriveState") and sm["selfdriveState"].active)
    flags |= STEERING * bool(fresh("carControl") and sm["carControl"].latActive)
    flags |= LEFT_BLINKER * bool(car.leftBlinker) | RIGHT_BLINKER * bool(car.rightBlinker)
    flags |= LANE_CHANGE * (str(model.meta.laneChangeState) in ("laneChangeStarting", "laneChangeFinishing"))

    way_off, map_lanes, map_way = 0., 0, LEFT_HAND * left_hand | DRIVER_STEERS * bool(car.steeringPressed) | BRAKE_LIGHTS * self.brake_lights(sm, now_ns)
    if fresh("mapdOut") and sm.valid["mapdOut"]:
      road = sm["mapdOut"]
      if road.tileLoaded and str(road.waySelectionType) == "current":
        map_lanes, one_way, off = int(road.lanes), bool(road.oneWay), float(road.distanceFromWayCenter)
        map_way |= min(15, int(road.directionalLanes)) | ONE_WAY * one_way
        if math.isfinite(off) and 0 <= off <= max(0., road.estimatedRoadWidth) / 2 + 3:
          flags |= WAY_VALID
          way_off = -off if left_hand and not one_way else off      # the map gives no side. On a two-way road we keep to our own

    eof = int(model.timestampEof)
    lat, lon, heading = self.position(sm, now_ns, eof, car.vEgo)
    flags |= POSITION_VALID * (lat is not None)
    tracks = pick_tracks(sm["radarState"] if fresh("radarState") else None, points, self.max_tracks)
    data = pack(self.seq, eof // 1_000_000, flags, car.vEgo, lat or 0., lon or 0., heading or 0., path, probs, left, right, tracks,
                max(0., px[-1]), way_off, self.lane, map_lanes, map_way, yaw)
    self.seq = (self.seq + 1) & 0xffff
    return data

  def lane_update(self, model, car, points, left_hand, yaw, at):
    dt = .05 if self.lane_at is None else min(.2, max(0., (at - self.lane_at) * 1e-9))
    self.lane_at = at
    if len(model.laneLines) < 4 or len(model.laneLineProbs) < 4 or len(model.roadEdges) < 2 or len(model.roadEdgeStds) < 2:
      return
    ahead = lambda line: -interp(8, list(line.x), list(line.y))
    self.lane = self.evidence.update(dt, car.vEgo, [ahead(l) for l in model.laneLines], list(model.laneLineProbs), [ahead(l) for l in model.roadEdges],
                                     list(model.roadEdgeStds), [(p.trackId, p.dRel, p.yRel, p.vRel) for p in points], -1 if left_hand else 1, yaw,
                                     int(car.rightBlinker) - int(car.leftBlinker))

  def position(self, sm, now_ns, eof, v_ego):
    """The comma's or the car's own fix, moved to the moment of the camera frame. The phone's fix is left to the phone."""
    if not self.include_position:
      return None, None, None
    chosen = self.select_source(sm, now_ns)
    if chosen is None or chosen[0] not in ("comma", "car"):
      return None, None, None
    stamp, gps = chosen[1]
    if (heading := self.bearing(gps)) is not None:
      self.heading = heading
    if self.heading is None:
      return None, None, None
    lat, lon = float(gps.latitude), float(gps.longitude)
    if v_ego > .3:
      driven = v_ego * (eof - (stamp - GPS_AGE_NS)) * 1e-9
      angle = math.radians(self.heading)
      lon += driven * math.sin(angle) / (111320 * max(.01, math.cos(math.radians(lat))))
      lat += driven * math.cos(angle) / 111132
    return lat, lon, self.heading


assert (HEAD.size, TRACK.size, TRAILER.size, MAX_LEN) == (67, 10, 23, 150)
