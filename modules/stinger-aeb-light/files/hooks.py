"""Hide the "AEB disabled" dash light on the 2022-23 Kia Stinger while openpilot controls speed.

Openpilot longitudinal turns the factory radar off, so factory AEB really is off. StarPilot sends FCA11 and FCA12 in
the radar's place with their status fields at 1 (disabled), and the cluster lights the warning. This sends 2 instead.

Only those two display fields and the FCA11 checksum change. Each message is edited only if it looks exactly as
expected. Otherwise it goes out as StarPilot made it, and the light comes back.
"""
CAR = "KIA_STINGER_2022"
FCA11 = 0x38D
FCA12 = 0x483


def _fca11(data):
  from opendbc.car.hyundai.hyundaican import hyundai_checksum
  # FCA_Status is bits 18-19, CR_FCA_ChkSum is byte 7 and covers bytes 0-6.
  if len(data) != 8 or (data[2] >> 2) & 0x3 != 1 or data[7] != hyundai_checksum(data[:7]):
    return data
  body = bytes((data[0], data[1], (data[2] & ~0x0C) | (2 << 2), *data[3:7]))
  return body + bytes((hyundai_checksum(body),))


def _fca12(data):
  # FCA_USM is bits 0-2. FCA12 has no checksum or counter.
  if len(data) != 8 or data[0] & 0x7 != 1:
    return data
  return bytes(((data[0] & ~0x7) | 2, *data[1:]))


def _rewrite(messages, CP, address, edit):
  if CP.carFingerprint != CAR or not CP.openpilotLongitudinalControl:
    return messages
  return [(addr, edit(data), bus) if addr == address else (addr, data, bus) for addr, data, bus in messages]


def acc_commands(next_call, settings, *args, **kwargs):
  messages = next_call(*args, **kwargs)
  return _rewrite(messages, kwargs["CP"] if "CP" in kwargs else args[10], FCA11, _fca11)


def acc_opt(next_call, settings, *args, **kwargs):
  messages = next_call(*args, **kwargs)
  return _rewrite(messages, kwargs["CP"] if "CP" in kwargs else args[1], FCA12, _fca12)
