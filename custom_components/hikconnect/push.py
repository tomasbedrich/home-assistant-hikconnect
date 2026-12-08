"""Push messages of the Hik-Connect cloud (LongLink of the app), see issue #86."""

import asyncio
import logging

from hikconnect.api import HikConnect
from hikconnect.push import Push, parse_message
from hikconnect.redact import redact
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# dispatcher signal with the parsed message, see hikconnect.push.parse_message
SIGNAL_PUSH = f"{DOMAIN}_push"
# serial of a device whose call Home Assistant ended, the app closes its ring page too
SIGNAL_CALL_ENDED = f"{DOMAIN}_call_ended"


async def async_start_push(
    hass: HomeAssistant, entry: ConfigEntry, api: HikConnect
) -> tuple[Push, asyncio.Task]:
    """Connect in the background, the push client ID survives restarts in the config entry."""

    @callback
    def on_state(new_state: dict) -> None:
        # at once, a reload must not create another push client
        hass.config_entries.async_update_entry(entry, data={**entry.data, "push": new_state})

    if "push" not in entry.data:
        # kept in a storage file up to 3.5.1
        store: Store[dict] = Store(hass, 1, f"{DOMAIN}.push.{entry.entry_id}")
        on_state(await store.async_load() or {})
        await store.async_remove()
    state = entry.data["push"]

    @callback
    def on_message(message: dict) -> None:
        parsed = parse_message(message)
        _LOGGER.debug(
            "Push message: %s",
            redact({k: v for k, v in parsed.items() if k not in ("content", "message")}),
        )
        async_dispatcher_send(hass, SIGNAL_PUSH, parsed)

    push = api.push(on_message, state, on_state)
    task = entry.async_create_background_task(hass, push.run(), f"{DOMAIN} push")
    return push, task
