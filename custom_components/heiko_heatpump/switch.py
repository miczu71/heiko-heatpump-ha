"""Switch platform for the Heiko Heat Pump integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HeikoCoordinator
from .entity import HeikoWritableEntity


@dataclass(frozen=True)
class HeikoSwitchEntityDescription:
    key: str
    name: str
    icon: str
    read_key: str
    write: Callable[[HeikoCoordinator, bool], Awaitable[None]]
    # inverted=True: pump stores 0.0=on, 1.0=off (e.g. HBH)
    inverted: bool = field(default=False)


_SWITCH_DESCS: list[HeikoSwitchEntityDescription] = [
    HeikoSwitchEntityDescription(
        key="power_switch",
        name="Heat Pump Power",
        icon="mdi:heat-pump",
        read_key="Power_State",
        write=lambda coord, v: coord.async_set_power(v),
    ),
    HeikoSwitchEntityDescription(
        key="heating_curve_switch",
        name="Heating Curve",
        icon="mdi:chart-bell-curve",
        read_key="HeatingCurve_State",
        write=lambda coord, v: coord.async_set_heating_curve(v),
    ),
    # Legacy alias of slot 50. The panel (26.09.2026) shows slot 50 as "Priority
    # of the DHW additional source vs AH" (0 = lower than AH, 1 = higher), NOT
    # an HBH on/off. ON = 0 = "lower than AH" (AH first). entity_id and
    # unique_id are unchanged on purpose (automations reference them); the
    # select "DHW Backup Priority" is the preferred control of the same slot.
    HeikoSwitchEntityDescription(
        key="hbh_switch",
        name="DHW Backup Priority Lower Than AH",
        icon="mdi:radiator",
        read_key="HBH_State",
        write=lambda coord, v: coord.async_set_hbh(v),
        inverted=True,
    ),
    HeikoSwitchEntityDescription(
        key="dhw_storage_switch",
        name="DHW Storage",
        icon="mdi:water-boiler",
        read_key="DHWStorage_State",
        write=lambda coord, v: coord.async_set_dhw_storage(v),
    ),
    HeikoSwitchEntityDescription(
        key="anti_leg_switch",
        name="Anti-Legionella Program",
        icon="mdi:bacteria",
        read_key="Anti_Leg_Program",
        write=lambda coord, v: coord.async_set_anti_leg_program(v),
    ),
    # Etap 5 (2026-09-17): idx 44/par45, named+confirmed via portal in Etap 3.
    # Write index confirmed same day by a real write + diagnostics read-back
    # (see WRITE_IDX_VACATION_MODE in protocol.py).
    HeikoSwitchEntityDescription(
        key="vacation_mode_switch",
        name="Vacation Mode",
        icon="mdi:bag-suitcase",
        read_key="Vacation_Mode",
        write=lambda coord, v: coord.async_set_vacation_mode(v),
    ),
    # 26.09.2026: slot → panel row confirmed by isolated panel changes
    # (docs/heiko_register_map.md, homeassistant-config). These supersede the
    # former read-only binary sensors for the same slots.
    HeikoSwitchEntityDescription(
        key="backup_heating_for_heating",
        name="Backup Source For Heating",
        icon="mdi:radiator-disabled",
        read_key="Backup_Heating_For_Heating",
        write=lambda coord, v: coord.async_set_backup_heating(v),
    ),
    HeikoSwitchEntityDescription(
        key="backup_source_dhw",
        name="Backup Source For DHW",
        icon="mdi:water-boiler-alert",
        read_key="Backup_Source_DHW",
        write=lambda coord, v: coord.async_set_backup_dhw(v),
    ),
    HeikoSwitchEntityDescription(
        key="reduced_setpoint",
        name="Reduced Setpoint",
        icon="mdi:thermometer-minus",
        read_key="Reduced_Setpoint",
        write=lambda coord, v: coord.async_set_reduced_setpoint(v),
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: HeikoCoordinator = hass.data[DOMAIN][entry.entry_id]
    mn_str = entry.data["mn"]
    async_add_entities([
        HeikoSwitchEntity(coordinator, mn_str, desc)
        for desc in _SWITCH_DESCS
    ])


class HeikoSwitchEntity(HeikoWritableEntity, SwitchEntity):
    """Generic switch entity for Heiko heat pump boolean settings.

    State is read back from CMD 0x02 setdata frames (via coordinator.data).
    See HeikoWritableEntity for how a written state is confirmed.
    """

    def __init__(
        self,
        coordinator: HeikoCoordinator,
        mn_str: str,
        desc: HeikoSwitchEntityDescription,
    ) -> None:
        super().__init__(coordinator, mn_str, desc.key)
        self._attr_name = desc.name
        self._attr_icon = desc.icon
        self._desc = desc

    def _reported_value(self) -> bool | None:
        v = self.coordinator.data.get(self._desc.read_key) if self.coordinator.data else None
        if v is None:
            return None
        return (round(v) == 1) != self._desc.inverted

    @property
    def is_on(self) -> bool | None:
        return self._shown_value()

    @property
    def assumed_state(self) -> bool:
        return self._pending is not None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_write(True, lambda: self._desc.write(self.coordinator, True))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_write(False, lambda: self._desc.write(self.coordinator, False))
