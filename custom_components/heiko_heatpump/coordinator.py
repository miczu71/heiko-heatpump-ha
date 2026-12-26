"""
Home Assistant DataUpdateCoordinator for the Heiko heat pump.

Responsibilities:
- Owns the HeikoTCPClient instance (one per config entry)
- Receives CMD 0x01 frames and extracts parameter values
- Also polls via CMD 0x06 every POLL_INTERVAL in case push frames stop arriving
- Exposes async methods to write Setpoint and Sw back to the unit
- Notifies HA entities via the standard coordinator update mechanism
"""

from __future__ import annotations

import logging
import struct
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue, async_delete_issue
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .calc import heating_efficiency
from .const import DOMAIN, DEFAULT_FLOW_RATE
from .protocol import (
    HeatPumpFrame,
    CMD_REALTIME,
    CMD_SETPARAMS,
    MODE_STANDBY,
    build_ack_realtime,
    build_ack_setparams,
    build_request_realtime,
    build_set_power,
    build_set_mode,
    build_set_dhw_setpoint,
    build_set_setpoint,
    build_set_vacation_mode,
    build_set_heating_curve,
    build_set_hbh,
    build_set_dhw_storage,
    build_set_curve_parallel,
    build_set_heating_stops_dt,
    build_set_heating_restarts_dt,
    build_set_dhw_restart_dt,
    build_set_curve_amb_point,
    build_set_curve_water_point,
    build_set_anti_leg_program,
    build_set_anti_leg_setpoint,
    build_set_anti_leg_duration,
    build_set_anti_leg_finish,
    build_set_circ_pump_type,
    build_set_circ_pump_mode,
    build_set_circ_pump_stop_time,
    build_set_circ_pump_run_time,
    build_set_low_freq_run_duration,
    build_set_circ_pump_speed_heating,
    build_set_circ_pump_speed_dhw,
    build_set_backup_heating,
    build_set_backup_priority_heating,
    build_set_backup_dhw,
    build_set_backup_priority_dhw,
    build_set_backup_accum,
    build_set_backup_start_delay,
    build_set_reduced_setpoint,
    build_set_reduced_drop,
    extract_all_params,
    decode_error_words,
    extract_all_floats,
)
from .tcp_client import HeikoTCPClient

_LOGGER = logging.getLogger(__name__)

# How often to actively poll (CMD 0x06) as a fallback.
# The pump pushes every 30 s; we poll at 60 s to avoid unnecessary traffic.
POLL_INTERVAL = timedelta(seconds=60)
_STALE_THRESHOLD = timedelta(minutes=5)
_ISSUE_ID = "pump_not_responding"

# SETDATA_MAP: (payload_idx, data_key, min_guard, precision)
# min_guard: if not None, skip value when v <= min_guard (0.0 filters uninitialised pump zeros)
# precision: None → float(round(v)) for boolean/mode flags; 1 → round(v, 1) for temperatures/times
_SETDATA_MAP: list[tuple[int, str, float | None, int | None]] = [
    (54,  "DHW_Setpoint",        0.0,  1),
    # par38 "Set temp. for Heating (without heating curve)" — the value
    # written by async_set_heating_setpoint(). Not the same as realtime idx 37
    # ("Setpoint"), which is the pump's current water target (curve/DHW).
    (37,  "Heating_Setpoint_NoCurve", 0.0, 1),
    (0,   "Power_State",         None, None),
    (3,   "Mode_Setdata",        None, None),
    (23,  "HeatingCurve_State",  None, None),
    (50,  "HBH_State",           None, None),
    (62,  "DHWStorage_State",    None, None),
    (19,  "Heating_Stops_DT",    0.0,  1),
    (20,  "Heating_Restarts_DT", 0.0,  1),
    (55,  "DHW_Restart_DT",      0.0,  1),
    (120, "Curve_Parallel",      None, 1),
    (40,  "Anti_Leg_Program",    None, None),
    (41,  "Anti_Leg_Setpoint",   0.0,  1),
    (42,  "Anti_Leg_Duration",   0.0,  1),
    (43,  "Anti_Leg_Finish",     0.0,  1),
    (24,  "Curve_Amb_1",         None, 1),
    (25,  "Curve_Amb_2",         None, 1),
    (26,  "Curve_Amb_3",         None, 1),
    (27,  "Curve_Amb_4",         None, 1),
    (28,  "Curve_Amb_5",         None, 1),
    (29,  "Curve_Water_1",       None, 1),
    (30,  "Curve_Water_2",       None, 1),
    (31,  "Curve_Water_3",       None, 1),
    (32,  "Curve_Water_4",       None, 1),
    (33,  "Curve_Water_5",       None, 1),

    # ── Etap 4 (2026-09-17): named via portal myheatpump.com, cross-validated ──
    # against a live diagnostics dump (74 pairs, 0 mismatches) — see
    # docs/heiko_register_map.md in the homeassistant-config repo. Read-only:
    # no write helpers added for any of these (that decision is Etap 5).
    #
    # idx 50 is NOT re-added here: it's already "HBH_State" above, written by
    # async_set_hbh()/WRITE_IDX_HBH (marked "confirmed MITM" — tested by
    # traffic capture). Despite the key name it is NOT an HBH on/off: the
    # portal ("Priority for Backup Heating Sources (HWTBH)", par51) and, since
    # 26.09.2026, the physical panel confirm it is the priority of the DHW
    # backup heater vs AH (0=lower/AH first, 1=higher). The key name is kept
    # (renaming would orphan history); the select "backup_priority_dhw" is the
    # correct control, the old switch is an alias of the same slot.
    (44,  "Vacation_Mode",              None, None),
    (45,  "Vacation_DHW_Drop",          None, 1),
    (46,  "Vacation_Heating_Drop",      None, 1),

    (66,  "Circuit2_Enabled",               None, None),
    (67,  "Circuit2_Cooling_Setpoint",      None, 1),
    (68,  "Circuit2_HeatingCurve_State",    None, None),
    (69,  "Circuit2_Curve_Water_1",         None, 1),
    (70,  "Circuit2_Curve_Water_2",         None, 1),
    (71,  "Circuit2_Curve_Water_3",         None, 1),
    (72,  "Circuit2_Curve_Water_4",         None, 1),
    (73,  "Circuit2_Curve_Water_5",         None, 1),
    (74,  "Circuit2_Heating_Setpoint_NoCurve", None, 1),

    (47,  "Backup_Heating_For_Heating",         None, None),
    (48,  "Backup_Priority_HBH",                None, None),
    (49,  "Backup_Source_DHW",                  None, None),
    (51,  "Backup_HBH_Accum_Value",             None, 1),
    (52,  "Backup_HWTBH_Temp_Rise_Interval",    None, 1),

    (56,  "Shifting_Priority",             None, None),
    (57,  "Shifting_Priority_Start_Temp",  None, 1),
    (58,  "Sanitary_Min_Working_Hours",    None, 1),
    (59,  "Heating_Max_Working_Hours",     None, 1),
    (60,  "Allowable_Temp_Drift_Heating",  None, 1),
    (61,  "DHW_Backup_For_Shifting",       None, None),

    (63,  "Reheating_Function",    None, None),
    (64,  "Reheating_Set_Temp",    None, 1),
    (65,  "Reheating_Restart_DT",  None, 1),

    (77,  "Reduced_Setpoint",         None, None),
    (78,  "Reduced_Setpoint_Drop",    None, 1),
    (79,  "Quiet_Operation",          None, None),
    (80,  "Quiet_Allowable_Drift",    None, 1),

    (82,  "Electrical_Utility_Lock",  None, None),
    (83,  "HBH_During_Lock",          None, None),
    (84,  "P0_During_Lock",           None, None),

    (18,  "Heating_Cooling_Timer",       None, None),
    (34,  "Room_Temp_Effect_On_Curve",   None, None),
    (8,   "Cooling_Heating_Switch",      None, None),
    (10,  "Ambient_Temp_Start_Heating",  None, 1),
    (11,  "Ambient_Temp_Start_Cooling",  None, 1),
    (85,  "Panel_Backlight",             None, None),
    (121, "Curve2_Parallel_Move",        None, 1),

    # ── Etap 7 (2026-09-23): circulation pump P0, named via a live panel diff
    # session — installer-level menu not covered by the portal or the user
    # manual. See docs/heiko_register_map.md (homeassistant-config repo) for
    # the full session log. All 6 confirmed by isolated single-field panel
    # changes; idx 88 additionally by a full 0→2→1→0 cycle.
    (86,  "Circ_Pump_Type",              None, None),
    (88,  "Circ_Pump_Mode",              None, None),
    (89,  "Circ_Pump_Stop_Time",         0.0,  1),
    (90,  "Circ_Pump_Run_Time",          0.0,  1),
    (130, "Circ_Pump_Speed_Heating",     None, None),
    (132, "Circ_Pump_Speed_DHW",         None, None),

    # ── Read-only diagnostics: installer limits and frost-protection thresholds.
    # Slots matched by name against the controller's parameter list and
    # confirmed against live values (2026-11-10). Never written.
    (5,   "Mode_DHW_Enabled",            None, None),
    (6,   "Mode_Heating_Enabled",        None, None),
    (7,   "Mode_Cooling_Enabled",        None, None),
    (12,  "Low_Freq_Run_Duration",       None, None),
    (13,  "Heating_Setpoint_Max",        None, 1),
    (14,  "Heating_Setpoint_Min",        None, 1),
    (15,  "Cooling_Setpoint_Max",        None, 1),
    (16,  "Cooling_Setpoint_Min",        None, 1),
    (75,  "Circuit2_Setpoint_Max",       None, 1),
    (76,  "Circuit2_Setpoint_Min",       None, 1),
    (107, "Frost_L1_Ambient_Start",      None, 1),
    (108, "Frost_L2_Ambient_Start",      None, 1),
    (109, "Frost_L2_Ambient_Stop",       None, 1),
    (110, "Frost_L2_Water_Start",        None, 1),
    (111, "Frost_L2_Water_Stop",         None, 1),
]
# Derived frozenset of keys that _handle_setdata writes — used to preserve them across
# realtime frames without manually maintaining a second list.
_SETDATA_KEYS: frozenset[str] = frozenset(key for _, key, _, _ in _SETDATA_MAP)


class HeikoCoordinator(DataUpdateCoordinator[dict[str, float]]):
    """
    Coordinator that bridges the async TCP client with HA's entity update system.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        mn: bytes,
        flow_rate_lps: float = DEFAULT_FLOW_RATE,
        debug_slot_logging: bool = False,
        power_entity: str = "",
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=POLL_INTERVAL,
        )
        self._mn              = mn
        self._flow_rate_lps   = flow_rate_lps
        self._power_entity    = power_entity
        self._debug_slot_logging = debug_slot_logging
        self._client          = HeikoTCPClient(host, port, self._on_frame, self._on_connection_change)
        self._latest_data: dict[str, float] = {}
        self._last_seen: datetime | None = None
        self._reconnect_count: int = 0
        self._ever_connected: bool = False
        # Time of the last realtime frame, or of the start before the first one.
        self._realtime_at: datetime = dt_util.utcnow()
        self._issue_id = f"{_ISSUE_ID}_{mn.hex()}"
        self._issue_active: bool = False
        # False until the first realtime frame clears an issue left over from a previous run.
        self._issue_checked: bool = False

        # ── Discovery/diagnostic state (Etap 1) ─────────────────────────────
        # Full, unfiltered float tables per frame type — everything the pump
        # sends, not just the ~24 slots currently named in PARAM_MAP. Exposed
        # via diagnostics.py; also used below to log every slot change when
        # debug_slot_logging is enabled (the "slot-watcher").
        self._raw_realtime: bytes | None = None
        self._raw_setdata: bytes | None = None
        self._floats_realtime: dict[int, float] = {}
        self._floats_setdata: dict[int, float] = {}
        self._frame_counts: dict[int, int] = {}

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def async_start(self) -> None:
        """Start the TCP client. Called from async_setup_entry."""
        await self._client.start()

    async def async_stop(self) -> None:
        """Stop the TCP client. Called from async_unload_entry."""
        await self._client.stop()
        self._clear_not_responding_issue()

    @property
    def connected(self) -> bool:
        return self._client.connected

    def _external_power_w(self) -> float | None:
        """Current reading of the configured external power meter in W, or None."""
        if not self._power_entity:
            return None
        state = self.hass.states.get(self._power_entity)
        if state is None:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None  # unavailable / unknown
        if state.attributes.get("unit_of_measurement") == "kW":
            value *= 1000.0
        return value

    @property
    def last_seen(self) -> datetime | None:
        return self._last_seen

    @property
    def reconnect_count(self) -> int:
        return self._reconnect_count

    @property
    def setdata_count(self) -> int:
        """Number of setdata frames received so far."""
        return self._frame_counts.get(CMD_SETPARAMS, 0)

    @property
    def crc_error_count(self) -> int:
        return self._client.crc_errors

    # ── Discovery/diagnostic accessors (Etap 1, used by diagnostics.py) ────

    @property
    def raw_realtime_hex(self) -> str | None:
        return self._raw_realtime.hex() if self._raw_realtime is not None else None

    @property
    def raw_setdata_hex(self) -> str | None:
        return self._raw_setdata.hex() if self._raw_setdata is not None else None

    @property
    def realtime_payload_len(self) -> int | None:
        return len(self._raw_realtime) if self._raw_realtime is not None else None

    @property
    def setdata_payload_len(self) -> int | None:
        return len(self._raw_setdata) if self._raw_setdata is not None else None

    @property
    def frame_counts(self) -> dict[int, int]:
        return dict(self._frame_counts)

    @property
    def all_floats_realtime(self) -> dict[int, float]:
        return dict(self._floats_realtime)

    @property
    def all_floats_setdata(self) -> dict[int, float]:
        return dict(self._floats_setdata)

    async def _on_connection_change(self, is_connected: bool) -> None:
        """Called by HeikoTCPClient when the TCP connection is established or lost."""
        if is_connected:
            if self._ever_connected:
                self._reconnect_count += 1
            else:
                self._ever_connected = True
        _LOGGER.info("Heat pump bridge connection: %s", "connected" if is_connected else "disconnected")
        # Only refresh the diagnostic entities: a (re)connected or lost socket says
        # nothing about the age of the pump data.
        self.async_update_listeners()

    # ── DataUpdateCoordinator override ────────────────────────────────────────

    async def _async_update_data(self) -> dict[str, float]:
        """
        Called by the coordinator on POLL_INTERVAL.
        We send CMD 0x06 to actively request fresh data.
        The actual data arrives via _on_frame() callback, which calls
        async_set_updated_data() to push to entities immediately.

        Returns the most recently seen data while it is younger than
        _STALE_THRESHOLD, so a slow reply or a short reconnect does not make the
        entities unavailable. Older data is reported as a failed update.
        """
        age = self._realtime_age
        stale = age > _STALE_THRESHOLD
        if stale and not self._issue_active:
            self._create_not_responding_issue(age)

        if self._latest_data and age < POLL_INTERVAL:
            # Pump pushed data recently — skip the active poll
            return self._latest_data

        if self._client.connected:
            await self._client.send(build_request_realtime(self._mn))

        if not self._latest_data:
            raise UpdateFailed("No data received from heat pump yet")
        if stale:
            raise UpdateFailed(f"No data received for {int(age.total_seconds() / 60)} min")

        # Short gap: keep the last known data; the reply arrives via _on_frame().
        return self._latest_data

    @property
    def _realtime_age(self) -> timedelta:
        return dt_util.utcnow() - self._realtime_at

    def _create_not_responding_issue(self, age: timedelta) -> None:
        async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key=_ISSUE_ID,
            translation_placeholders={
                "minutes": str(int(age.total_seconds() / 60)),
                "last_seen": (
                    dt_util.as_local(self._realtime_at).strftime("%H:%M:%S")
                    if CMD_REALTIME in self._frame_counts else "–"
                ),
            },
        )
        self._issue_active = True

    def _clear_not_responding_issue(self) -> None:
        async_delete_issue(self.hass, DOMAIN, self._issue_id)
        self._issue_active = False

    # ── Frame dispatch ────────────────────────────────────────────────────────

    async def _on_frame(self, frame: HeatPumpFrame) -> None:
        """
        Callback invoked by HeikoTCPClient for every valid received frame.
        CMD 0x01: realtime data (every ~30 s) — main sensor update path.
        CMD 0x02: setdata snapshot (every ~3 min) — reads DHW setpoint.
        """
        self._last_seen = dt_util.utcnow()
        self._frame_counts[frame.command] = self._frame_counts.get(frame.command, 0) + 1
        if frame.command == CMD_REALTIME:
            await self._handle_realtime(frame)
        elif frame.command == CMD_SETPARAMS:
            await self._handle_setdata(frame)
        # CMD 0x03/0x04/0x05 replies silently ignored

    async def _handle_setdata(self, frame: HeatPumpFrame) -> None:
        """
        Process CMD 0x02 setdata frame.

        Sends CMD 0x04 ACK — the cloud server always does this; omitting it
        may cause the pump to distrust the client and ignore CMD 0x05 writes.

        Extracts slow-changing state values not present in CMD 0x01 realtime frames:
        DHW_Setpoint, Power_State, HeatingCurve_State, HBH_State, DHWStorage_State.
        """
        if frame.mn != self._mn:
            self._mn = frame.mn

        # Always ACK the set-params frame (CMD 0x04)
        ack = build_ack_setparams(frame.mn, target=frame.target, device_id=frame.device_id)
        await self._client.send(ack)

        payload = frame.payload
        self._raw_setdata = payload

        # ── Full unfiltered float table + slot-watcher (Etap 1 discovery) ───
        new_floats = extract_all_floats(payload)
        if self._debug_slot_logging and _LOGGER.isEnabledFor(logging.INFO):
            for idx, new_val in new_floats.items():
                old_val = self._floats_setdata.get(idx)
                if old_val != new_val:
                    _LOGGER.info("setdata slot %d: %s → %s", idx, old_val, new_val)
        self._floats_setdata = new_floats

        def _read_float(idx: int) -> float | None:
            off = 2 + idx * 4
            if len(payload) >= off + 4:
                v = struct.unpack_from('<f', payload, off)[0]
                if -1e6 < v < 1e6:
                    return v
            return None

        changed_keys: list[str] = []
        for idx, key, min_guard, precision in _SETDATA_MAP:
            v = _read_float(idx)
            if v is None:
                continue
            if min_guard is not None and v <= min_guard:
                continue
            new_val = float(round(v)) if precision is None else round(v, precision)
            if self._latest_data.get(key) != new_val:
                self._latest_data[key] = new_val
                changed_keys.append(key)

        # Settings alone must not present old measurements as current ones.
        if changed_keys and self._realtime_age <= _STALE_THRESHOLD:
            if _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug("CMD 0x02 setdata updated: %s", changed_keys)
            self.async_set_updated_data(self._latest_data)

    async def _handle_realtime(self, frame: HeatPumpFrame) -> None:
        """Process a CMD 0x01 realtime data frame."""

        # Learn the pump's actual MN from its own frames.
        # The config MN is the WiFi module's MAC; the pump's MN in its frames
        # is what we must use in CMD 0x05 write commands.
        if frame.mn != self._mn:
            _LOGGER.info(
                "Updating write MN from config (%s) to pump MN (%s)",
                self._mn.hex(':'), frame.mn.hex(':'),
            )
            self._mn = frame.mn

        payload = frame.payload
        self._raw_realtime = payload

        # ── Full unfiltered float table + slot-watcher (Etap 1 discovery) ───
        new_floats = extract_all_floats(payload)
        if self._debug_slot_logging and _LOGGER.isEnabledFor(logging.INFO):
            for idx, new_val in new_floats.items():
                old_val = self._floats_realtime.get(idx)
                if old_val != new_val:
                    _LOGGER.info("realtime slot %d: %s → %s", idx, old_val, new_val)
        self._floats_realtime = new_floats

        params = extract_all_params(payload)

        if not params:
            _LOGGER.warning("CMD 0x01 frame yielded no parameters (payload too short?)")
            return

        self._realtime_at = dt_util.utcnow()
        if self._issue_active or not self._issue_checked:
            self._clear_not_responding_issue()
            self._issue_checked = True

        # Pump error words (BLEDY.md §6a): raw uint32 slots 0/1, not float-mapped.
        err_words = decode_error_words(payload)
        if err_words is not None:
            params["Err1"] = float(err_words[0])
            params["Err2"] = float(err_words[1])

        # ── Preserve slow-updating values from CMD 0x02 setdata frames ────────
        # These keys are only set when a CMD 0x02 arrives (~3 min). Carry them
        # forward into every realtime update so they don't vanish between frames.
        # Derived from _SETDATA_MAP — no separate list to maintain.
        for _key in _SETDATA_KEYS:
            if _key in self._latest_data:
                params[_key] = self._latest_data[_key]

        # ── Calculated / derived sensors ──────────────────────────────────────
        tuo = params.get("Tuo")
        tui = params.get("Tui")
        if tuo is not None and tui is not None:
            params["DeltaT"] = round(tuo - tui, 2)

        voltage = params.get("Voltage")
        current = params.get("Current")
        power_w: float | None = None
        if voltage is not None and current is not None:
            power_w = round(voltage * current, 1)
            params["Power"] = power_w

        tw = params.get("Tw")
        tc = params.get("Tc")
        if tw is not None and tc is not None:
            params["DeltaT_water"] = round(tw - tc, 2)

        # Prefer the external meter (includes fan, pump, electronics and the
        # heater AH, and is true active power); fall back to V × I when none
        # is configured or it is unavailable.
        external_w = self._external_power_w()
        params.update(heating_efficiency(
            params, self._flow_rate_lps, external_w if external_w is not None else power_w,
        ))

        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug("Received realtime data: %s", params)

        # Only notify entities when at least one value actually changed.
        # In standby the pump still pushes every 30s with identical readings.
        # After an outage notify always, so the entities become available again.
        changed = params != self._latest_data
        self._latest_data = params
        if changed or not self.last_update_success:
            self.async_set_updated_data(params)

        # Send acknowledgement back to the unit (CMD 0x03)
        ack = build_ack_realtime(frame.mn)
        await self._client.send(ack)

    # ── Write commands (all indices verified by CMD 0x05 traffic capture) ────

    async def async_set_power(self, on: bool) -> None:
        """Turn pump on/off. Write index 0: 1.0=on, 0.0=off."""
        await self._send_write(build_set_power(self._mn, on),
                               f"Power → {'ON' if on else 'OFF'}")

    async def async_set_mode(self, mode: int) -> None:
        """
        Set working mode. Write index 3.
        Use MODE_* constants: MODE_HEATING=1, MODE_DHW=3, MODE_AUTO=4, MODE_STANDBY=0.
        """
        await self._send_write(build_set_mode(self._mn, mode),
                               f"Mode → {mode}")

    @property
    def operating_mode(self) -> int | None:
        """Mode setting as a MODE_* constant; MODE_STANDBY when powered off."""
        data = self.data or {}
        if data.get("Power_State") == 0:
            return MODE_STANDBY
        mode = data.get("Mode_Setdata")
        return None if mode is None else round(mode)

    async def async_set_operating_mode(self, mode: int) -> None:
        """MODE_STANDBY powers the pump off; other modes power it on first."""
        if mode == MODE_STANDBY:
            await self.async_set_power(False)
            return
        await self.async_set_power(True)
        await self.async_set_mode(mode)

    async def async_set_dhw_setpoint(self, setpoint_celsius: float) -> None:
        """Set DHW (hot water) target temperature. Write index 54."""
        await self._send_write(build_set_dhw_setpoint(self._mn, setpoint_celsius),
                               f"DHW setpoint → {setpoint_celsius:.1f}°C")

    async def async_set_heating_setpoint(self, setpoint_celsius: float) -> None:
        """
        Set heating water circuit setpoint. Write index 37, confirmed MITM.

        Only takes effect when the heating curve is OFF — the pump's own
        portal labels idx 37 (par38) "Set temp. for Heating (without heating
        curve)". When switch.heating_curve is on, the pump computes its own
        target from Curve_Amb_*/Curve_Water_* and this value is ignored.
        The number entity (number.py) reflects this via its `available`
        property so a write here while the curve is on is visibly a no-op,
        not a silent one.
        """
        await self._send_write(build_set_setpoint(self._mn, setpoint_celsius),
                               f"Heating setpoint → {setpoint_celsius:.1f}°C")

    async def async_set_vacation_mode(self, on: bool) -> None:
        """
        Enable/disable Vacation Mode. Write index 44 — confirmed 2026-09-17
        by a real turn_on/turn_off + diagnostics dump read-back (0→1→0).
        """
        await self._send_write(build_set_vacation_mode(self._mn, on),
                               f"Vacation mode → {'ON' if on else 'OFF'}")

    async def async_set_heating_curve(self, on: bool) -> None:
        """Enable/disable heating curve. Write index 23: 1.0=on, 0.0=off."""
        await self._send_write(build_set_heating_curve(self._mn, on),
                               f"Heating curve → {'ON' if on else 'OFF'}")

    async def async_set_hbh(self, on: bool) -> None:
        """Enable/disable backup heater (HBH). Write index 50: inverted (0.0=on, 1.0=off)."""
        await self._send_write(build_set_hbh(self._mn, on),
                               f"Backup heater (HBH) → {'ON' if on else 'OFF'}")

    async def async_set_dhw_storage(self, on: bool) -> None:
        """Enable/disable DHW storage. Write index 62: 1.0=on, 0.0=off."""
        await self._send_write(build_set_dhw_storage(self._mn, on),
                               f"DHW storage → {'ON' if on else 'OFF'}")

    async def async_set_curve_parallel(self, value: float) -> None:
        """Set heating curve parallel shift. Write index 120. Range −9 to +9."""
        await self._send_write(build_set_curve_parallel(self._mn, value),
                               f"Curve parallel shift → {value:+.0f}")

    async def async_set_heating_stops_dt(self, value: float) -> None:
        """Set heating/cooling stop ΔT. Write index 19."""
        await self._send_write(build_set_heating_stops_dt(self._mn, value),
                               f"Heating stops ΔT → {value:.1f}°C")

    async def async_set_heating_restarts_dt(self, value: float) -> None:
        """Set heating/cooling restart ΔT. Write index 20."""
        await self._send_write(build_set_heating_restarts_dt(self._mn, value),
                               f"Heating restarts ΔT → {value:.1f}°C")

    async def async_set_dhw_restart_dt(self, value: float) -> None:
        """Set DHW restart ΔT. Write index 55."""
        await self._send_write(build_set_dhw_restart_dt(self._mn, value),
                               f"DHW restart ΔT → {value:.1f}°C")

    async def async_set_curve_amb(self, point: int, value: float) -> None:
        """Set heating curve ambient temperature breakpoint (point 1–5, write indices 24–28)."""
        await self._send_write(
            build_set_curve_amb_point(self._mn, point, value),
            f"Curve ambient point {point} → {value:.1f}°C",
        )

    async def async_set_curve_water(self, point: int, value: float) -> None:
        """Set heating curve water temperature breakpoint (point 1–5, write indices 29–33)."""
        await self._send_write(
            build_set_curve_water_point(self._mn, point, value),
            f"Curve water point {point} → {value:.1f}°C",
        )

    async def async_set_anti_leg_program(self, on: bool) -> None:
        """Enable/disable Anti-Legionella programme. Write index 40: 1.0=on, 0.0=off."""
        await self._send_write(build_set_anti_leg_program(self._mn, on),
                               f"Anti-Legionella program → {'ON' if on else 'OFF'}")

    async def async_set_anti_leg_setpoint(self, value: float) -> None:
        """Set Anti-Legionella target temperature. Write index 41."""
        await self._send_write(build_set_anti_leg_setpoint(self._mn, value),
                               f"Anti-Legionella setpoint → {value:.1f}°C")

    async def async_set_anti_leg_duration(self, value: float) -> None:
        """Set Anti-Legionella hold duration. Write index 42."""
        await self._send_write(build_set_anti_leg_duration(self._mn, value),
                               f"Anti-Legionella duration → {value:.0f} min")

    async def async_set_anti_leg_finish(self, value: float) -> None:
        """Set Anti-Legionella finish time. Write index 43."""
        await self._send_write(build_set_anti_leg_finish(self._mn, value),
                               f"Anti-Legionella finish time → {value:.0f} min")

    async def async_set_circ_pump_type(self, value: int) -> None:
        """Set circulation pump P0 type. Write index 86. Confirmed panel 2026-09-23.
        0=variable (PWM-controlled), 1=constant speed."""
        await self._send_write(build_set_circ_pump_type(self._mn, value),
                               f"Circ pump P0 type → {value}")

    async def async_set_circ_pump_mode(self, value: int) -> None:
        """Set circulation pump P0 operating mode. Write index 88. Confirmed
        panel 2026-09-23, full cycle through all 3 values.
        0=default/interval, 1=always on, 2=compressor-linked."""
        await self._send_write(build_set_circ_pump_mode(self._mn, value),
                               f"Circ pump P0 mode → {value}")

    async def async_set_circ_pump_stop_time(self, value: float) -> None:
        """Set circulation pump P0 interval-mode stop time, minutes. Write index 89."""
        await self._send_write(build_set_circ_pump_stop_time(self._mn, value),
                               f"Circ pump P0 stop time → {value:.0f} min")

    async def async_set_circ_pump_run_time(self, value: float) -> None:
        """Set circulation pump P0 interval-mode run time, minutes. Write index 90."""
        await self._send_write(build_set_circ_pump_run_time(self._mn, value),
                               f"Circ pump P0 run time → {value:.0f} min")

    async def async_set_low_freq_run_duration(self, value: float) -> None:
        """Set max compressor run time at minimum speed, minutes. Write index 12."""
        await self._send_write(build_set_low_freq_run_duration(self._mn, value),
                               f"Max compressor run time at min speed → {value:.0f} min")

    async def async_set_circ_pump_speed_heating(self, value: int) -> None:
        """Set circulation pump P0 speed in heating mode. Write index 130.
        0=high, 1=medium, 2=low."""
        await self._send_write(build_set_circ_pump_speed_heating(self._mn, value),
                               f"Circ pump P0 speed (heating) → {value}")

    async def async_set_circ_pump_speed_dhw(self, value: int) -> None:
        """Set circulation pump P0 speed in DHW mode. Write index 132.
        0=high, 1=medium, 2=low."""
        await self._send_write(build_set_circ_pump_speed_dhw(self._mn, value),
                               f"Circ pump P0 speed (DHW) → {value}")

    # ── Backup heat sources + reduced setpoint (panel-confirmed 2026-09-26) ──
    # Write index == setdata index. Slot → panel row confirmed by isolated
    # panel changes; the write path itself is verified by a live HA write test
    # before 1.13.0 is announced as confirmed (see CHANGELOG).

    async def async_set_backup_heating(self, on: bool) -> None:
        """Additional heat source present when heating (HBH). Write index 47."""
        await self._send_write(build_set_backup_heating(self._mn, on),
                               f"Backup source for heating → {'ON' if on else 'OFF'}")

    async def async_set_backup_priority_heating(self, value: int) -> None:
        """Priority of the additional source vs AH when heating. Write index 48.
        0=lower than AH, 1=higher than AH."""
        await self._send_write(build_set_backup_priority_heating(self._mn, value),
                               f"Backup priority (heating) → {value}")

    async def async_set_backup_dhw(self, on: bool) -> None:
        """Additional heat source present when heating DHW (HWTBH). Write index 49."""
        await self._send_write(build_set_backup_dhw(self._mn, on),
                               f"Backup source for DHW → {'ON' if on else 'OFF'}")

    async def async_set_backup_priority_dhw(self, value: int) -> None:
        """Priority of the DHW additional source vs AH. Write index 50
        (same slot as async_set_hbh). 0=lower than AH, 1=higher than AH."""
        await self._send_write(build_set_backup_priority_dhw(self._mn, value),
                               f"Backup priority (DHW) → {value}")

    async def async_set_backup_accum(self, value: float) -> None:
        """Temperature↔time dependency of the additional source. Write index 51, 0–600."""
        await self._send_write(build_set_backup_accum(self._mn, value),
                               f"Backup accumulating value → {value:.0f}")

    async def async_set_backup_start_delay(self, minutes: float) -> None:
        """Time until the additional source starts, minutes. Write index 52."""
        await self._send_write(build_set_backup_start_delay(self._mn, minutes),
                               f"Backup start delay → {minutes:.0f} min")

    async def async_set_reduced_setpoint(self, on: bool) -> None:
        """Reduced setpoint on/off. Write index 77."""
        await self._send_write(build_set_reduced_setpoint(self._mn, on),
                               f"Reduced setpoint → {'ON' if on else 'OFF'}")

    async def async_set_reduced_drop(self, celsius: float) -> None:
        """Reduced setpoint drop/rise in °C. Write index 78 (panel minimum 2)."""
        await self._send_write(build_set_reduced_drop(self._mn, celsius),
                               f"Reduced setpoint drop → {celsius:.0f}°C")

    async def _send_write(self, frame_bytes: bytes, description: str) -> None:
        """
        Send a CMD 0x05 write frame and log it.

        The bridge accepts bytes even when the pump behind it is silent, so a
        write without recent realtime data is an error, not a success.
        """
        if self._realtime_age > _STALE_THRESHOLD:
            raise HomeAssistantError(f"Heat pump is not responding, not sent: {description}")
        ok = await self._client.send(frame_bytes)
        if not ok:
            raise HomeAssistantError(f"Failed to send write command: {description}")
        _LOGGER.info("Write: %s", description)
