import logging
from datetime import timedelta
from typing import Callable

import aiohttp
from hikconnect.api import HikConnect
from hikconnect.redact import mask_serial, redact_error
from hikconnect.exceptions import HikConnectError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS, DOMAIN

_LOGGER = logging.getLogger(__name__)

CAPABILITIES_RETRY_INTERVAL = timedelta(minutes=30)

API_ERRORS = (HikConnectError, aiohttp.ClientError, TimeoutError, ValueError)


class IndoorStationCoordinator(DataUpdateCoordinator):
    """Polls one feature of an indoor station."""

    feature = ""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: HikConnect, device_info: dict
    ) -> None:
        # There is no known push for these, see issue #86. Changes made on the indoor station
        # itself are visible after this time.
        self.scan_interval = timedelta(
            seconds=entry.options.get(
                "indoor_station_scan_interval_seconds", DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS
            )
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {self.feature} of {device_info['name']}",
            update_interval=self.scan_interval,
        )
        self.api = api
        self.device_info = device_info
        self.serial = device_info["serial"]

    async def _async_update_data(self):
        try:
            return await self._fetch()
        except API_ERRORS as exc:
            # UpdateFailed is logged only for the first time
            _LOGGER.debug("Update of %s failed: %s", self.name, redact_error(exc))
            raise UpdateFailed(redact_error(exc)) from exc

    async def _fetch(self):
        raise NotImplementedError()

    async def execute(self, *commands) -> None:
        """Run commands in order and load what the device really did, even after a failure."""
        try:
            for command, *args in commands:
                _LOGGER.debug("Controlling %s: %s %s", self.name, command, args)
                await command(self.serial, *args)
        except API_ERRORS as exc:
            _LOGGER.debug("Control of %s failed", self.name, exc_info=True)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=f"{self.feature}_failed",
                translation_placeholders={
                    "name": self.device_info["name"],
                    "error": str(exc) or type(exc).__name__,
                },
            ) from exc
        finally:
            await self.async_refresh()
            _LOGGER.debug("State of %s after the command: %s", self.name, self.data)


class RelayCoordinator(IndoorStationCoordinator):
    """Data are relays by their ID."""

    feature = "relays"

    def __init__(self, *args) -> None:
        super().__init__(*args)
        # The duration can be changed on the device. Entities are created by the first one, it is
        # applied after reload of the integration.
        self.is_momentary: dict[int, bool] = {}

    async def _fetch(self) -> dict[int, dict]:
        relays = await self.api.get_relays(self.serial, self.device_info["relays"])
        for relay in relays:
            self.is_momentary.setdefault(relay["id"], relay["duration"] > 0)
        if relays and all(self.is_momentary.values()):
            self.update_interval = None  # buttons have no state
        _LOGGER.debug("Relays of '%s': %s, momentary: %s", mask_serial(self.serial), relays, self.is_momentary)
        return {relay["id"]: relay for relay in relays}


class AlarmCoordinator(IndoorStationCoordinator):
    """Data are `armed` and `scene`, each None if not supported, or None if neither is."""

    feature = "alarm"
    capabilities: dict | None = None

    async def _fetch(self) -> dict | None:
        if self.capabilities is None:
            # not every intercom answers this, do not ask so often
            self.update_interval = CAPABILITIES_RETRY_INTERVAL
            self.capabilities = await self.api.get_intercom_capabilities(self.serial)
            supported = self.capabilities["alarm"] or self.capabilities["scenes"]
            self.update_interval = self.scan_interval if supported else None
            _LOGGER.info("Capabilities of '%s': %s", mask_serial(self.serial), self.capabilities)
        if not (self.capabilities["alarm"] or self.capabilities["scenes"]):
            return None
        return {
            "armed": (
                await self.api.is_alarm_armed(self.serial) if self.capabilities["alarm"] else None
            ),
            "scene": (
                await self.api.get_scene(self.serial) if self.capabilities["scenes"] else None
            ),
        }


def add_when_available(
    entry: ConfigEntry,
    coordinator: IndoorStationCoordinator,
    async_add_entities: AddEntitiesCallback,
    create: Callable[[], dict[str, Entity]],
) -> None:
    """Add entities now or later, the device may be offline when the integration starts."""
    added: set[str] = set()

    @callback
    def add() -> None:
        new = {key: entity for key, entity in create().items() if key not in added}
        added.update(new)
        if new:
            async_add_entities(new.values())

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))
