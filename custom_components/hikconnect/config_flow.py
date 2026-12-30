import logging
import urllib.parse
from base64 import b64encode

import voluptuous as vol
from hikconnect.api import HikConnect
from hikconnect.exceptions import CaptchaRequired, LoginError
from homeassistant import config_entries, core
from homeassistant.core import callback

from .const import (
    DEFAULT_CALL_STATUS_SCAN_INTERVAL_SECONDS,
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


async def validate_input(hass: core.HomeAssistant, data: dict, image_code: str = ""):
    """
    Validate the user input by logging into Hik-Connect.

    BEWARE: It mutates `data` to normalize `base_url`.

    Data has the keys from DATA_SCHEMA with values provided by the user.
    Returns the CAPTCHA image when the login needs a CAPTCHA code.
    """
    url = urllib.parse.urlparse(data["base_url"])
    if url.path or url.params or url.query or url.fragment:
        raise InvalidBaseURL()
    if url.scheme not in ("http", "https"):
        raise InvalidBaseURL()
    data["base_url"] = f"{url.scheme}://{url.netloc}"  # normalize URL

    async with HikConnect() as api:
        api.BASE_URL = data["base_url"]
        try:
            await api.login(data["username"], data["password"], image_code=image_code)
        except CaptchaRequired as e:
            _LOGGER.info("Hik-Connect login needs a CAPTCHA code: %s", e)
            return await api.get_captcha(data["username"])
    return None


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):

    VERSION = 2

    _user_input: dict
    _captcha: bytes | None = None

    async def async_step_user(self, user_input=None):
        """Handle the initial step of config flow initiated by user manually."""
        errors = {}
        if user_input is not None:
            self._user_input = user_input
            errors = await self._async_login()
            if not errors:
                return await self._async_create_entry()
            if self._captcha:
                return await self.async_step_captcha()

        return self.async_show_form(step_id="user", data_schema=DATA_SCHEMA, errors=errors)

    async def async_step_captcha(self, user_input=None):
        """Ask for the CAPTCHA code like the app."""
        errors = {}
        if user_input is not None:
            errors = await self._async_login(user_input["captcha"])
            if not errors:
                return await self._async_create_entry()
            if not self._captcha:
                return self.async_show_form(
                    step_id="user", data_schema=DATA_SCHEMA, errors=errors
                )

        return self.async_show_form(
            step_id="captcha",
            data_schema=vol.Schema({vol.Required("captcha"): str}),
            errors=errors,
            description_placeholders={
                "captcha": f"![CAPTCHA](data:image/png;base64,{b64encode(self._captcha).decode()})"
            },
        )

    async def _async_login(self, image_code=""):
        """Log in with the user input, return the form errors."""
        self._captcha = None
        try:
            self._captcha = await validate_input(self.hass, self._user_input, image_code)
        except LoginError:
            # to show hikconnect library exception in logs
            _LOGGER.exception("Hik-Connect login failed")
            return {"base": "login_failed"}
        except InvalidBaseURL:
            return {"base_url": "invalid_base_url"}
        except Exception:  # NOQA
            _LOGGER.exception("Unexpected exception")
            return {"base": "unknown"}
        if self._captcha and image_code:
            return {"base": "captcha_failed"}
        if self._captcha:
            return {"base": "captcha_required"}
        return {}

    async def _async_create_entry(self):
        unique_id = self._user_input["username"]
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=unique_id, data=self._user_input)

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
                    "call_status_scan_interval_seconds",
                    default=self.config_entry.options.get(
                        "call_status_scan_interval_seconds",
                        DEFAULT_CALL_STATUS_SCAN_INTERVAL_SECONDS,
                    ),
                ): vol.All(int, vol.Range(min=1, max=3600)),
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
