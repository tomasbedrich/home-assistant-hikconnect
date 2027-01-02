"""Rings from the call status, alarms from push messages, see issue #86."""

import logging

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_RING
from .push import SIGNAL_PUSH

_LOGGER = logging.getLogger(__name__)

# common codes of AlarmType of the app, the rest is "other" with the code in `alarm_type`
ALARM_EVENTS = {
    10002: "motion",
    10006: "gas",
    10008: "water",
    10010: "pir",
    10011: "tamper",
    10013: "line_crossing",
    10014: "intrusion",
    10015: "face",
    10016: "doorbell",
    10019: "door_contact",
    10029: "region_entrance",
    10062: "call",
    10069: "door_open",
    10072: "door_open_abnormal",
    12048: "disarmed",
    12049: "armed",
    12056: "stay_armed",
    12121: "panic",
    12127: "zone_alarm",
    12635: "smoke",
    13046: "call_not_answered",
    13047: "call_answered",
    13371: "lock_open",
    13372: "lock_close",
    30010: "offline",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN]
    entities: list[EventEntity] = []
    for device_info in data["coordinator"].data:
        entities.append(RingEvent(device_info))
        if data["push"]:
            entities.append(AlarmEvent(device_info))
    async_add_entities(entities)


class _DeviceEvent(EventEntity):
    _attr_has_entity_name = True
    _suffix = ""

    def __init__(self, device_info: dict):
        self._serial = device_info["serial"]
        self._attr_translation_key = self._suffix
        self._attr_unique_id = "-".join((DOMAIN, device_info["id"], self._suffix))
        self._attr_device_info = {"identifiers": {(DOMAIN, device_info["id"])}}


class RingEvent(_DeviceEvent):
    """The call status sensor of the device became ringing, by a push or a poll."""

    _suffix = "ring"
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = ["ring"]

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_RING, self._on_ring))

    @callback
    def _on_ring(self, serial: str, channel: int) -> None:
        if serial == self._serial:
            self._trigger_event("ring", {"channel": channel})
            self.async_write_ha_state()


class AlarmEvent(_DeviceEvent):
    """An alarm message, the same as the notifications of the app."""

    _suffix = "alarm"
    _attr_event_types = sorted({*ALARM_EVENTS.values(), "other"})

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_PUSH, self._on_push))

    @callback
    def _on_push(self, event: dict) -> None:
        if event.get("serial") != self._serial or event["type"] != "alarm":
            return
        name = ALARM_EVENTS.get(event["alarm_type"], "other")
        attributes = {
            "alarm_type": event["alarm_type"],
            "channel": event["channel"],
            "message": event["message"],
        }
        self._trigger_event(name, attributes)
        self.async_write_ha_state()
