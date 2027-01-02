import logging

from hikconnect.api import HikConnect
from hikconnect.exceptions import CallError
from hikconnect.redact import mask_serial, redact_error
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import RelayCoordinator, add_when_available
from .push import SIGNAL_CALL_ENDED
from .session import call_with_relogin

_LOGGER = logging.getLogger(__name__)

# What a device answers to hang up or reject when no call is running: "noRequest", which the library
# words as "no call in progress", see docs/architecture.md
NO_CALL_TO_END = ("no call in progress",)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN]
    api, coordinator = data["api"], data["coordinator"]

    new_entities = []
    for device_info in coordinator.data:
        new_entities.append(AnswerCallButton(api, device_info))
        new_entities.append(CancelCallButton(api, device_info))
        new_entities.append(HangupCallButton(api, device_info))

    if new_entities:
        async_add_entities(new_entities, update_before_add=True)

    for relay_coordinator in data["relay_coordinators"]:

        def create(coordinator=relay_coordinator):
            return {
                relay_id: RelayButton(coordinator, relay_id)
                for relay_id, is_momentary in coordinator.is_momentary.items()
                if is_momentary
            }

        add_when_available(entry, relay_coordinator, async_add_entities, create)


def call_target(device_info: dict) -> dict:
    """The app signals the call on the first camera channel of support_isapi devices."""
    cameras = device_info.get("cameras") or [{"channel_number": 1}]
    return {"isapi": device_info.get("isapi", False), "channel_number": cameras[0]["channel_number"]}


async def end_call(hass: HomeAssistant, api: HikConnect, device_info: dict, hangup: bool) -> None:
    """Hang up or reject, no push ends a call this client ended."""
    operation = api.hangup_call if hangup else api.cancel_call
    try:
        await operation(device_info["serial"], **call_target(device_info))
    except CallError as exc:
        # There is no call to end, e.g. the device ended it itself after the door was opened. That is
        # the wanted state, so clear the call status instead of failing every press.
        if not any(reason in str(exc) for reason in NO_CALL_TO_END):
            raise
        _LOGGER.debug("No call to end on %s, treating it as ended: %s", mask_serial(device_info["serial"]), redact_error(exc))
    async_dispatcher_send(hass, SIGNAL_CALL_ENDED, device_info["serial"])


def call_failed(exc: Exception) -> HomeAssistantError:
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="call_failed", translation_placeholders={"error": redact_error(exc)}
    )


class AnswerCallButton(ButtonEntity):
    """
    Represents a answer call operation of an indoor station.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "answer_call"

    def __init__(self, api: HikConnect, device_info: dict):
        super().__init__()
        self._api = api
        self._device_info = device_info

    async def async_press(self) -> None:
        try:
            await call_with_relogin(
                self.hass,
                lambda: self._api.answer_call(
                    self._device_info["serial"], **call_target(self._device_info)
                ),
                f"Answer call on {self._device_info['name']}",
            )
        except CallError as exc:
            raise call_failed(exc) from exc

    @property
    def unique_id(self):
        return "-".join((DOMAIN, self._device_info["id"], "answer-call"))

    @property
    def device_info(self):
        # https://developers.home-assistant.io/docs/device_registry_index/#device-properties
        return {
            "identifiers": {(DOMAIN, self._device_info["id"])},
        }

    @property
    def icon(self):
        return "mdi:phone"
        

class CancelCallButton(ButtonEntity):
    """
    Represents a cancel call operation of an indoor station.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "cancel_call"

    def __init__(self, api: HikConnect, device_info: dict):
        super().__init__()
        self._api = api
        self._device_info = device_info

    async def async_press(self) -> None:
        try:
            await call_with_relogin(
                self.hass,
                lambda: end_call(self.hass, self._api, self._device_info, hangup=False),
                f"Cancel call on {self._device_info['name']}",
            )
        except CallError as exc:
            raise call_failed(exc) from exc

    @property
    def unique_id(self):
        return "-".join((DOMAIN, self._device_info["id"], "cancel-call"))

    @property
    def device_info(self):
        # https://developers.home-assistant.io/docs/device_registry_index/#device-properties
        return {
            "identifiers": {(DOMAIN, self._device_info["id"])},
        }

    @property
    def icon(self):
        return "mdi:phone-hangup"


class HangupCallButton(ButtonEntity):
    """
    Represents a hangup call operation of an indoor station.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "hangup_call"

    def __init__(self, api: HikConnect, device_info: dict):
        super().__init__()
        self._api = api
        self._device_info = device_info

    async def async_press(self) -> None:
        try:
            await call_with_relogin(
                self.hass,
                lambda: end_call(self.hass, self._api, self._device_info, hangup=True),
                f"Hangup call on {self._device_info['name']}",
            )
        except CallError as exc:
            raise call_failed(exc) from exc

    @property
    def unique_id(self):
        return "-".join((DOMAIN, self._device_info["id"], "hangup-call"))

    @property
    def device_info(self):
        # https://developers.home-assistant.io/docs/device_registry_index/#device-properties
        return {
            "identifiers": {(DOMAIN, self._device_info["id"])},
        }

    @property
    def icon(self):
        return "mdi:phone-hangup"


class RelayButton(ButtonEntity):
    """
    Represents a relay of an indoor station which turns itself off after a configured time.

    Relays which stay on are switches.
    """

    _attr_has_entity_name = True
    _attr_icon = "mdi:electric-switch"
    _attr_translation_key = "relay"

    def __init__(self, coordinator: RelayCoordinator, relay_id: int) -> None:
        super().__init__()
        self._coordinator = coordinator
        self._relay_id = relay_id
        self._attr_translation_placeholders = {"number": str(relay_id + 1)}
        device_id = coordinator.device_info["id"]
        self._attr_unique_id = f"{DOMAIN}-{device_id}-relay-{relay_id}"
        self._attr_device_info = {"identifiers": {(DOMAIN, device_id)}}
        if name := coordinator.data[relay_id]["name"]:
            self._attr_name = name

    async def async_press(self) -> None:
        await self._coordinator.execute((self._coordinator.api.set_relay, self._relay_id, True))
