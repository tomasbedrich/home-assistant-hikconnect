"""Reactive session recovery for directed Hik-Connect API calls."""

import logging
from typing import Awaitable, Callable, TypeVar

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")


async def call_with_relogin(
    hass: HomeAssistant, api_call: Callable[[], Awaitable[_T]], description: str
) -> _T:
    """Run api_call(); on HTTP 401 force one fresh login and retry once.

    HTTP 401 can mean the Hik-Connect cloud revoked the session server-side while
    the client-side JWT still looks valid - the periodic relogin_if_needed() only
    looks at the JWT expiry. The relogin helper is called at most once per failure
    to avoid tripping CAPTCHA (code 1015). Residual failures raise
    HomeAssistantError instead of looking like success. Other errors are left to
    the caller.
    """
    try:
        return await api_call()
    except aiohttp.ClientResponseError as exc:
        if exc.status != 401:
            raise
        _LOGGER.warning(
            "Hik-Connect API returned 401 (session revoked server-side); forcing fresh login"
        )
        try:
            await hass.data[DOMAIN]["force_relogin"]()
        except Exception as login_err:
            raise HomeAssistantError(f"{description} FAILED: {login_err}") from login_err
        try:
            return await api_call()
        except Exception as retry_err:
            raise HomeAssistantError(f"{description} FAILED: {retry_err}") from retry_err
