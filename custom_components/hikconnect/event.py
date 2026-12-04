"""Rings and alarms from push messages, see issue #86."""

import logging
import time

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .push import SIGNAL_PUSH

_LOGGER = logging.getLogger(__name__)

# a ring message after this time is a new ring even if its end was missed
RING_TIMEOUT = 60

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
    if not data["push"]:
        return
    entities: list[EventEntity] = []
    for device_info in data["coordinator"].data:
        entities += [RingEvent(device_info), AlarmEvent(device_info)]
    async_add_entities(entities)


class _PushEvent(EventEntity):
    _suffix = ""

    def __init__(self, device_info: dict):
        self._serial = device_info["serial"]
        self._attr_name = f"{device_info['name']} {self._suffix}"
        self._attr_unique_id = "-".join((DOMAIN, device_info["id"], self._suffix))
        self._attr_device_info = {"identifiers": {(DOMAIN, device_info["id"])}}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_PUSH, self._on_push))

    @callback
    def _on_push(self, event: dict) -> None:
        if event.get("serial") == self._serial:
            self._handle(event)

    def _handle(self, event: dict) -> None:
        raise NotImplementedError()


class RingEvent(_PushEvent):
    """A call from a door station starts ringing."""

    _suffix = "ring"
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = ["ring"]

    def __init__(self, device_info: dict):
        super().__init__(device_info)
        self._ringing_since: float | None = None

    def _handle(self, event: dict) -> None:
        if event["type"] != "call":
            return
        if event["status"] != "ringing":
            self._ringing_since = None
            return
        # one ring can come in more messages
        now = time.monotonic()
        if self._ringing_since is None or now - self._ringing_since > RING_TIMEOUT:
            self._ringing_since = now
            self._trigger_event("ring", {"channel": event["channel"]})
            self.async_write_ha_state()


class AlarmEvent(_PushEvent):
    """An alarm message, the same as the notifications of the app."""

    _suffix = "alarm"
    _attr_event_types = sorted({*ALARM_EVENTS.values(), "other"})

    def _handle(self, event: dict) -> None:
        if event["type"] != "alarm":
            return
        name = ALARM_EVENTS.get(event["alarm_type"], "other")
        attributes = {
            "alarm_type": event["alarm_type"],
            "channel": event["channel"],
            "message": event["message"],
        }
        self._trigger_event(name, attributes)
        self.async_write_ha_state()
