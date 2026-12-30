from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from hikconnect.exceptions import LoginError
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.hikconnect.const import DOMAIN
from test_camera import _agen, _api, _setup

ANSWER = "button.doorbell_answer_call"
LOCK = "lock.entrance_lock"


def _401() -> aiohttp.ClientResponseError:
    return aiohttp.ClientResponseError(
        request_info=MagicMock(), history=(), status=401, message="Unauthorized"
    )


async def _press(hass, entity_id):
    await hass.services.async_call(
        "button", "press", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def test_coordinator_relogins_once_on_401(hass: HomeAssistant):
    api = _api()
    api.refresh_login = AsyncMock()
    devices = None
    first = True

    def get_devices():
        nonlocal first
        if first:
            first = False

            async def failing():
                raise _401()
                yield  # pragma: no cover

            return failing()
        return _agen([{
            "id": "DS-KV-1", "name": "Doorbell", "serial": "D1", "type": "DS-KV6113",
            "version": "V1", "locks": {1: 1}, "local_ip": None, "wan_ip": None,
            "is_online": True, "wifi_signal": None, "update_available": False,
            "is_encrypted": False, "talk": 1, "relays": 0, "is_intercom": False,
        }])

    api.get_devices = get_devices
    await _setup(hass, api)
    api.refresh_login.assert_awaited_once()
    assert hass.states.get("button.doorbell_answer_call") is not None


async def test_force_relogin_falls_back_to_full_login(hass: HomeAssistant):
    api = _api()
    api.refresh_login = AsyncMock(side_effect=LoginError("refresh expired"))
    await _setup(hass, api)
    api.login = AsyncMock()
    await hass.data[DOMAIN]["force_relogin"]()
    api.login.assert_awaited_once_with("u", "p")


async def test_button_relogins_once_on_401(hass: HomeAssistant):
    api = _api()
    api.refresh_login = AsyncMock()
    api.answer_call = AsyncMock(side_effect=[_401(), None])
    await _setup(hass, api)
    await _press(hass, ANSWER)
    assert api.answer_call.await_count == 2
    api.refresh_login.assert_awaited_once()


async def test_button_does_not_loop_on_second_401(hass: HomeAssistant):
    api = _api()
    api.refresh_login = AsyncMock()
    api.answer_call = AsyncMock(side_effect=[_401(), _401()])
    await _setup(hass, api)
    with pytest.raises(HomeAssistantError, match="Answer call on Doorbell FAILED"):
        await _press(hass, ANSWER)
    assert api.answer_call.await_count == 2
    api.refresh_login.assert_awaited_once()


async def test_lock_relogins_once_on_401(hass: HomeAssistant):
    api = _api()
    api.refresh_login = AsyncMock()
    api.unlock = AsyncMock(side_effect=[_401(), None])
    await _setup(hass, api)
    await hass.services.async_call(
        "lock", "unlock", {ATTR_ENTITY_ID: LOCK}, blocking=True
    )
    assert api.unlock.await_count == 2
    api.refresh_login.assert_awaited_once()
    assert hass.states.get(LOCK).state == "unlocked"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
