"""Shared base entity class for all Heiko Heat Pump entity platforms."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
import logging
from typing import Any

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import HeikoCoordinator

_LOGGER = logging.getLogger(__name__)

# How long a written value is shown while waiting for the pump to report it.
# The pump normally sends a setdata frame within 1-10 s of a write. Keep this
# below 2 min: automations re-read the entity that long after a write to find
# out whether the pump accepted it.
WRITE_CONFIRM_TIMEOUT = 90.0


class HeikoBaseEntity(CoordinatorEntity[HeikoCoordinator]):
    """Sets unique_id and device_info from mn_str + key."""

    def __init__(
        self,
        coordinator: HeikoCoordinator,
        mn_str: str,
        key: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{mn_str}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mn_str)},
            name="Heiko Heat Pump",
            manufacturer=MANUFACTURER,
            model=MODEL,
        )


class HeikoDiagnosticEntity(HeikoBaseEntity):
    """Describes the link itself, so it stays available when the pump is silent."""

    @property
    def available(self) -> bool:
        return True


class HeikoWritableEntity(HeikoBaseEntity):
    """
    Entity that writes a setting and waits for the pump to report it back.

    The written value is shown until a setdata frame confirms it. If the pump
    does not confirm it within WRITE_CONFIRM_TIMEOUT, the entity returns to the
    value the pump reports. A write that cannot be sent raises, so the calling
    service or automation sees the failure.
    """

    _pending: Any = None
    _pending_setdata_count = 0  # setdata frames received before the write
    _pending_unsub: CALLBACK_TYPE | None = None

    def _reported_value(self) -> Any:
        """Value last reported by the pump, in the type passed to _async_write."""
        raise NotImplementedError

    def _shown_value(self) -> Any:
        return self._pending if self._pending is not None else self._reported_value()

    async def _async_write(self, value: Any, write: Callable[[], Awaitable[None]]) -> None:
        self._clear_pending()
        self._pending = value
        self._pending_setdata_count = self.coordinator.setdata_count
        unsub = async_call_later(self.hass, WRITE_CONFIRM_TIMEOUT, self._write_timed_out)
        self._pending_unsub = unsub
        self.async_write_ha_state()
        try:
            await write()
        except Exception as exc:
            if self._pending_unsub is unsub:  # not replaced by a newer write
                self._clear_pending()
                self.async_write_ha_state()
            if isinstance(exc, HomeAssistantError):
                raise
            raise HomeAssistantError(f"Failed to set {self.name} to {value}: {exc}") from exc

    @callback
    def _clear_pending(self) -> None:
        self._pending = None
        if self._pending_unsub is not None:
            self._pending_unsub()
            self._pending_unsub = None

    @callback
    def _write_timed_out(self, _now: datetime) -> None:
        self._pending_unsub = None
        reported = self._reported_value()
        if reported != self._pending:  # equal when the written value was already set
            _LOGGER.warning(
                "%s: the pump did not confirm %s within %.0f s, it still reports %s",
                self.entity_id, self._pending, WRITE_CONFIRM_TIMEOUT, reported,
            )
        self._clear_pending()
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        if (
            self._pending is not None
            and self.coordinator.setdata_count > self._pending_setdata_count
            and self._reported_value() == self._pending
        ):
            self._clear_pending()
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        self._clear_pending()
        await super().async_will_remove_from_hass()
