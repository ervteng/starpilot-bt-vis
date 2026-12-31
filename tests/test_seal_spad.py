import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from Crypto.Cipher import AES

from support import VECTORS, load

seal = load("seal_spad")
GOLDEN = {key: bytes.fromhex(VECTORS[key]) for key in ("pairing_key", "stream_key", "session_id", "spad", "wrap_key", "key_packet", "data_packet")}


def load_keys(path):
  """The behaviour of StarPilot's pairing.load_keys that matters here. test_starpilot.py runs the real one."""
  if os.stat(path).st_mode & 0o077:
    raise ValueError("Pairing file must be private")
  value = json.loads(Path(path).read_text())
  phones = value["phones"] if "phones" in value else [{"id": "legacy", "key": value["key"]}]
  return {p["id"]: bytes.fromhex(p["key"]) for p in phones}


class Phone:
  """What the app does with a pairing key."""

  def __init__(self, key):
    self.key, self.session = key, None

  def key_packet(self, packet):
    assert len(packet) == 70
    try:
      self.session = packet[6:22], self.open(seal.wrap_key(self.key, packet[6:22]), bytes(12), packet[:22], packet[22:])
    except ValueError:
      return False
    return True

  def data(self, packet):
    assert len(packet) == 180 and packet[6:10] == self.session[0][:4]
    return self.open(self.session[1], packet[6:14] + bytes(4), packet[:14], packet[14:])

  @staticmethod
  def open(key, nonce, extra, sealed):
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    cipher.update(extra)
    return cipher.decrypt_and_verify(sealed[:-16], sealed[-16:])


class Envelope(unittest.TestCase):
  def test_golden(self):
    self.assertEqual(seal.wrap_key(GOLDEN["pairing_key"], GOLDEN["session_id"]), GOLDEN["wrap_key"])
    session = seal.Session([GOLDEN["pairing_key"]], session_id=GOLDEN["session_id"], stream_key=GOLDEN["stream_key"], counter=VECTORS["counter"])
    self.assertEqual(session.key_packets, [GOLDEN["key_packet"]])
    self.assertEqual(session.seal(GOLDEN["spad"]), GOLDEN["data_packet"])
    self.assertEqual((seal.DATA_LEN, seal.KEY_LEN), (180, 70))

  def test_any_changed_byte_is_rejected(self):
    phone = Phone(GOLDEN["pairing_key"])
    phone.key_packet(GOLDEN["key_packet"])
    self.assertEqual(phone.data(GOLDEN["data_packet"]), GOLDEN["spad"].ljust(150, b"\0"))
    for i in [0, 4, 5, *range(10, 180)]:
      bad = bytearray(GOLDEN["data_packet"])
      bad[i] ^= 1
      with self.assertRaises(ValueError):
        phone.data(bytes(bad))
    for i in range(70):
      bad = bytearray(GOLDEN["key_packet"])
      bad[i] ^= 1
      self.assertFalse(Phone(GOLDEN["pairing_key"]).key_packet(bytes(bad)))

  def test_phones(self):
    keys = [os.urandom(32) for _ in range(3)]
    session = seal.Session(keys[:2])
    packet = session.seal(b"SPAD")
    for i, key in enumerate(keys):
      phone = Phone(key)
      self.assertEqual(sum(phone.key_packet(k) for k in session.key_packets), 1 if i < 2 else 0)
      if i < 2:
        self.assertEqual(phone.data(packet)[:4], b"SPAD")

  def test_length_hides_the_number_of_cars(self):
    session = seal.Session([bytes(32)])
    self.assertEqual({len(session.seal(bytes(n))) for n in (0, 90, 150)}, {180})
    with self.assertRaises(ValueError):
      session.seal(bytes(151))

  def test_counters_never_repeat(self):
    session = seal.Session([bytes(32)])
    counters = [session.seal(b"x")[10:14] for _ in range(500)]
    self.assertEqual(len(set(counters)), 500)


class PairingFile(unittest.TestCase):
  def setUp(self):
    self.dir = tempfile.TemporaryDirectory()
    self.addCleanup(self.dir.cleanup)
    self.path = Path(self.dir.name) / "pairing.json"
    self.a, self.b = os.urandom(32).hex(), os.urandom(32).hex()

  def write(self, value, mode=0o600):
    new = self.path.with_suffix(".new")
    new.write_text(value if isinstance(value, str) else json.dumps(value))
    new.chmod(mode)
    os.replace(new, self.path)

  def phones(self, *keys, used=""):
    self.write({"version": 2, "phones": [{"id": str(i), "key": key, "last_used": used} for i, key in enumerate(keys)]})

  def sealer(self):
    return seal.Sealer(load_keys, self.path)

  def test_not_one_byte_without_a_usable_file(self):
    def silent(sealer):
      self.assertFalse(sealer.refresh())
      self.assertIsNone(sealer.seal(b"SPAD"))
      self.assertEqual(sealer.key_packets(), [])
    silent(self.sealer())                                           # missing
    for bad in ("", "{", "[]", {"version": 2, "phones": []}, {"key": "zz"}, {"phones": [{"id": "a"}]}):
      self.write(bad)
      silent(self.sealer())
    self.write({"key": self.a}, 0o644)
    silent(self.sealer())
    sealer = self.sealer()                                          # and it stops again when a good file goes bad
    self.phones(self.a)
    self.assertTrue(sealer.refresh())
    self.assertIsNotNone(sealer.seal(b"SPAD"))
    self.path.unlink()
    silent(sealer)

  def test_sessions(self):
    sealer = self.sealer()
    self.phones(self.a)
    self.assertTrue(sealer.refresh())
    first = sealer.seal(b"SPAD")
    self.assertFalse(sealer.refresh())
    self.phones(self.a, used="today")                               # the bridge notes when a phone was last used
    self.assertFalse(sealer.refresh())
    self.assertEqual(sealer.seal(b"SPAD")[6:10], first[6:10])
    self.phones(self.a, self.b)                                     # a phone joins
    self.assertTrue(sealer.refresh())
    second = sealer.seal(b"SPAD")
    self.assertNotEqual(second[6:10], first[6:10])
    self.assertEqual(second[10:14], bytes(4))
    joined = Phone(bytes.fromhex(self.b))
    self.assertTrue(any(joined.key_packet(p) for p in sealer.key_packets()))
    self.phones(self.a)                                             # and is forgotten
    self.assertTrue(sealer.refresh())
    self.assertFalse(any(Phone(bytes.fromhex(self.b)).key_packet(p) for p in sealer.key_packets()))

  def test_restart_makes_new_keys(self):
    self.phones(self.a)
    one, two = self.sealer(), self.sealer()
    one.refresh()
    two.refresh()
    self.assertNotEqual(one.session._id, two.session._id)
    self.assertNotEqual(one.session._key, two.session._key)

  def test_shared_key_from_before_the_update(self):
    self.write({"key": self.a})
    sealer = self.sealer()
    sealer.refresh()
    phone = Phone(bytes.fromhex(self.a))
    self.assertTrue(phone.key_packet(sealer.key_packets()[0]))
    self.assertEqual(phone.data(sealer.seal(b"SPAD"))[:4], b"SPAD")

  def test_used_up_session_is_replaced(self):
    self.phones(self.a)
    sealer = self.sealer()
    sealer.refresh()
    old = sealer.session
    old.counter = seal.LAST_COUNTER
    self.assertEqual(sealer.seal(b"x")[10:14], b"\xff" * 4)
    self.assertEqual(sealer.seal(b"x")[10:14], bytes(4))
    self.assertIsNot(sealer.session, old)

  def test_errors_name_no_secrets(self):
    self.phones(self.a)
    sealer = self.sealer()
    sealer.refresh()
    with self.assertRaises(ValueError) as caught:
      sealer.seal(b"secret" * 40)
    self.assertNotIn("secret", str(caught.exception))

  def test_speed(self):
    self.phones(self.a)
    sealer = self.sealer()
    sealer.refresh()
    start = time.perf_counter()
    for _ in range(200):
      sealer.seal(bytes(150))
    self.assertLess((time.perf_counter() - start) / 200, .002)


if __name__ == "__main__":
  unittest.main()
