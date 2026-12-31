"""Against StarPilot's own pairing and GPS code. Set STARPILOT to a checkout of the testing branch."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace as Obj

from support import MS, Messages, load, unpack

CHECKOUT = os.environ.get("STARPILOT")
if CHECKOUT:
  sys.path[:0] = [CHECKOUT, os.path.join(CHECKOUT, "opendbc_repo")]


@unittest.skipUnless(CHECKOUT, "Set STARPILOT")
class WithStarPilot(unittest.TestCase):
  def test_pairing_file(self):
    from openpilot.starpilot.galaxy_bluetooth.bridge import pairing
    seal = load("seal_spad")
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / "pairing.json"
      sealer = seal.Sealer(pairing.load_keys, path)
      self.assertFalse(sealer.refresh())
      pairing.ensure_store(path)
      self.assertFalse(sealer.refresh())
      first, _ = pairing.add_phone("One", path)
      self.assertTrue(sealer.refresh())
      session = sealer.session
      pairing.mark_used(first, path)
      self.assertFalse(sealer.refresh())
      self.assertIs(sealer.session, session)
      pairing.add_phone("Two", path)
      self.assertTrue(sealer.refresh())
      self.assertEqual(len(sealer.key_packets()), 2)
      pairing.remove_phone(first, path)
      self.assertTrue(sealer.refresh())
      os.chmod(path, 0o644)
      self.assertFalse(sealer.refresh())
      self.assertIsNone(sealer.seal(b"SPAD"))

  def worker(self, sm, settings):
    """The real worker file, with stand-ins for what only exists on a comma."""
    messaging, params = ModuleType("openpilot.cereal"), ModuleType("openpilot.common.params")
    messaging.messaging, params.Params = Obj(SubMaster=None), object
    kept = {name: sys.modules.get(name) for name in ("openpilot.cereal", "openpilot.common.params")}
    sys.modules.update({"openpilot.cereal": messaging, "openpilot.common.params": params})
    try:
      module = load("worker_adas_ble")
    finally:
      for name, old in kept.items():
        sys.modules.pop(name)
        if old is not None:
          sys.modules[name] = old
    sent = []
    peripheral = Obj(wanted=True, start=lambda: None, offer=sent.append)
    return module.Worker(settings, sm, peripheral, Obj(get_bool=lambda key: key == "IsRhdDetected" and sm.rhd)), peripheral, sent

  def live(self):
    import time
    sm = Messages(time.monotonic_ns())
    gps = Obj(hasFix=True, latitude=12., longitude=-98., horizontalAccuracy=1., bearingDeg=90., bearingAccuracyDeg=1., source="ublox")
    sm.data["gpsLocationExternal"] = gps
    sm.data["starpilotNavigation"], sm.data["starpilotCarState"] = Obj(phoneGps=Obj(hasFix=False, sourceMonoTime=0)), Obj(gps=Obj(hasFix=False, sourceMonoTime=0))
    sm.data["gpsLocation"] = Obj(hasFix=False, source="qcomdiag")
    sm.logMonoTime["gpsLocationExternal"] = sm.now - 50 * MS
    sm.update, sm.rhd = lambda timeout: None, False
    return sm

  def test_worker(self):
    sm = self.live()
    worker, peripheral, sent = self.worker(sm, {"stream_hz": "15", "max_tracks": 6, "include_lanes": True, "include_position": True})
    for _ in range(8):
      worker.step()
    self.assertEqual((len(sent), worker.errors), (6, 0))            # three of every four
    data = unpack(sent[-1])
    self.assertTrue(data.flags & 128)                               # StarPilot's own chooser took the comma's fix
    self.assertEqual(data.way_off, 250)
    peripheral.wanted = False
    worker.step()
    self.assertEqual(len(sent), 6)

  def test_worker_survives_an_odd_message(self):
    sm = self.live()
    worker, _, sent = self.worker(sm, {"stream_hz": "20"})
    sm["modelV2"].position.x = None
    worker.step()
    self.assertEqual((worker.errors, sent), (1, []))

  def test_left_hand_traffic_comes_from_the_owners_setting(self):
    sm = self.live()
    sm.rhd = True
    worker, _, sent = self.worker(sm, {"stream_hz": "20"})
    worker.step()
    self.assertEqual(unpack(sent[0]).way_off, -250)

  def test_nothing_is_published(self):
    for name in ("worker_adas_ble.py", "worker_adas_ble_test.py", "ble_gatt.py", "pack_spad.py", "lane_evidence.py", "seal_spad.py"):
      code = (Path(__file__).parent.parent / "modules" / "adas-ble-stream" / "files" / "extension" / name).read_text()
      for word in ("PubMaster", "pub_sock", "sendcan", "put_bool", "params.put", "open("):
        self.assertFalse(word in code, f"{word} in {name}")


if __name__ == "__main__":
  unittest.main()
