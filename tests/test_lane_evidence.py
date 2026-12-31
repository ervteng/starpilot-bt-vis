import unittest

from support import load

module = load("lane_evidence")
N = module.N
DT = .05


class Road:
  """An invented straight road, seen from a car in one of its lanes. Left is positive."""

  def __init__(self, ours=3, lane=1, oncoming=2, width=3.5):
    self.ours, self.lane, self.oncoming, self.w = ours, lane, oncoming, width
    self.evidence = module.LaneEvidence()
    self.side_step = 0.

  def run(self, seconds, v=20., tracks=(), side=1, yaw=0., edges=False, move=0.):
    """tracks: (id, distance, lanes to the left, absolute speed). move: lanes crossed to the right over this run."""
    steps, out = round(seconds / DT), None
    for i in range(steps):
      off = self.side_step + move * (i + 1) / steps
      off -= round(off)                                             # the model numbers its lines from the lane the car is in
      lines = [(k + off) * self.w for k in (1.5, .5, -.5, -1.5)]
      left, right = (self.lane + self.oncoming + .5) * self.w, -(self.ours - self.lane - .5) * self.w
      cars = [(key, d, q * self.w, speed - v) for key, d, q, speed in tracks]
      sides = [left, right] if edges else [30., -30.]
      if side < 0:                                                  # the same road in a mirror
        lines, sides, cars = [-y for y in reversed(lines)], [-y for y in reversed(sides)], [(k, d, -y, r) for k, d, y, r in cars]
      out = self.evidence.update(DT, v, lines, [.8, .9, .9, .8], sides, [.5, .5] if edges else [9., 9.], cars, side, yaw)
    self.side_step += move
    self.side_step -= round(self.side_step)
    return out


def best(scores):
  return max(range(N), key=scores.__getitem__)


class Evidence(unittest.TestCase):
  def test_traffic_on_both_sides(self):
    _, _, left, right, _ = Road().run(6, tracks=[(1, 20, 1, 22), (2, 25, -1, 18), (3, 30, 2, -20)], edges=True)
    self.assertEqual((best(left), best(right)), (1, 1))
    self.assertLess(left[0], -3)
    self.assertLess(left[2], -3)

  def test_left_hand_traffic_is_the_mirror(self):
    tracks = [(1, 20, 1, 22), (3, 30, 2, -20)]
    here, there = Road(), Road()
    a, b = here.run(5, tracks=tracks, edges=True), there.run(5, tracks=tracks, edges=True, side=-1)
    for x, y in zip(a[2] + a[3], b[2] + b[3]):
      self.assertAlmostEqual(x, y)
    self.assertAlmostEqual(a[0], b[0])

  def test_centre_is_not_mirrored(self):
    road, mirror = Road(), Road()
    road.side_step = mirror.side_step = .1                          # the lane's centre is 0.1 lane to our left, so we are right of it
    self.assertAlmostEqual(road.run(1)[1], .35)
    self.assertAlmostEqual(mirror.run(1, side=-1)[1], -.35)

  def test_lane_changes(self):
    road = Road()
    road.run(4, tracks=[(1, 20, 1, 22), (3, 30, 2, -20)])
    _, _, left, right, steps = road.run(3, move=1)                  # to the right
    self.assertEqual(steps, 1)
    self.assertEqual(best(left), 2)
    self.assertLess(left[1], -2)
    _, _, left, _, steps = road.run(3, move=-1)
    self.assertEqual(steps, 0)
    self.assertEqual(best(left), 1)

  def test_lines_lost_halfway_through_a_lane_change(self):
    for way in (-1, 1):
      for blinker, expected in ((way, way), (0, 0)):                # without the blinker it could be a swerve
        evidence, w = module.LaneEvidence(), 4.
        def drive(right, prob, seconds, on=blinker):
          lines = [k * w + right for k in (1.5, .5, -.5, -1.5)]
          for _ in range(round(seconds / DT)):
            out = evidence.update(DT, 20., lines, [prob] * 4, [30., -30.], [9., 9.], [], 1, 0., on)
          return out
        drive(way * .15 * w, .9, 3)
        drive(way * .15 * w, .05, 2)
        out = drive(-way * .27 * w, .9, 1)
        self.assertEqual(out[4], expected)
        self.assertEqual(drive(0., .9, 5, 0)[4], expected)          # and no second one on the way to the middle

  def test_blinker_alone_is_no_lane_change(self):
    road = Road()
    road.run(3)
    for off in (.1, -.1, .15, 0.):
      road.side_step = off
      road.run(1)
    self.assertEqual(road.evidence.steps, 0)

  def test_turn_lane_on_the_right(self):
    _, _, _, right, _ = Road().run(3, v=12., tracks=[(5, 15, -1, 11)])
    self.assertLess(right[0], -3)
    self.assertEqual(right[1], 0)

  def test_queue_at_a_light_is_not_a_parked_row(self):
    queue = [(k, 8 + 7 * k, -1, 0) for k in range(4)]
    _, _, _, right, _ = Road().run(6, v=3., tracks=queue)
    self.assertEqual(right, [0.] * N)
    _, _, _, right, _ = Road().run(6, v=12., tracks=queue)          # the same cars passed at speed are parked
    self.assertEqual(best(right), 0)
    self.assertLess(right[1], -3)

  def test_street_corner_starts_again_once(self):
    road = Road()
    road.run(4, tracks=[(1, 20, 1, 22), (3, 30, 2, -20)])
    out = road.run(3.5, v=6., yaw=.45, tracks=[(1, 20, 1, 8)])      # 90 degrees at a 13 m radius
    self.assertEqual((out[2], out[3], out[4]), ([0.] * N, [0.] * N, 64))
    self.assertEqual(road.run(5)[4], 64)
    self.assertEqual(road.run(3.5, v=6., yaw=-.45)[4], 128)

  def test_highway_bend_is_not_a_corner(self):
    road = Road()
    road.run(4, tracks=[(1, 20, 1, 32), (3, 30, 2, -20)], v=30.)
    out = road.run(12, v=30., yaw=.1)                               # 300 m radius, 69 degrees
    self.assertEqual(out[4], 0)
    self.assertLess(out[2][0], -1)

  def test_without_radar_it_does_not_guess(self):
    out = Road().run(10)
    self.assertTrue(all(s > -.01 for s in out[2] + out[3]))

  def test_nothing_is_forgotten_while_stopped(self):
    road = Road()
    before = [*road.run(4, tracks=[(1, 20, 1, 22), (3, 30, 2, -20)])[2]]
    after = road.run(60, v=0.)[2]
    for a, b in zip(before, after):
      self.assertAlmostEqual(a, b)

  def test_no_lane_seen_yet(self):
    self.assertEqual(module.LaneEvidence().update(DT, 10., [5, 1.7, -1.7, -5], [.1] * 4, [9, -9], [9, 9], [])[0], 0.)


if __name__ == "__main__":
  unittest.main()
