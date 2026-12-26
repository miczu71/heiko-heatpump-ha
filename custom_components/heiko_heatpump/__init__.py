"""
Heiko Heat Pump — Home Assistant custom integration.

Connects to the USR-W600 WiFi-to-RS-485 bridge over TCP and exposes
heat pump sensor values and controls as Home Assistant entities.

Platforms loaded:
  - binary_sensor  (connection, anti-legionella running)
  - sensor         (temperatures, pressures, frequency, voltage, current, etc.)
  - switch         (power, heating curve, HBH, DHW storage, anti-legionella)
  - number         (setpoints, deltas, heating curve breakpoints)
  - select         (working mode)
  - water_heater   (DHW control)
"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import (
    DOMAIN,
    CONF_HOST,
    CONF_PORT,
    CONF_MN,
    CONF_FLOW_RATE,
    DEFAULT_FLOW_RATE,
    LIMITS,
    CONF_DEBUG_SLOT_LOGGING,
    DEFAULT_DEBUG_SLOT_LOGGING,
    CONF_POWER_ENTITY,
)
from .coordinator import HeikoCoordinator
from .protocol import MODE_STANDBY, MODE_HEATING, MODE_COOLING, MODE_DHW, MODE_AUTO, parse_mn

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["binary_sensor", "sensor", "switch", "number", "select", "water_heater"]

_MODE_NAMES: dict[str, int] = {
    "standby": MODE_STANDBY,
    "heating": MODE_HEATING,
    "cooling": MODE_COOLING,
    "dhw":     MODE_DHW,
    "auto":    MODE_AUTO,
}


def _in_limits(key: str) -> vol.All:
    low, high = LIMITS[key]
    return vol.All(vol.Coerce(float), vol.Range(min=low, max=high))


def _all_coordinators(hass: HomeAssistant) -> list[HeikoCoordinator]:
    return list(hass.data.get(DOMAIN, {}).values())


def _register_services(hass: HomeAssistant) -> None:
    async def set_dhw_setpoint(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_dhw_setpoint(call.data["temperature"])

    async def set_heating_setpoint(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_heating_setpoint(call.data["temperature"])

    async def set_vacation_mode(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_vacation_mode(call.data["enabled"])

    async def set_backup_heating(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_backup_heating(call.data["enabled"])

    async def set_backup_priority_heating(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_backup_priority_heating(call.data["priority"])

    async def set_backup_dhw(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_backup_dhw(call.data["enabled"])

    async def set_backup_priority_dhw(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_backup_priority_dhw(call.data["priority"])

    async def set_backup_accum(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_backup_accum(call.data["value"])

    async def set_backup_start_delay(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_backup_start_delay(call.data["minutes"])

    async def set_reduced_setpoint(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_reduced_setpoint(call.data["enabled"])

    async def set_reduced_drop(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_reduced_drop(call.data["temperature"])

    async def set_mode(call: ServiceCall) -> None:
        mode = call.data["mode"]
        if isinstance(mode, str):
            mode = _MODE_NAMES[mode.lower()]
        for coord in _all_coordinators(hass):
            await coord.async_set_mode(mode)

    async def set_power(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_power(call.data["power"])

    async def set_heating_curve(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_heating_curve(call.data["enabled"])

    async def set_hbh(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_hbh(call.data["enabled"])

    async def set_dhw_storage(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_dhw_storage(call.data["enabled"])

    async def set_curve_parallel(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_curve_parallel(call.data["shift"])

    async def set_heating_stops_delta(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_heating_stops_dt(call.data["delta"])

    async def set_heating_restarts_delta(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_heating_restarts_dt(call.data["delta"])

    async def set_dhw_restart_delta(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_dhw_restart_dt(call.data["delta"])

    async def set_curve_ambient_temp(call: ServiceCall) -> None:
        point = int(call.data["point"])
        value = float(call.data["temperature"])
        for coord in _all_coordinators(hass):
            await coord.async_set_curve_amb(point, value)

    async def set_curve_water_temp(call: ServiceCall) -> None:
        point = int(call.data["point"])
        value = float(call.data["temperature"])
        for coord in _all_coordinators(hass):
            await coord.async_set_curve_water(point, value)

    async def set_anti_leg_program(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_anti_leg_program(call.data["enabled"])

    async def set_anti_leg_setpoint(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_anti_leg_setpoint(call.data["temperature"])

    async def set_anti_leg_duration(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_anti_leg_duration(call.data["minutes"])

    async def set_anti_leg_finish(call: ServiceCall) -> None:
        for coord in _all_coordinators(hass):
            await coord.async_set_anti_leg_finish(call.data["minutes"])

    hass.services.async_register(
        DOMAIN, "set_dhw_setpoint", set_dhw_setpoint,
        schema=vol.Schema({
            vol.Required("temperature"): _in_limits("dhw_setpoint"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_heating_setpoint", set_heating_setpoint,
        schema=vol.Schema({
            vol.Required("temperature"): _in_limits("heating_setpoint"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_vacation_mode", set_vacation_mode,
        schema=vol.Schema({vol.Required("enabled"): cv.boolean}),
    )
    _bool_schema = vol.Schema({vol.Required("enabled"): cv.boolean})
    _priority_schema = vol.Schema({
        vol.Required("priority"): vol.All(vol.Coerce(int), vol.In((0, 1))),
    })
    hass.services.async_register(DOMAIN, "set_backup_heating", set_backup_heating, schema=_bool_schema)
    hass.services.async_register(DOMAIN, "set_backup_priority_heating", set_backup_priority_heating,
                                 schema=_priority_schema)
    hass.services.async_register(DOMAIN, "set_backup_dhw", set_backup_dhw, schema=_bool_schema)
    hass.services.async_register(DOMAIN, "set_backup_priority_dhw", set_backup_priority_dhw,
                                 schema=_priority_schema)
    hass.services.async_register(
        DOMAIN, "set_backup_accum", set_backup_accum,
        schema=vol.Schema({vol.Required("value"): _in_limits("backup_accum_value")}),
    )
    hass.services.async_register(
        DOMAIN, "set_backup_start_delay", set_backup_start_delay,
        schema=vol.Schema({vol.Required("minutes"): _in_limits("backup_start_delay")}),
    )
    hass.services.async_register(DOMAIN, "set_reduced_setpoint", set_reduced_setpoint, schema=_bool_schema)
    hass.services.async_register(
        DOMAIN, "set_reduced_drop", set_reduced_drop,
        schema=vol.Schema({vol.Required("temperature"): _in_limits("reduced_setpoint_drop")}),
    )
    hass.services.async_register(
        DOMAIN, "set_mode", set_mode,
        schema=vol.Schema({
            vol.Required("mode"): vol.Any(
                vol.All(int, vol.Range(min=0, max=4)),
                vol.All(str, vol.Lower, vol.In(_MODE_NAMES)),
            ),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_power", set_power,
        schema=vol.Schema({vol.Required("power"): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "set_heating_curve", set_heating_curve,
        schema=vol.Schema({vol.Required("enabled"): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "set_hbh", set_hbh,
        schema=vol.Schema({vol.Required("enabled"): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "set_dhw_storage", set_dhw_storage,
        schema=vol.Schema({vol.Required("enabled"): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "set_curve_parallel", set_curve_parallel,
        schema=vol.Schema({
            vol.Required("shift"): _in_limits("curve_parallel"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_heating_stops_delta", set_heating_stops_delta,
        schema=vol.Schema({
            vol.Required("delta"): _in_limits("heating_stops_dt"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_heating_restarts_delta", set_heating_restarts_delta,
        schema=vol.Schema({
            vol.Required("delta"): _in_limits("heating_restarts_dt"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_dhw_restart_delta", set_dhw_restart_delta,
        schema=vol.Schema({
            vol.Required("delta"): _in_limits("dhw_restart_dt"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_curve_ambient_temp", set_curve_ambient_temp,
        schema=vol.Schema({
            vol.Required("point"): vol.All(int, vol.Range(min=1, max=5)),
            vol.Required("temperature"): _in_limits("curve_amb"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_curve_water_temp", set_curve_water_temp,
        schema=vol.Schema({
            vol.Required("point"): vol.All(int, vol.Range(min=1, max=5)),
            vol.Required("temperature"): _in_limits("curve_water"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_anti_leg_program", set_anti_leg_program,
        schema=vol.Schema({vol.Required("enabled"): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "set_anti_leg_setpoint", set_anti_leg_setpoint,
        schema=vol.Schema({
            vol.Required("temperature"): _in_limits("anti_leg_setpoint"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_anti_leg_duration", set_anti_leg_duration,
        schema=vol.Schema({
            vol.Required("minutes"): _in_limits("anti_leg_duration"),
        }),
    )
    hass.services.async_register(
        DOMAIN, "set_anti_leg_finish", set_anti_leg_finish,
        schema=vol.Schema({
            vol.Required("minutes"): _in_limits("anti_leg_finish"),
        }),
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Heiko Heat Pump from a config entry."""
    host      = entry.data[CONF_HOST]
    port      = int(entry.data[CONF_PORT])
    mn_str    = entry.data[CONF_MN]
    flow_rate = float(entry.data.get(CONF_FLOW_RATE, DEFAULT_FLOW_RATE))
    debug_slot_logging = bool(entry.data.get(CONF_DEBUG_SLOT_LOGGING, DEFAULT_DEBUG_SLOT_LOGGING))
    power_entity = entry.data.get(CONF_POWER_ENTITY, "")

    mn = parse_mn(mn_str)

    coordinator = HeikoCoordinator(
        hass, host, port, mn,
        flow_rate_lps=flow_rate,
        debug_slot_logging=debug_slot_logging,
        power_entity=power_entity,
    )

    # Store coordinator for platforms to access
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.services.has_service(DOMAIN, "set_dhw_setpoint"):
        _register_services(hass)

    _LOGGER.info(
        "Heiko Heat Pump integration started: %s:%d (MN %s)", host, port, mn_str
    )
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow the user to remove any device registered under this entry.

    There is exactly one physical device (the heat pump bridge); this only
    exists to let stale/orphaned registry entries be deleted from the UI.
    """
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        coordinator: HeikoCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_stop()
        if not hass.data[DOMAIN]:
            for svc in (
                "set_dhw_setpoint", "set_heating_setpoint", "set_vacation_mode",
                "set_mode", "set_power",
                "set_heating_curve", "set_hbh", "set_dhw_storage",
                "set_curve_parallel", "set_heating_stops_delta",
                "set_heating_restarts_delta", "set_dhw_restart_delta",
                "set_curve_ambient_temp", "set_curve_water_temp",
                "set_anti_leg_program", "set_anti_leg_setpoint",
                "set_anti_leg_duration", "set_anti_leg_finish",
                "set_backup_heating", "set_backup_priority_heating",
                "set_backup_dhw", "set_backup_priority_dhw",
                "set_backup_accum", "set_backup_start_delay",
                "set_reduced_setpoint", "set_reduced_drop",
            ):
                hass.services.async_remove(DOMAIN, svc)

    return unload_ok
