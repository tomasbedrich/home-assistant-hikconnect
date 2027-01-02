from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from hikconnect.exceptions import UnlockError
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from test_camera import _api, _setup

LOCK = "lock.entrance_lock"


async def _unlock(hass):
    await hass.services.async_call(
        "lock", "unlock", {ATTR_ENTITY_ID: LOCK}, blocking=True
    )


async def test_unlock_retries_a_rejected_command(hass: HomeAssistant):
    api = _api()
    api.unlock = AsyncMock(side_effect=[UnlockError("device network abnormal"), None])
    await _setup(hass, api)
    with patch("custom_components.hikconnect.lock.asyncio.sleep", AsyncMock()) as sleep:
        await _unlock(hass)
    assert api.unlock.await_count == 2
    sleep.assert_awaited_once_with(8)
    assert hass.states.get(LOCK).state == "unlocked"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert hass.states.get(LOCK).state == "locked"


async def test_unlock_gives_up_after_attempts(hass: HomeAssistant):
    api = _api()
    api.unlock = AsyncMock(side_effect=UnlockError("device network abnormal"))
    await _setup(hass, api)
    with patch("custom_components.hikconnect.lock.asyncio.sleep", AsyncMock()) as sleep:
        with pytest.raises(HomeAssistantError, match="device network abnormal"):
            await _unlock(hass)
    assert api.unlock.await_count == 3
    assert sleep.await_count == 2
    assert hass.states.get(LOCK).state == "locked"


async def test_unlock_does_not_retry_a_timeout(hass: HomeAssistant):
    api = _api()
    api.unlock = AsyncMock(side_effect=TimeoutError())
    await _setup(hass, api)
    with patch("custom_components.hikconnect.lock.asyncio.sleep", AsyncMock()) as sleep:
        with pytest.raises(HomeAssistantError):
            await _unlock(hass)
    assert api.unlock.await_count == 1
    sleep.assert_not_awaited()
    assert hass.states.get(LOCK).state == "locked"
