# StarPilot CarPlay ADAS Overlays: Implementation Plan

Agent-ready implementation specification for streaming compact openpilot/StarPilot ADAS telemetry (planned path, lane lines, lead and nearby radar cars) over BLE from a comma device via a **ZeroG plugin**, and rendering 3D driving overlays on top of Mapbox in a fork of **StarPilot BT** (`starpilot-galaxy-ios`).

This is revision 11. It corrects a mistake: the Mapbox upgrade that lane detail needs was never blocked. It also changes how the painted road is drawn, after the first pictures from the iOS simulator (section 5.3). Revision 10 added the two car models and lit up the driver's own car when it brakes. Revision 9 fixed what the first look at the real Mapbox map showed: the path swung wide out of a turn, and the car dropped under a raised highway. The driver has since checked the highway fix on the real map. It uses Mapbox's own lane detail, a full-width road with lane lines and lines the car up with those lanes. Where Mapbox has none, it paints the current road at its real width. The car's position is steadied with a short memory of past packets. The car's position is in the live stream, the stream is encrypted for paired phones, the car is placed in its lane using Mapbox's lane count first and the comma's second, and nothing on screen may depend on what the phone could not know at that moment. Section 9 lists what changed from the first plan and why.

### How sure each claim is

Claims that matter carry one of these tags. Do not upgrade a tag without the evidence it names.

| Tag | Meaning |
| :--- | :--- |
| `[drive]` | Measured in one real drive of three `rlog` segments in a row, 180 s: 0 to 27 mph, 88 s of it stopped, one cut-in, one right turn from a two-way street of four and then five lanes onto a one-way two-lane ramp, 22 s with no map match, no lane change. "The first minute" is the first segment, which earlier revisions were tuned on |
| `[viewer]` | Seen in Mapbox's own online map viewer for the streets of the test drive, not yet in this app or the browser demo |
| `[sim]` | Seen only in an invented highway drive (sweeping curve, lane change, cut-in, hard slow-down) played through the same encoder and a browser emulator |
| `[source]` | Read in the source code at the commits in section 1, or run against it. Not run on a device |
| `[untested]` | A design choice or an estimate. Treat its number as a starting value |

**Nothing here has been run on a comma, an iPhone or in CarPlay.** The app with the painted road has run in the iOS 27 simulator from a log. Other rendering results come from a browser emulator with a stand-in map, and from the real Mapbox Standard style in a browser.

## 1. Repositories, Branches & Verified Constraints

Checked in late December 2026 at the commits shown. Re-check line-level facts if the branch has moved.

| Component | Repository | Branch and commit | Key facts `[source]` |
| :--- | :--- | :--- | :--- |
| ZeroG plugin | This repository, laid out as a ZeroG package repo. Tooling comes from `https://github.com/firestar5683/ZeroG` | `main` at `e744298` | Managed Workers (`Workers: 1`, catalog format 14) support `intervalMs` 10 to 60000, `mode` `"driving"` or `"parked"`, and a `when` toggle. Read `ZEROG_AGENT.md` and `HOWTO.md` there first. |
| StarPilot runtime | `https://github.com/StarPilotHQ/StarPilot` | `testing` at `ebda0f0` | `openpilot/starpilot/software/zerog_extensions.py` and `zerog_services.py` define the worker runtime. `openpilot/starpilot/galaxy_bluetooth/bridge/galaxy-ble-fork.service` runs as `User=comma` with `NoNewPrivileges=true` and uses the vendored `dbus_next` 0.2.3. |
| iOS / CarPlay app | `https://github.com/ervteng/starpilot-galaxy-ios`, where the work in Part 3 happens. Forked from `https://github.com/natehuby76/starpilot-galaxy-ios` | `ios-companion-testing` at `b800b1c`. Branch off it. It is the same commit as `ios-companion-dev` in the fork, which this plan was checked against | `MapboxMaps` 11.16.0, `MapboxNavigationUIKit` 3.16.0, iOS 17 target, CarPlay entitlements `carplay-driving-task` and `carplay-maps`. |

### Critical Architecture Rules

1. **Omit `"network"` from `extension.access`.** Declaring it pauses the worker whenever the comma is offline (`paused = (self.network and not online) ...`). Omitting it installs a `local_only` audit hook that blocks only `AF_INET`/`AF_INET6` sockets, so `AF_UNIX` (BlueZ on the system D-Bus) and shared-memory `cereal` still work. `[source]`
2. **Do not route telemetry through the existing StarPilot BLE HTTP tunnel.** `BluetoothTransport.swift` handles one request at a time (`active: Pending?`) with `.withResponse` writes, JSON, zlib and AES-GCM. Use a separate unacknowledged `notify` characteristic carrying fixed-layout encrypted binary packets of at most 220 bytes. `[source]`
3. **Subscribe only to services that exist on `testing`.** `liveLocationKalman` is not in `openpilot/cereal/services.py`; naming it makes `SubMaster` raise `KeyError` and ZeroG stops the worker. Position comes from `gpsLocationExternal`, then `gpsLocation`. `[source]` `[drive]`
4. **Draw everything from one display pose.** The camera, the car marker and every overlay use the same coordinate and bearing in the same rendered frame (section 5.2). That pose is normally built from the comma's position in the packet. Nothing is ever projected from latitude and longitude separately, because two estimates of the car would drift apart on screen.
5. **On the wire, left is positive.** `modelV2` lateral values are positive to the right, and `radarState`/`radarTracks` `yRel` is positive to the left. The encoder negates `modelV2` `y` and leaves `yRel` alone. `[source]` `[drive]`
6. **Never send plaintext over Bluetooth.** The live stream carries the car's position, so every packet is encrypted for the paired phones (section 2.4). If there is no usable key, the worker sends nothing.
7. **ZeroG tooling runs on the developer's Mac or Linux machine.** Do not start ZeroG Studio over SSH or look for it inside Galaxy.
8. **Use only what the phone has at that moment.** Position, lane, geometry and warnings come from packets and Mapbox answers that have already arrived. Remembering the last few seconds is fine; knowing the next one is not. No smoothing or fitting over a whole drive, no reading ahead in a replay, and no value typed in for one street or one drive. Cutting a drive short at time T must not change anything drawn before T. Milestones 1 and 2 test this.
9. **Do not claim on-road validation from parked, replay or emulator checks.** Replay validates encoding, projection, smoothing and rendering. BLE contention and live latency need an actual drive.

## 2. Shared Binary Wire Contract (`SPAD` v1)

This section defines the `SPAD` packet, which is what the encoder writes, what replay files hold and what the app draws. Over Bluetooth it travels inside the encrypted envelope of section 2.4.

Every frame is one little-endian (`<`) packet with no padding: a 67-byte header, `N` 10-byte tracks and a 23-byte trailer. Length is always `90 + 10 * N`, `N` = 0 to 6, so 90 to 150 bytes. On the air it is always 180 bytes with the envelope. That is 40 bytes under the 220-byte cap.

A notification must fit in one ATT packet, so the negotiated MTU must be at least 183 (180 + 3). iOS normally negotiates 185 or more, which leaves only 2 spare bytes at 185. `[untested]` Do not add fields without measuring the MTU first. There is no fragmentation or reassembly.

### 2.1 Packet Layout

| Offset | Field | Type | Scale / Meaning |
| :--- | :--- | :--- | :--- |
| `0..3` | `magic` | `4s` | ASCII `"SPAD"` |
| `4` | `version` | `u8` | `1` |
| `5` | `flags` | `u8` | See the flag table |
| `6..7` | `seq` | `u16` | Increments once per packet sent, wraps at 65535 |
| `8..11` | `timestamp_ms` | `u32` | `modelV2.timestampEof / 1e6`, modulo `2^32`. This is when the camera frame was taken, not when the packet was sent |
| `12..13` | `v_ego_cms` | `i16` | `carState.vEgo * 100` |
| `14..17` | `lat_e7` | `i32` | Latitude `* 1e7`, moved to `timestamp_ms` (section 2.2). `0` unless flag bit 7 is set |
| `18..21` | `lon_e7` | `i32` | Longitude `* 1e7`, moved the same way. `0` unless flag bit 7 is set |
| `22..23` | `heading_cdeg` | `u16` | GPS `bearingDeg * 100`, `0..35999`. `0` unless flag bit 7 is set |
| `24..39` | `path_y_cm[8]` | `8 * i16` | Planned path lateral offset (cm) at `x = [0, 5, 10, 18, 28, 40, 55, 75]` m |
| `40` | `left_lane_prob` | `u8` | `modelV2.laneLineProbs[1] * 255` |
| `41` | `right_lane_prob` | `u8` | `modelV2.laneLineProbs[2] * 255` |
| `42..53` | `left_y_cm[6]` | `6 * i16` | Left ego lane line offset (cm) at `x = [0, 8, 16, 28, 44, 65]` m |
| `54..65` | `right_y_cm[6]` | `6 * i16` | Right ego lane line offset (cm) at the same `x` |
| `66` | `track_count` | `u8` | `N`, `0..6` |
| `67 .. 66+10N` | `tracks[N]` | `N * 10 B` | See the track table |
| `67+10N .. 68+10N` | `path_len_cm` | `u16` | How far the model's path really reaches: `max(0, modelV2.position.x[-1]) * 100`, clamped to 65535 |
| `69+10N .. 70+10N` | `way_off_cm` | `i16` | Car's distance to the **right** of the mapped road line, from GPS and the map (left is negative). On a one-way road the map gives no side, so this is the plain distance. `0` unless flag bit 6 is set |
| `71+10N` | `lane_w` | `u8` | Lane width in steps of 2 cm. `0` = no lane seen yet, so ignore the lane fields |
| `72+10N` | `lane_c` | `i8` | Car's distance to the **right** of its lane's centre, in steps of 2 cm |
| `73+10N .. 78+10N` | `ev_left[6]` | `6 * u8` | Evidence **against** having 0, 1 ... 5 lanes to the left, in steps of 0.05 (section 2.6) |
| `79+10N .. 84+10N` | `ev_right[6]` | `6 * u8` | The same for lanes to the right |
| `85+10N` | `lane_steps` | `u8` | Lanes crossed to the right since the worker started, minus those crossed to the left, plus 64 for each turn onto another road, modulo 256 |
| `86+10N` | `map_lanes` | `u8` | Lanes on the road in the comma's map, both directions together on a two-way road. `0` = unknown |
| `87+10N` | `map_way` | `u8` | Bits 0 to 3: lanes in our direction if the map says, else 0. Bit 4: one-way. Bit 5: left-hand traffic. Bit 6: the driver is steering by hand (`carState.steeringPressed`). Bit 7 (value 128): the car's own brake lights are on (section 2.2) |
| `88+10N .. 89+10N` | `yaw_cdegs` | `i16` | How fast the car turns to the right, in 0.01 degrees a second. `-32768` = unknown |

Struct strings: header `<4sBBHIhiiH8hBB6h6hB` (67 bytes), track `<BBhhhBB` (10 bytes), trailer `<HhBb6B6BBBBh` (23 bytes). Clamp every scaled value to its type's range before packing.

**Flags (offset 5)**

| Bit | Value | Name | Source |
| :--- | :--- | :--- | :--- |
| 0 | 1 | `engaged` | `selfdriveState.active` |
| 1 | 2 | `left_blinker` | `carState.leftBlinker` |
| 2 | 4 | `right_blinker` | `carState.rightBlinker` |
| 3 | 8 | `lane_change` | `modelV2.meta.laneChangeState` is `laneChangeStarting` or `laneChangeFinishing` |
| 4 | 16 | `lanes_valid` | `include_lanes` is on. When clear, probabilities and offsets are `0` |
| 5 | 32 | `steering` | `carControl.latActive` |
| 6 | 64 | `way_off_valid` | `way_off_cm` was computed (section 2.2) |
| 7 | 128 | `position_valid` | `include_position` is on and the comma has a usable fix (section 2.2) |

**Track (10 bytes)**

| Offset in track | Field | Type | Meaning |
| :--- | :--- | :--- | :--- |
| `0` | `id` | `u8` | `trackId % 255`. `255` means the car has no radar track, which is a camera-only lead (`radarTrackId == -1`) |
| `1` | `kind` | `u8` | `0` = `leadOne`, `1` = a `leadTwo` that is a different car, `2` = nearby radar car |
| `2..3` | `d_rel_cm` | `i16` | Distance from the front bumper |
| `4..5` | `y_rel_cm` | `i16` | Left-positive |
| `6..7` | `v_rel_cms` | `i16` | Relative speed, negative when closing |
| `8` | `prob` | `u8` | `modelProb * 255` for leads, `255` for radar cars |
| `9` | `reserved` | `u8` | `0` |

**Sizes**

| Tracks | `SPAD` packet | On the air | At 15 Hz | At 20 Hz |
| :--- | :--- | :--- | :--- | :--- |
| 0 | 90 bytes | 180 bytes | 2.7 KB/s | 3.6 KB/s |
| 4 | 130 bytes | 180 bytes | 2.7 KB/s | 3.6 KB/s |
| 6 | 150 bytes | 180 bytes | 2.7 KB/s | 3.6 KB/s |

Key packets add about 0.1 KB/s.

**Reader rules.** Reject a packet unless the magic is `SPAD`, the version is `1`, `N <= 6` and the length is at least `90 + 10 * N`. Ignore any bytes past that, so fields can be added after the trailer without a new version. Any change to existing offsets or scales needs `version = 2`. The envelope pads with zeros, which this rule already allows. Discard a packet whose `seq` is older than the last one accepted, comparing modulo 65536, and reset that comparison after 2 s without a packet or when `timestamp_ms` jumps back.

**Golden `SPAD` packet** (invented values and an invented position at sea, `N` = 2, 110 bytes). Both the Python and Swift tests must match it:

```text
5350414401f1020140e20100d00715cd5b074f9721c5393000000200060012002800500096001801
e5ccb400b600be00cd00f00036014cff4eff56ff65ff88ffceff022100de0d14006afff9003d02c9
0498fe2800ff004c1dfa00aa056400787878780028507878780104009600
```

It decodes to: flags `0xF1` (engaged, lanes, steering, way offset, position), `seq` 258, `timestamp_ms` 123456, 20.00 m/s, latitude 12.3456789, longitude -98.7654321, heading 123.45°, path `[0, 2, 6, 18, 40, 80, 150, 280]` cm, lane probability bytes 229 and 204, left line `[180, 182, 190, 205, 240, 310]` cm, right line `[-180, -178, -170, -155, -120, -50]` cm, lead 33 at 35.50 m, y 0.20 m, -1.50 m/s, probability byte 249; radar car 61 at 12.25 m, y -3.60 m, 0.40 m/s, 255; path length 75.00 m; way offset 2.50 m to the right; lane 3.40 m wide with the car 0.10 m right of its centre; evidence against 0 to 5 lanes on the left `[5.0, 0, 6, 6, 6, 6]` and on the right `[0, 2.0, 4.0, 6, 6, 6]`; 1 lane crossed; 4 lanes on a two-way road, direction count unknown, right-hand traffic; turning right at 1.50 degrees a second.

### 2.2 Encoder Rules (`pack_spad.py`)

These live in the shared encoder so the worker and the `rlog` converter behave the same.

- **Path.** Interpolate `-modelV2.position.y` at the eight distances. Past the model's last point, repeat the last value; `path_len_cm` tells the app where to stop. The model's path was shorter than 75 m in 78% of frames and shorter than 5 m in 39%, because it shrinks to almost nothing when the car stops. `[drive]`
- **Tracks, in this order, up to `max_tracks`:**
  1. `leadOne`, if `present`.
  2. `leadTwo`, if `present` **and** it is a different car. It is the same car when both have the same radar track ID (not -1), or when they are within 2.5 m in distance and 1.2 m sideways. It was the same car in 99% of frames. `[drive]`
  3. `radarTracks.points` with `0 <= dRel < 60` m and `|yRel| < 9` m, nearest first, skipping any that match a car already added by the same test.
- **`max_tracks` defaults to 6.** After removing duplicates, 83% of frames held five or more cars, and 32% six. With four slots, the car that was about to cut in was left out of 22 of the 41 frames it appeared in just before and during the cut-in. With six it was never left out. `[drive]`
- **`way_off_cm`.** `mapdOut.distanceFromWayCenter` is an unsigned distance. `[source]` Set bit 6 only when `mapdOut` is valid and fresh, `tileLoaded` is true, `waySelectionType` is `current` and the distance is at most `estimatedRoadWidth / 2 + 3` m. On a two-way road, send it positive (right) for right-hand traffic and negative for left-hand traffic. Read that from StarPilot's saved setting (`IsRhdDetected`), because ZeroG's check refused `driverMonitoringState`. On a one-way road, which includes most divided highways, the car can be on either side, so send the plain distance; `map_way` bit 4 tells the app to work out the side (section 5.2).
- **Lane fields.** From `lane_evidence.py` (section 2.6) and `mapdOut.lanes`, `directionalLanes` and `oneWay`. They do not depend on `include_position`, because they help the phone's position too.
- **Position.** Let StarPilot choose the fix: call `select_source(sm, now_ns)` from `openpilot.starpilot.gps.source`. It checks age and accuracy and follows the owner's GPS source setting. Set bit 7 only when it returns `"comma"` or `"car"`. When it returns `"phone"` or nothing, clear bit 7, because the app already has the phone's own fix. On the real drive it chose the comma's fix in all but the first 2 of 1,200 frames. `[source]` `[drive]`
- **Turn rate.** `deviceMotion.angularVelocityDevice.z`, positive to the right, when `valid` and under 300 ms old, else `-32768`. `[drive]` It is the calibrated gyroscope. On the real drive it was steady to 0.01 degrees a second when stopped, with 0.03 of bias, while GPS heading jumped by 0.4 degrees between packets. `carState.yawRate` was always 0 on that car, and there is no `livePose` on `testing`.
- **Brake lights.** Set `map_way` bit 7 when `starpilotCarState.brakeLights` is true and that message is `valid` and under 200 ms old. Else clear it. Use nothing in its place: StarPilot's reader says never to stand in the pedal, brake pressure or cruise requests for it. `[source]`
  - StarPilot's `opendbc/car/brake_lights.py` fills the field from the car's own report, for the makes it knows. On Hyundai and Kia cars with classic CAN that is `TCS13.BrakeLight` (address 916, bit 11), and a report over 150 ms old counts as unknown. The field stays false on makes it does not know and on StarPilot builds from before that file, so the lights never come on there. `[source]`
  - It covers openpilot's own braking. On the real drive the pedal was never pressed, and the light was on 99% of the time at a standstill, always while openpilot asked for over 1 m/s² of braking, and never while speeding up. It came on four times, at gentle braking of about 0.5 to 1.3 m/s². The recorded build was too old to fill the field, so this was read from the CAN messages with StarPilot's own reader. `[drive]` The field itself has not been seen working on a comma. `[untested]`
  - Bits 40 and 41 of the same message follow slowing too, but they are the top bits of an acceleration value (`ACCEL_REF_ACC`), not a lamp. `[source]`
- **Move the fix to the camera frame.** Shift it along its bearing by `v_ego * (timestamp - (fix time - 90 ms))` before packing, so one timestamp covers the whole packet. The 90 ms is how old the comma's position was when published, found by lining it up with wheel speed. `[drive]` Skip the shift below 0.3 m/s.
- **Stale inputs.** If `modelV2` has not updated since the last packet, send nothing. If `radarState` is older than 300 ms, omit leads. If `radarTracks` is older than 300 ms, omit radar cars. If `carControl` or `selfdriveState` is older than 300 ms, clear their flags. If `carState` is older than 300 ms, send nothing. `[untested]`

### 2.3 Position in the Stream

`include_position` defaults to **on**. The comma's fix is faster than the phone's and shares a clock with the model, so it places the overlay better (section 5.2). It goes together with encryption for paired phones. The switch stays for anyone who wants to turn it off; the overlay then runs from the phone's position.

### 2.4 Encrypted Envelope (`SPAE` v1)

Only phones paired with the comma can read the stream. Each phone already shares a 32-byte key with the comma from pairing. The worker makes a new random stream key each time it starts, sends that key to each paired phone locked with the phone's own key, and encrypts every `SPAD` packet once with the stream key.

**Why this shape**

- One notification reaches every subscriber, and the worker is not told which phones subscribed. A shared stream key needs one packet for all of them, rather than one per phone.
- BlueZ's `encrypt-notify` flag would need a Bluetooth bond. The app bonds only for notification sharing, a bond is not the same as being paired in the app, and the BlueZ version on the device has not been checked.
- The bridge's `seal()` uses the pairing key directly with a random 12-byte nonce. This keeps its AES-256-GCM, 16-byte tag and direction-bound associated data, but never encrypts stream data with the pairing key, and uses a counter as the nonce to save space and reject replays.

**Keys**

| Name | Size | How it is made |
| :--- | :--- | :--- |
| Pairing key | 32 bytes | Already in `/data/galaxy-ble/pairing.json`, one per phone. The app holds the same key in its Keychain |
| Session ID `S` | 16 bytes | `os.urandom(16)`, new for each stream session |
| Stream key `K` | 32 bytes | `os.urandom(32)`, new for each stream session, kept only in memory |
| Wrap key | 32 bytes | `HKDF-SHA256(ikm = pairing key, salt = S, info = "starpilot-spad-v1/wrap", length = 32)`, one per phone and session |

**Data packet: always 180 bytes**

| Offset | Field | Type | Meaning |
| :--- | :--- | :--- | :--- |
| `0..3` | `magic` | `4s` | ASCII `"SPAE"` |
| `4` | `version` | `u8` | `1` |
| `5` | `type` | `u8` | `1` |
| `6..9` | `key_id` | `4s` | First 4 bytes of `S` |
| `10..13` | `counter` | `u32` | Starts at 0 for each session and goes up by one per data packet |
| `14..163` | `ciphertext` | `150 B` | The `SPAD` packet, padded with zeros to 150 bytes, under AES-256-GCM with `K` |
| `164..179` | `tag` | `16 B` | GCM tag |

The nonce is `key_id` followed by `counter` as a little-endian `u64` (12 bytes). The associated data is bytes `0..13`. Padding keeps the length from showing how many cars are nearby.

**Key packet: always 70 bytes, one per paired phone**

| Offset | Field | Type | Meaning |
| :--- | :--- | :--- | :--- |
| `0..3` | `magic` | `4s` | ASCII `"SPAE"` |
| `4` | `version` | `u8` | `1` |
| `5` | `type` | `u8` | `2` |
| `6..21` | `session_id` | `16 B` | `S` |
| `22..53` | `wrapped_key` | `32 B` | `K` under AES-256-GCM with this phone's wrap key |
| `54..69` | `tag` | `16 B` | GCM tag |

The nonce is 12 zero bytes. That is safe only because a wrap key encrypts one value, once: build each key packet once per session and resend the same bytes. The associated data is bytes `0..21`. The packet names no phone; each phone tries to open it and ignores the ones it cannot.

**Worker rules**

- Load keys with `load_keys()` from `openpilot.starpilot.galaxy_bluetooth.bridge.pairing`. It refuses a file that others can read. ZeroG workers and the bridge both run as the user that owns the file, and ZeroG's only sandbox for this worker blocks internet sockets, so no extra `access` entry is needed. `[source]` Confirm on the device in Milestone 3. The package `notes` tell the owner that it reads the pairing keys.
- **If the file is missing, unreadable, invalid or has no phones, send nothing**, forget `K`, and try again each second. There is no plaintext mode and no setting for one.
- Check the file's inode and modification time once a second. The bridge rewrites it for harmless reasons, such as a last-used date, so compare the loaded keys. If the set of keys changed, start a new session: new `S`, new `K`, counter 0. A forgotten phone then loses the stream within about a second.
- Encrypt on the BLE thread, just before sending, so the counter always matches the send order. Never reuse a counter, even when a send fails. Start a new session if the counter reaches `2^32 - 1`, which is over six years at 20 Hz.
- A restart always makes a new `K`, so a nonce can never repeat across restarts. `seq` in the `SPAD` header plays no part in encryption, so its `u16` wrap does not matter. Never save `K` or the counter to disk.
- Never write a pairing key, `S`, `K` or a decrypted packet to a log, a status or an exception message.

**App rules**

- Use the pairing key already held in `BluetoothTransport.key` for the current connection. Accept the stream only after the bridge's own handshake has verified that connection (`connected == true`). CryptoKit has both pieces: `HKDF<SHA256>.deriveKey` and `AES.GCM.open`.
- On a key packet with a new `session_id`, derive the wrap key and try to open it. On success, switch to it and retire the old session. Never go back to a retired session.
- Accept a data packet only if `key_id` matches, `counter` is higher than any accepted in that session, and the tag verifies. Update the highest counter only after the tag verifies. Remember it across a reconnect.
- Drop everything else without reporting an error to the bridge connection. Never accept a bare `SPAD` packet from Bluetooth; only the `#if DEBUG` replay player may supply those.
- If data packets arrive for 10 s and no key packet opens, show "Pair this phone again to see the driving overlay".

**Phones that share a key.** A pairing file from before per-phone keys (`{"key": ...}`, listed as "Phones paired before update") holds one key that several phones may share. It works here like any other entry, so every phone with that key can read the stream, and forgetting it removes all of them. Pairing a phone again gives it its own key. `[source]`

**What stays visible to anyone in range:** that a comma is there, that its driving stream is on, when packets are sent, and when the stream restarts. Not the position, speed, cars, or how many phones are paired beyond what the key-packet rhythm suggests.

**What it does not cover:** any phone still paired can read the stream, including a passenger's. Someone who records packets and later relays or impersonates the comma's connection could replay an old session to an app that has restarted since; they still could not read it or make up new data. The overlay is display only.

**Cost.** Encrypting one packet took 0.04 ms and loading `pycryptodome` added 3.4 MB on a cloud server. `[source]` The comma is slower and will need measuring, but this should stay a small part of the 1.5 ms step target. `[untested]`

**Golden envelope** (invented keys; both the Python and Swift tests must match it). Pairing key = bytes `00` to `1f`, `K` = `20` to `3f`, `S` = `a0` to `af`, counter 7, and the golden `SPAD` packet above as plaintext. Computed with `pycryptodome` and opened with a second library.

Wrap key:

```text
48360db6539f067dbd3009e2e892d5505ad1f06d965693d579414f9a50a229db
```

Key packet (70 bytes):

```text
535041450102a0a1a2a3a4a5a6a7a8a9aaabacadaeaf14b5771115325c27aea501ff55230033df3b
fcbc4d81577710678ec0b494ac0cde5362e90c58ac92388e9d5ed8a79fcb
```

Data packet (180 bytes):

```text
535041450101a0a1a2a307000000fc3166eb99a38926510692e6abb7b9a663725580d94fbee4dacf
352d0ae0f55731c222a5668ee2ad45aa16ebbf2f49e2b12a532d8c667f2b928abf01f923a9f85395
7165bcd86dda819741d0aa767a25ddebf345f45ccc43f86b5b7f028acc777613627020b891101242
fafe48173044f346af54113919f78232200e6cb98fc991896fbb48f3c6524023d544416e2530f4cf
5cb747b812a64cddfbaf6d5e51e80684659230ba
```

### 2.5 BLE GATT UUIDs

- **Existing StarPilot BT service (unchanged):** `bd490001-6dc1-4de7-a7d0-6cdb441f7650`. Its characteristics already use `bd490002` through `bd490006`.
- **Primary (ZeroG Managed Worker) service:**
  - Service UUID: `bd491001-6dc1-4de7-a7d0-6cdb441f7650`
  - Notify characteristic UUID: `bd491002-6dc1-4de7-a7d0-6cdb441f7650` (`flags = ["notify"]`)
- **Fallback (ZeroG System package) characteristic inside `bd490001-...`:**
  - Notify characteristic UUID: `bd490007-6dc1-4de7-a7d0-6cdb441f7650`

None of the new UUIDs is used in either repository today. `[source]`

### 2.6 Lane Evidence (`lane_evidence.py`)

Working out the lane needs two things that live in different places. The evidence (radar, lane lines, road edges) is on the comma, at the full `modelV2` rate. Mapbox's lane count exists only on the phone. So the work is split:

- **The comma scores the evidence without needing any lane count.** It keeps two lists: how unlikely it is to have 0 to 5 lanes on the left, and the same for the right.
- **The phone picks the lane** by combining those lists with whichever lane count it trusts (section 5.2).

This keeps one place that decides, lets the count change source without learning the road again, and costs nothing when a packet is lost, because each packet carries the whole score. A phone that reconnected had the lane again in 0.5 s, 1.2 s at worst. `[drive]`

**Inputs:** the model's four lane lines and two road edges at `x = 8` m, all `radarTracks` points, speed, turn rate, and whether traffic keeps left (section 2.2). No `numpy`. For left-hand traffic, mirror the inputs, so "left" always means towards oncoming traffic.

| Seen | Adds to | Per second |
| :--- | :--- | :--- |
| Traffic moving with us, 0.55 to 1.5 lanes to the left | "0 lanes on the left" | 2.5 |
| The same on the right | "0 lanes on the right" | 2 |
| Oncoming traffic at `q` lanes to the left (over 0.6) | "`i` lanes on the left", for each `i > q - 0.6` | 6 |
| Stationary cars 0.8 to 1.7 lanes to the right, while we do over 5 m/s. Slower than that, a queue at a light looks the same | "1 or more lanes on the right" | 1 |
| A road edge closer than `i` lanes, when its `roadEdgeStds` is under 1.5 | "`i` lanes" on that side | up to 3 |

- Count a radar track only when it is 0.5 s old, under 45 m ahead, and steady sideways, so a car turning off or changing lanes does not count.
- Keep the lowest score of each list at 0 and cap the rest at 6. Fade scores over about 400 m driven, and never while stopped.
- When the nearest lane lines jump by more than 0.6 of a lane, the car has crossed a line: move both lists by one lane and change `lane_steps`. The model can lose the lines halfway through a lane change, and then the jump is smaller. Against the blinker, more than 0.3 of a lane is enough. A blinker alone changes nothing.
- **A street corner starts again.** Turning tighter than a 45 m radius is a corner, not a bend. Add nothing while it lasts. After 35° of it, clear both lists and add 64 to `lane_steps`, once per corner, so the phone knows it is on another road. No lane change adds that much.
- Lane width and the offset inside the lane come from the two nearest lane lines.

**How it did, with the phone's half included**

The rules tuned on the first minute were run unchanged on the next two, then fixed. The fixes are general, but they were made with these same segments, so only another drive can test them. The driver confirmed the middle lane of three at the light, at the end of the five-lane part. The other lanes are the best reading of the radar and lane lines.

| Real drive, comma's lane count `[drive]` | Before | After |
| :--- | :--- | :--- |
| Street, four lanes (56 s) | Right-hand lane of two, known 83% of the time, never wrong | The same |
| Street, five lanes (90 s) | **Wrong throughout:** right-hand lane of two, drawn 3.5 m (12 ft) too far right | Middle lane of three |
| One-way ramp (first 9 s) | **Wrong for 6 s**, with the old street's lane, then drawn 5 m to the wrong side | Left lane of two, 3 s after the corner |
| Rest of the ramp, no map match (22 s) | No lane, GPS only | The same |

Three things went wrong. Cars queued at a light were taken for parked cars. An odd lane count was always rounded down, though the extra lane can be on our side. And the old street's lane was kept through the corner.

In 30 simulated highways with the new rules the lane was first known after 6.4 to 8.0 s, was never wrong and followed the lane change. The car was typically 0.2 m from its true place, against 1.3 m by GPS alone. `[sim]`

Started at 70 different moments of the real drive, it was usually right or silent. Started during the approach to the first light it took the wrong lane for up to 16 s, and started while stopped it says nothing until traffic moves. `[drive]`

**Limits**

- Only one lane has been confirmed, and the weights and thresholds were chosen on this one drive. Treat them as starting values. `[untested]`
- For about 3 s after a corner the lane is not known. In the real turn the car was drawn 3.3 m left of the comma's ramp line at worst, 1.5 m further than the middle of its lane. About 0.4 m of that was a leftover shift from the old street. The rest is a gap between GPS and that line: GPS ran 4 m left of it for the first 60 m of the ramp, then came back to it. Mapbox's picture of the ramp turns more like the GPS track than like the comma's line, so the line is the likelier one to be off, but this is not proven. `[drive]` `[viewer]` On the real Mapbox map in a browser the car stayed on the ramp there. `[drive]`
- It needs cars with `radarTracks`. Without radar it never found the lane on the street, and an empty road gives it little to go on.
- The model's road edges alone do not work. On the real drive the left "edge" sat on the oncoming lanes. `[drive]`

## 3. Part 1: ZeroG Plugin (`modules/adas-ble-stream`)

Implement as a **ZeroG Extension + Managed Worker** (`Extensions: 1`, `Workers: 1`, catalog format 14) so it survives StarPilot releases without rebasing commit pins.

### 3.1 Directory Structure

This repository is the package repo. ZeroG's tools (`zerog.py`, `catalog.py`, `studio.py`, `studio.html`) go into its root for local use, but do not commit them: the ZeroG repository has no licence file. `tools/get_zerog.sh` downloads them.

```text
.
├── PLAN.md
├── README.md
├── zerog.py, catalog.py, studio.py, studio.html   # downloaded by tools/get_zerog.sh, not committed
├── zerog.json                                     # generated by catalog.py
├── modules/
│   └── adas-ble-stream/
│       ├── module.json
│       └── files/
│           └── extension/
│               ├── worker_adas_ble.py   # Managed Worker entrypoint: def step(context)
│               ├── ble_gatt.py          # Non-blocking dbus_next BlueZ GATT notify peripheral
│               ├── pack_spad.py         # Shared SPAD v1 encoder (reused by the rlog converter)
│               ├── lane_evidence.py     # Lane evidence, no lane count needed (reused by the rlog converter)
│               └── seal_spad.py         # SPAE v1 envelope: keys, key packets, data packets
├── tests/
│   ├── test_pack_spad.py
│   ├── test_lane_evidence.py
│   └── test_seal_spad.py
└── tools/
    └── rlog_to_spad.py                  # Offline rlog -> .spadlog converter
```

Never commit an `rlog`, a `.spadlog` made from a real drive, a `.gpx`, or a Mapbox token. Real drives hold locations and the device ID. Add these to `.gitignore` before Milestone 1.

### 3.2 `module.json`

This manifest passed `zerog.py test` against StarPilot `testing` with a stub worker. `[source]`

```json
{
  "id": "adas-ble-stream",
  "name": "ADAS BLE Stream",
  "version": "0.1.0",
  "author": "ervteng",
  "categories": ["Utilities"],
  "experimental": true,
  "description": "Streams the planned path, lanes, nearby vehicles and position to your paired phones over encrypted BLE for CarPlay map overlays.",
  "notes": "Settings are in Galaxy → ZeroG → Installed → Settings. Restart while parked after changing one. Reads this comma's phone pairing keys, only to encrypt the stream.",
  "settings": [
    { "id": "enable_adas_ble", "type": "toggle", "label": "Enable ADAS BLE Stream", "default": true },
    { "id": "stream_hz", "type": "select", "label": "Stream Rate", "choices": ["10", "15", "20"], "default": "15" },
    { "id": "max_tracks", "type": "slider", "label": "Max Lead/Radar Tracks", "min": 1, "max": 6, "step": 1, "default": 6 },
    { "id": "include_lanes", "type": "toggle", "label": "Include Lane Lines", "default": true },
    { "id": "include_position", "type": "toggle", "label": "Include GPS Position", "default": true }
  ],
  "extension": {
    "version": 1,
    "access": ["python", "vehicle", "models", "location", "hardware"],
    "workers": {
      "adas_ble": {
        "mode": "driving",
        "intervalMs": 50,
        "when": "enable_adas_ble"
      }
    }
  }
}
```

- `select` settings use the key `choices`. `options` fails validation. `[source]`
- `mode: "driving"` means onroad (`deviceState.started`), not moving. The worker keeps running at a red light. `[source]`
- `context.settings` is copied when the worker process starts, and Galaxy reports "Restart while parked" after a change. A new stream rate does not apply mid-drive. `[source]`
- The worker ticks at 20 Hz to match `modelV2`. For 15 Hz it sends three of every four ticks, so packets are 50, 50 and 100 ms apart, not evenly spaced. The app must rely on `timestamp_ms`, never on a fixed interval.

### 3.3 Worker (`worker_adas_ble.py`, `ble_gatt.py`)

ZeroG's supervisor stops a worker that takes **2 s or more in one `step(context)`**, exceeds **96 MiB peak RSS**, or averages **more than 10% CPU over 10 s**. It also runs workers at `os.nice(10)` under `SCHED_OTHER`. An exception in `step` ends the worker, and ZeroG does not start it again until the comma restarts, so catch and count expected errors. `[source]`

**Subscriptions.** Create this once, on the first `step(context)`:

```python
SERVICES = ["modelV2", "radarState", "radarTracks", "carState", "carControl", "selfdriveState",
            "mapdOut", "deviceMotion",
            "gpsLocationExternal", "gpsLocation", "starpilotCarState", "starpilotNavigation"]   # the last four are GPS_SERVICES. starpilotCarState also has the brake lights
sm = messaging.SubMaster(SERVICES, ignore_avg_freq=SERVICES)   # a list, not True
```

- Import it as `from openpilot.cereal import messaging`. There is no top-level `cereal` package.
- Import helpers with a relative import (`from .pack_spad import encode_frame`). The extension folder is not on `sys.path`.
- Avoid `numpy` in the worker; the interpolation is small, and the lane evidence took about 0.01 ms per frame on a cloud server. Memory is the limit to watch, because the `modelV2` queue alone is 10 MB of shared memory and may count toward RSS. `[untested]`

**BLE peripheral.** Start one daemon thread running an `asyncio` loop with `openpilot.starpilot.galaxy_bluetooth.vendor.dbus_next`.

- Find the adapter the way `bridge/server.py` does (an object exposing `GattManager1`) rather than hard-coding `hci0`.
- Register an application at `/link/galaxy/ble/adas0` with `GattManager1.RegisterApplication`. Do not register an advertisement: the phone is already connected to the bridge, and the bridge manages advertising.
- Watch `org.bluez` for a restart (`NameOwnerChanged`) and register again. The bridge's setup can restart `bluetooth.service`. `[source]`
- When the worker is killed on a mode change, its D-Bus connection closes and BlueZ removes the service. No cleanup in `step` is needed or possible.

**Per tick in `step(context)`** (target under 1.5 ms `[untested]`):

1. Return if no phone is subscribed (`StartNotify` has not been called).
2. Call `sm.update(0)`, which does not block.
3. Return if `modelV2` did not update, or if this tick is skipped for the chosen rate. Update the lane evidence (section 2.6) even on a skipped tick, so it sees every lane change.
4. Once a second, check the pairing file (section 2.4).
5. Call `pack_spad.encode_frame(...)`, store the bytes in a single "latest" slot, and wake the BLE thread with `loop.call_soon_threadsafe(...)` if it is idle.

The BLE thread encrypts and sends whatever is in the slot, so a late thread sends the newest frame and drops the rest. It sends key packets on their own schedule: all of them 50 ms apart when `StartNotify` is called or a session starts, then one per second, taking the phones in turn. BlueZ calls `StartNotify` only for the first subscriber, so a second phone may wait one second per paired phone. `PropertiesChanged` gives no sign that BlueZ or the radio is backed up. If Milestone 3 shows packets arriving in bursts or growing older, switch to `AcquireNotify`, whose socket does report back-pressure. `[untested]`

**Fallback (ZeroG System package).** If iOS caches the GATT table and misses the `bd491001-...` service when the worker starts, move the transport into a System package (`port.system: true`, format 5, pinned to StarPilot's `base` commit plus `requires` blobs) that adds `ADAS_NOTIFY_UUID = "bd490007-6dc1-4de7-a7d0-6cdb441f7650"` inside `openpilot/starpilot/galaxy_bluetooth/bridge/server.py`. Keep `pack_spad.py` and `seal_spad.py` unchanged: this characteristic is not covered by the bridge's own encryption either.

### 3.4 Validation & Install Commands (Run Locally on Mac/Linux)

`test` and `install` take module IDs, not paths. `<host>` is an SSH host already configured with a key and a verified host key. `[source]`

```bash
export STARPILOT=../StarPilot            # a clean checkout of the testing branch
python3 zerog.py test adas-ble-stream
python3 catalog.py
python3 zerog.py install --device <host> adas-ble-stream
python3 zerog.py studio --device <host>
```

`install` only uploads. Approve it on the comma's local Galaxy address under **ZeroG → Sources → Review upload**, then restart while parked.

## 4. Part 2: Offline `rlog` Simulation & Visualization Tuning

`DevReplay` exists only on the older `backup-dev-3d-view-20261222` branch of the upstream `starpilot-galaxy-ios`, not on `ios-companion-testing`. `[source]` Build a clock-locked replay pipeline so the display pose and `ADASTelemetry` stay synchronized during simulator tuning.

### 4.1 Offline Converter (`tools/rlog_to_spad.py`)

- **Input:** one or more real `rlog.zst` / `rlog.bz2` segments from `/data/media/0/realdata/`. Still needed: a sweeping highway curve, an automated lane change, a cut-in at speed and stop-and-go traffic. The one segment tried so far has none of the first two.
- **Processing:** stream messages with `openpilot.tools.lib.logreader.LogReader`, keep the latest of each service in section 3.3, and call the **same `pack_spad.py` and `lane_evidence.py`** on each `modelV2` at 10/15/20 Hz. Keep `include_position` on, because replay needs it. The converter writes plain `SPAD` packets and never uses a key. Work strictly in log order: a packet may use only messages logged before it, and its send time is when `modelV2` was logged, not when the camera frame was taken.
- **Output:** a `.spadlog` file, a sequence of `[dt_ms: u16][len: u16][SPAD v1 bytes]` (up to about 139 KB per minute at 15 Hz with six tracks), and an optional `.gpx` for cross-checking against Xcode's GPX playback. Both contain real locations, so keep them out of the repository.

### 4.2 Clock-Locked iOS Replay Player (`#if DEBUG` `GalaxyBluetooth/Navigation/ADASReplayPlayer.swift`)

- Loads a `.spadlog` from the app's Documents folder, or receives frames over localhost TCP from the Mac to swap drives without rebuilding. Do not bundle a real drive in the app.
- On each frame tick:
  1. Delivers the raw `SPAD` bytes to `ADASTelemetry.swift`, entering after the decryption step and bypassing CoreBluetooth. Position comes from the packet, exactly as it does live, so the real parser, display pose, filtering and layers all run.
  2. Also feeds the same position as a `CLLocation` into the app's phone-location input, for the fallback in section 5.2. `MapboxDriveMap` does not use a Mapbox location provider, so injecting into Mapbox's own location source would have no effect on it. `[source]`
- Offer a "phone position only" mode that clears bit 7 and feeds the `CLLocation` at 1 Hz, to exercise the fallback and the switch between the two.

### 4.3 In-App Debug Tuning HUD (`#if DEBUG`)

Expose controls on the iPhone UI while the Xcode CarPlay Simulator renders the map:

- **Playback:** play/pause, scrubber, `0.5x` / `1x` / `2x` speed, A-B loop on a corner or cut-in.
- **Sliders:** every value in the section 5.4 table.
- **Anchor:** display pose with the lane offset, with the GPS offset, with neither, and phone position only. Show the lane, the lane count, **which source the count came from** (Mapbox lane lines, SDK, route, road ahead, comma) and what the other source says.
- **Lane count source:** Mapbox then comma, or comma only.
- **Road:** lane detail, painted, plain or satellite, with which one is showing, the road's height, and the distance from openpilot's lane lines to Mapbox's.
- **Check mode:** step through a list of moments, hold each for 8 s, and end with a table of what was found. The browser demo has one.
- **BLE impairment simulator:** 40 to 120 ms latency jitter, 10% random packet loss, and a 600 ms dropout button.

## 5. Part 3: `ervteng/starpilot-galaxy-ios` Fork (branch off `ios-companion-testing`)

**Before starting:** `carplay-maps` and `carplay-driving-task` are entitlements Apple grants to a developer account, and the project is signed to the upstream author's team. A fork signed with another account runs in the CarPlay Simulator but not in a car until Apple grants that account the entitlements, or the work ships in the upstream author's build. The app's `CARPLAY-PILOT.md` says the same of the driving-task entitlement. Settle this before Milestone 4.

### 5.1 File-by-File Changes

| File | Action | Details |
| :--- | :--- | :--- |
| `GalaxyBluetooth/CarPlaySceneDelegate.swift` | Modify | Add a persistent **Drive Map** row to `refreshNavigationMenu()` that calls `openNavigation()` in free-drive mode. Today the map row needs `nav.destination != nil && nav.navigating`. In free-drive, `refreshNavigation()` must not show its "Trip ended" button, which it does whenever `!nav.navigating`. `openNavigation()` also needs `navigationEnabled`. |
| `GalaxyBluetooth/CarPlayDashboard.swift` | Modify | `CompanionCarPlayMap` builds `CarDisplayMapOptions` and hosts `MapboxDriveMap`. Pass the free-drive and ADAS flags through here. It falls back to MapKit when Mapbox is not in use; hide the overlay toggle there. |
| `GalaxyBluetooth/Wire.swift` | Modify | Add `static let adasService = "bd491001-..."`, `adasNotify = "bd491002-..."` and `adasFallbackNotify = "bd490007-..."` as strings, matching the existing constants. |
| `GalaxyBluetooth/BluetoothTransport.swift` | Modify | See section 5.5. |
| `GalaxyBluetooth/Navigation/ADASTelemetry.swift` | New | Open the `SPAE` envelope, decode `SPAD` v1, keep the latest frame, estimate packet age, match cars, smooth, and produce geometry in metres relative to the display pose. No UIKit or Mapbox imports, so it can be unit tested. |
| `GalaxyBluetooth/Navigation/LaneChooser.swift` | New | Picks the lane from the evidence in the packet and a lane count (section 5.2). No UIKit or Mapbox imports. |
| `GalaxyBluetooth/Navigation/MapboxLanes.swift` | New | Gets the lane count and road line from Mapbox, and keeps to the request limits (section 5.2). |
| `GalaxyBluetooth/Navigation/ADASRoadSurface.swift` | New | Turns the road line, lane count and lane width into the painted road (section 5.3). No UIKit or Mapbox imports. |
| `GalaxyBluetooth/Navigation/NavigationModel.swift` | Modify | `decodeMapboxRoutes` already reads each step's `intersections`. Also decode `lanes` there, and keep each intersection's place along the route. |
| `GalaxyBluetooth/Navigation/ADASReplayPlayer.swift` | New (`#if DEBUG`) | Section 4.2. |
| `GalaxyBluetooth/Navigation/MapboxDriveView.swift` | Modify | In `MapboxDriveMap`: free-drive mode, display pose, camera, and the overlay layers (sections 5.2 to 5.4). `driving` is `navigation.navigating` today, and it selects the 68° pitch and close zoom; without it the camera uses 48° and zoom 16.8. Add a separate `freeDrive` flag for the camera and keep `commaTrip` tied to `navigating`. |

### 5.2 Display Pose

**What the app does today `[source]`.** The CarPlay marker is not map-matched by Mapbox. `carPlayLocation()` returns the phone's GPS fix (or the comma's position), and `aligned()` snaps it to the **selected route line** if it is within 20 m. With no route there is no snapping. The camera then animates linearly to each new fix over the time between fixes, so with 1 Hz fixes the map runs about one second behind the car: roughly 100 ft at 67 mph. On a curve, a path drawn from that late position will not follow the road.

**Build one `DrivePose { coordinate, bearing }`, evaluated every rendered frame:**

1. **Choose the source.** Use the comma's position while the last packet is at most 1.5 s old and has flag bit 7. Otherwise use the phone's fix from `carPlayLocation()`. Also use the phone if both are fresh, the phone claims 15 m or better, and they stay more than 30 m apart for 2 s. These are the limits the app already uses. When the source changes, blend over about 1 s; jump if they are more than 30 m apart. `[untested]`
2. **Steady it, predict it and snap.** `PoseFilter` keeps only the car's position and bearing at the last packet, so an old bad fix fades out by itself. `[drive]` `[sim]`
   - **Carry forward** from packet to packet with speed and turn rate. This does the short-term work, so GPS jitter does not reach the screen.
   - **Let GPS correct it slowly:** bearing with a time constant of 2 s, only above 2.5 m/s; position with 3 s. Without a turn rate, use 0.3 s for the bearing. After turning faster than 0.1 rad/s, start again at 0.3 s and grow back to 2 s, because the turn sensor alone left the bearing about 2 to 4° short after the real turn. `[drive]`
   - **When stopped** (under 0.3 m/s), hold position and bearing still.
   - **Ignore jumps:** a fix more than 3 m from the prediction, or a heading more than 20 degrees off, has to last 1 s before it counts. Then glide to it, or jump if it is over 30 m.
   - **For each rendered frame,** predict from the last packet to now, for at most 1.5 s, and blend out the small step each packet brings over 0.12 s, or 0.4 s if it is over 1 m. For the comma's fix, the age is the packet age from section 5.4.
   - **In a turn,** the comma sits about 1.8 m ahead of the back axle, so it also moves sideways at the turn rate times 1.8 m. Add that to the position, and take `atan(turn rate * 1.8 / speed)` off the GPS bearing before using it. GPS bearing lags in a tight turn, so above 0.1 rad/s trust the turn rate alone. The 1.8 m is typical, not measured on this car. `[drive]` `[untested]`
   - A phone fix goes through the same filter, with its own speed and no turn rate.
   - Then pass the result through the existing `aligned()`.
3. **Move into the lane.** `lane_off` is how far right of the mapped line the car should be, from the lane (below).
   - **With Mapbox's own lane lines beside the car** (section 5.3): the target is the middle of the drawn lane plus `lane_c`, measured from those lines. They give the count too. Across a junction, carry the last lanes straight on for 40 m. If the lane is not known, only keep the car inside our lanes. When lanes appear or end, carry the lane over by where the car already is on the drawn road, unless the evidence argues against it by more than 3. Right after a corner, move at up to 3 m/s while the car is outside its lanes.
   - **Else, with a road line from Mapbox** (the selected route, or the road ahead below) within 20 m: snap to it, then shift right by `lane_off`. If the lane is not known, use the sideways distance from the snapped point to the unsnapped one, low-passed over about 3 s.
   - **Without one:** shift the steadied position by `lane_off` minus its own distance from the mapped line, which is `way_off` plus how far the filter sits to the right of the raw fix. Leaving out that second part would let GPS drift through. If the map match drops out, or a new lane count is not yet trusted, keep the last shift for up to 10 s. The real drive has such gaps, and dropping the shift there made the car slide sideways. `[drive]` With no lane, do not shift. If the lane and GPS disagree by more than 4 m, the lane, the side or the map line is wrong: treat it as no data. `[drive]`
   - **Through a street corner** the shift belongs to the ground, not to the car. Turn it with the car's bearing, so what was sideways on the old road becomes along the new one, and learn nothing new until the corner ends. Then fade the part along the road at up to 1.5 m/s. Keeping the old sideways shift put the car up to 4.5 m left of the ramp's centre, off the road, for about 3 s. `[drive]`
   - **Before the lane is known, but with a lane count,** the car must still be in one of our lanes. Shift it just far enough to be in the nearest one. On a one-way road with no line from Mapbox, use the side that fits the lane evidence so far, and do nothing when both fit equally. `[drive]`
   - **On a one-way road** `way_off` has no side. Follow both possibilities, and use the one whose GPS error stays smaller and steadier. Let a possibility change side only within 0.6 m of the line. When the two are too close to call, keep the last shift. This can still pick the wrong side: in 30 simulated highways with GPS up to 3 m off, the car was over 1.2 m out for 6% of the time, and 2.6 m at worst against 2.7 m for GPS alone. A road line from Mapbox avoids the guess. `[sim]`

   Clamp a lane offset to half the road's lanes times 3.7 m and any other to ±8 m. Average the shift over 0.7 s, ease it over 0.4 s, and never move it faster than 1.5 m/s, or 0.7 m/s when the lane is lost, so the car slides rather than jumps.
4. **Bearing.** Use the filter's bearing for the camera and the overlay. The app's 0.5 s smoothing is too slow for the overlay: at 67 mph on a 300 m radius curve it lags by about 3 degrees, which puts the far end of a 75 m path about 4 m off.

Set the camera from this pose every frame in ADAS mode, and draw the marker and overlays from the same value. Leave the existing 1 Hz camera animation in place when overlays are off.

**What the filter gains.** The first version pulled position to each fix over 0.3 s and bearing over 0.15 s. Both versions ran in the browser emulator on the same packets. Wobble is what is left after removing slower movement, and the real drive has no true position to compare with, so its reference is a fit made afterwards.

| | Before | With the filter |
| :--- | :--- | :--- |
| Bearing wobble, real drive | 0.32° (42 cm at the end of a 75 m path) | 0.04° (6 cm) |
| Sideways wobble, real drive | 9.7 cm, up to 42 cm | 2.2 cm, up to 9 cm |
| Movement while stopped | 21 cm | 2 cm |
| Lag along the road, real drive | 9 ms | 22 ms |
| Lag in bends, simulated highway | 127 ms | 10 ms |
| A 15 m GPS jump lasting 0.6 s | Moved the car 13 m | Moved it 4 cm |
| Three bad headings in a row | Turned the car 81° | Not visible |

Those figures are for the first minute. The next two minutes confirmed them with nothing changed: 0.03° and 1 to 3 cm of wobble, and 2 cm of movement in 67 s stopped. They also gave the first real turn, 85° at 13 mph, where the filter ran up to 1.2 m wide of GPS. With the turn rules above that is 0.6 m. `[drive]`

The time constants were chosen on these drives. `[drive]` `[sim]` A real bend at highway speed is still `[untested]`. After a real, lasting GPS change the car takes a few seconds to settle, and after a 2 s gap in packets it was up to 4 m out for about 2 s.

**Lane count: Mapbox first, then the comma.** Where Mapbox's lane lines can be read (section 5.3), count those and skip this table. Otherwise try these in turn:

| Source | What it gives | Cost | State |
| :--- | :--- | :--- | :--- |
| 1. The selected route's `intersections[].lanes` | One entry per lane in our direction, before some intersections, and the road's line | None. The app already makes this request with `steps=true` and discards `lanes` `[source]` | On |
| 2. Navigation SDK road graph, with no route: `electronicHorizon()`, then `roadMatching.roadGraph.edgeMetadata(edgeIdentifier:)?.laneCount` and `edgeShape(edgeIdentifier:)` | "The number of parallel traffic lanes along the edge", `directionality`, and the line of the road. The count is optional, so it can be missing | One free-drive trip, billed again each hour | **On**, inside the free amount. The app already includes this SDK and uses it for routes on the phone. It needs `electronicHorizonConfig` in `CoreConfig` and a trip session, which the CarPlay map does not start today. `[source]` |
| 3. The road ahead by Directions, only if source 2 gives no line | The same `lanes` as source 1, plus the line Mapbox draws | One Directions request each | On as the backup |
| 4. The comma's `map_lanes` and `map_way` | OpenStreetMap's count for the whole road | None | Always there as the fallback |

**What the app already uses from Mapbox `[source]`:** the Maps SDK with the Standard style and the `mapbox-traffic-v1` tiles, Directions with full GeoJSON geometry (`NavigationModel.swift`), the Navigation SDK for routes on the phone (`MapboxNavigator.swift`), and offline tile areas. The comma makes its own Directions requests. Sources 1 to 3 add no new Mapbox product. Map Matching would also give the road's line, but not lane counts, and is not needed.

The browser demo uses only source 3, because the Navigation SDK does not run in a browser. So the demo shows that a line and lanes can come from Mapbox, not how well source 2 works.

**Staying inside the free amounts.** Prices are from Mapbox's pricing page in late December 2026.

| Product | Free each month | Use per hour of driving | Past the free amount |
| :--- | :--- | :--- | :--- |
| Navigation SDK trips | 1,000 trips and 100 users | 1 trip | $0.08 a trip, $0.30 a user |
| Directions | 100,000 requests | Up to about 280, only if source 2 gives no line | $2 per 1,000 |
| Maps SDK | 25,000 users | None extra | $4 per 1,000 users |

- Count both on the phone. Stop at 300 Directions requests an hour or 20,000 a month, and at 500 trips a month, then use the comma's map until the month ends. Mapbox bills the token's account, so anything else using that token counts there too and is not seen by this limit.
- **Do not store answers.** Mapbox's Product Terms (October 2026, section 2.10.1) bar caching or storing results from its navigation APIs. Keep only the answer in use, in memory. Never write one to disk or into a `.spadlog`. In replay, ask at the same moments as in a live drive, and not again when scrubbing back within one session.

- **What each count means.** Sources 1 and 3 count lanes in the direction of travel, left to right. The SDK's edges are directed, so its count is probably per direction too, but Mapbox does not say. `[untested]` Check it in Milestone 2 on a two-way road with uneven lanes. For the comma: use the direction count if given, else all lanes on a one-way road, else half. An odd count can have its extra lane on either side, so try both splits and let the evidence choose. `[drive]`
- **Whole road.** `lane_off` also needs the total. With a Mapbox count on a two-way road, use the comma's total if it is larger than the count, else twice the count.
- **Where sources 1 and 3 apply.** Only from the previous intersection to the one that lists lanes, and at most the last 100 m. Elsewhere they say nothing, and the comma's count is used. Mapbox does not document how many intersections have them. `[untested]`
- **Asking about the road ahead.** Aim 20 s of driving ahead, 250 m at least. Ask again when under a third of the line is left, the heading has turned by more than 35°, or the car has been off the line for 5 s. Pass `bearings` for both ends. Reject an answer that starts more than 20 m or 45° away, or is more than 1.6 times the straight distance. On a curve the point ahead can miss the road; then there is simply no answer. `[untested]`
- **What Mapbox does not offer.** Mapbox Streets tiles have a lane count only in Japan, and the Standard style documents none. Its lane detail tiles hold the lines themselves (section 5.3). `[source]`

**Picking the lane (`LaneChooser.swift`).** On each packet, with `n` lanes in our direction and `total` on the road:

- Score lane `i`, counted from 0 at the left, as `ev_left[i] + ev_right[n - 1 - i]`, for every possible `n`. Lower is better. Turn scores into probabilities with `exp(-score)`.
- Accept the first lane after 0.5 s above 93%. Switch only after 1.5 s above 93%. If `lane_steps` changes by less than 32, move the lane by that much at once. A bigger change means another road: forget the lane, the count and the shift.
- `lane_off = (total / 2 - n + i + 0.5) * lane_w + lane_c`. For left-hand traffic, negate the first part.
- **Counts disagree:** Mapbox wins, unless the evidence argues against every lane in its count (best score over 3) while the comma's count fits (best score under 1). For example, Mapbox says one lane while a car drives beside you in another. This exception is a safety check on that order, and the HUD shows when it applies.
- **The source or count changes:** wait until the new count has lasted 1 s. If the lane still exists in it and scores within 1 of the best, keep it. Otherwise hold the car where it is until the evidence settles on a lane in the new count, for up to 5 s, then fall back to GPS.
- **A count drops out:** use the other source under the same rule. If neither has one, keep the last road for 3 s.
- **Turn lanes** are part of the counts from every source. The rules above cover them: the evidence is against lanes on each side, so a new lane on the left does not move a car that is known to be rightmost.

In a browser test with made-up Mapbox answers on the real drive, the same count from Mapbox changed the source and not the car's place, wrong counts of one and three lanes were ruled out by radar, and the car never moved sideways faster than 1.5 m/s. The real service's lane counts have not been seen yet. `[drive]` `[untested]`

**What the comma's position gains `[drive]`.** In the real log it arrived 9.8 times a second, with no gap over 0.2 s. It claimed 0.6 m accuracy and wandered less than 0.2 m while stopped. Predicting from each fix with wheel speed, and comparing with where the later fix landed:

| Gap covered | Typical error | 95% within |
| :--- | :--- | :--- |
| 0.1 s, the comma's rate | 0.03 m | 0.15 m |
| 1 s, a phone's usual rate | 0.2 m | 0.9 m |
| 1 s without predicting, as the app does today | 4.7 m | 9.2 m |

So prediction does most of the work, and the comma's faster fix removes most of what is left. That matters more on a fast curve: holding the last heading for 1 s at 67 mph on a 300 m radius drifts 1.5 m sideways, against about 2 cm for 0.1 s. This was calculated, not measured.

These errors show that the fixes agree with each other, not that they are in the right place. The 0.6 m is the receiver's own claim, and StarPilot's GPS code warns that a receiver without assistance data can be tens of metres off while claiming far better. A comma without a u-blox receiver reports about once a second. The phone's real rate and accuracy have not been measured. `[source]` `[untested]`

**How far to trust the offset.** Three methods agree that the car was right of the mapped line in the first minute, and disagree on how far: `[drive]`

| Method | Distance to the right |
| :--- | :--- |
| Model's road edges | 1.1 m (4 ft) |
| GPS and the map | 3.0 m (10 ft), from 0 to 4.4 m |
| Lane | 4.8 m (16 ft) |

On the five-lane part the lane says 3.5 m and GPS 4.5 m, so the gap there is 1 m the other way. The lane is the default because it is the only one that lands in a lane. The driver confirmed it at one place, the light on the five-lane part. The rest waits for Milestone 4.

### 5.3 Layers

**Which road to show.** Three choices, in this order. The debug HUD can force any of them and always says which one is showing.

1. **Mapbox lane detail** where it exists: full-width surfaces, lane lines, arrows and raised roads, drawn by the Standard style itself.
2. **The painted road** (below) where there is no lane detail, or while the app is on an older Maps SDK.
3. **The plain map** only if painting fails.

**Mapbox lane detail.** `[source]`

- **Turn it on** with the `basemap` setting `showHdRoads: true`. It is off by default, starts at zoom 16, and is documented for the Maps SDK from 11.30.1 and GL JS from 3.30. The iOS SDK has it as a named option from 11.33. `colorHdRoads` sets its colour.
- **Coverage** is 71 cities and major highways, with no public list. The streets of the test drive have it: three lanes our way at the light, a right turn allowed from the middle one, and two lanes on the ramp. That agrees with the comma's five lanes in total, its two on the ramp, and the lane the driver confirmed. `[viewer]`
- **The upgrade is possible. Revisions 8 to 10 said it was blocked, and that was a mistake.** Mapbox dropped the "v" from its newer Navigation SDK tags, so a sorted list ended at `v3.27.3` and hid the rest. Navigation SDK 3.37.1 takes exactly Maps SDK 11.37.1, which has lane detail and still supports iOS 14 and up. `[source]` Upgrade both together, since they share native libraries. The app's branch `adas-lane-detail` does this. Not built in Xcode yet. `[untested]`
- **What the upgrade may break,** from the changelogs: Maps SDK 11.32 reports a partly loaded offline region as a failure instead of a success, which affects the app's offline areas. Newer versions drop CocoaPods, which this app does not use. Test routes, offline areas and the CarPlay map before and after.
- **Cost:** no separate price for lane detail was found. Check again before the upgrade.

**Lining up with the drawn lanes.** With lane lines on screen, a car half a lane out is obvious. In a browser the lines can be read from the tiles already loaded, at no extra request. The layer names below are **not documented**. They come from sample tiles in Mapbox's public `mapbox-gl-js` repository, so treat every read as something that can fail.

| Layer | Used for |
| :--- | :--- |
| `hd_road_line` | `class` is `lanes`, `edge`, `road_island` and others. `color` tells yellow from white, `line_type` solid from dashed |
| `hd_road_polygon` | The road surface. `road_island`, `hatched_area` and `parking_area` are not lanes |
| `hd_road_elevation` | Height along raised roads, matched to surfaces by `3d_elevation_id`. `height` is in 1/10,000 m |
| `hd_road_coverage` | Where lane detail exists |

- **Find the lanes:** cut straight across the road at the car. Keep lines within 32° of its bearing, and count two lines under 1 m apart as one. A gap of 2.2 to 7 m over road surface is a lane. Measure one wider than 4.6 m from its inner line, because parking or a shoulder is on the outside.
- **Shoulders:** a gap between a solid white line and the road's edge can be a turn lane or a shoulder. Count it if the comma's count for our direction agrees, leave it out if the count without it agrees, and with no count treat it as a lane only above 3.2 m. Counting the ramp's shoulder as a third lane made the lane source flip on the real map, and the car slid onto the dashed line. `[drive]`
- **Keep it steady:** another number of lanes has to last 0.5 s, except in the 8 s after a corner. When the lines stop, or do not fit the lane, GPS is still off by about as much as when they last fitted: keep that shift for up to 10 s, then use the count.
- **Find our side:** a row of lanes ends at a yellow line, an edge or an island. Our row never has yellow on its outer side. Take the closest such row, within 5 m. Where no line is yellow, as in most of Europe, a two-way road reads as one row, so use the comma's direction count to pick our part. The browser demo does not do that last step yet. `[untested]`
- **Checked on Mapbox's sample tiles** from places in the US, Germany and Japan: typical lanes came out 3.2 to 3.8 m wide. `[source]` On made-up tiles along the real drive, openpilot's lane lines landed within 0.5 m of the drawn ones on straight road and the ramp, and up to 1 m off in the turn, and the car climbed a raised ramp. `[sim]` The real tiles for the drive have not been read yet. `[untested]`
- **Heights.** Raise the car, path, lane lines and other cars to the road, each at its own distance ahead, and lift the camera with the car. Ramps and highways run above other roads, so pick the surface with care:
  - A curve's points (`elevation_idx`) start again at 0 in every tile. Join points only within one tile's piece. A road with `fixed_height` repeats it in every tile. Getting these two wrong dropped the car to the street under the highway, seen by the driver on the real map. In Mapbox's sample tiles, 378 curves crossed a tile border and most had one or the other. `[drive]` `[source]`
  - Use a surface only inside its own tile. A surface with an ID but no heights yet is unknown, not at ground level.
  - Follow the last 400 m driven, every 3 m, and keep each height that could be true with a cost: 5 per metre climbed or dropped beyond a 12% grade, 0.3 per metre driven with no road at that height. Choose the cheapest. Missing road costs nothing, and the height holds. Work it out again when tiles arrive late or playback jumps.
  - Take lane lines and surfaces only within 2.5 m of that height, so a road above or below does not add lanes.
  - `tools/heights.mjs` in the emulator passes 13 cases with made-up roads: tile borders, a ramp onto a highway over a street, missing road, late tiles, bridges overhead, drifting off the edge and jumps. `[sim]` The driver checked the fix on the real Mapbox map in a browser, and it works. `[drive]` On iOS it is `[untested]`.
- **Lane lines:** fade openpilot's own white lines out where Mapbox already draws the lane, so there is one set. Keep the distance between the two sets in the HUD.
- **On iOS** this is open. The app's branch `adas-lane-detail` does the second of these. `querySourceFeatures` may not reach the sources inside the Standard style. If it does not, try adding the same tile source to the map with a hidden layer and query that. If neither works, show the lane detail and place the car from the count. For heights, the SDK can lift shapes itself: layers have an elevation reference (`hd-road-markup`) that follows the road named by a feature's `3d_elevation_id`. That still needs the right ID, so it depends on the same reading. Without it, keep the overlay on the ground and use the painted road wherever lane detail shows a raised road, or the car ends up underneath. Check in Milestone 2, and ask Mapbox whether reading these layers is allowed and stable. `[untested]`

**Satellite.** `mapbox://styles/mapbox/standard-satellite` also shows the real road width, and the app already offers it. It is a daytime photo with real cars in it, so keep it as an extra look, not the default. Hide its drawn roads with `showRoadsAndTransit: false`.

**Paint the current road at its real width.** Confirmed on the real Mapbox Standard map in a browser, with lane detail off: at this zoom it drew a four-lane street about 5 m wide, a third of its real 14.8 m, so a car in the right place sat beside the road. Not checked on iOS yet, but the style is the same. The plain road has no width setting. `[drive]` `[source]`

Two fixes were tried on a stand-in map that draws roads as narrow:

- **Squeezing the sideways offset** to fit the drawn road put the car on it, but the lane lines still ran off the edge and cars in the next lane sat on the far side. Rejected.
- **Painting the road over Mapbox's** keeps the car, lanes and other cars in real metres. Chosen.

How to paint it (`ADASRoadSurface.swift`):

- **Shape:** a `FillLayer` polygon in slot `.middle`, above Mapbox's roads and below 3D buildings and labels. The app already draws its route line in that slot. `[source]`
- **Line:** the road line from Mapbox (sources 1 to 3 in section 5.2), carried straight back as far as the car itself came that way, and cut where it turns a corner. Without one, the car's own last 60 m and the path ahead, moved over by the car's distance from the mapped line.
- **Width:** `total * lane_w`, plus 0.6 m each side. When at least two radar cars stand still beside the outer lane while we drive past, they are parked: widen that side by up to 3.7 m to hold them. The real drive has such a row early on. `[drive]`
- **Ends:** narrow to under 2 m over the last 18 m ahead and 15 m behind, so that the end lies hidden on Mapbox's own road. Do not fade: on a phone the see-through pieces showed as steps. Fade only where there is no mapped line at all. Ease a change of width over about a second, but start another road at its own width. In a tight bend keep the inner edge short of the bend's middle, or the shape folds over itself. `[drive]`
- **Never let the car leave it.** With no lane count, reach from the road line to the far side of the car's lane, on that side only. Also paint the car's own lane along its track and path, which covers street corners and the moment before the next road's line arrives. Add the lanes beside it, up to three each way, that other cars going our way or waiting have used for 0.8 s or more in the last 5 s. That covers ramps and turn lanes the map does not have. On the logged drive it cut the cars drawn beside the paint from 9% to 2%. `[drive]`
- **Lane marks:** thin and pale, at the lane boundaries the count gives, solid between the two directions once the split is known. Shift them so that they meet the edges of the lane openpilot sees, and leave out the ones that openpilot's own lines already show ahead of the car. Leave them out within 9 m of an intersection and wherever there is no count.
- **After a corner,** keep the last two roads painted until they are behind the car.
- **Colour:** set the style's `colorRoads`, `colorTrunks` and `colorMotorways` to the fill's colour, so the same light falls on both. Give the fill an emissive strength equal to `roadsBrightness`, because Mapbox's roads glow by that much at dusk and at night. Without it the paint was much darker than the roads around it on the real map. Worked out from the colours in that screenshot, not yet seen again. `[drive]` `[untested]`
- It is fixed to the ground, so update the source only when the road, its width or the car's lane changes, not every frame.

**Look.** The night preset looked flat and nearly black at this zoom. Default to `dusk` in the evening and at night in ADAS mode, with the user's own choice kept. `[untested]` Newer versions of the style add `show3dFacades` and building colours (Maps SDK 11.17). `[source]`


- **Ground shapes are polygons in metres.** Draw the path ribbon and lane lines as `FillLayer` polygons built from the smoothed points, not as `LineLayer`. Line widths are screen points by default, and the metre unit is still experimental in 11.16.0. `[source]`
- **Sources:** `adas-path-source`, `adas-lanes-source`, `adas-leads-source`. Update them with `mapboxMap.updateGeoJSONSource(withId:geoJSON:)` through `MapReader`. Do not rebuild the SwiftUI map content every frame.
- **Slots:** path and lanes in `.middle`, which is above roads and below 3D buildings. Cars above that, with distance labels in `.top`.
- **Cars:** `ModelLayer` with two bundled models, `fastback.glb` for the driver's own car and `sedan.glb` for every other car, plus `fastback_brake.glb`, the same fastback with its brake lights on. They are original designs made in code (metres, y up, nose toward -z), with no brand, badge or logo. `ModelLayer` needs `@_spi(Experimental) import MapboxMaps` in 11.16.0. `[source]` Fall back to a `SymbolLayer` if it does not hold frame rate.
- **Check first in Milestone 2** that GeoJSON updates keep up with the camera. The emulator drew the overlay in the same pass as the map; GeoJSON sources update asynchronously and may trail by a frame or more. If they visibly slide, use a Metal `CustomLayer`. `[untested]`
- **Frame rate** is the CarPlay screen's own maximum, capped at 60. Some screens run at 30.

### 5.4 Rendering Rules and Starting Values

Smoothing alphas are per 1/60 s. Convert them for the real frame time with `1 - (1 - alpha)^(dt * 60)`.

| Setting | Start | Range | Basis |
| :--- | :--- | :--- | :--- |
| Camera closeness over the app's own zoom | +2.1 levels | -1 to 3 | `[sim]` |
| Camera pitch | 70° | 65 to 78° | `[sim]` |
| Car position on screen | centred, 80% down | | `[sim]` |
| Path width / taper toward the far end | 1.7 m / 35% | 0.6 to 3 m / 0 to 90% | `[sim]` |
| Sideways smoothing alpha | 0.20 | 0.03 to 1 | `[drive]` `[sim]` |
| Distance smoothing alpha | 0.28 | 0.03 to 1 | `[drive]` `[sim]` |
| Lane probability: show above / hide below | 0.50 / 0.35 | 0 to 0.95 | `[drive]` |
| Lane-line reset jump | 1.4 m | | `[sim]` |
| Car matching window | 3.2 m ahead, 1.3 m sideways | | `[drive]` |
| Time to contact, amber / red | 5.5 s / 3.0 s | | `[sim]` |
| Braking needed, amber / red | 0.8 / 2.0 m/s² | | `[drive]` `[sim]` |
| Stale: warnings off / fade starts / gone | 500 / 750 / 1250 ms | | `[sim]` |

**Camera and marker.** At the app's own zoom on a small (800 x 480) CarPlay screen, 75 m of path takes up about 10% of the screen height on the highway, and the location arrow and distance label cover most of it. `[sim]` In ADAS mode, move the camera in and replace the arrow with the car model at the display pose. Apply the closeness as its own value: the user's zoom setting stops at +2.

**Car models.**

- The driver's own car is the fastback in white. Leads and radar cars are the sedan, in the lead, nearby and warning colours below. Do not try to show a car's type: nothing in the comma's data gives one.
- **Brake lights, own car only.** While `map_way` bit 7 is set and the data is fresh, swap to the braking look: the whole rear bar, the lenses and the light in the rear window, with a faint red glow on the road behind. Switch at once, with no fade. Other cars keep plain lights, because nothing says when they brake.
- Keep the light bar readable when the car is small. From far away it is thinner than a pixel and turns pale pink, so count red as 2.4 times its share of a pixel. `[sim]` At night, add a little light of its own to the white paint, or it turns gray-blue.
- A half-faded car must not show its far side and wheels through its body: write its depth first, then its colour. `[sim]`
- Six cars do not need the full models. In the browser the sedan is cut to about 2,100 triangles and the fastback to 10,900. In a software renderer, texture filtering (anisotropy) cost more than triangles, and 2 looked as good as 8. `[sim]` Measure on the phone. `[untested]`

**Packet age.** The two clocks are unrelated, so estimate age on the phone. Keep the smallest `arrival - timestamp_ms` seen over the last 30 s, and use `age = (now - timestamp_ms) - smallest + base`. `base` is the best-case delay from camera to phone. Start at 80 ms: 55 ms from camera to `modelV2` `[drive]` plus a guess for the rest `[untested]`. Move path, lane lines and cars into the car's frame at the time being drawn: with `dx = v_ego * age` (age capped at 500 ms) and `a = turn_rate * age`, a point `x` ahead and `y` to the left becomes `x - dx`, `y + a * (x - dx) + a * dx / 2`. Cars also move by `v_rel * age`. Use the same `a` that the display pose turned by. Do not work the rotation out from the path's slope: its points are 5 m apart, too coarse in a tight turn, and that error bent the drawn path about 8 m too far left at 40 m in the real turn. With this rule it is 1.3 m there, and 1.6 m just after the turn, down from 2.5 m. `[drive]` When smoothing from frame to frame, turn the old points by the change of bearing first. The path, lanes and position are measured from the comma, but `d_rel` starts at the front bumper, so add 1.52 m (`RADAR_TO_CAMERA` in `radard.py`) before drawing a car. `[source]`

**Path.**

- End it at `min(75 m, path_len_cm - v_ego * age)`. Fade it in between 2.5 and 5.5 m of length, so it disappears when stopped instead of running through the car ahead. `[drive]`
- Start it just ahead of the car model's nose.
- Colour, first match wins: amber when a blinker is on; cyan to green when `steering` is set; pale cyan when `engaged` but not `steering`, or when the driver steers (`map_way` bit 6); gray otherwise. `engaged` stayed on for the whole real drive while `latActive` was off for half of it: it is off at a standstill on cars that cannot steer when stopped. `[drive]` `[source]`

- **It shows what openpilot plans, not where the car will go.** In the real turn the driver steered by hand from 2:25 to 2:30 (`steeringPressed`, state `overriding`), while openpilot still planned to go straight on at 2:26, 25 m away from where the car went at 40 m ahead. Never bend or clip the path to fit the road. Show "You steer" while bit 6 is set. `engaged` stays on during an override. `[drive]`

**Lane lines.** Smooth each probability (alpha 0.12) before comparing it, then show and hide at the two thresholds above. A plain 0.5 cutoff on raw values switched the lines 212 times in the real three minutes; this switches them 26 times. `[drive]` If a line's offset at `x = 0` jumps by more than 1.4 m, the model has renumbered its lines, as it does halfway through a lane change: reset the smoothing and fade the line back in, rather than letting it slide across the lane. `[sim]`

**Cars: one marker per car.** Track IDs are hints, not identities. As a car merged on the real drive, the lead's ID changed six times in about half a second, partly because the camera saw it before the radar did. `[drive]`

1. Match by `id` if the car is within 6 m of where that ID was. Never match on `255`.
2. Otherwise match any unclaimed car inside the matching window, and keep its marker and smoothing.
3. Otherwise add a new marker, fading in over 200 ms. Fade out unseen cars over 300 ms.
4. If a car ends up within 2.5 m and 1.2 m of one already matched in this frame, drop it.
5. Ease between "nearby" and "lead" styling. Only the lead gets a distance label.

**Warning tint, leads only.** Use time to contact, `d_rel / -v_rel`: red under 3.0 s, amber under 5.5 s, both only when closing faster than 1 m/s. Time alone is not enough: an ordinary stop at a light turned the lead red. `[drive]` So also work out the braking needed to stop closing 2 m short of the car, `v_rel² / (2 * (d_rel - 2))`. Red needs over 2 m/s². Amber needs over 0.8 m/s², or a gap under 0.8 s at more than 5 m/s. With that, nothing lit up in the real three minutes, which held no hard braking, and the hard slow-down on the simulated highway still did. The first plan's `v_rel < -2 m/s` rule was on for 4.8 s of the highway scene, and for 3.1 s of that the car was more than 5 s away. `[sim]` This is a visual cue and must never be described as a collision warning.

**Stale data.** Drop warning tint at 500 ms. Hold the rest until 750 ms, then fade over 500 ms. Fade back in over 150 ms. With the first plan's fade starting at 500 ms, a 600 ms dropout made the overlay almost vanish and return. With these values the same dropout does not show, and it dims to 83% at worst with latency jitter added. `[sim]` The cost is that geometry can be on screen up to 1.25 s after the last packet.

### 5.5 Bluetooth Changes

`BluetoothTransport.swift` treats most surprises as a failed connection, so ADAS traffic must be separated first. `[source]`

- Request both services in `discoverServices`. A missing `adasService` is normal, not an error: the worker runs only onroad.
- `didModifyServices` **already exists**. It ignores changes to other services, and drops the whole connection when `Wire.service` is invalidated. Extend it: if `adasService` was invalidated, or appears after a change, rediscover only that service and leave the bridge session alone.
- In `didDiscoverServices` and `didDiscoverCharacteristicsFor`, separate the first connection from a later ADAS rediscovery. Today both always restart the bridge handshake: they reassign `rx`/`tx`, read a new challenge and fail the connection if the bridge characteristics are missing. A rediscovery on a verified connection must touch only the ADAS service.
- In `didUpdateValueFor`, handle the ADAS UUIDs **before** the general error check, which calls `failConnection`. `didUpdateNotificationStateFor` ignores everything but `Wire.notify`, so add the ADAS branch ahead of its guard. An ADAS error must never disconnect the bridge.
- Pass ADAS bytes straight to `ADASTelemetry` without touching `active: Pending?`. The central manager delivers on the main queue, so keep the handler to a length check and a copy, and decrypt and decode off the main thread.
- Hand `ADASTelemetry` the connection's pairing key when `completeConnection()` succeeds, and clear it on disconnect or when the pairing is removed.
- If no `Service Changed` arrives when the car goes onroad, rediscover once when the app's own car status first reports onroad, before moving to the System package. `[untested]`

## 6. Execution Milestones & Acceptance Criteria

1. **Milestone 1: Encoder, envelope & `rlog` converter.** Implement `pack_spad.py`, `seal_spad.py` and `tools/rlog_to_spad.py`.
   - The golden `SPAD` packet in section 2.1 and the golden envelope in section 2.4 match byte for byte, and `len == 90 + 10 * N` for `N` = 0 to 6, never above 220.
   - Unit tests cover: the `modelV2` sign flip, duplicate `leadTwo`, track ID `-1`, a track ID that is a multiple of 255, nearest-first order with more than six cars, a stopped car (`path_len_cm` near 0), one-way roads and left-hand traffic for `way_off_cm`, position moved to the camera frame, bit 7 clear when `select_source` picks the phone or nothing, `map_way` bit 7 with the brake light on, off, stale and invalid and with only the pedal pressed, and stale inputs.
   - Lane evidence tests cover: left-hand traffic giving the mirrored answer, a lane change each way, a turn-lane car on the right, a queue at a light on the right, a street corner clearing both lists and adding 64 once, a highway bend not doing so, and no radar (all scores near 0).
   - **Nothing looks ahead:** for each segment, converting the log cut short at several times gives exactly the same bytes up to the cut.
   - Envelope tests cover: any changed byte is rejected; another phone's key opens nothing; two phones open the same data packet; a restart gives a new `S` and `K`; no counter is used twice; adding or forgetting a phone starts a new session, but a last-used rewrite does not; a shared legacy key works; and with a missing, empty, unreadable or invalid pairing file **not one byte is sent**.
   - Three or four real `.spadlog` segments exported, including a highway curve and a lane change, and kept out of the repository.
2. **Milestone 2: iOS free-drive map & simulator tuning.** Implement `ADASTelemetry.swift`, `ADASReplayPlayer.swift`, the display pose, the Drive Map row and the overlay layers.
   - The Swift code passes the same golden packets, and rejects short, wrong-version and `N > 6` packets, bare `SPAD` packets from Bluetooth, repeated or older counters, and retired sessions.
   - `LaneChooser` tests cover: one lane each way, a one-way road, an uneven two-way road, an odd count split either way, a turn onto a road with the same count, Mapbox and the comma agreeing, disagreeing and dropping out mid-road, a count that radar rules out, a turn lane appearing, a count gap under and over 3 s, and no lane before the evidence supports one.
   - **Nothing looks ahead:** playing a `.spadlog` cut short at time T gives exactly the same pose, lane, geometry, fades and filter memory up to T as the full file, for at least eight values of T, with and without late packets, lost packets and recorded Mapbox answers. The browser emulator passed this on both drives, painted road and drawn lane lines included, with 14 cuts in the real one. Also check that the test fails when one line is changed to read the next packet.
   - `PoseFilter` tests cover: a stop of 20 s, pulling away, a 15 m jump of 0.6 s, a lasting 8 m change, bad headings, a 2 s gap, no turn rate, and a gap in the map match, and a tight right turn after which the car stays on the new road. Bearing wobble stays under 0.1° and sideways wobble under 5 cm on the real segment.
   - The HUD shows the lane count's source, and the car does not jump when it changes. On ten real roads, record what each Mapbox source and the comma say, and whether the SDK's count is per direction. The request limits hold, and no answer is written to disk.
   - The car, its lane lines and cars beside it sit on the painted road on a two-way street, a divided road, a one-way road, a ramp and through a street corner, with and without a lane count. The paint matches Mapbox's roads by day, at dusk and at night, and side streets still join it cleanly.
   - Once the Maps SDK allows lane detail: record on ten roads whether it is there and whether its lines can be read. Where they can, the car stays between the drawn lines, within 0.5 m of where openpilot sees them, on a two-way street, a widening road, a ramp and a bridge. Only one set of lane lines shows. Where they cannot, or there is no detail, the painted road takes over without a jump.
   - Heights pass the 13 cases above in Swift. On a real ramp, highway and underpass, the car stays on its own road for the whole drive, also after a jump in playback and on a slow connection.
   - In a tight turn, the drawn path ends within 2 m of openpilot's plan at 40 m, and cars turn with it. "You steer" shows while the driver steers.
   - The own car's light bar lights within one packet of the car's lamp, also when openpilot brakes, and goes dark when data is stale. No other car ever shows brake lights. Check it once against the real lamp, parked.
   - `laneCut` tests cover: a shoulder, a turn lane beside a solid line, double yellow lines, a median, a one-way road, left-hand traffic, a road with only white lines, parking beside the outer lane, a bike lane, a junction with no lines, and two roads crossing at different heights.
   - Overlay, marker and camera move together at the screen's full frame rate, from the comma's position and from a 1 Hz phone fix. Switching between them does not jump unless they are over 30 m apart.
   - On a curve, the path stays on the drawn road. Cars sit at their real distance from the front bumper, not from the comma. With a route, the car sits in the lane the packet names, not on the centre line, on a two-way and a one-way road, and moves across in a lane change without jumping.
   - When stopped behind a car, no path is drawn through it. During the cut-in there is one marker per car and the label does not flicker.
   - In a lane change, lane lines reset instead of sliding. A 600 ms dropout does not blink, and the overlay is gone 1.25 s after the last packet.
   - At the default zoom on a small CarPlay screen, the path and lead car are visible past the car marker.
3. **Milestone 3: ZeroG worker bench test.** Implement `module.json`, `worker_adas_ble.py` and `ble_gatt.py`. Pass `python3 zerog.py test adas-ble-stream`, then install with `mode: "parked"` for the bench and change it back afterwards.
   - `step()` under 2 ms, peak RSS under 96 MiB and CPU under 10% over 10 s, measured on the device. Measure memory first.
   - Clean 15 Hz notifications for 10 minutes alongside normal StarPilot BT traffic, with no bridge disconnects.
   - Restarting `bluetooth.service` brings the stream back.
   - The worker can read the pairing file as its own user. A generic BLE scanner that subscribes sees only `SPAE` packets of 180 and 70 bytes, and the negotiated MTU is at least 183. A paired phone shows the overlay; an unpaired phone, and one forgotten a few seconds earlier, does not.
   - No key, session ID or decrypted packet appears in any log.
   - Record the delay from `timestamp_ms` to arrival, and replace the 80 ms guess.
   - Parked, `modelV2` may not be running. Use a replay on the device or a synthetic frame source, and say which was used.
4. **Milestone 4: Live on-road validation (`mode: "driving"`).** Have a passenger check the screen, or review a recording afterwards.
   - The phone picks up the service when the car goes onroad. Move to the System-package fallback if it does not.
   - BLE stays stable during wireless CarPlay, and the existing StarPilot BT features still work.
   - The comma's position keeps the car on the right road, compared with the phone's, including just after a cold start.
   - A passenger notes the real lane at intervals, on city streets and a highway. Record how often the lane is known, how often it is right, and which count was used. If it is wrong more than 5% of the time it is known, use the GPS position alone until it is fixed.
   - Final tuning of the road offset, smoothing, time-to-contact thresholds and stale timing on real roads, then update their tags in this file.

## 7. Open Risks

| Risk | Why it matters | Settled by |
| :--- | :--- | :--- |
| iOS may not notice the service that appears when the worker starts | Without it there is no stream; the System package must be rebuilt for each StarPilot release | Milestones 3 and 4 |
| The lane may be wrong, or never found on cars without radar | The car would be drawn in the wrong lane, or between lanes | Milestone 4 |
| The app moves up 21 minor versions of both Mapbox SDKs at once | Routes, offline areas or the CarPlay map may behave differently | Milestone 2, on the branch `adas-lane-detail` first |
| Lane detail's layers are undocumented | A Mapbox update could change them, or its terms may not allow reading them | Milestone 2, and ask Mapbox |
| Mapbox may rarely have a lane count, or count differently from what this plan assumes | The comma's count would do most of the work | Milestone 2 |
| The MTU may be under 183 on some phones | No stream at all. Then drop to 4 tracks, which needs 163 | Milestone 3 |
| The painted road may not match Mapbox's in colour, or hide something at a junction | It would look like a patch | Milestone 2 |
| Mapbox's Product Terms (section 1.2.2) appear to ask for a separate licence for apps meant for use in vehicles | It may apply to the app as well as this overlay | Ask Mapbox before sharing the app |
| GeoJSON layers may trail the camera | Overlays would slide on the road; `CustomLayer` is more work | Start of Milestone 2 |
| The comma's GPS may be confidently wrong, for example after a cold start | The whole overlay would sit off the road | Milestone 4 |
| The worker may exceed 96 MiB or 10% CPU | ZeroG stops it | Start of Milestone 3 |
| BLE shares the radio with other links during wireless CarPlay | Older or lost packets | Milestone 4 |
| CarPlay entitlements belong to the upstream author's Apple team | A fork may not run in a car | Before Milestone 4 |

## 8. Open Decisions

Each has a default, so work can start without an answer.

1. **What cyan means.** Default: openpilot is steering (`latActive`). Alternative: openpilot is engaged, even when stopped.
2. **What to do past Mapbox's free amounts.** Default: stop asking and use the comma's map until the month ends.
3. **How to get onto a real CarPlay screen.** Work with the upstream author's build, or request entitlements from Apple. No default.

Settled: position is in the live stream, only paired phones can read it, lane counts come from Mapbox first and the comma second, Mapbox's own products may be used within their free amounts, and the overlay uses nothing it could not have live.

## 9. What Changed From the First Plan

**Car models and brake lights (revision 10)**

| Change | Why |
| :--- | :--- |
| A white fastback for the driver's car, a sedan for the rest | The driver's choice |
| `map_way` bit 7: brake lights on. Same packet size and golden packet | The car reports its own lamp, also when openpilot brakes |
| The road height fix is marked as seen on the real map | The driver checked it |
| Left-hand traffic comes from a saved setting, and ZeroG's tools are not committed | Found while building the plugin |

**From the first look at the real Mapbox map (revision 9)**

| Change | Why |
| :--- | :--- |
| Path, lines and cars turned by the turn rate, not by the path's slope | The path swung about 8 m wide in the real turn |
| Road heights read tile by tile, and the car follows its own road | It dropped under the highway |
| Shoulders are not lanes, and the lane source holds steady | The source flipped on the ramp, and the car slid onto the dashed line |
| A flag for the driver steering | The path shows openpilot's plan, which differed from the drive while the driver had taken over |
| Bearing settles faster after a turn | It stayed 2 to 4° short |

How soon Mapbox's lane lines arrive depends on how fast the map loads, so two plays of the same drive can differ by a second or two.

**From trying Mapbox's lane detail (revision 8)**

| Change | Why |
| :--- | :--- |
| Mapbox's lane detail first, the painted road second | It draws the road at full width with lane lines, and covers the test drive's streets |
| The car lines up with the lane lines Mapbox draws | Next to drawn lanes, a small error would show |
| Height from the map | Ramps and bridges are raised in lane detail, and the overlay would sit underneath |
| openpilot's lane lines fade where Mapbox draws them | One set of lines is easier to read than two |
| Painted road: same glow as Mapbox's, longer fade, and room for parked cars | On the real map it looked like a dark slab, and parked cars stood off its edge |
| Upgrade of both Mapbox SDKs, to 3.37.1 and 11.37.1 | Lane detail needs it. Holding it back was a mistake: the newer releases were there, under tags without a "v" |

**From replaying the real drive and the simulated highway**

| Change | Why |
| :--- | :--- |
| Real path length added to the packet | The path was drawn through the stopped car ahead |
| `radarTracks` subscribed, and 6 car slots by default, not 4 | Nearby cars never arrived, and four slots left out the car that was cutting in |
| Road offset added to the packet, with rules for using it | The overlay sat on the road's centre line, 4 to 16 ft left of the car |
| `leadTwo` dropped when it is the same car | It was a duplicate 99% of the time |
| Cars matched by position, not only by ID | The lead flickered during the cut-in |
| Lane smoothing resets on a jump | Lines slid across the lane in a lane change |
| Closer camera, and a car in place of the arrow | The arrow hid most of the overlay |
| Fade starts at 750 ms, not 500 ms | A 600 ms dropout made the overlay blink |
| `latActive` flag added and used for colour | openpilot stayed "engaged" while not steering |
| Time to contact replaces closing speed for the tint | It lit up for cars that were far away |

`SPAD` packets grew by 23 bytes: 130 bytes with 4 tracks, 150 with 6. Every offset from the first plan is unchanged.

**From two more minutes of real driving and the real Mapbox map (revision 7)**

| Change | Why |
| :--- | :--- |
| Lane evidence: queues are not parked cars, odd counts are tried both ways, and a street corner starts again | The first rules had the wrong lane for a minute and a half on the five-lane street, and for 6 s on the ramp |
| Lane and GPS may not differ by more than 4 m | The car was drawn 5 m to the wrong side on the ramp |
| Turn rules in the position filter | It ran 1.2 m wide in the first real turn |
| The sideways shift turns with the car at a corner | The old street's shift put the car off the ramp for about 3 s |
| Warning colour also needs hard braking | A normal stop lit up red |
| The current road painted at its real width | Mapbox draws it about a third as wide, so the car sat beside it |
| The Navigation SDK's lane count on by default, with limits | It is free at this use, and the app already has the SDK |
| No stored Mapbox answers | Mapbox's terms bar it |

The packet did not change.

**Design decisions (revisions 3 to 6)**

| Change | Why |
| :--- | :--- |
| Position on by default, and the display pose built from it | The comma's fix is about ten times faster than a phone's and shares the model's clock |
| Every Bluetooth packet encrypted, 180 bytes on the air | Only paired phones should be able to read the stream |
| No plaintext mode | A missing key must not expose the position |
| The car is placed in its lane: evidence scored on the comma (section 2.6), lane picked on the phone (section 5.2) | GPS alone puts it between lanes, and only the phone can know Mapbox's lane count |
| Mapbox's lane count first, then the comma's | Mapbox's count should match the road it draws |
| Position steadied with a short memory, and turn rate added to the packet | Recent past data is available live. GPS heading jitter swung the far end of the path by about 40 cm |
| Rule 8 and the cut-short test | The first emulator placed the car partly with data from later in the drive. The overlay must work from live data only |

**From checking the source code**

| Change | Why |
| :--- | :--- |
| `liveLocationKalman` removed | StarPilot `testing` has no such service, and subscribing would stop the worker |
| `module.json` uses `choices`; commands take module IDs | The first version failed ZeroG's own check |
| Settings need a parked restart | ZeroG reads them once, when the worker starts |
| Display pose added in place of "Mapbox's map-matched puck" | The CarPlay map snaps only to a route line, never to Mapbox's matcher, and runs about a second behind |
| StarPilot's own GPS chooser picks the fix | It checks age and accuracy and follows the owner's setting |
| 1.52 m added to car distances | They start at the bumper, and everything else starts at the comma |
| `didModifyServices` is extended, not added | It exists, and today it ignores new services or drops the connection |
| `timestamp_ms` is the camera frame time | It lets the app correct for the full delay |
| Polygons for the ribbon, and imperative source updates | Line widths are in screen points by default |
