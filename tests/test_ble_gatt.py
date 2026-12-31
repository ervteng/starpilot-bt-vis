"""The Bluetooth side against an invented BlueZ on a private D-Bus. Needs dbus-daemon and STARPILOT set to a checkout, for its vendored dbus_next."""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import load

CHECKOUT = os.environ.get("STARPILOT")
READY = bool(CHECKOUT and shutil.which("dbus-daemon"))
if READY:
  sys.path.insert(0, CHECKOUT)
  gatt, seal = load("ble_gatt"), load("seal_spad")
  from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next import Message, MessageType, Variant
  from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next.aio import MessageBus
  from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next.service import ServiceInterface, method

  class Objects(ServiceInterface):
    def __init__(self):
      super().__init__("org.freedesktop.DBus.ObjectManager")

    @method()
    def GetManagedObjects(self) -> 'a{oa{sa{sv}}}':
      return {"/org/bluez": {"org.bluez.AgentManager1": {}}, "/org/bluez/hci0": {"org.bluez.GattManager1": {}}}

  class Manager(ServiceInterface):
    def __init__(self, bluez):
      super().__init__("org.bluez.GattManager1")
      self.bluez = bluez

    @method()
    async def RegisterApplication(self, application: 'o', options: 'a{sv}'):
      self.bluez.apps.append(application)
      asyncio.get_running_loop().create_task(self.bluez.adopt(application))

  class Bluez:
    """Enough of BlueZ: takes the application, lets a phone subscribe, and keeps what is notified."""

    def __init__(self, address):
      self.address, self.apps, self.packets, self.tree = address, [], [], None
      self.adopted = asyncio.Event()

    async def start(self):
      self.adopted.clear()
      self.bus = await MessageBus(bus_address=self.address).connect()
      self.bus.export("/", Objects())
      self.bus.export("/org/bluez/hci0", Manager(self))
      self.bus.add_message_handler(self.heard)
      await self.bus.request_name("org.bluez")
      await self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", ["type='signal',member='PropertiesChanged'"])

    async def call(self, name, path, interface, member, signature="", body=()):
      reply = await self.bus.call(Message(destination=name, path=path, interface=interface, member=member, signature=signature, body=list(body)))
      assert reply.message_type is MessageType.METHOD_RETURN, reply.body
      return reply.body

    async def adopt(self, application):
      owners = [n for n in (await self.call("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "ListNames"))[0] if n.startswith(":") and n != self.bus.unique_name]
      for owner in owners:
        try:
          self.tree = (await self.call(owner, application, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))[0]
          self.owner = owner
        except AssertionError:
          continue
      self.adopted.set()

    async def notify(self, on):
      await self.call(self.owner, gatt.NOTIFY_PATH, "org.bluez.GattCharacteristic1", "StartNotify" if on else "StopNotify")

    def heard(self, message):
      if message.member == "PropertiesChanged" and message.path == gatt.NOTIFY_PATH and "Value" in message.body[1]:
        self.packets.append((time.monotonic(), bytes(message.body[1]["Value"].value)))


@unittest.skipUnless(READY, "Set STARPILOT and install dbus-daemon")
class Bluetooth(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.dir.cleanup)
    self.daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    self.addCleanup(self.daemon.stdout.close)
    self.addCleanup(self.daemon.wait)
    self.addCleanup(self.daemon.terminate)
    self.address = self.daemon.stdout.readline().strip()
    self.path = Path(self.dir.name) / "pairing.json"
    self.keys = {"a": os.urandom(32), "b": os.urandom(32)}
    self.path.write_text("x")

  def test_stream(self):
    asyncio.run(self.stream())

  async def until(self, ready, seconds=5.):
    end = time.monotonic() + seconds
    while not ready():
      self.assertLess(time.monotonic(), end, "timed out")
      await asyncio.sleep(.01)

  async def stream(self):
    peripheral = gatt.Peripheral(seal.Sealer(lambda path: self.keys, self.path), bus_address=self.address)
    peripheral.start()                                              # BlueZ is not there yet
    await asyncio.sleep(.3)
    self.assertFalse(peripheral.wanted)
    bluez = Bluez(self.address)
    await bluez.start()
    await asyncio.wait_for(bluez.adopted.wait(), 6)
    self.assertEqual(set(bluez.tree), {gatt.SERVICE_PATH, gatt.NOTIFY_PATH})
    self.assertEqual(bluez.tree[gatt.NOTIFY_PATH]["org.bluez.GattCharacteristic1"]["Flags"].value, ["notify"])
    await self.until(lambda: peripheral.registered)

    peripheral.offer(b"SPAD unheard")                               # nobody listens, nothing is worth sending
    self.assertFalse(peripheral.wanted)
    bluez.packets.clear()
    await bluez.notify(True)
    await self.until(lambda: peripheral.wanted and len(bluez.packets) >= 2)
    self.assertEqual([p[5] for _, p in bluez.packets[:2]], [2, 2])  # both phones' keys come first
    self.assertNotEqual(bluez.packets[0][1], bluez.packets[1][1])

    for i in range(30):
      peripheral.offer(b"SPAD%d" % i)
      await asyncio.sleep(.02)
    await self.until(lambda: sum(p[5] == 1 for _, p in bluez.packets) >= 30)
    data = [p for _, p in bluez.packets if p[5] == 1]
    self.assertEqual({len(p) for p in data}, {180})
    counters = [int.from_bytes(p[10:14], "little") for p in data]
    self.assertEqual(counters, list(range(30)))
    self.assertFalse(any(b"SPAD" in p for _, p in bluez.packets))

    for i in range(50):                                             # a burst: only the newest matters
      peripheral.outbox.latest.append(b"%d" % i)
    self.assertEqual(list(peripheral.outbox.latest), [b"49"])

    session = data[0][6:10]
    del self.keys["b"]                                              # forgetting a phone starts a new session
    self.path.write_text("xy")
    await self.until(lambda: any(p[5] == 2 and p[6:10] != session for _, p in bluez.packets), 3)
    self.keys.clear()                                               # and without phones it goes quiet
    self.path.write_text("xyz")
    await self.until(lambda: not peripheral.wanted, 3)
    bluez.packets.clear()
    peripheral.offer(b"SPAD")
    await asyncio.sleep(1.2)
    self.assertEqual(bluez.packets, [])

    self.keys["c"] = os.urandom(32)
    self.path.write_text("xyzz")
    await bluez.notify(False)
    self.assertFalse(peripheral.wanted)
    bluez.bus.disconnect()                                          # bluetooth.service restarts
    await self.until(lambda: not peripheral.registered)
    again = Bluez(self.address)
    await again.start()
    await asyncio.wait_for(again.adopted.wait(), 8)
    await self.until(lambda: peripheral.registered)
    await again.notify(True)
    await self.until(lambda: any(p[5] == 2 for _, p in again.packets), 4)
    self.assertEqual(peripheral.outbox.failed, 0)


if __name__ == "__main__":
  unittest.main()
