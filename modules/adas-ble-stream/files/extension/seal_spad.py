"""SPAE v1: SPAD packets that only paired phones can read. See PLAN.md section 2.4.

Each worker run makes a random stream key. Every paired phone gets it locked with its own pairing key, and each SPAD packet is encrypted once for all of them.
Without a usable pairing file nothing is sent. Never log, print or raise anything that holds a key, a session id or a packet.
"""
import hashlib
import hmac
import os
import struct

from Crypto.Cipher import AES

MAGIC, VERSION, DATA, KEY = b"SPAE", 1, 1, 2
DATA_HEAD = struct.Struct("<4sBB4sI")
PLAIN_LEN = 150
DATA_LEN = DATA_HEAD.size + PLAIN_LEN + 16
KEY_LEN = 6 + 16 + 32 + 16
WRAP_INFO = b"starpilot-spad-v1/wrap"
LAST_COUNTER = 2**32 - 1


def wrap_key(pairing_key, session_id):
  """HKDF-SHA256 with one 32-byte output block."""
  secret = hmac.new(session_id, pairing_key, hashlib.sha256).digest()
  return hmac.new(secret, WRAP_INFO + b"\x01", hashlib.sha256).digest()


def gcm(key, nonce, extra, plain):
  cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=16)
  cipher.update(extra)
  sealed, tag = cipher.encrypt_and_digest(plain)
  return sealed + tag


def key_packet(pairing_key, session_id, stream_key):
  # The nonce can be all zeros only because a wrap key encrypts one value, once. Build this once per session and resend the same bytes.
  head = struct.pack("<4sBB16s", MAGIC, VERSION, KEY, session_id)
  return head + gcm(wrap_key(pairing_key, session_id), bytes(12), head, stream_key)


class Session:
  def __init__(self, keys, *, session_id=None, stream_key=None, counter=0):
    self._id, self._key = session_id or os.urandom(16), stream_key or os.urandom(32)
    self.counter = counter
    self.key_packets = [key_packet(key, self._id, self._key) for key in sorted(set(keys))]

  def seal(self, spad):
    if len(spad) > PLAIN_LEN:
      raise ValueError("Packet too long")
    if self.counter > LAST_COUNTER:
      raise OverflowError("Session used up")
    counter, self.counter = self.counter, self.counter + 1          # used up even if the send fails
    head = DATA_HEAD.pack(MAGIC, VERSION, DATA, self._id[:4], counter)
    return head + gcm(self._key, self._id[:4] + struct.pack("<Q", counter), head, spad.ljust(PLAIN_LEN, b"\0"))


class Sealer:
  """Keeps a session for the phones that are paired right now."""

  def __init__(self, load_keys, path):
    self.load_keys, self.path = load_keys, path
    self.keys, self.session, self.stamp = frozenset(), None, None

  def refresh(self):
    """Call once a second. True when a new session started, so its key packets have to go out."""
    try:
      info = os.stat(self.path)
      stamp = info.st_ino, info.st_mtime_ns, info.st_size, info.st_mode
      if stamp == self.stamp and self.session is not None:
        return False
      keys = frozenset(bytes(key) for key in self.load_keys(self.path).values())
    except Exception:                                               # missing, unreadable, open to others or not a pairing file
      self.keys, self.session, self.stamp = frozenset(), None, None
      return False
    self.stamp = stamp
    if keys == self.keys and self.session is not None:              # the bridge also rewrites the file for harmless reasons
      return False
    self.keys = keys
    self.session = Session(keys) if keys else None
    return self.session is not None

  def key_packets(self):
    return self.session.key_packets if self.session else []

  def seal(self, spad):
    """The packet to send, or None when nobody may read it."""
    if self.session is None:
      return None
    if self.session.counter > LAST_COUNTER:
      self.session = Session(self.keys)
    return self.session.seal(spad)
