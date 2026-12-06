from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from hikconnect.exceptions import HikConnectError
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from test_camera import FakePush, _api, _setup
from test_indoor_station import FakeStation

CALL = "sensor.doorbell_call_status"
RING = "event.doorbell_ring"
ALARM = "event.doorbell_alarm"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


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
    polls = api.get_call_status.await_count
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "ringing"
    assert hass.states.get(CALL).attributes["building_number"] == 1
    assert api.get_call_status.await_count == polls + 1, "one caller info read on a ring"
    assert hass.states.get(RING).attributes["event_type"] == "ring"
    ring_time = hass.states.get(RING).state
    # the same ring in another message
    _send(api, "14,2026-01-01 10:00:00,D1,1,5,abc,1,")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == ring_time

    # the device still reports the ring after the end of the call, issue #86
    polls = api.get_call_status.await_count
    _send(api, "3,20,2026-01-01 10:00:30,D1,1")
    await _tick(hass, 10)
    assert hass.states.get(CALL).state == "idle"
    assert api.get_call_status.await_count == polls, "no read on the end of a call"


async def test_polling_until_push_connects(hass: HomeAssistant):
    api = _api()
    pushes = []

    def unconnected_push(*args):
        push = FakePush(*args)
        push.connected.clear()
        pushes.append(push)
        return push

    api.push.side_effect = unconnected_push
    await _setup(hass, api)
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls

    pushes[0].connected.set()
    status = api.get_call_status.return_value
    api.get_call_status.side_effect = HikConnectError("timeout")
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    await _tick(hass, 8)
    # a failed poll does not end the polling yet
    assert api.get_call_status.await_count >= polls + 2
    api.get_call_status.side_effect = None
    api.get_call_status.return_value = status
    await _tick(hass, 4)
    polls = api.get_call_status.await_count
    await _tick(hass, 10)
    assert api.get_call_status.await_count == polls
    # no switching back to polling
    pushes[0].connected.clear()
    await _tick(hass, 10)
    assert api.get_call_status.await_count == polls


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
    assert hass.states.get(RING) is None
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls


async def _press(hass, button):
    await hass.services.async_call(
        "button", "press", {"entity_id": f"button.doorbell_{button}_call"}, blocking=True
    )


async def test_answered_on_another_device(hass: HomeAssistant):
    api = _api()
    api.answer_call, api.hangup_call = AsyncMock(), AsyncMock()
    await _setup(hass, api)
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    _send(api, "3,21,2026-01-01 10:00:05,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "answered on another device"
    await _tick(hass, 2)
    assert hass.states.get(CALL).state == "idle"

    # a failed answer of Home Assistant, another device answers then
    _send(api, "3,3,2026-01-01 10:01:00,D1,1")
    await hass.async_block_till_done()
    api.answer_call.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        await _press(hass, "answer")
    _send(api, "3,21,2026-01-01 10:01:05,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "answered on another device"
    await _tick(hass, 2)


async def test_answered_by_home_assistant(hass: HomeAssistant):
    api = _api()
    api.answer_call, api.hangup_call = AsyncMock(), AsyncMock()
    await _setup(hass, api)
    api.get_call_status.return_value = {"status": "ringing", "info": {"building_number": 1}}
    _send(api, "14,2026-01-01 10:00:00,D1,1,5,abc,1,")
    await hass.async_block_till_done()
    await _press(hass, "answer")
    # the same ring in another message does not forget the answer
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    _send(api, "3,21,2026-01-01 10:00:05,D1,1")
    await _tick(hass, 2)
    assert hass.states.get(CALL).state == "call in progress"
    assert hass.states.get(CALL).attributes["building_number"] == 1

    # no push ends a call Home Assistant hangs up
    await _press(hass, "hangup")
    assert hass.states.get(CALL).state == "idle"
    assert "building_number" not in hass.states.get(CALL).attributes


async def test_push_during_poll(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)

    async def slow_idle(*args, **kwargs):
        api.get_call_status.side_effect = None
        _send(api, "3,3,2026-01-01 10:00:00,D1,1")
        return {"status": "idle", "info": {}}

    entity = hass.data["sensor"].get_entity(CALL)
    entity._pushed = False
    api.get_call_status.side_effect = slow_idle
    await entity.async_update()
    assert entity.native_value == "ringing"
    await hass.async_block_till_done()


async def test_ring_after_missed_end(hass: HomeAssistant, monkeypatch):
    api = _api()
    await _setup(hass, api)
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    first = hass.states.get(RING).state
    # the end of the call never came, a ring a minute later is a new one
    monkeypatch.setattr("custom_components.hikconnect.event.RING_TIMEOUT", -1)
    _send(api, "3,3,2026-01-01 10:01:30,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state != first
