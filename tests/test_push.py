from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from test_camera import _api, _setup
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


async def test_call_status_from_push(hass: HomeAssistant, monkeypatch):
    api = _api()
    await _setup(hass, api)
    assert hass.states.get(CALL).state == "idle"
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls, "polling until the push delivers a call"

    api.get_call_status.return_value = {"status": "ringing", "info": {"building_number": 1}}
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    assert hass.states.get(CALL).state == "ringing"
    assert hass.states.get(CALL).attributes["building_number"] == 1
    assert hass.states.get(RING).attributes["event_type"] == "ring"
    ring_time = hass.states.get(RING).state
    # the same ring in another message
    _send(api, "14,2026-01-01 10:00:00,D1,1,5,abc,1,")
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == ring_time

    # polled until the call ends
    polls = api.get_call_status.await_count
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls
    api.get_call_status.return_value = {"status": "idle", "info": {}}
    monkeypatch.setattr("custom_components.hikconnect.sensor.POLL_AFTER_PUSH", -1)
    _send(api, "3,20,2026-01-01 10:00:30,D1,1")
    await _tick(hass, 4)
    assert hass.states.get(CALL).state == "idle"

    # no polling while the push tells about calls
    polls = api.get_call_status.await_count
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


async def test_lagging_poll_keeps_ringing(hass: HomeAssistant):
    api = _api()
    await _setup(hass, api)
    # the cloud does not know about the call yet
    _send(api, "3,3,2026-01-01 10:00:00,D1,1")
    await hass.async_block_till_done()
    assert api.get_call_status.await_count >= 2
    assert hass.states.get(CALL).state == "ringing"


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


async def test_hang_up_while_device_still_rings(hass: HomeAssistant):
    # issue #86: the device reported the ring 0.2 s after the "hang up" push
    api = _api()
    await _setup(hass, api)
    api.get_call_status.return_value = {"status": "ringing", "info": {}}
    _send(api, "14,2026-01-01 10:00:00,D1,0,4,abc,1,")
    await hass.async_block_till_done()
    polls = api.get_call_status.await_count
    _send(api, "3,20,2026-01-01 10:00:06,D1,0")
    await hass.async_block_till_done()
    assert api.get_call_status.await_count == polls, "no caller info after the end of a call"
    assert hass.states.get(CALL).state == "idle"
    await _tick(hass, 4)
    assert api.get_call_status.await_count > polls
    assert hass.states.get(CALL).state == "idle"
