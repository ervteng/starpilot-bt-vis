"""ZeroG worker: reads StarPilot's messages, packs the overlay's data and streams it, encrypted, to paired phones.

It only subscribes and broadcasts. It publishes no message, sends nothing to the car and writes no file.
"""
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.starpilot.gps.source import bearing, select_source
from openpilot.starpilot.galaxy_bluetooth.bridge.pairing import DEFAULT_KEY_PATH, load_keys

from .ble_gatt import Peripheral
from .lane_evidence import LaneEvidence
from .pack_spad import SERVICES, FrameBuilder
from .seal_spad import Sealer

import time

MODEL_HZ = 20
SETTINGS_S = 5.


class Worker:
  def __init__(self, settings, sm=None, peripheral=None, params=None):
    self.sm = sm or messaging.SubMaster(list(SERVICES), ignore_avg_freq=list(SERVICES))
    self.hz = min(MODEL_HZ, max(1, int(settings.get("stream_hz", "15"))))
    self.builder = FrameBuilder(LaneEvidence(), select_source, bearing, max_tracks=int(settings.get("max_tracks", 6)),
                                include_lanes=bool(settings.get("include_lanes", True)), include_position=bool(settings.get("include_position", True)))
    self.params, self.asked = params or Params(), -SETTINGS_S
    self.due = 0.
    self.errors = 0
    self.peripheral = peripheral or Peripheral(Sealer(load_keys, DEFAULT_KEY_PATH))
    self.peripheral.start()

  def step(self):
    if not self.peripheral.wanted:
      return
    self.sm.update(0)
    if not self.sm.updated["modelV2"]:
      return
    if (now := time.monotonic()) - self.asked >= SETTINGS_S:
      self.asked = now
      self.builder.left_hand = bool(self.params.get_bool("IsRhdDetected"))      # StarPilot's own right-hand-drive setting
    self.due += self.hz / MODEL_HZ                                  # 15 Hz sends three of every four frames
    send = self.due >= .999
    if send:
      self.due -= 1.
    try:
      frame = self.builder.update(self.sm, time.monotonic_ns(), send)
    except Exception:                                               # one odd message must not end the stream until the next restart
      self.errors += 1
      return
    if frame is not None:
      self.peripheral.offer(frame)


_worker = None


def step(context):
  global _worker
  if _worker is None:
    _worker = Worker(context.settings)
  _worker.step()
