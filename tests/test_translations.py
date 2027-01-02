import json
import re
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.hikconnect.event import ALARM_EVENTS
from test_camera import _api, _setup

TRANSLATIONS = Path(__file__).parent.parent / "custom_components/hikconnect/translations"


def _load(language: str) -> dict:
    return json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))


def _keys(data, path=()):
    if not isinstance(data, dict):
        return {path}
    return {key for name, value in data.items() for key in _keys(value, (*path, name))}


@pytest.mark.parametrize("language", ["cs", "es", "fi", "pl"])
def test_translation_is_complete(language):
    translation = _load(language)
    services = translation.pop("services")  # the English texts are in services.yaml
    english = _load("en")
    assert _keys(translation) == _keys(english)
    for path in _keys(english):
        assert _placeholders(translation, path) == _placeholders(english, path), path
    yaml = (TRANSLATIONS.parent / "services.yaml").read_text(encoding="utf-8")
    assert set(services) == {line[:-1] for line in yaml.splitlines() if line.endswith(":") and line[0] != " "}


def _placeholders(data, path):
    for key in path:
        data = data[key]
    return sorted(re.findall(r"{\w+}", data))


def test_alarm_events_are_translated():
    states = _load("en")["entity"]["event"]["alarm"]["state_attributes"]["event_type"]["state"]
    assert set(states) == {*ALARM_EVENTS.values(), "other"}


async def test_czech_names_keep_registered_entity_ids(hass: HomeAssistant):
    hass.config.language = "cs"
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", "hikconnect", "hikconnect-DS-KV-1-call-status", suggested_object_id="doorbell_call_status"
    )
    await _setup(hass, _api())
    assert hass.states.get("sensor.doorbell_call_status").attributes["friendly_name"] == "Doorbell Stav hovoru"
