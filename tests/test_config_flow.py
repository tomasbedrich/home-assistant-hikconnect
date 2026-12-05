from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hikconnect.exceptions import CaptchaRequired, LoginError
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.hikconnect.const import DOMAIN

USER_INPUT = {"username": "u", "password": "p", "base_url": "https://api.hik-connect.com"}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _api(*login_results):
    api = MagicMock()
    api.__aenter__ = AsyncMock(return_value=api)
    api.__aexit__ = AsyncMock(return_value=False)
    api.login = AsyncMock(side_effect=login_results)
    api.get_captcha = AsyncMock(side_effect=[b"img1", b"img2"])
    return api


async def _user_step(hass, api):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch("custom_components.hikconnect.config_flow.HikConnect", return_value=api):
        return await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)


async def _captcha_step(hass, api, flow_id, code):
    with (
        patch("custom_components.hikconnect.config_flow.HikConnect", return_value=api),
        patch("custom_components.hikconnect.async_setup_entry", return_value=True),
    ):
        return await hass.config_entries.flow.async_configure(flow_id, {"captcha": code})


async def test_captcha(hass: HomeAssistant):
    api = _api(CaptchaRequired(), CaptchaRequired(), None)
    result = await _user_step(hass, api)
    assert result["step_id"] == "captcha"
    assert result["errors"] == {}
    assert "data:image/png;base64,aW1nMQ==" in result["description_placeholders"]["captcha"]
    api.get_captcha.assert_awaited_with("u")

    result = await _captcha_step(hass, api, result["flow_id"], "wrong")
    assert result["step_id"] == "captcha"
    assert result["errors"] == {"base": "captcha_failed"}
    assert "aW1nMg==" in result["description_placeholders"]["captcha"]

    result = await _captcha_step(hass, api, result["flow_id"], "ab12")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER_INPUT
    api.login.assert_awaited_with("u", "p", image_code="ab12")


async def test_captcha_wrong_password(hass: HomeAssistant):
    api = _api(CaptchaRequired(), LoginError())
    result = await _user_step(hass, api)
    result = await _captcha_step(hass, api, result["flow_id"], "ab12")
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "login_failed"}
