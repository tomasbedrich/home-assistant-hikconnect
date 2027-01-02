# Architecture

Developer documentation of the mechanisms which are not obvious from one file. It covers this
integration and the parts of the [`hikconnect` library] it relies on. Each section gives the rule,
the reason and where the code is.

It describes the state of 3.5.5. Keep it current: a change of anything described here updates this file in the same commit, see
[AGENTS.md](../AGENTS.md).

- "The app" is the official Hik-Connect Android app 7.0.220.1028, decompiled with jadx. Classes are
  cited by name and method.
- "Assumption" marks a statement which was not confirmed on a real device or in a tester's log.
- Paths starting with `hikconnect/` are in the library repository, the others in
  `custom_components/hikconnect/` of this one.

## Contents

- [Call status: polling and push](#call-status-polling-and-push)
- [Call control](#call-control)
- [Talk to a ringing door station](#talk-to-a-ringing-door-station)
- [Live stream: DESCRIBE before the first frame](#live-stream-describe-before-the-first-frame)
- [Encrypted video](#encrypted-video)
- [Push messages](#push-messages)
- [Ring and alarm events](#ring-and-alarm-events)
- [ISAPI through the cloud](#isapi-through-the-cloud)
- [Unlocking](#unlocking)
- [Polled data](#polled-data)
- [Login and CAPTCHA](#login-and-captcha)
- [Log redaction](#log-redaction)
- [Testing](#testing)
- [Releases](#releases)

## Call status: polling and push

Code: `sensor.py`, `CallStatusSensor`. Tests: `tests/test_push.py`.

The sensor has the states `idle`, `ringing` and `call in progress` (and `unknown` for a status the
library does not know). **These strings are a public API**, users have automations on them. Do not
add states: an "answered on another device" state was built and removed for this reason.

### Which source is used

**A device is not polled only while it is idle and its push is confirmed.** Confirmed means: a
call push for the device arrived in this run of Home Assistant, and `Push.connected` is set now.

```mermaid
stateDiagram-v2
    [*] --> Polling
    Polling --> Confirmed: a call push for this device arrived, the push is connected
    Confirmed --> Polling: the push disconnected
    state Confirmed {
        [*] --> Idle
        Idle --> NotIdle: ring or answer push
        NotIdle --> Idle: hang-up push, a poll says idle, or Home Assistant ended the call
    }
```

- **Polling** runs every 3 s (`SCAN_INTERVAL`) and calls `HikConnect.get_call_status()`. Until the
  push is confirmed, the state and the caller info attributes are taken from the answer, like in
  3.4.2. A failed or timed out poll makes the sensor unavailable. The timeout is 2 s:
  `SCAN_INTERVAL_TIMEOUT` is 2.8 s, but the code passes its `.seconds`, which is the integer 2.
- **A connected push is no proof.** In issue #90 the push connected, the sensor stopped polling in
  3.5.0, and a real ring brought no push: the cloud does not deliver the calls of every device to
  every client (the "Receive Call from Doorbell" switch of the app, the registration lost after a
  reload, see [Connection](#connection)). Only a call push for the device proves the delivery.
- **The proof is not stored.** After a restart every device is polled until its next call push. A
  stored proof would stop the polling at once although the delivery can have stopped meanwhile
  without any error, like in issue #90.
- **The push disconnected: polling again**, so calls during a push outage are not missed. After the
  reconnect the device is confirmed again without a new call push.
- **With the option `use_push` off** no push client exists and the sensor polls forever.
- The diagnostic binary sensor `push` of each device (`PushConfirmedSensor` in `binary_sensor.py`,
  off by default, only with `use_push`) shows the confirmation. The call status sensor sends it
  over `SIGNAL_PUSH_CONFIRMED` when it changes.

### Push mode

`_on_push()` receives the parsed message, see [Message formats](#message-formats). Only messages
of the type `call` with the serial of the device are used.

| Input | State | Attributes |
|-------|-------|------------|
| Ring push (ext `3,3`, or type 14 state 1) | `ringing` | caller info from the next poll |
| Answer push (ext `3,21` / `3,100`, or type 14 state 2) | `call in progress` | kept |
| Hang-up push (ext `3,4` / `3,20`, or type 14 state 3) | `idle` | cleared |
| `SIGNAL_CALL_ENDED` for the device | `idle` | cleared |

A device which is not idle is polled every 3 s also with a confirmed push. The answer of such a
poll **never sets `ringing`**: devices can keep reporting the ring after the call ended
(issue #86). It sets `idle` (a lost hang-up push, or an answered call, whose end no push tells) or
`call in progress` (answered elsewhere). If the state is `ringing` and the poll says `ringing`, only
the caller info attributes are taken.

- **The caller info comes from the poll.** The app reads it once for its ring page
  (`RingLivePlayActivity.mb()`); the integration polls a ringing device anyway, so it takes the
  attributes from those polls, at most 3 s after the ring.
- **A hang-up push needs no request.** The device is idle and confirmed, so it is not polled; a read
  at that moment could turn the state back to `ringing` (issue #86).
- **An answered call is polled for its end.** No push ends an answered call: in a tester's log of
  3.5.0b7 there is no message between the answer and the next ring. **This is a deliberate
  deviation from the app.** The app closes its ring page when the call is answered elsewhere and
  does not track the end of that call (`HcPushReceiverHandler.devicePushPresenter()` maps the
  subtypes 4 and 20 to "ended", 21 and 100 to "answered"; `RingLivePlayFragment.onEventMainThread()`
  finishes the page on both).
- **A call Home Assistant ends is idle at once** when the push is confirmed. No push ends a call
  which this client hung up or rejected. `end_call()` in `button.py` sends `SIGNAL_CALL_ENDED`
  after the cloud accepted the operation, or answered that there is no call to end (see
  [Call control](#call-control)). It is used by the hang-up and cancel buttons and by the
  talk path. Without a confirmed push the signal is ignored, the next poll shows the end.
- **The answer button sends no signal.** The state changes by the answer push. Assumption: the
  cloud sends this push also to the client which answered.

### A poll must not overwrite a newer push

A push can arrive while a poll waits for its answer. `async_update()` counts the call pushes of
the device and drops the answer of a poll during which one arrived. Test: `test_push_during_poll`.

### Which channel is asked

`call_target()` in `button.py` gives the arguments of every call request: `isapi` of the device and
the channel number of its first camera, 1 if it has none. The cameras are already filtered to the
channels with locks for intercoms (`_is_real_channel()` in `__init__.py`). The channel matters only
for `isapi` devices, the other endpoints have no channel.

The app differs in one point: `RingLivePlayActivity.mb()` uses the channel of the push message and
falls back to the first camera, then to 1, only if that channel is 0. The integration ignores the
channel of the push message.

### Logging of the polling

- `_get_call_status()` swallows every error of a poll without a log line, the errors are too
  frequent. The request and the answer are in the debug log of `hikconnect.api`.
- `_patch_hikconnect_logger()` drops the INFO line of the library for each call status read, unless
  the logger is at DEBUG.

## Call control

Code: `button.py`; `hikconnect/api.py`, `answer_call()`, `cancel_call()`, `hangup_call()`,
`_call_operation()`.

The three buttons answer, reject ("cancel") and hang up a call. The request depends on the device,
like in the app:

| Device | Request | Success |
|--------|---------|---------|
| `isapi` | ISAPI `PUT /ISAPI/VideoIntercom/callSignal?format=json`, apiKey `100113`, body `{"CallSignal":{"channelID":0,"cmdType":…,"sessionId":<username>}}` with `cmdType` `answer`, `reject` or `hangUp` | `statusCode` 1 |
| other | `PUT /v3/devconfig/v1/call/<serial>/operation` with `cmdId` 2 (answer), 3 (reject) or 5 (hang up) and `handler` = username | `rc` 1 in the JSON of `data` |

- **Anything but success raises `CallError`**, the button shows it as an error (a translated
  `call_failed` exception).
- **Hang up and reject of a call that is not there are not errors.** An `isapi` device answers
  `noRequest`, which the library turns into "no call in progress". Seen on a DS-KH6320-WTE1/EU: a
  hang-up pressed after the door was opened during the call. Assumption: the door station ends the
  call itself when it is unlocked. `end_call()` treats it as an ended call: it sends
  `SIGNAL_CALL_ENDED` like after a success, so a call status that stayed on `ringing` or
  `call in progress` is cleared and the card or automation of the user does not get an error. The
  answer button still raises, there is nothing to answer without a call.
- **`invalidOperation` (statusCode 4) stays an error.** The same device answers it to hang up while
  a talk session opened from Home Assistant runs: it reports `onCall`, so there is a call, it just
  can't be hung up (it ends by itself when the talk closes). Treating it as ended would show `idle`
  during the talk and hide the failed hang up.
- **The names of the entities are translated** (`entity.*` in `translations/*.json`). The English
  names are the same as before (apart from capital letters), so the entity IDs do not change. Home
  Assistant derives the IDs of new entities from its language, registered entities keep theirs. The
  call status states and the scene options stay in English: they are a public API and Home Assistant
  translates only lowercase keys without spaces.
- The username is the one of the login answer (`loginUser.username`), the login name can be an
  e-mail.

## Talk to a ringing door station

Code: `camera.py`, `_talk()` and `_end_ringing()`.

A door station accepts a talk session only when it is idle. While it rings, and also right after
the call is answered, it refuses the talk (issue #83). So before a talk session `_end_ringing()`:

1. reads the call status; if the read fails, the talk is tried anyway;
2. if it is `ringing`: answers the call and waits for `call in progress`;
3. hangs up through `end_call()` (which also sets the call status sensor idle) and waits for `idle`.

Each wait polls every 0.5 s for at most 5 s (`CALL_STATE_POLL`, `CALL_STATE_TIMEOUT`). A timeout
fails the talk, the next try is allowed after `TALK_RETRY_DELAY`.

A talk from Home Assistant is no ring. Seen on a DS-KH6320-WTE1/EU: about 0.3 s after the talk session
opens, the caller info reports `ring`, then `onCall` 3 s later and idle after the talk ends. The
sensor would take it for a ring: the ring event and the user's ring automations (notification) would
fire although nobody rang. So `_talk()` sends `SIGNAL_TALK` (serial, active) while the session is open,
and `CallStatusSensor._set_status()` turns a `ringing` into `call in progress` while a talk is open.
The device reported the ring only right after the session opened, never after it closed, so there is
no grace period: a ring right after the talk is a real one. A change of the talk state drops the result
of a poll which is running (`_push_count`, as for a push), else a short talk could still end with a
polled `ring`. A real ring during a talk is not
expected: the door station accepts a talk only when idle. Test: `test_ring_during_a_talk_from_home_assistant_is_no_ring`.

Only devices with `support_talk` 1 (full duplex) get the talk button. Value 3 (push to talk) needs
other commands and is not implemented.

## Live stream: DESCRIBE before the first frame

Code: `rtsp.py` `_Session._describe()`, `camera.py` `_produce()`. Tests: `tests/test_rtsp.py`,
`test_ha_stream_slow_first_frame` in `tests/test_live_e2e.py`.

The SDP of the RTSP server needs the codec. go2rtc reads the DESCRIBE response within 5 s, HA
stream (ffmpeg) has a 5 s socket timeout. Most devices give the first keyframe in ~0.5 s, some
take ~5 s (issue #91). The app does not ask for a keyframe over the cloud either, it asks only over
a LAN login (`Player.setMakeKeyFrame()`, `NET_DVR_MakeKeyFrame`).

- **Only the first stream a camera ever has waits for a frame**, at most 4.5 s
  (`DESCRIBE_TIMEOUT`), then it answers 503. The cloud stream keeps running for `STREAM_LINGER`,
  its first frame stores the codec in `codecs` of the config entry, by camera unique ID. go2rtc
  retries at once, HA stream after 10 s.
- **Later streams are described with the stored codec at once.** RTCP sender reports
  (`_keepalive()`) hold the connection until the video comes, 6 s in the e2e test.
- **The codec is not guessed** (maintainer's decision after a test): go2rtc keeps the codec of a
  consumer when the source reconnects, a wrong guess leaves the view black.
- **A frame of another codec disconnects the client**, the stored codec is stale after the device
  settings changed. The retry gets the new codec.

## Encrypted video

Code: `hikconnect/stream.py`, `_decrypt()`, `_Demuxer`; `hikconnect/api.py`,
`_check_verification_code()`. Tests: `tests/test_stream.py`, `tests/test_api.py` of the library.

With "Image and Video Encryption" on, the device encrypts the beginning of NAL units with a key
made of its verification code. Where the encryption is signalled depends on the container of the
stream.

### MPEG-PS

- **`PES_scrambling_control` says whether an access unit is encrypted**, the Hik descriptor (tag
  `0x80` of the program stream map) only refines the type. Without a descriptor the scrambling value
  is the type. This is from the disassembly of the app player (`mpeg2_parse_es_packet`,
  `mpeg2_parse_hik_encrypt_descriptor`).
- A tester confirmed with an encrypted H.265 stream that the picture is clean (#85).

### H.264 over RTP

- The encryption type comes with the RTP header extension (tag `0x4000`). MPEG-PS carried in RTP
  packets is handled as MPEG-PS.
- **An encrypted NAL unit comes behind a clear copy of its NAL header**, its own header is
  encrypted with it. `_RtpDepay._depay()` drops the clear one in single NAL unit and FU-A start
  packets, otherwise the decryption is shifted by one byte. The app player does the same
  (`hik_rtp_process_payload_h264`, disassembly).
- H.265 has no such header. Neither have NAL units too short to be encrypted: a single NAL unit
  packet of at most 16 bytes is kept whole. Some NVRs repeat the header of a short SPS or PPS too,
  there one is dropped (hikconnect#60).
- A tester confirmed encryption type `0x2` with the header dropped: the picture is clean (#85).

### Verification code check

`live_stream()` compares `md5(md5(code))` with `encryptPwd` of the device, which `get_devices()`
reads from `statusInfos`. The app plays an encrypted device only if they match (`ias.java`). A
mismatch is warned once per device and the stream is opened anyway, the result is in the debug log.
Testers' logs showed a match for a right code (#85). Assumption: nobody reported the warning for a
wrong code.

## Push messages

Code: `push.py` (integration), `hikconnect/push.py` (client and `parse_message()`),
`hikconnect/api.py` `push()`, `register_push()`, `get_push_server()`.

The integration receives the same messages as the app over its "LongLink". No Google or Huawei
service is involved. The protocol was reverse-engineered from `libezLongLink.so` of the app, the
module docstring of `hikconnect/push.py` has the details.

### Connection

1. **Registration.** Login v6 and every session refresh register the push
   (`PUSH_REGISTRATION`: channel 99). The fallback login v2 does not, so `push()` refreshes the
   session first in that case. Before each connection `register_push()` repeats the registration
   and `get_push_server()` reads the LBS server from the system info of the cloud.

   **A failed registration refreshes the session**, at most once per `PUSH_REFRESH_INTERVAL`
   (10 min), and registers again. In issues #85 and #90 the registration answered 404 after a
   reload of the integration, and the LBS then rejected every try with 10005 until the session
   changed. Assumption: a login right after the previous push connection of the same client ended
   loses its registration in the cloud, and the refresh registers it again. The app has no such
   recovery: it sends `PUT /v3/push/token` only when a Google or Huawei token changes, and
   `libezLongLink.so` treats 10005 like 10001 ("invalid authcode") and retries with the same key.
   The integration keeps the request because its 404 is the only early sign of this state.
2. **LBS handshake** (`_Lbs`). The client authenticates with a key derived from the session ID and
   gets a device ID, a master key and a session key, then asks for the address of the broker.
3. **MQTT 3.1.1 broker** (`Push._mqtt()`). The client subscribes `/<subserial>/#`. Payloads are
   AES-128-CBC encrypted with the session key.

Only messages of **domain 9000, command 1** are passed on. Domain 1000 is control: command 1 sets
the keepalive interval, command 3 forces the client offline (it reconnects).

The app acknowledges each message on `/9000/2`. The client does not: pyEzvizApi found that the
EZVIZ broker disconnects after such an answer. A message repeated with the same `Seq` would show a
missing answer, it is logged at INFO.

### Client ID in the config entry

The device ID and the master key are kept in `push` of the config entry data
(`async_start_push()`), like the app keeps them in `mobileConfig.conf`. Without them every start
creates a new push client in the cloud. The state is saved at once after each change, so a reload
does not create another client. Up to 3.5.2 they were in the storage file
`hikconnect.push.<entry_id>`, it is moved into the entry and removed.

**Data of the integration goes into the config entry, not into storage files** (maintainer's
decision): a file stays on the disk after the entry is removed. Nothing listens for updates of the
entry and no flow replaces its data, so an update neither reloads the integration nor loses the
data.

A master key is reused for 3 days and only with the same session ID, otherwise the client
authenticates again with its device ID (`Push._handshake()`).

### Reconnecting

`Push.run()` never ends by itself, the integration runs it as a background task of the config entry
and cancels it on unload.

- **Every failure is followed by a new try** after 2 s times the number of failures in a row, at
  most 120 s. After a connection which worked the first delay is 2 s.
- LBS error 10004 (unknown device) forgets the device ID, 10010 forgets the master key, 10001
  switches between the uppercase and the lowercase share key like the app.
- CONNACK code 4 ("session exist") makes the next try connect without a clean session.
- No packet for 2 keepalive intervals is a failure. The keepalive is 30 s until the broker
  changes it.
- `Push.connected` is set after the subscription and cleared after a failure. The call status
  sensor reads it for the [confirmation of the push](#which-source-is-used).

### Message formats

`parse_message()` decodes the `ext` field of a message the way `HcPushReceiverHandler` of the app
does. The integration sends the result to the dispatcher signal `SIGNAL_PUSH`.

| `ext` | Result |
|-------|--------|
| `1,<time>,<serial>,<channel>,<alarm type>,…` | `alarm` with `serial`, `channel`, `alarm_type` and `message` (the `alert` text) |
| `3,<subtype>,<time>,<serial>,<channel>` | `call`; subtype 3 = `ringing`, 4 and 20 = `idle`, 21 and 100 = `call in progress` |
| `14,<time>,<serial>,<channel>,…` with the state in the 7th field | `call`; state 1 = `ringing`, 2 = `call in progress`, 3 = `idle` |
| `99,<id>,deviceOffline,{"deviceSerial":…}` | `offline` with `serial` |
| JSON with `x-type` | `status` with `serial`, `kind` (the `x-type`) and `content` (the whole JSON) |
| anything else | `other` |

Consumers of `SIGNAL_PUSH`:

- `CallStatusSensor`: `call`. `RingEvent` gets rings from the sensor, see
  [Ring and alarm events](#ring-and-alarm-events).
- `AlarmEvent`: `alarm`.
- `refresh_on_push()` in `__init__.py`: `offline` refreshes the device list; `alarm` and `status`
  refresh the relay and alarm coordinators of that device. Nothing else is known to tell that the
  polled data of an indoor station changed.

### The option `use_push`

On by default (`DEFAULT_USE_PUSH`). When off, no push client is started, the alarm event and the
diagnostic `push` entities are not created and the call status is polled forever. Changing an option reloads the
integration.

## Ring and alarm events

Code: `event.py`. Each device gets the ring entity, and the alarm entity when the push is on.

- **Ring** fires `ring` with the attribute `channel` when the call status sensor of the device
  becomes `ringing`, by a push or by a poll (`SIGNAL_RING`). So it works also without a push and
  for devices whose calls are not pushed. One ring can come in more messages (ext type 3 and 14)
  and polls, it fires once because the state does not change. The channel is the one of the push
  message; for a poll, or a push with channel 0, the one `call_target()` asks.
- **Alarm** fires for each `alarm` message with the attributes `alarm_type` (the code of
  `AlarmType` of the app), `channel` and `message`. The event type is the name of the code in
  `ALARM_EVENTS` (`motion`, `door_open`, `lock_open`, …), or `other` for a code which is not listed.
  **The event type names stay as they are** (maintainer's decision). They are a public API like
  the call states: adding a name later is safe, renaming one breaks automations.
- **Ring and alarm stay `event` entities**, they are not fired as events on the Home Assistant
  bus (maintainer's decision).

## ISAPI through the cloud

Code: `hikconnect/api.py`, `_isapi()`, `_check_isapi_status()`, `_parse_isapi()`.

The cloud relays ISAPI requests to a device. There are two endpoints and the library uses the one
the app uses for the given request:

| Endpoint | Form fields | Cloud success |
|----------|-------------|---------------|
| `POST /v3/userdevices/v1/isapi` | `deviceSerial`, `apiKey`, `apiData`, optional `channelNo` | `meta.code` 200 |
| `POST /api/device/isapi` | `subSerial`, `cmdId` `19713`, `transmissionData` | `resultCode` 0 |

The data is `<METHOD> <path>\r\n<body>`. The answer of the device is JSON or XML; of XML only the
direct children of the root are parsed.

**The device status is checked too**: a `PUT` must be confirmed with `statusCode` 1, another
request fails only if its answer has a `statusCode` other than 1. Known `errorMsg` / `errorCode` values are turned into
readable messages (`ISAPI_ERROR_MESSAGES`).

apiKeys in use:

| apiKey | Request | Used for |
|--------|---------|----------|
| `100112` | `GET /ISAPI/VideoIntercom/callerInfo?format=json` | call status |
| `100113` | `PUT /ISAPI/VideoIntercom/callSignal?format=json` | answer, reject, hang up |
| `100044` | `PUT /ISAPI/AccessControl/RemoteControl/door/<n>` | unlock |
| `100067` | `POST /ISAPI/SecurityCP/status/outputStatus?format=json` | relay states |
| `100014` | `PUT /ISAPI/SecurityCP/control/outputs/<id>?format=json` | relay control |

The capabilities, the alarm and the scene of indoor stations go through the endpoint without an
apiKey.

### Which devices

`get_devices()` sets `isapi` to true for devices with `"145": 1` in `supportExt` (`support_isapi`
of the app). For these the call status, the call control and the unlock use ISAPI, like the app
does. The other devices use the older call endpoints of the cloud. The indoor station features
(relays, alarm, scene) use ISAPI for every device with `deviceSubCategory` `VIS`.

### Call status by ISAPI

`get_call_status(isapi=True)` reads the caller info and maps its `status` (`idle`, `ring`,
`onCall`).

**An error containing `invalidOperation` means idle.** Devices answer `statusCode` 4 with
`invalidOperation` when no call is in progress (issue #86). The app asks only after a ring push
and shows no call on any error. Other errors are raised.

Without ISAPI the status comes from `GET /v3/devconfig/v1/call/<serial>/status`. This endpoint
wants the session in the query parameters and rejects the usual headers, so the library has a
separate HTTP session for it (`_call_status_client`). Empty `data` means idle.

**This client also sends the requests which must go without the `sessionId` header**: the download
of the snapshot `picUrl` (a storage server must not get the session) and the session refresh
(`refresh_login()`). Both take the headers of the main client minus `sessionId`
(`_headers_without_session()`). Never remove the header from the main client for a request: every
request sent meanwhile gets 401, e.g. answer and hang up while a dashboard loads snapshots (issue
#93). A tester confirmed: no 401 with overlapping snapshot downloads, nor in 3 days with calls and
session refreshes.

## Unlocking

Code: `lock.py`; `hikconnect/api.py`, `unlock()`.

- `isapi` devices are unlocked by ISAPI (apiKey `100044`, door = lock index + 1), the others by
  `PUT /v3/devconfig/v1/call/<serial>/<channel>/remote/unlock`, which must answer `rc` 1. The cloud
  can report `meta.code` 200 for a command the device rejected, so only `rc` 1 counts.
- **The lock state is assumed**, the cloud does not report it. After a successful unlock the
  entity is unlocked for `DOOR_LATCH_UNLOCKED_FOR` (5 s), then locked again. A failed unlock raises
  an error and does not change the state.

## Polled data

Code: `__init__.py`, `async_update()`; `coordinator.py`.

- **Devices, cameras and areas** are read by one coordinator every `scan_interval_minutes`
  (30 by default). Each run refreshes the session first if it is valid for less than an hour. Keep
  the interval well under the session lifetime, see issue #27.
- **The cloud sends at most 8 devices a page**, whatever `limit` asks for, and `offset` counts
  devices. So `_next_offset()` of the library steps by the devices received. The app asks for 8 and
  steps by the devices loaded (`DeviceRemoteDataSource`, `DeviceListLoaderUnit`) (hikconnect#58).
- **Relays, alarm and scene of an indoor station** have a coordinator per device and feature, with
  `indoor_station_scan_interval_seconds` (30 by default). No push message is known for them.
  `IndoorStationCoordinator.execute()` runs a command and then always reads what the device really
  did. Assumption: nobody confirmed these features on a real device yet.
- **A device is online if `deviceInfos[].status` is 1** (`_parse_is_online()`).
  `statusInfos.globalStatus` is the arming state, not connectivity: disarmed devices looked offline
  (issue #85). An offline device has no IP addresses and WiFi signal, the cloud keeps stale ones. A
  tester confirmed the online sensor.
- Intercoms list about 50 channels. Only the channels with locks are real (issues #54, #60), the
  others are skipped.

## Login and CAPTCHA

Code: `config_flow.py`; `hikconnect/api.py`, `login()`, `get_captcha()`.

- **Login v6 like the app** (password encrypted with the public key of the server), login v2 as a
  fallback when v6 fails for an unknown reason. Code 1100 repeats the login at the regional API
  domain.
- **Code 1015 without a CAPTCHA code raises `CaptchaRequired`.** The config flow then reads the
  image with `get_captcha()` and shows the step `captcha`. The code is sent as `imageCode` with the
  next login.
- A wrong code (1011, 1101) raises `CaptchaRequired` again, the flow shows a new image with the
  error `captcha_failed`. Code 1015 with a CAPTCHA code is a wrong username or password, like in
  the app (`LoginActivity`), and the flow goes back to the first step.
- Code 6002 means the account has terminal binding on. The library only tells the user to turn it
  off in the app.

**Known gap: there is no reauth step.** `async_setup_entry()` logs in without a CAPTCHA code and
raises `ConfigEntryAuthFailed` on any `LoginError`. A CAPTCHA demanded at that moment cannot be
answered from Home Assistant.

**Session revoked server-side.** `relogin_if_needed()` reads only the JWT expiration, so a session
the cloud revoked while the JWT still looks valid causes HTTP 401 until the expiration. The
coordinator (`__init__.py`) and the entity actions (`call_with_relogin()` in `session.py`) catch a
401, call `force_relogin()` once and retry once. `force_relogin()` runs `refresh_login()` with a
single full `login()` fallback. It is serialized by an `asyncio.Lock` and never loops, so it does
not trip CAPTCHA (code 1015). A failure of the retry is raised (`UpdateFailed`, or
`HomeAssistantError` for an entity action). The refresh initiated by the push client inside the
library is not covered by this recovery.

## Log redaction

Code: `hikconnect/redact.py`. Tests: `tests/test_redact.py` of the library,
`test_push_log_masks_serial` of the integration.

**Testers post their debug logs in public issues**, so every log line has to be safe to publish.

- `redact(value)` takes a dict, a list or a text. It replaces the values of `SECRET_KEYS`
  (session IDs, user name, e-mail, phone, device codes, …), masks serial numbers, also in JSON
  escaped inside JSON and in the `ext` of push messages, masks public IPv4 addresses anywhere in
  a text, and replaces URLs with `<url>` (they can carry tokens).
- **A masked value keeps its last 3 characters, an IP its last byte** (maintainer's decision), so
  a reader can tell the objects in a log apart. A value shorter than 8 characters is fully `***`.
  LAN addresses and network masks stay, they say nothing outside the network. Camera and device
  names stay too, the integration logs them in its own messages.
- `mask_serial(serial)` gives `***` and the last 3 characters. Use it wherever a serial is logged
  on its own.
- `redact_error(exc)` gives the redacted text of an exception, or the name of its class if the
  text is empty. Use it for every logged exception: an aiohttp `ClientResponseError` carries the
  URL and the session headers.

Rules for new code:

- Never log credentials, personal data, public IP addresses, URLs or stream bytes.
- Never format an exception with `%r` or log it unredacted. Log `redact_error(exc)`.
- Log an answer of the cloud as `redact(answer)`, a serial as `mask_serial(serial)`.
- The integration logs a parsed push message without its `content` and `message` (`on_message()`
  in `push.py`).

## Testing

**Never call the real Hik-Connect API from tests or from an agent session.** It acts on a real
account and on real doors. The tests use mocks.

Library (the CI runs `make test-unit`, which adds a random order and the coverage):

```sh
poetry run pytest tests -m "not manual"
```

`tests/test_manual.py` (marker `manual`) logs in with a real account. Do not run it.

Integration, against the library checked out next to it (a beta may not be on PyPI yet):

```sh
uv run --no-project --python 3.14 \
  --with pytest-homeassistant-custom-component --with ../hikconnect \
  --with av --with numpy --with PyTurboJPEG --with go2rtc-client --with ha-ffmpeg \
  --with habluetooth==7.1.2 \
  python -m pytest tests --ignore=tests/test_live_e2e.py
```

`habluetooth` is pinned to the version Home Assistant 2026.10.4 requires. 10.0.1 lacks
`recover_adapter`, which the test plugin patches, so every test fails at setup.

`tests/test_live_e2e.py` is not part of the routine run. It uses a fake upstream, no account, but
it opens real sockets and needs a go2rtc binary and ffmpeg. The CI of the integration runs only
hassfest and the HACS action, which checks the Home Assistant Marketplace metadata.

**Changes are verified by testers' debug logs**, not by the maintainer's own devices. So the code
has to log enough at DEBUG for one log to answer the question: which path was taken, what the
device answered, why a state changed. Until a tester's log confirms a change, it is a hypothesis.

## Releases

Betas and stable releases follow the same order.

1. **Check the library before tagging**, not only with pytest: run `make check` (isort, black,
   mypy, and pylint with `fail-under=10`). The CI on `main` failed on formatting after the 3.5.0
   tag, because only the tests had been run.
2. **Library first.** Push a tag `X.Y.Z` (no `v` prefix). The Release workflow builds the package
   with the version taken from the tag and publishes it to PyPI. Then create the GitHub release,
   a pre-release for a beta. The workflow does not create it.
3. **Merge `origin/main` into the release branch of the integration first.** `main` can have
   commits which the beta branch misses (3.4.2 was released from `main` during the 3.5.0 betas).
4. **Then the integration**, pinned to exactly that library version: set `version` and
   `hikconnect==X.Y.Z` in `manifest.json` in one commit ("Bump version to X, require hikconnect
   X"), tag it and create the GitHub release, a pre-release for a beta.

Branches: `main` is the stable line. Betas live on a release branch until the stable release
(`feat/push` held the 3.5.0 betas in both repositories).

[`hikconnect` library]: https://github.com/tomasbedrich/hikconnect
