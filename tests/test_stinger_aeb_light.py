import importlib.util
import sys
import types
import unittest
from unittest import mock

from support import ROOT

spec = importlib.util.spec_from_file_location("stinger_hooks", ROOT / "modules/stinger-aeb-light/files/hooks.py")
hooks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hooks)


def checksum(data):
  """StarPilot's hyundai_checksum: CRC8 J1850 with init 0xFD and xor 0xDF."""
  crc = 0xFD ^ 0xDF
  for byte in data:
    crc ^= byte
    for _ in range(8):
      crc = (crc << 1 ^ 0x1D if crc & 0x80 else crc << 1) & 0xFF
  return crc ^ 0xDF


def car(name="KIA_STINGER_2022", long=True):
  return types.SimpleNamespace(carFingerprint=name, openpilotLongitudinalControl=long)


# What StarPilot sends, and what the sg-stinger-combined branch sends in its place.
FCA11 = {"000045000000004a": "0000490000000088", "0000450008000046": "0000490008000084", "0000450010000052": "0000490010000090"}
FCA12 = {"1100000000000000": "1200000000000000"}
SCC = (0x420, bytes(range(8)), 0)


class StingerAebLight(unittest.TestCase):
  def setUp(self):
    module = types.ModuleType("opendbc.car.hyundai.hyundaican")
    module.hyundai_checksum = checksum
    names = ("opendbc", "opendbc.car", "opendbc.car.hyundai")
    patch = mock.patch.dict(sys.modules, {**{name: types.ModuleType(name) for name in names}, module.__name__: module})
    patch.start()
    self.addCleanup(patch.stop)

  def acc(self, data, CP):
    return hooks.acc_commands(lambda *a, **k: [SCC, (0x38D, data, 0)], {}, *range(10), CP)

  def opt(self, data, CP):
    return hooks.acc_opt(lambda *a, **k: [SCC, (0x483, data, 0)], {}, None, CP)

  def test_the_same_messages_as_the_branch(self):
    for stock, hidden in FCA11.items():
      self.assertEqual(self.acc(bytes.fromhex(stock), car()), [SCC, (0x38D, bytes.fromhex(hidden), 0)])
    for stock, hidden in FCA12.items():
      self.assertEqual(self.opt(bytes.fromhex(stock), car()), [SCC, (0x483, bytes.fromhex(hidden), 0)])

  def test_other_cars_and_factory_cruise_are_left_alone(self):
    for CP in (car("KIA_STINGER"), car("GENESIS_G90"), car(long=False)):
      for stock in FCA11:
        self.assertEqual(self.acc(bytes.fromhex(stock), CP)[1][1].hex(), stock)
      for stock in FCA12:
        self.assertEqual(self.opt(bytes.fromhex(stock), CP)[1][1].hex(), stock)

  def test_a_message_that_looks_different_is_left_alone(self):
    for data in ("0000490000000088", "000045000000004b", "0000410000000000", "000045"):  # already hidden, bad checksum, other status, short
      self.assertEqual(self.acc(bytes.fromhex(data), car())[1][1].hex(), data)
    for data in ("1200000000000000", "1300000000000000", "11"):
      self.assertEqual(self.opt(bytes.fromhex(data), car())[1][1].hex(), data)


if __name__ == "__main__":
  unittest.main()
