"""A second GATT service next to StarPilot's Bluetooth bridge, with one notify characteristic for the encrypted stream.

It runs in a thread of its own, so step() never waits for Bluetooth. The way BlueZ is used follows StarPilot's
openpilot/starpilot/galaxy_bluetooth/bridge/server.py (MIT, see THIRD_PARTY.md).
"""
import asyncio
from collections import deque
import threading
import time

from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next import BusType, Variant
from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next.aio import MessageBus
from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next.constants import PropertyAccess
from openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next.service import ServiceInterface, dbus_property, method

SERVICE_UUID = "bd491001-6dc1-4de7-a7d0-6cdb441f7650"
NOTIFY_UUID = "bd491002-6dc1-4de7-a7d0-6cdb441f7650"
ROOT = "/link/galaxy/ble/adas0"
SERVICE_PATH = ROOT + "/service0"
NOTIFY_PATH = SERVICE_PATH + "/notify"
BLUEZ, GATT_MANAGER = "org.bluez", "org.bluez.GattManager1"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
RETRY_S = 2.
CALL_S = 10.


class Service(ServiceInterface):
  def __init__(self):
    super().__init__("org.bluez.GattService1")

  @dbus_property(access=PropertyAccess.READ)
  def UUID(self) -> 's':
    return SERVICE_UUID

  @dbus_property(access=PropertyAccess.READ)
  def Primary(self) -> 'b':
    return True

  def props(self):
    return {"UUID": Variant("s", SERVICE_UUID), "Primary": Variant("b", True)}


class Stream(ServiceInterface):
  def __init__(self, changed):
    super().__init__("org.bluez.GattCharacteristic1")
    self.value, self.notifying, self.changed = b"", False, changed

  @dbus_property(access=PropertyAccess.READ)
  def UUID(self) -> 's':
    return NOTIFY_UUID

  @dbus_property(access=PropertyAccess.READ)
  def Service(self) -> 'o':
    return SERVICE_PATH

  @dbus_property(access=PropertyAccess.READ)
  def Flags(self) -> 'as':
    return ["notify"]

  @dbus_property(access=PropertyAccess.READ)
  def Value(self) -> 'ay':
    return self.value

  @dbus_property(access=PropertyAccess.READ)
  def Notifying(self) -> 'b':
    return self.notifying

  @method()
  def StartNotify(self):
    self.notifying = True
    self.emit_properties_changed({"Notifying": True})
    self.changed()

  @method()
  def StopNotify(self):
    self.stopped()

  def stopped(self):
    if self.notifying:
      self.notifying = False
      self.emit_properties_changed({"Notifying": False})
      self.changed()

  def send(self, packet):
    self.value = packet
    self.emit_properties_changed({"Value": packet})

  def props(self):
    return {"UUID": Variant("s", NOTIFY_UUID), "Service": Variant("o", SERVICE_PATH), "Flags": Variant("as", ["notify"]),
            "Value": Variant("ay", self.value), "Notifying": Variant("b", self.notifying)}


class Application(ServiceInterface):
  def __init__(self, objects):
    super().__init__(OBJECT_MANAGER)
    self.objects = objects

  @method()
  def GetManagedObjects(self) -> 'a{oa{sa{sv}}}':
    return {path: {interface.name: interface.props()} for path, interface in self.objects.items()}


class Outbox:
  """What goes out and when, without any D-Bus. offer() is called from step(), everything else on the Bluetooth loop."""

  def __init__(self, sealer, send):
    self.sealer, self.send = sealer, send
    self.latest = deque(maxlen=1)                                   # step() and the loop share this, and both of its ends are atomic
    self.turn = 0
    self.sent = self.failed = 0

  def data(self):
    """Encrypts and sends the newest frame. Older ones are gone."""
    try:
      frame = self.latest.pop()
    except IndexError:
      return
    if (packet := self.sealer.seal(frame)) is not None:
      self.put(packet)

  def key(self):
    """Sends one phone's key packet, taking the phones in turn."""
    if packets := self.sealer.key_packets():
      self.turn = (self.turn + 1) % len(packets)
      self.put(packets[self.turn])

  def put(self, packet):
    try:
      self.send(packet)
      self.sent += 1
    except Exception:
      self.failed += 1


class Peripheral:
  """offer() hands over a SPAD packet. wanted is True while a phone is subscribed and one may read the stream."""

  def __init__(self, sealer, *, bus_type=BusType.SYSTEM, bus_address=None):
    self.sealer = sealer
    self.bus_type, self.bus_address = bus_type, bus_address
    self.loop = self.outbox = None
    self.stream = None
    self.registered = False
    self.errors = 0
    self.thread = threading.Thread(target=self._thread, name="adas-ble", daemon=True)

  def start(self):
    self.thread.start()

  @property
  def wanted(self):
    stream = self.stream
    return bool(self.registered and stream and stream.notifying and self.sealer.session is not None)

  def offer(self, frame):
    loop, outbox = self.loop, self.outbox
    if loop is None or outbox is None or not self.wanted:
      return
    outbox.latest.append(frame)
    try:
      loop.call_soon_threadsafe(outbox.data)
    except RuntimeError:                                            # the loop is closing
      pass

  def _thread(self):
    asyncio.run(self._forever())

  async def _forever(self):
    self.loop = asyncio.get_running_loop()
    while True:
      try:
        await self._serve()
      except Exception:
        self.errors += 1
      finally:
        self.registered = False
      await asyncio.sleep(RETRY_S)

  async def _serve(self):
    """One stay on the bus. Ends when BlueZ restarts or the bus closes, and the caller starts over."""
    bus = await asyncio.wait_for(MessageBus(bus_address=self.bus_address, bus_type=self.bus_type).connect(), CALL_S)
    try:
      restarted, subscribed = asyncio.Event(), asyncio.Event()
      self.stream = stream = Stream(subscribed.set)
      self.outbox = Outbox(self.sealer, stream.send)
      objects = {SERVICE_PATH: Service(), NOTIFY_PATH: stream}
      bus.export(ROOT, Application(objects))
      for path, interface in objects.items():
        bus.export(path, interface)

      daemon = bus.get_proxy_object("org.freedesktop.DBus", "/org/freedesktop/DBus", await self._call(bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")))
      daemon.get_interface("org.freedesktop.DBus").on_name_owner_changed(lambda name, old, new: restarted.set() if name == BLUEZ else None)

      root = bus.get_proxy_object(BLUEZ, "/", await self._call(bus.introspect(BLUEZ, "/")))
      managed = await self._call(root.get_interface(OBJECT_MANAGER).call_get_managed_objects())
      adapter = next((path for path, interfaces in sorted(managed.items()) if GATT_MANAGER in interfaces), None)
      if adapter is None:
        raise RuntimeError("No Bluetooth adapter")
      manager = bus.get_proxy_object(BLUEZ, adapter, await self._call(bus.introspect(BLUEZ, adapter))).get_interface(GATT_MANAGER)
      await self._call(manager.call_register_application(ROOT, {}))
      self.registered = True

      keys = asyncio.create_task(self._keys(subscribed, stream))
      ends = [asyncio.create_task(restarted.wait()), asyncio.create_task(bus.wait_for_disconnect()), keys]
      try:
        done, _ = await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
          task.result()
      finally:
        for task in ends:
          task.cancel()
        await asyncio.gather(*ends, return_exceptions=True)
    finally:
      self.registered = False
      self.outbox = None
      bus.disconnect()

  @staticmethod
  async def _call(awaitable):
    return await asyncio.wait_for(awaitable, CALL_S)

  async def _keys(self, subscribed, stream):
    """Watches the pairing file, and sends key packets: all of them 50 ms apart at a new session or subscriber, then one a second."""
    outbox, checked = self.outbox, 0.
    while True:
      burst = subscribed.is_set()
      subscribed.clear()
      if time.monotonic() - checked >= 1.:
        checked = time.monotonic()
        burst = self.sealer.refresh() or burst
      if stream.notifying:
        for left in range(len(self.sealer.key_packets()) if burst else 1, 0, -1):
          outbox.key()
          if left > 1:
            await asyncio.sleep(.05)
      try:
        await asyncio.wait_for(subscribed.wait(), 1.)
      except TimeoutError:
        pass
