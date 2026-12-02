"""UI setup, SMS login, reauthentication and integration options."""

import asyncio
import re
from time import monotonic
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_CODE, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import AuthenticationExpired, CloudClient, CloudError, RateLimited, Rejected
from .const import (
    CONF_ALLOW_HEATING,
    CONF_CAMERA_RESOLUTION,
    CONF_ENABLE_CAMERA,
    CONF_PHONE,
    CONF_USER_ID,
    DOMAIN,
)
from .i9 import CAMERA_RESOLUTIONS, DEFAULT_CAMERA_RESOLUTION
from .profiles import PROFILES

_PHONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEL)
        )
    }
)
_CODE_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_CODE): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="one-time-code")
        ),
        vol.Optional("resend", default=False): bool,
    }
)
_RESEND_INTERVAL = 60


class HauswirtConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Pair a Hauswirt account and its supported devices."""

    VERSION = 1

    def __init__(self) -> None:
        self._phone = ""
        self._last_send: float | None = None
        self._verification_task: asyncio.Task | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Open the integration options for this account."""
        return HauswirtOptionsFlow()

    def _client(self) -> CloudClient:
        return CloudClient(async_get_clientsession(self.hass))

    async def _send(self, phone: str) -> str | None:
        if (
            self._last_send is not None
            and monotonic() - self._last_send < _RESEND_INTERVAL
        ):
            return "sms_cooldown"
        self._last_send = monotonic()
        self._phone = phone
        try:
            await self._client().async_send_code(phone)
        except RateLimited:
            return "sms_cooldown"
        except (AuthenticationExpired, Rejected):
            self._last_send = None
            return "sms_rejected"
        except CloudError:
            return "cannot_connect"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Accept a mainland mobile number and request its code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            phone = user_input[CONF_PHONE].strip().removeprefix("+86").lstrip()
            if re.fullmatch(r"1[3-9][0-9]{9}", phone) is None:
                errors[CONF_PHONE] = "invalid_phone"
            else:
                if (reason := await self._send(phone)) is None:
                    return await self.async_step_code()
                errors["base"] = reason
        return self.async_show_form(
            step_id="user", data_schema=_PHONE_SCHEMA, errors=errors
        )

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Verify a four-digit code and discover the paired devices."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (
                self._verification_task is not None
                and not self._verification_task.done()
            ):
                errors["base"] = "login_in_progress"
            elif user_input.get("resend"):
                if (reason := await self._send(self._phone)) is not None:
                    errors["base"] = reason
            elif (
                re.fullmatch(r"[0-9]{4}", code := user_input.get(CONF_CODE, "").strip())
                is None
            ):
                errors[CONF_CODE] = "invalid_code"
            else:
                # HA can still be finishing the entry after this step returns.
                self._verification_task = asyncio.current_task()
                try:
                    return await self._finish_login(code)
                except RateLimited:
                    errors["base"] = "sms_cooldown"
                except (AuthenticationExpired, Rejected):
                    errors[CONF_CODE] = "invalid_code"
                except CloudError:
                    errors["base"] = "cannot_connect"
                except asyncio.CancelledError:
                    self._verification_task = None
                    raise
                self._verification_task = None
        return self.async_show_form(
            step_id="code",
            data_schema=_CODE_SCHEMA,
            description_placeholders={"phone_last4": self._phone[-4:]},
            errors=errors,
        )

    async def _finish_login(self, code: str) -> FlowResult:
        account = await self._client().async_login(self._phone, code)
        await self.async_set_unique_id(account.id)
        entry_data = {
            CONF_PHONE: self._phone,
            CONF_USER_ID: account.id,
            CONF_TOKEN: account.token,
        }
        if self.source == config_entries.SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=entry_data
            )

        self._abort_if_unique_id_configured()
        client = CloudClient(async_get_clientsession(self.hass), account)
        if not await client.async_devices(PROFILES):
            return self.async_abort(reason="no_supported_devices")
        return self.async_create_entry(title="Hauswirt", data=entry_data)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Renew an expired session after the user requests a code."""
        self._phone = entry_data[CONF_PHONE]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask before sending another SMS."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (reason := await self._send(self._phone)) is None:
                return await self.async_step_code()
            errors["base"] = reason
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"phone_last4": self._phone[-4:]},
            errors=errors,
        )


class HauswirtOptionsFlow(config_entries.OptionsFlowWithReload):
    """Configure remote heating and oven video preferences."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show the integration options."""
        if user_input is not None:
            return self.async_create_entry(
                data={**self.config_entry.options, **user_input}
            )
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ALLOW_HEATING,
                        default=options.get(CONF_ALLOW_HEATING, False),
                    ): bool,
                    vol.Required(
                        CONF_ENABLE_CAMERA,
                        default=options.get(CONF_ENABLE_CAMERA, False),
                    ): bool,
                    vol.Required(
                        CONF_CAMERA_RESOLUTION,
                        default=options.get(
                            CONF_CAMERA_RESOLUTION, DEFAULT_CAMERA_RESOLUTION
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=list(CAMERA_RESOLUTIONS),
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )
