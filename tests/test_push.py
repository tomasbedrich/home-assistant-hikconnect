from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from hikconnect.exceptions import CallError, HikConnectError
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.hikconnect.const import DOMAIN, SIGNAL_TALK
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from test_camera import FakePush, _api, _setup
from test_indoor_station import FakeStation

CALL = "sensor.doorbell_call_status"
RING = "event.doorbell_ring"
ALARM = "event.doorbell_alarm"
PUSH = "binary_sensor.doorbell_push"


async def _tick(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done(wait_background_tasks=True)


def _send(api, ext, alert="text"):
    api.push.call_args.args[0]({"ext": ext, "alert": alert})


async def test_call_status_from_push(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    assert hass.states.get(CALL).state == "idle"

    api.get_call_status.return_value = {"status": "ringing", "info": {"building_number": 1}}
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "ringing"
    assert hass.states.get(RING).attributes["event_type"] == "ring"
    assert hass.states.get(RING).attributes["channel"] == 1
    ring_time = hass.states.get(RING).state
    # the same ring in another message
    _send(api, "14,2026-01-01 10:00:00,D1,1,5,abc,1,")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == ring_time
    # a ringing device is polled, for the caller info
    await _tick(hass, 4)
    assert hass.states.get(CALL).attributes["building_number"] == 1

    # the device still reports the ring after the end of the call, issue #86
    polls = api.get_call_status.await_count
    _send(api, "3,20,2026-01-01 10:00:30,D1,1")
    await _tick(hass, 10)
    assert hass.states.get(CALL).state == "idle"
    assert api.get_call_status.await_count == polls, "an idle device with a confirmed push is not polled"


async def test_polling_until_a_call_push(hass: HomeAssistant):
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "binary_sensor", DOMAIN, "hikconnect-DS-KV-1-push", suggested_object_id="doorbell_push"
    )
    api = _api()
    pushes = []

    def remembered_push(*args):
        pushes.append(FakePush(*args))
        return pushes[-1]

    api.push.side_effect = remembered_push
    await _setup(hass, api)
    # a connected push does not prove that the calls of the device are pushed (issue #90)
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    await _tick(hass, 8)
    assert api.get_call_status.await_count >= polls + 2
    assert hass.states.get(PUSH).state == "off"

    _send(api, "3,20,2026-01-01 10:00:30,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(PUSH).state == "on"
    polls = api.get_call_status.await_count
    await _tick(hass, 12)
    await _tick(hass, 16)
    assert api.get_call_status.await_count == polls

    # polling again while the push is disconnected
    pushes[0].connected.clear()
    await _tick(hass, 20)
    await _tick(hass, 24)
    assert api.get_call_status.await_count > polls
    assert hass.states.get(PUSH).state == "off"
    pushes[0].connected.set()
    await _tick(hass, 28)
    polls = api.get_call_status.await_count
    await _tick(hass, 32)
    assert api.get_call_status.await_count == polls
    assert hass.states.get(PUSH).state == "on"


async def test_ring_from_poll(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    assert hass.states.get(RING).state == "unknown"
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    await _tick(hass, 4)
    assert hass.states.get(CALL).state == "ringing"
    first = hass.states.get(RING).state
    assert hass.states.get(RING).attributes["channel"] == 1
    await _tick(hass, 8)
    assert hass.states.get(RING).state == first, "one ring fires once"
    api.get_call_status.return_value = {"status": "idle", "info": {}}
    await _tick(hass, 12)
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    await _tick(hass, 16)
    assert hass.states.get(RING).state != first


async def test_ring_during_a_talk_from_home_assistant_is_no_ring(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    async_dispatcher_send(hass, SIGNAL_TALK, "D1", True)
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    await _tick(hass, 4)
    assert hass.states.get(CALL).state == "call in progress"
    assert hass.states.get(RING).state == "unknown", "no ring event"
    # after the talk a ring is a real one
    async_dispatcher_send(hass, SIGNAL_TALK, "D1", False)
    api.get_call_status.return_value = {"status": "idle", "info": {}}
    await _tick(hass, 8)
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    await _tick(hass, 12)
    assert hass.states.get(CALL).state == "ringing"
    assert hass.states.get(RING).state != "unknown"


async def test_lost_end_of_a_pushed_ring(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "ringing"
    # no hang-up push came, the poll ends the ring
    await _tick(hass, 4)
    assert hass.states.get(CALL).state == "idle"


async def test_alarm_event(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    _send(api, "1,2026-01-01 10:00:00,D1,1,10002,,,,,0", alert="Motion at the door")
    await hass.async_block_till_done()
    state = hass.states.get(ALARM)
    assert state.attributes["event_type"] == "motion"
    assert state.attributes["alarm_type"] == 10002
    assert state.attributes["message"] == "Motion at the door"
    _send(api, "1,2026-01-01 10:00:01,D1,1,99999,,,,,0")
    await hass.async_block_till_done()
    assert hass.states.get(ALARM).attributes["event_type"] == "other"
    # other devices are ignored
    _send(api, "1,2026-01-01 10:00:02,OTHER,1,10002,,,,,0")
    await hass.async_block_till_done()
    assert hass.states.get(ALARM).attributes["alarm_type"] == 99999


async def test_push_log_masks_serial(hass: HomeAssistant, caplog):
    caplog.set_level("DEBUG")
    api = _api()
    await _setup(hass, api)
    _send(api, "1,2026-01-01 10:00:02,D12345678,1,10002,,,,,0")
    await hass.async_block_till_done()
    assert "D12345678" not in caplog.text
    assert "'serial': '***678'" in caplog.text


async def test_alarm_refreshes_indoor_station(hass: HomeAssistant):
    station = FakeStation()
    await _setup(hass, station.api)
    station.armed = True
    _send(station.api, "1,2026-01-01 10:00:00,D1,0,12049,,,,,0")
    await _tick(hass, 1)
    assert hass.states.get("alarm_control_panel.indoor_alarm").state == "armed_away"


async def test_polling_without_push(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api, use_push=False)
    api.push.assert_not_called()
    assert hass.states.get(RING) is not None, "a ring comes from the polled call status too"
    assert hass.states.get(ALARM) is None
    assert hass.states.get(PUSH) is None
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls


async def _press(hass, button):
    await hass.services.async_call(
        "button", "press", {"entity_id": f"button.doorbell_{button}_call"}, blocking=True
    )


async def test_answered_call_is_polled_until_its_end(hass: HomeAssistant):
    api = _api()
    api.hangup_call = AsyncMock()
    await _setup(hass, api)
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    _send(api, "3,21,2026-01-01 10:00:05,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "call in progress"

    # no push ends an answered call; a device can still report the ring, issue #86
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls
    assert hass.states.get(CALL).state == "call in progress"
    api.get_call_status.return_value = {"status": "idle", "info": {}}
    await _tick(hass, 4)
    assert hass.states.get(CALL).state == "idle"
    polls = api.get_call_status.await_count
    await _tick(hass, 10)
    assert api.get_call_status.await_count == polls, "back to the push only"

    # a call Home Assistant hangs up is idle at once
    api.get_call_status.return_value = {"status": "ringing", "info": {"building_number": 1}}
    _send(api, "3,3,2026-01-01 10:01:00,D1,1")
    await _tick(hass, 14)
    _send(api, "3,21,2026-01-01 10:01:05,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).attributes["building_number"] == 1
    await _press(hass, "hangup")
    assert hass.states.get(CALL).state == "idle"
    assert "building_number" not in hass.states.get(CALL).attributes


@pytest.mark.parametrize("button", ["hangup", "cancel"])
async def test_ending_a_call_that_is_not_there_is_ignored(hass: HomeAssistant, button):
    # e.g. the door station ended the call itself after the door was opened
    reason = "no call in progress"
    api = _api()
    api.hangup_call = api.cancel_call = AsyncMock(side_effect=CallError(reason))
    await _setup(hass, api)
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "ringing"

    await _press(hass, button)
    assert hass.states.get(CALL).state == "idle"


@pytest.mark.parametrize(
    "reason", ["Device rejected call operation 'hangUp'", "Device rejected ISAPI request: invalidOperation"]
)
async def test_a_failed_call_operation_is_an_error(hass: HomeAssistant, reason):
    # invalidOperation comes while a talk from Home Assistant runs: there is a call, it can't be hung up
    api = _api()
    api.hangup_call = AsyncMock(side_effect=CallError(reason))
    await _setup(hass, api)
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError) as error:
        await _press(hass, "hangup")
    assert reason in str(error.value)
    assert hass.states.get(CALL).state == "ringing", "the call status stays"


async def test_poll_running_when_a_talk_ends_is_dropped(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    entity = hass.data["sensor"].get_entity(CALL)
    async_dispatcher_send(hass, SIGNAL_TALK, "D1", True)

    async def ring_as_the_talk_ends(*args, **kwargs):
        async_dispatcher_send(hass, SIGNAL_TALK, "D1", False)
        return {"status": "ringing", "info": {}}

    api.get_call_status.side_effect = ring_as_the_talk_ends
    await entity.async_update()
    await hass.async_block_till_done()
    assert entity.native_value != "ringing"
    assert hass.states.get(RING).state == "unknown", "no ring event"


async def test_push_during_poll(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)

    async def slow_idle(*args, **kwargs):
        api.get_call_status.side_effect = None
        _send(api, "3,3,2026-01-01 10:00:00,D1,1")
        return {"status": "idle", "info": {}}

    entity = hass.data["sensor"].get_entity(CALL)
    entity._push_seen = False
    api.get_call_status.side_effect = slow_idle
    await entity.async_update()
    assert entity.native_value == "ringing"
    await hass.async_block_till_done()


async def test_push_state_in_config_entry(hass: HomeAssistant, hass_storage):
    """The push client state is kept in the config entry, the storage file of 3.5.2 is migrated."""
    hass_storage["hikconnect.push.E1"] = {"version": 1, "key": "hikconnect.push.E1", "data": {"device_id": "old"}}
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, entry_id="E1",
        data={"username": "u", "password": "p", "base_url": "https://api.hik-connect.com"},
    )
    entry.add_to_hass(hass)
    api = _api()
    with patch("custom_components.hikconnect.HikConnect", return_value=api):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert api.push.call_args.args[1] == {"device_id": "old"}
    assert "hikconnect.push.E1" not in hass_storage

    api.push.call_args.args[2]({"device_id": "new"})
    assert entry.data["push"] == {"device_id": "new"}
    assert entry.data["username"] == "u"
