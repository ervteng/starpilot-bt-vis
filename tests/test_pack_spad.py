import math
import unittest

from support import MS, VECTORS, Messages, bearing, fix, load, unpack

spad = load("pack_spad")
LaneEvidence = load("lane_evidence").LaneEvidence


def build(sm, **options):
  source = options.pop("source", None) or fix(sm)
  left_hand = options.pop("left_hand", False)
  builder = spad.FrameBuilder(LaneEvidence(), source, bearing, **options)
  builder.left_hand = left_hand
  data = builder.update(sm, sm.now)
  return None if data is None else unpack(data)


class Golden(unittest.TestCase):
  def test_matches_the_plan(self):
    data = spad.pack(258, 123456, 0xF1, 20., 12.3456789, -98.7654321, 123.45, [0, .02, .06, .18, .4, .8, 1.5, 2.8], (.9, .8),
                     [1.8, 1.82, 1.9, 2.05, 2.4, 3.1], [-1.8, -1.78, -1.7, -1.55, -1.2, -.5], [(33, 0, 35.5, .2, -1.5, .98), (61, 2, 12.25, -3.6, .4, 1.)],
                     75., 2.5, (3.4, .1, [-5, 0, -6, -6, -6, -6], [0, -2, -4, -6, -6, -6], 1), 4, 0, math.radians(1.5))
    self.assertEqual(data.hex(), VECTORS["spad"])

  def test_length(self):
    for n in range(8):
      data = spad.pack(0, 0, 0, 0, 0, 0, 0, [0] * 8, (0, 0), [0] * 6, [0] * 6, [(1, 2, 5, 0, 0, 1)] * n)
      self.assertEqual(len(data), 90 + 10 * min(n, 6))
      self.assertLessEqual(len(data), 220)

  def test_extremes_are_clamped(self):
    huge = 1e9
    data = unpack(spad.pack(70000, 2**40 + 5, 255, huge, 95, -200, 725, [huge, -huge, math.nan, math.inf, 0, 0, 0, 0], (7, -7), [huge] * 6, [-huge] * 6,
                            [(9, 0, huge, -huge, huge, 9)], huge, -huge, (99, -99, [-99] * 6, [5] * 6, 300), 999, 0, 99))
    self.assertEqual((data.path[0], data.path[1], data.path[2], data.path[3]), (32767, -32768, 0, 32767))
    self.assertEqual((data.path_len, data.way_off, data.lane_w, data.lane_c, data.map_lanes, data.steps), (65535, -32768, 255, -128, 255, 44))
    self.assertEqual((data.heading, data.seq, data.stamp, data.lat, data.lon, data.yaw), (500, 4464, 5, 900000000, -1800000000, 32767))


class Frame(unittest.TestCase):
  def setUp(self):
    self.sm = Messages()

  def test_left_is_positive(self):
    data = build(self.sm)
    self.assertEqual(data.left[0], 170)                             # modelV2 has the left line at -1.7
    self.assertEqual(data.right[0], -170)
    self.assertLess(data.path[4], 0)                                # the model's path bends to the right
    self.assertEqual(data.tracks[0].y, 20)                          # yRel already is left-positive
    self.assertEqual(data.yaw, round(math.degrees(.02) * 100))

  def test_flags(self):
    car = self.sm["carState"]
    data = build(self.sm)
    self.assertEqual(data.flags, spad.ENGAGED | spad.STEERING | spad.LANES_VALID | spad.WAY_VALID | spad.POSITION_VALID)
    car.leftBlinker = car.steeringPressed = True
    self.sm["modelV2"].meta.laneChangeState = "laneChangeStarting"
    data = build(self.sm)
    self.assertTrue(data.flags & spad.LEFT_BLINKER and data.flags & spad.LANE_CHANGE and data.map_way & spad.DRIVER_STEERS)
    self.sm["modelV2"].meta.laneChangeState = "preLaneChange"
    self.assertFalse(build(self.sm).flags & spad.LANE_CHANGE)

  def lit(self):
    return bool(build(self.sm).map_way & spad.BRAKE_LIGHTS)

  def test_brake_lights_come_from_the_cars_own_report(self):
    sm = self.sm
    before = build(sm)
    self.assertFalse(before.map_way & 128)                          # an older StarPilot build has no such field
    sm["starpilotCarState"].brakeLights = False
    self.assertFalse(self.lit())
    sm["starpilotCarState"].brakeLights = True
    data = build(sm)
    self.assertEqual(data.map_way, before.map_way | 128)            # nothing else in the byte moves
    self.assertEqual((data.map_lanes, data.yaw, data.flags), (before.map_lanes, before.yaw, before.flags))
    sm.logMonoTime["starpilotCarState"] = sm.now - 200 * MS
    self.assertTrue(self.lit())
    sm.logMonoTime["starpilotCarState"] -= 1
    self.assertFalse(self.lit(), "over 200 ms old")
    sm.logMonoTime["starpilotCarState"] = sm.now - 10 * MS
    sm.valid["starpilotCarState"] = False
    self.assertFalse(self.lit(), "not valid")
    sm.valid["starpilotCarState"], sm.seen["starpilotCarState"] = True, False
    self.assertFalse(self.lit(), "never came")

  def test_the_pedal_is_not_the_brake_lights(self):
    car = self.sm["carState"]
    car.brakePressed, car.brake, car.brakeLights, car.aEgo = True, 1., True, -5.
    self.assertFalse(self.lit())
    self.sm["starpilotCarState"].brakeLights = 1                    # only a real yes counts
    self.assertFalse(self.lit())

  def test_lanes_can_be_left_out(self):
    data = build(self.sm, include_lanes=False)
    self.assertFalse(data.flags & spad.LANES_VALID)
    self.assertEqual((data.probs, data.left, data.right), ((0, 0), (0,) * 6, (0,) * 6))

  def test_stopped_car_has_a_short_path(self):
    self.sm["modelV2"].position.x = [i * .01 for i in range(17)]
    data = build(self.sm)
    self.assertEqual(data.path_len, 16)
    self.assertEqual(len(set(data.path[1:])), 1)                    # past the model's last point the last value repeats

  def test_path_that_ends_behind_the_camera(self):
    self.sm["modelV2"].position.x = [-.01] * 17
    self.assertEqual(build(self.sm).path_len, 0)


class Tracks(unittest.TestCase):
  def setUp(self):
    self.sm = Messages()

  def cars(self, **options):
    return [(t.id, t.kind) for t in build(self.sm, **options).tracks]

  def test_same_lead_twice(self):
    radar = self.sm["radarState"]
    radar.leadTwo = self.sm.lead(33, 60.)                           # the same radar track
    self.assertEqual(self.cars(), [(33, 0)])
    radar.leadTwo = self.sm.lead(-1, 36.5, .9)                      # no track, but the same place
    self.assertEqual(self.cars(), [(33, 0)])
    radar.leadTwo = self.sm.lead(-1, 55.)
    self.assertEqual(self.cars(), [(33, 0), (255, 1)])

  def test_two_camera_leads_are_two_cars(self):
    self.sm["radarState"].leadOne, self.sm["radarState"].leadTwo = self.sm.lead(-1, 20.), self.sm.lead(-1, 40.)
    self.assertEqual(self.cars(), [(255, 0), (255, 1)])

  def test_ids(self):
    self.assertEqual([spad.track_byte(i) for i in (-1, 0, 254, 255, 510, 511)], [255, 0, 254, 0, 0, 1])

  def test_nearest_first_and_no_more_than_asked(self):
    self.sm["radarTracks"].points = [self.sm.point(i, 58 - 6 * i, 3.6 if i % 2 else -3.6) for i in range(9)]
    cars = self.cars()
    self.assertEqual(cars, [(33, 0), (8, 2), (7, 2), (6, 2), (5, 2), (4, 2)])
    self.assertEqual(len(self.cars(max_tracks=2)), 2)

  def test_radar_cars_out_of_reach_or_already_there(self):
    point = self.sm.point
    self.sm["radarTracks"].points = [point(1, -2.), point(2, 60.), point(3, 20., 9.), point(33, 35.), point(4, 36., -.5), point(5, 0., 3.)]
    self.assertEqual(self.cars(), [(33, 0), (5, 2)])


class Road(unittest.TestCase):
  def setUp(self):
    self.sm = Messages()

  def test_side_of_the_mapped_line(self):
    self.assertEqual(build(self.sm).way_off, 250)
    data = build(self.sm, left_hand=True)
    self.assertEqual((data.way_off, data.map_way & spad.LEFT_HAND), (-250, spad.LEFT_HAND))
    self.sm["mapdOut"].oneWay = True                                # the map gives no side there, so it is the plain distance either way
    self.assertEqual(build(self.sm, left_hand=True).way_off, 250)
    self.assertTrue(build(self.sm).map_way & spad.ONE_WAY)

  def test_when_the_distance_is_not_usable(self):
    for change in ({"tileLoaded": False}, {"waySelectionType": "predicted"}, {"distanceFromWayCenter": 10.1}, {"distanceFromWayCenter": math.nan}):
      sm = Messages()
      vars(sm["mapdOut"]).update(change)
      data = build(sm)
      self.assertEqual((data.flags & spad.WAY_VALID, data.way_off), (0, 0), change)
    self.sm.valid["mapdOut"] = False
    self.assertEqual((build(self.sm).flags & spad.WAY_VALID, build(self.sm).map_lanes), (0, 0))

  def test_lane_counts(self):
    vars(self.sm["mapdOut"]).update(lanes=5, directionalLanes=3)
    data = build(self.sm)
    self.assertEqual((data.map_lanes, data.map_way), (5, 3))


class Position(unittest.TestCase):
  def setUp(self):
    self.sm = Messages()

  def test_moved_to_the_camera_frame(self):
    # The frame is 60 ms old. The fix was published 50 ms ago and was 90 ms old then, so 140 ms: 80 ms of driving east at 20 m/s is 1.6 m.
    data = build(self.sm, source=fix(self.sm, age_ms=50, heading=90.))
    east = (data.lon / 1e7 + 98) * 111320 * math.cos(math.radians(12))
    self.assertAlmostEqual(east, 1.6, delta=.02)
    self.assertAlmostEqual(data.lat / 1e7, 12., places=6)

  def test_not_moved_when_standing(self):
    self.sm["carState"].vEgo = .2
    self.assertEqual(build(self.sm).lon, -980000000)

  def test_only_the_comma_or_the_car(self):
    for source, there in (("comma", True), ("car", True), ("phone", False), (None, False)):
      data = build(self.sm, source=fix(self.sm, source))
      self.assertEqual(bool(data.flags & spad.POSITION_VALID), there, source)
      if not there:
        self.assertEqual((data.lat, data.lon, data.heading), (0, 0, 0))

  def test_switched_off(self):
    data = build(self.sm, include_position=False)
    self.assertEqual((data.flags & spad.POSITION_VALID, data.lat, data.lon), (0, 0, 0))

  def test_no_heading_yet(self):
    self.assertFalse(build(self.sm, source=fix(self.sm, heading=math.nan)).flags & spad.POSITION_VALID)


class Stale(unittest.TestCase):
  def setUp(self):
    self.sm = Messages()
    self.sm["radarTracks"].points = [self.sm.point(7, 20., 3.6)]

  def old(self, name):
    self.sm.logMonoTime[name] = self.sm.now - 301 * MS

  def test_no_new_frame_no_packet(self):
    self.sm.updated["modelV2"] = False
    self.assertIsNone(build(self.sm))

  def test_car_state(self):
    self.old("carState")
    self.assertIsNone(build(self.sm))

  def test_the_rest_is_left_out(self):
    self.old("radarState")
    self.assertEqual([t.kind for t in build(self.sm).tracks], [2])
    self.old("radarTracks")
    self.assertEqual(build(self.sm).tracks, [])
    self.old("carControl")
    self.old("selfdriveState")
    self.assertFalse(build(self.sm).flags & (spad.ENGAGED | spad.STEERING))
    self.old("deviceMotion")
    self.assertEqual(build(self.sm).yaw, spad.NO_YAW)

  def test_never_arrived(self):
    for name in ("radarState", "radarTracks", "carControl", "selfdriveState", "deviceMotion", "mapdOut"):
      self.sm.seen[name] = False
    data = build(self.sm)
    self.assertEqual((data.tracks, data.flags, data.yaw), ([], spad.LANES_VALID | spad.POSITION_VALID, spad.NO_YAW))

  def test_sequence_counts_packets_sent(self):
    builder = spad.FrameBuilder(LaneEvidence(), fix(self.sm), bearing)
    seen = [builder.update(self.sm, self.sm.now, send) for send in (True, False, True)]
    self.assertIsNone(seen[1])
    self.assertEqual((unpack(seen[0]).seq, unpack(seen[2]).seq), (0, 1))


if __name__ == "__main__":
  unittest.main()
