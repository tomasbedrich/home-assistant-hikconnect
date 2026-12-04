import logging
import urllib.parse

import voluptuous as vol
from hikconnect.api import HikConnect
from hikconnect.exceptions import LoginError
from homeassistant import config_entries, core
from homeassistant.core import callback

from .const import (
    DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS,
    DEFAULT_USE_PUSH,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_schema = {
    vol.Required("username"): str,
    vol.Required("password"): str,
    vol.Required("base_url", default=HikConnect.BASE_URL): str,
}
DATA_SCHEMA = vol.Schema(_schema)


class InvalidBaseURL(ValueError):
    """Used to drive ConfigFlow from validate_input()."""


async def validate_input(hass: core.HomeAssistant, data: dict):
    """
    Validate the user input by logging into Hik-Connect.

    BEWARE: It mutates `data` to normalize `base_url`.

    Data has the keys from DATA_SCHEMA with values provided by the user.
    """
    url = urllib.parse.urlparse(data["base_url"])
    if url.path or url.params or url.query or url.fragment:
        raise InvalidBaseURL()
    if url.scheme not in ("http", "https"):
        raise InvalidBaseURL()
    data["base_url"] = f"{url.scheme}://{url.netloc}"  # normalize URL

    async with HikConnect() as api:
        api.BASE_URL = data["base_url"]
        await api.login(data["username"], data["password"])


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):

    VERSION = 2
    CONNECTION_CLASS = config_entries.CONN_CLASS_CLOUD_POLL

    async def async_step_user(self, user_input=None):
        """Handle the initial step of config flow initiated by user manually."""
        errors = {}
        if user_input is not None:
            try:
                await validate_input(self.hass, user_input)
                unique_id = user_input["username"]
                _LOGGER.info("Adding Hik-Connect config entry with unique_id=%s", unique_id)
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=unique_id, data=user_input)
            except LoginError as e:
                # to show hikconnect library exception in logs
                _LOGGER.exception("Hik-Connect login failed")
                errors["base"] = "login_failed"
            except InvalidBaseURL:
                errors["base_url"] = "invalid_base_url"
            except Exception:  # NOQA
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"

        return self.async_show_form(step_id="user", data_schema=DATA_SCHEMA, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Return the options flow handler."""
        return OptionsFlowHandler()


class OptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """Handle Hik-Connect options (scan interval, etc.)."""

    async def async_step_init(self, user_input=None):
        """Manage the options."""
        if user_input is not None:
            self._options = user_input
            return await self.async_step_devices()

        current_interval = self.config_entry.options.get(
            "scan_interval_minutes", DEFAULT_SCAN_INTERVAL_MINUTES
        )
        options_schema = vol.Schema(
            {
                vol.Required(
                    "scan_interval_minutes", default=current_interval
                ): vol.All(int, vol.Range(min=5, max=60)),
                vol.Required(
                    "indoor_station_scan_interval_seconds",
                    default=self.config_entry.options.get(
                        "indoor_station_scan_interval_seconds",
                        DEFAULT_INDOOR_STATION_SCAN_INTERVAL_SECONDS,
                    ),
                ): vol.All(int, vol.Range(min=10, max=3600)),
                vol.Required(
                    "use_push",
                    default=self.config_entry.options.get("use_push", DEFAULT_USE_PUSH),
                ): bool,
                vol.Optional(
                    "verification_code",
                    description={
                        "suggested_value": self.config_entry.options.get("verification_code")
                    },
                ): str,
            }
        )
        return self.async_show_form(step_id="init", data_schema=options_schema)

    async def async_step_devices(self, user_input=None):
        """Optional verification code of each device, overriding the global one."""
        devices = {
            device["serial"]: f"{device['name']} ({device['serial']})"
            for device in self.hass.data[DOMAIN]["coordinator"].data
            if any(camera["is_shown"] for camera in device["cameras"])
        }
        if not devices:
            return self.async_create_entry(title="", data=self._options)
        if user_input is not None:
            codes = {serial: code for serial, code in user_input.items() if code}
            return self.async_create_entry(
                title="", data={**self._options, "verification_codes": codes}
            )

        saved = self.config_entry.options.get("verification_codes", {})
        schema = vol.Schema(
            {
                vol.Optional(serial, description={"suggested_value": saved.get(serial)}): str
                for serial in devices
            }
        )
        return self.async_show_form(
            step_id="devices",
            data_schema=schema,
            description_placeholders={
                "devices": "\n".join(f"- {name}: {serial}" for serial, name in devices.items())
            },
        )
