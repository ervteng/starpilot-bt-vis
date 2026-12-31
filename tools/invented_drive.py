#!/usr/bin/env python3
"""Writes a .spadlog of an invented drive, through the plugin's own encoder. It holds nothing real, so it can be shared.

  python3 tools/invented_drive.py invented-road.spadlog

A four-lane road at sea near 1 N 1 E: standing at a light, pulling away, a bend, a car cutting in, a lane change, and braking behind a slower car.
The same file every time.
"""
import math
import struct
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rlog_to_spad import extension, spadlog

HZ, SECONDS, LANE = 20, 60, 3.5
START = 1., 1.


def ease(t, start, end):
  """0 before the start, 1 after the end, and smooth between them."""
  u = min(1., max(0., (t - start) / (end - start)))
  return u * u * (3 - 2 * u)


def speed(t):
  return 16 * ease(t, 5, 15) - 9 * ease(t, 43, 50) + 4 * ease(t, 53, 58)


def turn(t):
  """Radians a second to the right."""
  return math.radians(6) * (ease(t, 18, 20) - ease(t, 25, 27)) - math.radians(4) * (ease(t, 28, 30) - ease(t, 34, 36))


def right(t):
  """Metres to the right of the left one of our two lanes."""
  return LANE * ease(t, 37, 41)


def drive():
  spad = extension("pack_spad")
  x = y = heading = 0.
  packets = []
  for i in range(SECONDS * HZ):
    t, v = i / HZ, speed(i / HZ)
    heading += turn(t) / HZ
    x, y = x + math.sin(heading) * v / HZ, y + math.cos(heading) * v / HZ
    side = right(t)
    place = x + math.cos(heading) * side, y - math.sin(heading) * side
    lane = int(side > LANE / 2)
    off = side - lane * LANE                                       # right of our own lane's middle

    def ahead(distance):
      """How far left the lane's middle is at this distance, from the bend as it is now and the lane change that is under way."""
      seconds = distance / max(v, 1)
      return off - (right(min(t + seconds, 41)) - side if 37 <= t < 41 else 0) - turn(t) / max(v, 3) * distance ** 2 / 2

    reach = min(75., max(.2, v * 6))
    path = [ahead(min(d, reach)) for d in spad.PATH_X]
    path = [p - path[0] for p in path]
    lines = [[off + shift - turn(t) / max(v, 3) * d ** 2 / 2 for d in spad.LANE_X] for shift in (LANE / 2, -LANE / 2)]
    cars = [(12, 0, 6 + 22 * ease(t, 5, 18) - 12 * ease(t, 44, 50), off + .1, 1.5 * ease(t, 5, 9) - 2.4 * (ease(t, 43, 46) - ease(t, 48, 51)), .98)] if t < 37 or t > 42 else []
    cars += [(31, 2, 14 + 6 * math.sin(t / 5), off + (LANE if lane else -LANE), .8 * math.cos(t / 5), 1.)]
    cars += [(47, 2, 34 - 5 * math.sin(t / 7), off + (LANE if lane else -LANE), -.5, 1.), (58, 2, (70 - 21 * t) % 58, off + LANE * (2 if lane else 1), -12 * (v > 2), 1.)]
    sure = lambda lanes: [0. if n == lanes else -6. for n in range(6)]
    flags = spad.ENGAGED | spad.STEERING | spad.LANES_VALID | spad.WAY_VALID | spad.POSITION_VALID
    flags |= spad.RIGHT_BLINKER * (36 <= t < 41) | spad.LANE_CHANGE * (37 <= t < 41)
    braking = t < 5.2 or 43 <= t < 50
    packets.append((i * 1_000_000_000 // HZ, spad.pack(
      i, 5000 + i * 1000 // HZ, flags, v, START[0] + place[1] / 111132, START[1] + place[0] / (111320 * math.cos(math.radians(START[0]))), math.degrees(heading) % 360,
      path, (.95, .9), *lines, cars, reach, LANE / 2 + side, (LANE, off, sure(lane), sure(1 - lane), lane), 4, 2 | spad.BRAKE_LIGHTS * braking, turn(t))))
  return packets


if __name__ == "__main__":
  if len(sys.argv) != 2:
    sys.exit(__doc__)
  Path(sys.argv[1]).write_bytes(spadlog(drive()))
