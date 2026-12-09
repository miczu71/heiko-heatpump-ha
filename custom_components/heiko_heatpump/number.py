"""
Number platform for the Heiko Heat Pump integration.

Exposes adjustable numeric controls read from CMD 0x02 setdata frames.
All values are read from the pump; entities show None until the first
setdata frame arrives (~3 min after connection).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HeikoCoordinator
from .entity import HeikoBaseEntity

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class HeikoNumberEntityDescription:
    key: str
    name: str
    icon: str
    min_value: float
    max_value: float
    step: float
    unit: str
    read_key: str | None
    write: Callable[[HeikoCoordinator, float], Awaitable[None]]
    # Optional extra guard beyond "coordinator has data" — e.g. the heating
    # setpoint is only meaningful when the heating curve is off (the pump
    # ignores it otherwise). None means always available.
    available_when: Callable[[HeikoCoordinator], bool] | None = None




_BASE_DESCS: list[HeikoNumberEntityDescription] = [
    # Etap 5 (2026-09-17): the one real control gap from the original design —
    # protocol.py had build_set_setpoint()/WRITE_IDX_HEATING="confirmed MITM"
    # since before Etap 1, but coordinator.py never wired it to anything.
    # Only meaningful when the heating curve is off: the portal labels idx 37
    # (par38) "Set temp. for Heating (without heating curve)" — confirmed via
    # Etap 3's register map. available_when guards against writing to a value
    # the pump silently ignores while the curve is on.
    HeikoNumberEntityDescription(
        key="heating_setpoint",
        name="Heating Setpoint",
        icon="mdi:radiator",
        min_value=15.0, max_value=55.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="Heating_Setpoint_NoCurve",
        write=lambda coord, v: coord.async_set_heating_setpoint(v),
        available_when=lambda coord: (
            coord.data is not None
            and round(coord.data.get("HeatingCurve_State", 0)) == 0
        ),
    ),
    HeikoNumberEntityDescription(
        key="dhw_setpoint",
        name="DHW Setpoint",
        icon="mdi:water-boiler",
        min_value=16.0, max_value=60.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="DHW_Setpoint",
        write=lambda coord, v: coord.async_set_dhw_setpoint(v),
    ),
    HeikoNumberEntityDescription(
        key="curve_parallel",
        name="HC Parallel",
        icon="mdi:chart-line",
        min_value=-9.0, max_value=9.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="Curve_Parallel",
        write=lambda coord, v: coord.async_set_curve_parallel(v),
    ),
    HeikoNumberEntityDescription(
        key="heating_stops_dt",
        name="Heating Stops ΔT",
        icon="mdi:thermometer-chevron-up",
        min_value=1.0, max_value=15.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="Heating_Stops_DT",
        write=lambda coord, v: coord.async_set_heating_stops_dt(v),
    ),
    HeikoNumberEntityDescription(
        key="heating_restarts_dt",
        name="Heating Restarts ΔT",
        icon="mdi:thermometer-chevron-down",
        min_value=1.0, max_value=15.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="Heating_Restarts_DT",
        write=lambda coord, v: coord.async_set_heating_restarts_dt(v),
    ),
    HeikoNumberEntityDescription(
        key="dhw_restart_dt",
        name="DHW Restart ΔT",
        icon="mdi:thermometer-water",
        min_value=2.0, max_value=15.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="DHW_Restart_DT",
        write=lambda coord, v: coord.async_set_dhw_restart_dt(v),
    ),
    # Anti-Legionella numbers (write indices 41–43, confirmed MITM)
    HeikoNumberEntityDescription(
        key="anti_leg_setpoint",
        name="Anti-Legionella Setpoint",
        icon="mdi:thermometer-high",
        min_value=60.0, max_value=70.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="Anti_Leg_Setpoint",
        write=lambda coord, v: coord.async_set_anti_leg_setpoint(v),
    ),
    HeikoNumberEntityDescription(
        key="anti_leg_duration",
        name="Anti-Legionella Duration",
        icon="mdi:timer",
        min_value=5.0, max_value=60.0, step=1.0,
        unit=UnitOfTime.MINUTES,
        read_key="Anti_Leg_Duration",
        write=lambda coord, v: coord.async_set_anti_leg_duration(v),
    ),
    HeikoNumberEntityDescription(
        key="anti_leg_finish",
        name="Anti-Legionella Finish Time",
        icon="mdi:timer-check",
        min_value=10.0, max_value=240.0, step=1.0,
        unit=UnitOfTime.MINUTES,
        read_key="Anti_Leg_Finish",
        write=lambda coord, v: coord.async_set_anti_leg_finish(v),
    ),
]

# Heating curve ambient and water temperature breakpoints (points 1–5).
# Water range 25–55 °C is the controller's own limit for curve points.
_CURVE_DESCS: list[HeikoNumberEntityDescription] = [
    *(
        HeikoNumberEntityDescription(
            key=f"curve_amb_{pt}",
            name=f"HC Amb {pt}",
            icon="mdi:thermometer-lines",
            min_value=-25.0, max_value=20.0, step=1.0,
            unit=UnitOfTemperature.CELSIUS,
            read_key=f"Curve_Amb_{pt}",
            write=lambda coord, v, _pt=pt: coord.async_set_curve_amb(_pt, v),
        )
        for pt in range(1, 6)
    ),
    *(
        HeikoNumberEntityDescription(
            key=f"curve_water_{pt}",
            name=f"HC Water {pt}",
            icon="mdi:water-thermometer",
            min_value=25.0, max_value=55.0, step=1.0,
            unit=UnitOfTemperature.CELSIUS,
            read_key=f"Curve_Water_{pt}",
            write=lambda coord, v, _pt=pt: coord.async_set_curve_water(_pt, v),
        )
        for pt in range(1, 6)
    ),
]


# Circulation pump P0 interval timing — Etap 7 (2026-09-23), confirmed by a
# live panel diff session (installer-level menu, not covered by the portal
# or the user manual). See docs/heiko_register_map.md (homeassistant-config
# repo) for the session log. Baseline observed on this installation: 1 min
# run / 6 min stop; both confirmed writable (1→2, 6→7) and reverted.
_CIRC_PUMP_DESCS: list[HeikoNumberEntityDescription] = [
    HeikoNumberEntityDescription(
        key="circ_pump_run_time",
        name="Circulation Pump P0 Run Time",
        icon="mdi:timer-play",
        min_value=1.0, max_value=10.0, step=1.0,
        unit=UnitOfTime.MINUTES,
        read_key="Circ_Pump_Run_Time",
        write=lambda coord, v: coord.async_set_circ_pump_run_time(v),
    ),
    HeikoNumberEntityDescription(
        key="circ_pump_stop_time",
        name="Circulation Pump P0 Stop Time",
        icon="mdi:timer-pause",
        min_value=5.0, max_value=60.0, step=1.0,
        unit=UnitOfTime.MINUTES,
        read_key="Circ_Pump_Stop_Time",
        write=lambda coord, v: coord.async_set_circ_pump_stop_time(v),
    ),
]


# Compressor low-frequency limit — slot 12 confirmed 2026-12-09 by a panel change
# 5→6→5 (Settings → 9 Operating modes, page 1/2). Range 5–60 min is the
# manufacturer's (params.csv ID 12).
_COMPRESSOR_DESCS: list[HeikoNumberEntityDescription] = [
    HeikoNumberEntityDescription(
        key="low_freq_run_duration",
        name="Max Compressor Run Time at Min Speed",
        icon="mdi:timer-sand",
        min_value=5.0, max_value=60.0, step=1.0,
        unit=UnitOfTime.MINUTES,
        read_key="Low_Freq_Run_Duration",
        write=lambda coord, v: coord.async_set_low_freq_run_duration(v),
    ),
]


# Backup heat sources + reduced setpoint — slot → panel row confirmed
# 2026-09-26 by isolated panel changes (docs/heiko_register_map.md in the
# homeassistant-config repo). Ranges are deliberately conservative where the
# panel range is not known: 78 (panel minimum 2 confirmed, maximum unknown),
# 52 (minutes). Slot 51 range 0–600 was read off the panel.
_BACKUP_DESCS: list[HeikoNumberEntityDescription] = [
    HeikoNumberEntityDescription(
        key="reduced_setpoint_drop",
        name="Reduced Setpoint Drop/Rise",
        icon="mdi:thermometer-minus",
        min_value=2.0, max_value=10.0, step=1.0,
        unit=UnitOfTemperature.CELSIUS,
        read_key="Reduced_Setpoint_Drop",
        write=lambda coord, v: coord.async_set_reduced_drop(v),
    ),
    HeikoNumberEntityDescription(
        key="backup_accum_value",
        name="Backup Source Start Dependency",
        icon="mdi:timer-cog",
        min_value=0.0, max_value=600.0, step=1.0,
        unit="",
        read_key="Backup_HBH_Accum_Value",
        write=lambda coord, v: coord.async_set_backup_accum(v),
    ),
    HeikoNumberEntityDescription(
        key="backup_start_delay",
        name="Backup Source Start Delay",
        icon="mdi:timer-sand",
        min_value=5.0, max_value=120.0, step=1.0,
        unit=UnitOfTime.MINUTES,
        read_key="Backup_HWTBH_Temp_Rise_Interval",
        write=lambda coord, v: coord.async_set_backup_start_delay(v),
    ),
]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HeikoCoordinator = hass.data[DOMAIN][entry.entry_id]
    mn_str = entry.data["mn"]
    async_add_entities([
        HeikoNumberEntity(coordinator, mn_str, desc)
        for desc in _BASE_DESCS + _CURVE_DESCS + _CIRC_PUMP_DESCS + _COMPRESSOR_DESCS + _BACKUP_DESCS
    ])


class HeikoNumberEntity(HeikoBaseEntity, NumberEntity):
    """A numeric control entity that reads from and writes to the heat pump."""

    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        coordinator: HeikoCoordinator,
        mn_str: str,
        desc: HeikoNumberEntityDescription,
    ) -> None:
        super().__init__(coordinator, mn_str, desc.key)
        self._attr_name = desc.name
        self._attr_icon = desc.icon
        self._attr_native_min_value = desc.min_value
        self._attr_native_max_value = desc.max_value
        self._attr_native_step = desc.step
        self._attr_native_unit_of_measurement = desc.unit
        self._desc = desc
        self._optimistic: float | None = None

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        if self._desc.available_when is not None:
            return self._desc.available_when(self.coordinator)
        return True

    @property
    def native_value(self) -> float | None:
        val = self._optimistic
        if val is None:
            if not self._desc.read_key or not self.coordinator.data:
                return None
            val = self.coordinator.data.get(self._desc.read_key)
        if val is None:
            return None
        if self._attr_native_step == 1.0:
            return int(val)
        return val

    async def async_set_native_value(self, value: float) -> None:
        value = max(self._attr_native_min_value, min(self._attr_native_max_value, value))
        self._optimistic = value
        self.async_write_ha_state()
        try:
            await self._desc.write(self.coordinator, value)
        except Exception:
            _LOGGER.exception("Failed to set %s to %.1f", self._attr_name, value)
            self._optimistic = None
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        # Only clear optimistic once coordinator has a confirmed readback.
        # DHW_Setpoint comes from CMD 0x02 (~3 min), not CMD 0x01 (30s).
        if self._desc.read_key and self.coordinator.data:
            if self.coordinator.data.get(self._desc.read_key) is not None:
                self._optimistic = None
        self.async_write_ha_state()
