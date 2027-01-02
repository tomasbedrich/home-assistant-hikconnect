from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RelayCoordinator, add_when_available


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    for coordinator in hass.data[DOMAIN]["relay_coordinators"]:

        def create(coordinator=coordinator):
            return {
                relay_id: RelaySwitch(coordinator, relay_id)
                for relay_id, is_momentary in coordinator.is_momentary.items()
                if not is_momentary
            }

        add_when_available(entry, coordinator, async_add_entities, create)


class RelaySwitch(CoordinatorEntity[RelayCoordinator], SwitchEntity):
    """
    Represents a relay of an indoor station which stays on until turned off.

    Relays which turn themselves off are buttons.
    """

    _attr_has_entity_name = True
    _attr_icon = "mdi:electric-switch"
    _attr_translation_key = "relay"

    def __init__(self, coordinator: RelayCoordinator, relay_id: int) -> None:
        super().__init__(coordinator)
        self._relay_id = relay_id
        self._attr_translation_placeholders = {"number": str(relay_id + 1)}
        device_id = coordinator.device_info["id"]
        self._attr_unique_id = f"{DOMAIN}-{device_id}-relay-{relay_id}"
        self._attr_device_info = {"identifiers": {(DOMAIN, device_id)}}
        if name := coordinator.data[relay_id]["name"]:
            self._attr_name = name

    @property
    def available(self) -> bool:
        return super().available and self._relay_id in self.coordinator.data

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data[self._relay_id]["is_on"]

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.execute((self.coordinator.api.set_relay, self._relay_id, True))

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.execute((self.coordinator.api.set_relay, self._relay_id, False))
