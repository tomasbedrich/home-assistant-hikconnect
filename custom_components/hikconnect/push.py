"""Push messages of the Hik-Connect cloud (LongLink of the app), see issue #86."""

import logging

from hikconnect.api import HikConnect
from hikconnect.push import Push, parse_message
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# dispatcher signal with the parsed message, see hikconnect.push.parse_message
SIGNAL_PUSH = f"{DOMAIN}_push"


async def async_start_push(hass: HomeAssistant, entry: ConfigEntry, api: HikConnect) -> Push:
    """Connect in the background, the push client ID survives restarts in the storage."""
    store: Store[dict] = Store(hass, 1, f"{DOMAIN}.push.{entry.entry_id}")
    state = await store.async_load() or {}

    @callback
    def on_state(new_state: dict) -> None:
        store.async_delay_save(lambda: new_state, 1)

    @callback
    def on_message(message: dict) -> None:
        parsed = parse_message(message)
        _LOGGER.debug(
            "Push message: %s", {k: v for k, v in parsed.items() if k != "content"}
        )
        async_dispatcher_send(hass, SIGNAL_PUSH, {**parsed, "message": message.get("alert")})

    push = api.push(on_message, state, on_state)
    entry.async_create_background_task(hass, push.run(), f"{DOMAIN} push")
    return push
