"""How likely is it to have 0 to 5 lanes on each side? See PLAN.md section 2.6.

Runs once per modelV2 frame. It needs no lane count: the phone has the better one (Mapbox's) and picks the lane from these scores.
"""
import math

N = 6                                                               # most lanes one way
CORNER_RADIUS = 45.                                                 # tighter than this is a street corner, not a bend
CORNER_ANGLE = .6                                                    # radians, about 35 degrees
CORNER_STEPS = 64                                                   # too many to be lane changes, so the phone knows it is on another road


class LaneEvidence:
  def __init__(self):
    self.left, self.right = [0.] * N, [0.] * N                      # 0 is likely, -6 is ruled out
    self.tracks = {}
    self.width, self.centre, self.seen = 3.4, None, False
    self.steps = 0
    self.turn, self.calm, self.told = 0., 0., False
    self.way, self.way_for = 0, 0.

  def update(self, dt, v, lines, probs, edges, stds, tracks, side=1, yaw=None, blinker=0):
    """lines, edges: metres to the left at 8 m ahead, left to right. tracks: (id, dRel, yRel, vRel). side: 1 right-hand traffic, -1 left-hand.
    yaw: radians a second to the right, or None. blinker: -1 left, 1 right, 0 neither or both.
    Returns (lane width or 0, car right of the lane's centre, scores by lanes to the left, scores by lanes to the right, lanes crossed to the right).
    In left-hand traffic all but the centre is mirrored, so "left" always means towards oncoming traffic."""
    if side < 0:
      lines, edges = [-y for y in reversed(lines)], [-y for y in reversed(edges)]
      probs, stds = list(reversed(probs)), list(reversed(stds))
      tracks = [(key, d, -y, r) for key, d, y, r in tracks]
      blinker = -blinker
    self.way_for = 2. if blinker else max(0., self.way_for - dt)    # a lane change ends a little after the blinker
    self.way = blinker or (self.way if self.way_for > 0 else 0)
    if self.corner(dt, v, yaw):
      return self.result(side)
    self.nearest_lines(dt, lines, probs)
    self.cars(dt, v, tracks)
    self.road_edges(dt, lines, edges, stds)
    keep = math.exp(-v * dt / 400)                                  # forget over about 400 m driven, never while stopped
    for scores in (self.left, self.right):
      best = max(s * keep for s in scores)
      scores[:] = [max(-6., s * keep - best) for s in scores]
    return self.result(side)

  def result(self, side):
    return self.width if self.seen else 0., side * (self.centre or 0.), self.left, self.right, self.steps

  def corner(self, dt, v, yaw):
    """True while turning a street corner, when nothing seen says anything about lanes. Once per corner it forgets the old road."""
    tight = yaw is not None and v > .5 and abs(yaw) * CORNER_RADIUS > v
    if tight:
      self.turn += yaw * dt
      self.calm = 0.
    else:
      self.calm += dt
      if self.calm > 1:
        self.turn, self.told = 0., False
    if abs(self.turn) > CORNER_ANGLE and not self.told:
      self.left[:], self.right[:] = [0.] * N, [0.] * N
      self.tracks, self.centre, self.told = {}, None, True
      self.steps += CORNER_STEPS
    return tight

  def nearest_lines(self, dt, lines, probs):
    if not (probs[1] > .3 and probs[2] > .3 and 2.5 < lines[1] - lines[2] < 4.4):
      return
    self.width += (lines[1] - lines[2] - self.width) * min(1., dt)
    centre = (lines[1] + lines[2]) / 2
    # The model renumbered its lines: a lane was crossed. It can lose the lines halfway, and then the jump is smaller. But it still goes against the blinker,
    # from one side of the old lane to the other side of the new one.
    jump = 0. if self.centre is None else (centre - self.centre) / self.width
    if abs(jump) > (.3 if jump * self.way < 0 else .6):
      self.way = 0
      if centre > self.centre:
        self.left[:], self.right[:] = self.left[1:] + [-3.], [-3.] + self.right[:-1]
        self.steps -= 1
      else:
        self.left[:], self.right[:] = [-3.] + self.left[:-1], self.right[1:] + [-3.]
        self.steps += 1
    self.centre, self.seen = centre, True

  def cars(self, dt, v, tracks):
    known, self.tracks = self.tracks, {}
    for key, d, y, v_rel in tracks:
      steady, age = known.get(key, (y, 0.))
      steady += (y - steady) * min(1., dt)
      self.tracks[key] = steady, age + dt
      if not 0 < d < 45 or age < .5 or abs(y - steady) > .35:       # new, changing lanes or turning off
        continue
      speed, lanes = v + v_rel, y / self.width
      if speed > 2.5 and .55 < lanes < 1.5:                         # traffic with us on the left, so a lane is there
        self.left[0] -= 2.5 * dt
      if speed > 2.5 and -1.5 < lanes < -.55:
        self.right[0] -= 2. * dt
      if speed < -2.5 and lanes > .6:                               # oncoming, where our own lanes would be
        for i in range(N):
          self.left[i] -= 6. * dt * (lanes < i + .6)
      if v > 5 and abs(speed) < .7 and -1.7 < lanes < -.8:          # parked beside us. Slower than this, a queue at a light looks the same
        for i in range(1, N):
          self.right[i] -= 1. * dt

  def road_edges(self, dt, lines, edges, stds):
    for scores, std, room in ((self.left, stds[0], (edges[0] - lines[1]) / self.width), (self.right, stds[1], (lines[2] - edges[1]) / self.width)):
      if std < 1.5:
        for i in range(N):                                          # more lanes than there is room for
          scores[i] -= 1.5 * dt * min(2., max(0., (i - room) / .5))
