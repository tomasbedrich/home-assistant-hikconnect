from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from hikconnect.exceptions import IsapiError
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from test_camera import _agen, _api, _setup

ALARM = "alarm_control_panel.indoor_alarm"
SWITCH = "switch.indoor_relay_2"
BUTTON = "button.indoor_gate"
SCENE = "select.indoor_scene"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


class FakeStation:
    """Indoor station with a momentary and a permanent relay."""

    def __init__(self, alarm=True, scenes=True):
        self.relays = [
            {"id": 0, "name": "Gate", "is_on": False, "duration": 5},
            {"id": 1, "name": "", "is_on": False, "duration": 0},
        ]
        self.armed, self.scene, self.calls = False, 1, []
        self.api = api = _api()
        api.get_devices = lambda: _agen([{
            "id": "KH-1", "name": "Indoor", "serial": "D1", "type": "DS-KH6320", "version": "V1",
            "locks": {}, "local_ip": None, "wan_ip": None, "is_online": True, "wifi_signal": None,
            "update_available": False, "is_encrypted": False, "talk": 0, "relays": 2, "is_intercom": True,
        }])
        api.get_cameras = lambda serial: _agen([])
        api.get_relays = AsyncMock(side_effect=lambda *a: [dict(r) for r in self.relays])
        api.set_relay = AsyncMock(side_effect=self._set_relay)
        api.get_intercom_capabilities = AsyncMock(return_value={"alarm": alarm, "scenes": scenes})
        api.is_alarm_armed = AsyncMock(side_effect=lambda *a: self.armed)
        api.get_scene = AsyncMock(side_effect=lambda *a: self.scene)
        api.set_alarm_armed = AsyncMock(side_effect=self._set_armed)
        api.set_scene = AsyncMock(side_effect=self._set_scene)

    def _set_relay(self, serial, relay_id, is_on):
        self.calls.append(("relay", relay_id, is_on))
        self.relays[relay_id]["is_on"] = is_on

    def _set_armed(self, serial, armed):
        self.calls.append(("armed", armed))
        self.armed = armed

    def _set_scene(self, serial, scene):
        self.calls.append(("scene", scene))
        self.scene = scene


async def _call(hass, domain, service, entity_id):
    await hass.services.async_call(domain, service, {ATTR_ENTITY_ID: entity_id}, blocking=True)


async def _tick(hass, **delta):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(**delta))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_relays(hass: HomeAssistant):
    station = FakeStation()
    await _setup(hass, station.api)
    assert hass.states.async_entity_ids("switch") == [SWITCH]
    assert hass.states.get(SWITCH).state == "off"

    await _call(hass, "button", "press", BUTTON)
    await _call(hass, "switch", "turn_on", SWITCH)
    assert hass.states.get(SWITCH).state == "on"
    await _call(hass, "switch", "turn_off", SWITCH)
    assert hass.states.get(SWITCH).state == "off"
    assert station.calls == [("relay", 0, True), ("relay", 1, True), ("relay", 1, False)]

    station.api.set_relay.side_effect = IsapiError("rejected")
    with pytest.raises(HomeAssistantError, match="rejected"):
        await _call(hass, "switch", "turn_on", SWITCH)
    assert hass.states.get(SWITCH).state == "off"
    with pytest.raises(HomeAssistantError, match="rejected"):
        await _call(hass, "button", "press", BUTTON)

    station.api.get_relays.side_effect = IsapiError("offline")
    await _tick(hass, seconds=31)
    assert hass.states.get(SWITCH).state == "unavailable"


async def test_alarm(hass: HomeAssistant):
    station = FakeStation()
    await _setup(hass, station.api)
    assert hass.states.get(ALARM).state == "disarmed"
    assert hass.states.get(ALARM).attributes["supported_features"] == 2  # ARM_AWAY only
    await _call(hass, "alarm_control_panel", "alarm_arm_away", ALARM)
    assert hass.states.get(ALARM).state == "armed_away"
    await _call(hass, "alarm_control_panel", "alarm_disarm", ALARM)
    assert hass.states.get(ALARM).state == "disarmed"
    assert station.calls == [("armed", True), ("armed", False)]

    # changed on the indoor station
    station.armed = True
    await _tick(hass, seconds=31)
    assert hass.states.get(ALARM).state == "armed_away"


async def test_scene_does_not_arm(hass: HomeAssistant):
    station = FakeStation()
    await _setup(hass, station.api)
    assert hass.states.get(SCENE).state == "Stay"
    assert hass.states.get(SCENE).attributes["options"] == ["Stay", "Away", "Sleep", "Custom"]
    await hass.services.async_call(
        "select", "select_option", {ATTR_ENTITY_ID: SCENE, "option": "Sleep"}, blocking=True
    )
    assert station.calls == [("scene", 3)]
    assert hass.states.get(SCENE).state == "Sleep"
    assert hass.states.get(ALARM).state == "disarmed"

    # changed on the indoor station
    station.scene = 2
    await _tick(hass, seconds=31)
    assert hass.states.get(SCENE).state == "Away"


async def test_alarm_shows_only_confirmed_state(hass: HomeAssistant):
    station = FakeStation()
    await _setup(hass, station.api)
    station.api.set_alarm_armed.side_effect = IsapiError("set the password")
    with pytest.raises(HomeAssistantError, match="set the password"):
        await _call(hass, "alarm_control_panel", "alarm_arm_away", ALARM)
    assert hass.states.get(ALARM).state == "disarmed"

    # accepted, but the device stays disarmed
    station.api.set_alarm_armed.side_effect = None
    await _call(hass, "alarm_control_panel", "alarm_arm_away", ALARM)
    assert hass.states.get(ALARM).state == "disarmed"


async def test_alarm_without_scenes(hass: HomeAssistant):
    station = FakeStation(scenes=False)
    await _setup(hass, station.api)
    assert hass.states.get(SCENE) is None
    await _call(hass, "alarm_control_panel", "alarm_arm_away", ALARM)
    assert hass.states.get(ALARM).state == "armed_away"
    station.api.get_scene.assert_not_awaited()


async def test_scenes_without_alarm(hass: HomeAssistant):
    station = FakeStation(alarm=False)
    await _setup(hass, station.api)
    assert hass.states.get(ALARM) is None
    assert hass.states.get(SCENE).state == "Stay"
    station.api.is_alarm_armed.assert_not_awaited()


async def test_no_alarm(hass: HomeAssistant):
    station = FakeStation(alarm=False, scenes=False)
    await _setup(hass, station.api)
    assert hass.states.get(ALARM) is None and hass.states.get(SCENE) is None
    await _tick(hass, hours=1)
    assert station.api.get_intercom_capabilities.await_count == 1
    station.api.is_alarm_armed.assert_not_awaited()


async def test_offline_at_startup(hass: HomeAssistant):
    station = FakeStation()
    get_relays = station.api.get_relays.side_effect
    station.api.get_relays.side_effect = IsapiError("offline")
    station.api.get_intercom_capabilities.side_effect = IsapiError("offline")
    await _setup(hass, station.api)
    assert hass.states.get(ALARM) is None and hass.states.get(SWITCH) is None

    station.api.get_relays.side_effect = get_relays
    station.api.get_intercom_capabilities.side_effect = None
    await _tick(hass, seconds=31)
    assert hass.states.get(SWITCH).state == "off"
    assert hass.states.get(BUTTON) is not None
    await _tick(hass, minutes=31)
    assert hass.states.get(ALARM).state == "disarmed"
    assert hass.states.get(SCENE).state == "Stay"


async def test_relay_kind_changes_on_reload_only(hass: HomeAssistant):
    station = FakeStation()
    entry = await _setup(hass, station.api)
    station.relays[1]["duration"] = 3
    await _tick(hass, seconds=31)
    assert hass.states.get(SWITCH).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_scan_interval_option(hass: HomeAssistant):
    station = FakeStation()
    await _setup(hass, station.api, indoor_station_scan_interval_seconds=10)
    station.armed = True
    await _tick(hass, seconds=11)
    assert hass.states.get(ALARM).state == "armed_away"
