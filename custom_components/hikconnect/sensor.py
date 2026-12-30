import asyncio
import json
import logging
from datetime import timedelta

import aiohttp
from hikconnect.api import HikConnect
from hikconnect.redact import mask_serial
from hikconnect.exceptions import HikConnectError
from homeassistant.components.sensor import (
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)
from .button import call_target
from .const import (
    DEFAULT_CALL_STATUS_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    SIGNAL_PUSH_CONFIRMED,
    SIGNAL_RING,
)
from .push import SIGNAL_CALL_ENDED, SIGNAL_PUSH

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL_TIMEOUT = timedelta(seconds=2.8)


def _patch_hikconnect_logger():
    """
    Discard a single log message from HikConnect.get_call_status() if log level is INFO.

    This is to prevent too verbose logging, because get_call_status() is called in the
    call status polling loop. It should remain working when explicitly desired by setting
    log level to DEBUG.
    """
    def log_filter(record: logging.LogRecord):
        return not (record.levelno == logging.INFO and "call status" in record.msg)

    hikconnect_logger = logging.getLogger("hikconnect.api")
    if hikconnect_logger.getEffectiveLevel() == logging.INFO:
        hikconnect_logger.addFilter(log_filter)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    data = hass.data[DOMAIN]
    api, coordinator, push = data["api"], data["coordinator"], data["push"]

    _patch_hikconnect_logger()

    scan_interval = timedelta(
        seconds=entry.options.get(
            "call_status_scan_interval_seconds",
            DEFAULT_CALL_STATUS_SCAN_INTERVAL_SECONDS,
        )
    )
    new_entities = []
    for device_info in coordinator.data:
        new_entities.append(CallStatusSensor(api, device_info, push, scan_interval))
        new_entities.append(LocalIpSensor(coordinator, device_info["id"]))
        new_entities.append(WanIpSensor(coordinator, device_info["id"]))
        new_entities.append(WifiSignalSensor(coordinator, device_info["id"]))

    if new_entities:
        async_add_entities(new_entities, update_before_add=True)


class CallStatusSensor(SensorEntity):
    """
    Represents a call status of an indoor station.
    """

    _attr_should_poll = False

    def __init__(
        self,
        api: HikConnect,
        device_info: dict,
        push=None,
        scan_interval: timedelta = timedelta(
            seconds=DEFAULT_CALL_STATUS_SCAN_INTERVAL_SECONDS
        ),
    ):
        super().__init__()
        self._api = api
        self._device_info = device_info
        self._push = push
        self._scan_interval = scan_interval
        self._push_seen = False  # a call push for the device proved that its calls are pushed
        self._push_count = 0
        self._confirmed = False
        self._attr_available = False

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_PUSH, self._on_push))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_CALL_ENDED, self._on_call_ended))
        self.async_on_remove(
            async_track_time_interval(self.hass, self._poll, self._scan_interval)
        )

    async def _poll(self, _now) -> None:
        await self.async_update()
        self.async_write_ha_state()

    @property
    def _serial(self) -> str:
        return self._device_info["serial"]

    def _push_confirmed(self) -> bool:
        confirmed = self._push_seen and self._push is not None and self._push.connected.is_set()
        if confirmed != self._confirmed:
            self._confirmed = confirmed
            _LOGGER.debug("Push of '%s' confirmed: %s", mask_serial(self._serial), confirmed)
            async_dispatcher_send(self.hass, SIGNAL_PUSH_CONFIRMED, self._serial, confirmed)
        return confirmed

    @callback
    def _on_call_ended(self, serial: str) -> None:
        # no push ends a call this client ended; a poll would see it
        if serial == self._serial and self._push_confirmed():
            self._idle()

    @callback
    def _idle(self) -> None:
        self._attr_native_value = "idle"
        self._attr_extra_state_attributes = {}
        self.async_write_ha_state()

    @callback
    def _set_status(self, status: str, channel: int | None = None) -> None:
        if status == "ringing" and self.native_value != "ringing":
            channel = channel or call_target(self._device_info)["channel_number"]
            async_dispatcher_send(self.hass, SIGNAL_RING, self._serial, channel)
        self._attr_native_value = status

    @callback
    def _on_push(self, event: dict) -> None:
        if event["type"] != "call" or event["serial"] != self._serial:
            return
        _LOGGER.debug("Call status of '%s' from push: %s", mask_serial(event["serial"]), event["status"])
        self._push_seen = True
        self._push_count += 1
        self._push_confirmed()
        self._attr_available = True
        if event["status"] == "idle":
            self._idle()
            return
        self._set_status(event["status"], event["channel"])
        self.async_write_ha_state()

    async def async_update(self) -> None:
        # only an idle device with a confirmed push needs no poll; a poll ends a call whose end no
        # push tells, e.g. an answered one or a ring whose hang-up push was lost
        confirmed = self._push_confirmed()
        if confirmed and self.native_value == "idle":
            return
        push_count = self._push_count
        res = await self._get_call_status()
        if self._push_count != push_count:
            return  # a push came during the poll, it is newer
        if not confirmed:
            if res:
                self._set_status(res["status"])
                self._attr_extra_state_attributes = res["info"]
            self._attr_available = bool(res)
            return
        if not res:
            return
        # a device can still report the ring after its end (issue #86), only a push tells a ring
        if res["status"] == "idle":
            _LOGGER.debug("Call of '%s' ended", mask_serial(self._serial))
            self._idle()
        elif res["status"] == "call in progress":
            self._set_status(res["status"])
        elif res["status"] == "ringing" and self.native_value == "ringing":
            self._attr_extra_state_attributes = res["info"]  # the caller info

    async def _get_call_status(self) -> dict | None:
        get_call_status_coro = self._api.get_call_status(
            self._device_info["serial"], **call_target(self._device_info)
        )
        try:
            return await asyncio.wait_for(get_call_status_coro, SCAN_INTERVAL_TIMEOUT.seconds)
        except (
            asyncio.TimeoutError,
            aiohttp.ClientError,
            HikConnectError,
            KeyError,
            json.decoder.JSONDecodeError,
        ):
            # hikconnect API errors are so frequent, that they can spam logs A LOT
            return None

    @property
    def name(self):
        return f"{self._device_info['name']} call status"  # TODO translate?

    @property
    def unique_id(self):
        return "-".join((DOMAIN, self._device_info["id"], "call-status"))

    @property
    def device_info(self):
        # https://developers.home-assistant.io/docs/device_registry_index/#device-properties
        return {
            "identifiers": {(DOMAIN, self._device_info["id"])},
        }

    @property
    def icon(self):
        if self.native_value == "idle":
            return "mdi:phone-hangup"
        elif self.native_value == "ringing":
            return "mdi:phone-ring"
        elif self.native_value == "call in progress":
            return "mdi:phone-in-talk"
        else:
            return "mdi:phone-alert"


class _DeviceFieldSensor(CoordinatorEntity, SensorEntity):
    """Base sensor backed by a single coordinator device field."""

    _field: str = ""
    _suffix: str = ""
    _icon: str = ""
    _name_suffix: str = ""

    # Diagnostic, off by default.
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: DataUpdateCoordinator, device_id: str):
        super().__init__(coordinator)
        self._device_id = device_id
        self._attr_unique_id = "-".join((DOMAIN, device_id, self._suffix))

    @property
    def _device_info_data(self) -> dict:
        for device in self.coordinator.data or []:
            if device.get("id") == self._device_id:
                return device
        return {}

    @property
    def name(self):
        name = self._device_info_data.get("name") or self._device_id
        return f"{name} {self._name_suffix}"

    @property
    def native_value(self):
        return self._device_info_data.get(self._field)

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._device_id)},
        }

    @property
    def icon(self):
        return self._icon


class LocalIpSensor(_DeviceFieldSensor):
    """LAN IP address reported by Hik-Connect cloud."""

    _field = "local_ip"
    _suffix = "local-ip"
    _icon = "mdi:ip-network"
    _name_suffix = "local IP"


class WanIpSensor(_DeviceFieldSensor):
    """Public/WAN IP address reported by Hik-Connect cloud."""

    _field = "wan_ip"
    _suffix = "wan-ip"
    _icon = "mdi:wan"
    _name_suffix = "WAN IP"


class WifiSignalSensor(_DeviceFieldSensor):
    """WiFi signal strength reported by the device (0-100)."""

    _field = "wifi_signal"
    _suffix = "wifi-signal"
    _icon = "mdi:wifi-strength-3"
    _name_suffix = "WiFi signal"

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
