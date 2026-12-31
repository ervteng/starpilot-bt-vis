# starpilot-bt-vis: StarPilot CarPlay overlays

A ZeroG plugin for StarPilot. It streams the planned path, lane lines, nearby cars, position and lane evidence from a comma to its paired phones over encrypted Bluetooth. The StarPilot BT iPhone app draws them on its Mapbox map in CarPlay.

[PLAN.md](PLAN.md) is the full specification, for the plugin and for the app.

**It only reads and broadcasts.** It publishes no message on the comma, sends nothing to the car and changes no setting. The overlay is a display, not a safety system.

## What has been tested

| | |
| :--- | :--- |
| Packets, lane evidence, encryption, stale and odd input | Unit tests with invented data, and the test packets in PLAN.md |
| Pairing file and GPS choice | StarPilot's own code, from a checkout |
| Bluetooth service | A stand-in for BlueZ on a private D-Bus, including a restart |
| Package format | `zerog.py test` against StarPilot `testing` at `89e13c6` |
| **On a comma, over the air, or in a car** | **Never.** Speed, memory, packet size on real phones and coexistence with the Bluetooth bridge are all unmeasured |

## Install

1. In Galaxy, open **ZeroG → Sources**, pick **GitHub** and enter `ervteng/starpilot-bt-vis`.
2. While parked, install **ADAS BLE Stream** and restart.
3. To check a phone without driving, open **Installed → Settings**, switch on **Parked Test Pattern** and restart. It streams an invented road and sends no position. Switch it off afterwards.

The phone has to be paired in the StarPilot BT app. Without a paired phone the plugin sends nothing.

## Develop

```sh
pip install pycryptodome
python3 -m unittest discover -s tests                       # without StarPilot
STARPILOT=../StarPilot python3 -m unittest discover -s tests  # all of them. Needs dbus-daemon

tools/get_zerog.sh                                          # ZeroG's packaging tools
STARPILOT=../StarPilot python3 zerog.py test adas-ble-stream
python3 catalog.py                                          # after any change to the module: writes zerog.json
```

`tools/rlog_to_spad.py` turns real logs into a file the app's replay player can play. For logs from older StarPilot builds, `--lamp` adds the brake lights. `--help` explains it.

The car's own brake lights come only from `starpilotCarState.brakeLights`. Older StarPilot builds, and makes whose lamps StarPilot can't read, leave them off.

`tools/invented_drive.py` writes a one-minute drive on an invented road, for tests and pictures that show nothing real. The app's simulator tools play either file to the app as Bluetooth packets.

Keep real drive logs, anything converted from them and Mapbox tokens out of this repository. They contain locations, device IDs or keys.

Credits: [THIRD_PARTY.md](THIRD_PARTY.md).
