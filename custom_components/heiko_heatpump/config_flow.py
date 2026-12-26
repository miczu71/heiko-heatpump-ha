"""Config flow for the Heiko Heat Pump integration."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from .const import (
    DOMAIN,
    DEFAULT_HOST,
    DEFAULT_PORT,
    CONF_MN,
    CONF_FLOW_RATE,
    DEFAULT_FLOW_RATE,
    CONF_DEBUG_SLOT_LOGGING,
    DEFAULT_DEBUG_SLOT_LOGGING,
    CONF_POWER_ENTITY,
)
from .protocol import parse_mn

_LOGGER = logging.getLogger(__name__)

_FLOW_RATE = vol.All(vol.Coerce(float), vol.Range(min=0.01))

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
        vol.Required(CONF_MN): str,
        vol.Required(CONF_FLOW_RATE, default=DEFAULT_FLOW_RATE): _FLOW_RATE,
    }
)


async def _test_connection(host: str, port: int) -> bool:
    """Attempt a TCP connection to verify the bridge is reachable."""
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=5.0,
        )
        writer.close()
        await writer.wait_closed()
        return True
    except Exception as exc:
        _LOGGER.debug("Connection test failed: %s", exc)
        return False


class HeikoConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the UI config flow for Heiko Heat Pump."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> HeikoOptionsFlow:
        return HeikoOptionsFlow(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = int(user_input[CONF_PORT])
            mn_str = user_input[CONF_MN].strip()

            # Validate MN format
            try:
                mn = parse_mn(mn_str).hex().upper()
            except ValueError as exc:
                errors[CONF_MN] = "invalid_mn"
                _LOGGER.debug("Invalid MN %r: %s", mn_str, exc)
                mn = None

            if mn is not None:
                # Test TCP connectivity
                can_connect = await _test_connection(host, port)
                if not can_connect:
                    errors["base"] = "cannot_connect"
                else:
                    # Use MN as the unique ID to prevent duplicate entries
                    await self.async_set_unique_id(mn)
                    self._abort_if_unique_id_configured()

                    return self.async_create_entry(
                        title=f"Heat Pump {host}",
                        data={
                            CONF_HOST: host,
                            CONF_PORT: port,
                            CONF_MN:   mn,
                            CONF_FLOW_RATE: float(user_input[CONF_FLOW_RATE]),
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )


class HeikoOptionsFlow(config_entries.OptionsFlow):
    """Allow editing host/port/MN/flow-rate after initial setup."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            mn_str = user_input[CONF_MN].strip()
            try:
                mn = parse_mn(mn_str)
                stored_mn = self._entry.data[CONF_MN]
                # Entity unique IDs contain the stored spelling: keep it if the MN is the same.
                if mn == parse_mn(stored_mn):
                    mn_str = stored_mn
                else:
                    mn_str = mn.hex().upper()
            except ValueError:
                errors[CONF_MN] = "invalid_mn"
            else:
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data={
                        CONF_HOST:      user_input[CONF_HOST].strip(),
                        CONF_PORT:      int(user_input[CONF_PORT]),
                        CONF_MN:        mn_str,
                        CONF_FLOW_RATE: float(user_input[CONF_FLOW_RATE]),
                        CONF_DEBUG_SLOT_LOGGING: bool(user_input[CONF_DEBUG_SLOT_LOGGING]),
                        CONF_POWER_ENTITY: user_input.get(CONF_POWER_ENTITY, ""),
                    },
                )
                await self.hass.config_entries.async_reload(self._entry.entry_id)
                return self.async_create_entry(title="", data={})

        current = self._entry.data
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST,      default=current.get(CONF_HOST, "")): str,
                vol.Required(CONF_PORT,      default=current.get(CONF_PORT, DEFAULT_PORT)): int,
                vol.Required(CONF_MN,        default=current.get(CONF_MN, "")): str,
                vol.Required(CONF_FLOW_RATE, default=current.get(CONF_FLOW_RATE, DEFAULT_FLOW_RATE)): _FLOW_RATE,
                vol.Required(
                    CONF_DEBUG_SLOT_LOGGING,
                    default=current.get(CONF_DEBUG_SLOT_LOGGING, DEFAULT_DEBUG_SLOT_LOGGING),
                ): bool,
                # Optional: suggested_value (not default) so the field can be cleared.
                vol.Optional(
                    CONF_POWER_ENTITY,
                    description={"suggested_value": current.get(CONF_POWER_ENTITY) or None},
                ): EntitySelector(EntitySelectorConfig(domain="sensor", device_class="power")),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
