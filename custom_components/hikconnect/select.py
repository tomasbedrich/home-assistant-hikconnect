from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AlarmCoordinator, add_when_available

# Named as in the Hik-Connect app, IDs as in the ISAPI
SCENES = {1: "Stay", 2: "Away", 3: "Sleep", 4: "Custom"}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    for coordinator in hass.data[DOMAIN]["alarm_coordinators"]:

        def create(coordinator=coordinator):
            data = coordinator.data
            return {"scene": SceneSelect(coordinator)} if data and data["scene"] is not None else {}

        add_when_available(entry, coordinator, async_add_entities, create)


class SceneSelect(CoordinatorEntity[AlarmCoordinator], SelectEntity):
    """
    Represents the scene of an indoor station, i.e. which zones are guarded when armed.

    Changing it does not arm or disarm the alarm, the same as in the Hik-Connect app.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "scene"
    _attr_icon = "mdi:home-switch"
    _attr_options = list(SCENES.values())

    def __init__(self, coordinator: AlarmCoordinator) -> None:
        super().__init__(coordinator)
        device_id = coordinator.device_info["id"]
        self._attr_unique_id = f"{DOMAIN}-{device_id}-scene"
        self._attr_device_info = {"identifiers": {(DOMAIN, device_id)}}

    @property
    def current_option(self) -> str | None:
        return SCENES.get(self.coordinator.data["scene"])

    async def async_select_option(self, option: str) -> None:
        scene = next(scene for scene, name in SCENES.items() if name == option)
        await self.coordinator.execute((self.coordinator.api.set_scene, scene))
