"""Parked test pattern: the same encrypted stream with an invented road, to check a phone without driving.

Off unless its switch is on, and ZeroG runs it only while parked. It reads no car data, and sends no position, so the phone uses its own.
"""
from openpilot.starpilot.galaxy_bluetooth.bridge.pairing import DEFAULT_KEY_PATH, load_keys

from .ble_gatt import Peripheral
from .pack_spad import LANE_X, LANES_VALID, PATH_X, pack
from .seal_spad import Sealer

import math
import time


def pattern(seq, t):
  """A path that sways, a lead that comes and goes, and a car passing on the left. The car itself stands still."""
  bend = .0012 * math.sin(t / 4)
  curve = lambda xs, off: [off + bend * x * x for x in xs]
  lead = 24 + 10 * math.sin(t / 5)
  tracks = [(1, 0, lead, bend * lead * lead, 2 * math.cos(t / 5), 1.), (2, 2, (t * 4) % 55, 3.6, 4., 1.)]
  return pack(seq, t * 1000, LANES_VALID, 0., 0., 0., 0., curve(PATH_X, 0.), (.9, .9), curve(LANE_X, 1.75), curve(LANE_X, -1.75), tracks, path_len=60.)


_state = None


def step(context):
  global _state
  if _state is None:
    peripheral = Peripheral(Sealer(load_keys, DEFAULT_KEY_PATH))
    peripheral.start()
    _state = {"peripheral": peripheral, "seq": 0}
  if _state["peripheral"].wanted:
    _state["peripheral"].offer(pattern(_state["seq"], time.monotonic()))
    _state["seq"] += 1
