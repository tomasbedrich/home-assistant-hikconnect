# Architecture

Developer documentation of the mechanisms which are not obvious from one file. It covers this
integration and the parts of the [`hikconnect` library] it relies on. Each section gives the rule,
the reason and where the code is.

It describes the state of 3.5.0. Keep it current: a change of anything described here updates this file in the same commit, see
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

The sensor starts by polling and switches to the push once. It never switches back.

```mermaid
stateDiagram-v2
    [*] --> Polling
    Polling --> Push: a poll succeeded and the push is connected
    Polling --> Push: a call push for this device arrived
    state Push {
        [*] --> PushOnly
        PushOnly --> PollingForTheEnd: answer push
        PollingForTheEnd --> PushOnly: poll says idle, ring or hang-up push, or Home Assistant ended the call
    }
```

- **Polling** is the fallback. `async_update()` runs every 3 s (`SCAN_INTERVAL`) and calls
  `HikConnect.get_call_status()`. The state and the caller info attributes are taken from the
  answer. A failed or timed out poll makes the sensor unavailable. The timeout is 2 s:
  `SCAN_INTERVAL_TIMEOUT` is 2.8 s, but the code passes its `.seconds`, which is the integer 2.
- **The switch to the push** (`_pushed = True`) happens on the first of:
  - a poll succeeded while `Push.connected` is set. A failed poll does not end the polling, so the
    sensor has a state from the device when it stops;
  - a call push for the device arrived, even if no poll ever succeeded.
- **No switching back** in that run of Home Assistant, also when the push disconnects later
  (maintainer's decision). The push client reconnects by itself, see
  [Push messages](#push-messages). A consequence: in push mode the sensor never becomes
  unavailable, and calls during a push outage are missed.
- **With the option `use_push` off** no push client exists and the sensor polls forever.

### Push mode

`_on_push()` receives the parsed message, see [Message formats](#message-formats). Only messages
of the type `call` with the serial of the device are used.

| Input | State | Attributes | Requests |
|-------|-------|------------|----------|
| Ring push (ext `3,3`, or type 14 state 1) | `ringing` | caller info, when the read answers | one `get_call_status()` |
| Answer push (ext `3,21` / `3,100`, or type 14 state 2) | `call in progress` | kept | a poll every 3 s until it says `idle` |
| Hang-up push (ext `3,4` / `3,20`, or type 14 state 3) | `idle` | cleared | none |
| `SIGNAL_CALL_ENDED` for the device | `idle` | cleared | none |

- **A ring reads the caller info once** (`_read_caller_info()`). Only the attributes are taken
  from the answer, never the state, and only if the sensor is not idle again by then. The app reads
  the caller info for its ring page the same way (`RingLivePlayActivity.mb()`) and does not poll.
- **A hang-up push needs no request.** Devices can keep reporting the ring after the call ended
  (issue #86), so a read at that moment could turn the state back to `ringing`.
- **An answered call is polled for its end.** No push ends an answered call: in a tester's log of
  3.5.0b7 there is no message between the answer and the next ring. While the state is
  `call in progress`, `async_update()` polls every 3 s and accepts only `idle` from the answer,
  because a device can still report the ring (issue #86). Then the sensor is push only again.
  **This is a deliberate deviation from the app.** The app closes its ring page when the call is
  answered elsewhere and does not track the end of that call
  (`HcPushReceiverHandler.devicePushPresenter()` maps the subtypes 4 and 20 to "ended", 21 and 100
  to "answered"; `RingLivePlayFragment.onEventMainThread()` finishes the page on both).
- **A call Home Assistant ends is idle at once.** No push ends a call which this client hung up or
  rejected. `end_call()` in `button.py` sends `SIGNAL_CALL_ENDED` after the cloud accepted the
  operation. It is used by the hang-up and cancel buttons and by the talk path. In polling mode the
  signal is ignored, the next poll shows the end.
- **The answer button sends no signal.** The state changes by the answer push. Assumption: the
  cloud sends this push also to the client which answered.

### A poll must not overwrite a newer push

A push can arrive while a poll waits for its answer. `async_update()` checks again after the
`await`: in polling mode it drops the answer if `_pushed` was set meanwhile, in push mode it accepts
`idle` only if the state is still `call in progress`. Test: `test_push_during_poll`.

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

- **Anything but success raises `CallError`**, the button shows it as an error. An `isapi` device
  answers `noRequest` when no call is in progress, the library turns it into "no call in progress".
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

Only devices with `support_talk` 1 (full duplex) get the talk button. Value 3 (push to talk) needs
other commands and is not implemented.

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
2. **LBS handshake** (`_Lbs`). The client authenticates with a key derived from the session ID and
   gets a device ID, a master key and a session key, then asks for the address of the broker.
3. **MQTT 3.1.1 broker** (`Push._mqtt()`). The client subscribes `/<subserial>/#`. Payloads are
   AES-128-CBC encrypted with the session key.

Only messages of **domain 9000, command 1** are passed on. Domain 1000 is control: command 1 sets
the keepalive interval, command 3 forces the client offline (it reconnects).

The app acknowledges each message on `/9000/2`. The client does not: pyEzvizApi found that the
EZVIZ broker disconnects after such an answer. A message repeated with the same `Seq` would show a
missing answer, it is logged at INFO.

### Client ID in the storage

The device ID and the master key are kept in the Home Assistant storage under
`hikconnect.push.<entry_id>` (`async_start_push()`), like the app keeps them in
`mobileConfig.conf`. Without them every start creates a new push client in the cloud. The state is
saved at once after each change, so a reload does not create another client.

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
  sensor reads it only for the switch from polling.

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

- `CallStatusSensor` and `RingEvent`: `call`.
- `AlarmEvent`: `alarm`.
- `refresh_on_push()` in `__init__.py`: `offline` refreshes the device list; `alarm` and `status`
  refresh the relay and alarm coordinators of that device. Nothing else is known to tell that the
  polled data of an indoor station changed.

### The option `use_push`

On by default (`DEFAULT_USE_PUSH`). When off, no push client is started, the ring and alarm event
entities are not created and the call status is polled forever. Changing an option reloads the
integration.

## Ring and alarm events

Code: `event.py`. Each device gets two event entities, only when the push is on.

- **Ring** fires `ring` with the attribute `channel` on a call push with the status `ringing`.
  One ring can come in more messages (ext type 3 and 14), so further ring messages are ignored
  until a call push with another status arrives, or until `RING_TIMEOUT` (60 s) after the fired
  ring. The timeout makes a ring a new one when the end of the previous call was missed.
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
- **Relays, alarm and scene of an indoor station** have a coordinator per device and feature, with
  `indoor_station_scan_interval_seconds` (30 by default). No push message is known for them.
  `IndoorStationCoordinator.execute()` runs a command and then always reads what the device really
  did. Assumption: nobody confirmed these features on a real device yet.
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

## Log redaction

Code: `hikconnect/redact.py`. Tests: `tests/test_redact.py` of the library,
`test_push_log_masks_serial` of the integration.

**Testers post their debug logs in public issues**, so every log line has to be safe to publish.

- `redact(value)` takes a dict, a list or a text. It replaces the values of `SECRET_KEYS`
  (session IDs, user name, e-mail, phone, public IPs, …) with `***`, masks serial numbers, also in
  JSON escaped inside JSON and in the `ext` of push messages, and replaces URLs with `<url>`
  (they can carry tokens).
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
  python -m pytest tests --ignore=tests/test_live_e2e.py
```

`tests/test_live_e2e.py` is not part of the routine run. It uses a fake upstream, no account, but
it opens real sockets and needs a go2rtc binary and ffmpeg. The CI of the integration runs only
hassfest.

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
