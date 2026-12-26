# Changelog

All notable changes to this project are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [1.18.0] - 2026-12-26

No entity ID, unique ID or service name changes. Requires Home Assistant 2025.11 or newer.

### Changed
- **A failed write now raises an error.** `number`, `select`, `switch` and `water_heater` entities used to log it and report success. An automation stops at the failed step unless it has `continue_on_error: true`. The `heiko_heatpump.*` services also fail when the pump has sent no realtime data for more than 5 minutes; before, they reported success as long as the bridge was connected.
- **Entities become unavailable after 5 minutes without realtime data** from the pump, also when the TCP bridge itself still answers. Shorter gaps and reconnects do not affect them. `Connection`, `Last Seen` and `Reconnect Count` stay available, and `Connection` shows `off` when disconnected.
- Entities, `water_heater` and services share one table of writable ranges, so some services accept a narrower range than before (see `services.yaml`). `Heating Curve Parallel Shift` is limited to −3…+3, which is what the pump accepts. The water temperatures of the heating curve now start at 20 °C.
- The *Working Mode* select and `water_heater` show `Standby` when the pump is switched off, and both set it the same way. The service `heiko_heatpump.set_mode` still changes the mode only, not the power.
- `Anti-Legionella Running` also requires the current water target to be above the DHW setpoint, so it no longer turns on during every normal DHW cycle. It stays off if the DHW setpoint is at or above the anti-legionella target.
- Temperature differences use the `temperature_delta` device class.

### Fixed
- After a write, the entity keeps the requested value until the pump confirms it, instead of jumping back to the old one for a moment. If the pump does not confirm it within 90 seconds, the entity returns to the pump's value and a warning is logged.
- Frames with a wrong CRC are dropped; the number of dropped frames is in the diagnostics (`crc_error_count`).
- A corrupt frame no longer delays the valid frame after it, and a false length field can no longer block reception.
- A failed send closes the connection and reconnects. An outage is logged once instead of on every attempt, and a bridge that accepts and immediately closes connections is retried with increasing delays.
- The "pump not responding" repair issue is also created when the bridge cannot be reached or no frame has ever arrived, and is cleared after a reload once data returns.
- An MN with dashes, colons or spaces is accepted; dashes used to break the start of the integration.

## [1.17.0] - 2026-12-19

### Added
- **Error Codes** diagnostic sensor (`sensor.heiko_heat_pump_error_codes`): state is the number of active pump error codes (`0` = no error), unavailable until the first realtime frame. Attributes `codes` (e.g. `["P01", "F16"]`), `descriptions` (English text for the active codes), `err1` and `err2` (raw 32-bit error words). Decoded from realtime slots 0 and 1 (`Err1`, `Err2`).

## [1.16.0] - 2026-12-09

### Added
- **Max Compressor Run Time at Min Speed** number entity (slot 12, 5–60 min): the panel setting "Max czas pracy sprężarki przy minimalnej prędkości obrotowej" (Settings → 9 Operating modes, page 1/2) can now be changed from Home Assistant. The slot was confirmed on the panel (5→6→5 seen in SETDATA).

### Removed
- The read-only diagnostic sensor `Low Frequency Run Duration` (same slot 12); the new number entity replaces it. Its entity and history are no longer updated.

## [1.15.2] - 2026-11-10

### Fixed
- CRC check of frames received from the pump now uses the pump's real rule (CRC-16/Modbus over the bytes after the 2-byte header, no offset). The previous XOR offsets were an artefact of including the header in the CRC range, so every setdata frame was reported as a CRC mismatch. A genuine CRC mismatch is now logged as a warning for all frame types. Parsed values are unchanged.

## [1.15.1] - 2026-11-10

### Fixed
- The example MAC address in the "invalid MN" setup message was a real device address; it is replaced with a neutral placeholder (`A1:B2:C3:D4:E5:F6`) in `strings.json` and all translations.

## [1.15.0] - 2026-11-10

### Added
- 15 read-only diagnostic sensors for installer settings the pump already reports: availability of DHW/heating/cooling modes, low-frequency run duration, heating/cooling/circuit 2 setpoint limits and frost-protection thresholds. Nothing new is ever written to the pump.
- Polish translation of the setup dialog, options and the "pump not responding" repair issue.

### Changed
- Several `number` ranges now match the limits the controller itself enforces (only narrowed, never widened): DHW Restart ΔT 2–15, Anti-Legionella setpoint 60–70 °C, duration 5–60 min, finish time 10–240 min, heating-curve water points 25–55 °C, circulation pump P0 run time 1–10 min and stop time 5–60 min, backup source start delay from 5 min. A value already stored on the pump outside the new range is still shown, but values written from Home Assistant are clamped to it.

## [1.14.3] - 2026-11-09

### Changed
- The `DHW Setpoint` number now accepts 16–60 °C (the minimum was a hard-coded 40 °C). The pump itself accepts low values (e.g. 20 °C for an away period), so the lower bound only blocked legitimate use from Home Assistant. Upper bound and step are unchanged.

## [1.14.2] - 2026-11-02

### Changed
- The `CRC mismatch` message for the pump's set-parameter snapshot (command 0x02, unit → server) is now logged at debug level instead of warning. That frame arrives with a CRC offset of `0x04B3` instead of the assumed `0x0DB0` and decodes correctly, so it produced a warning every minute without any data loss. Mismatches on all other frames (realtime, server → unit) still warn. No change to decoding.

## [1.14.1] - 2026-11-02

### Changed
- The `CRC mismatch` warning now also logs the command byte, the frame direction and the payload length (e.g. `cmd=0x06, server->unit, payload=0 B`). A frame with the same bad CRC has been logged once a minute for a long time; its received CRC equals the computed one without the 0x0903 offset, so it is a frame type with a different CRC rule, not line noise. The extra fields identify it. No behaviour change.

## [1.14.0] - 2026-10-11

### Fixed
- **COP Estimated and Thermal Output Power never appeared while heating.** They used Tw − Tc, but Tw is the DHW tank and Tc the heating-circuit water: two different circuits, 17–34 K apart in normal heating, so the 15 K plausibility cap always rejected them (and when it did not, the result was nonsense, 9–15). They now use Tuo − Tui, the supply/return of the unit's plate heat exchanger that the configured flow rate passes through. Live check (2026-10-11, 90 Hz, 7.7 °C outside): ΔT 4.3 K → about 5.2 kW thermal, COP about 2.9.
- **COP Carnot** used the DHW tank temperature; it now uses the supply temperature Tuo.

### Added
- Options flow: optional **external power meter** (sensor in W or kW). When set, COP is computed from it instead of the pump's own voltage × current, which covers only the compressor and is apparent power. Falls back to V × I while the meter is unavailable.
- `tests/test_calc.py`; the COP logic moved to the pure-Python `calc.py`.

## [1.13.1] - 2026-10-11

### Fixed
- **Heating Setpoint (number) showed the wrong register.** It read realtime slot 37 (portal par36), which is the pump's *current* water target — the curve result while heating, 48/58 °C while heating DHW / anti-legionella — instead of setdata slot 37 (par38, "Set temp. for Heating (without heating curve)"), the slot it writes to. It now reads setdata slot 37 (new key `Heating_Setpoint_NoCurve`), so it shows the value set on the panel. Writes are unchanged.

### Changed
- Sensor *Heating Water Setpoint* (`Setpoint`, realtime slot 37) renamed to **Current Water Target** to say what it is. Entity ID unchanged, so history, automations and dashboards keep working.

## [1.13.0] - 2026-09-26

Panel-confirmed control of the reduced setpoint and of the additional heat sources ("Dodatkowe źródła ciepła"). Slot → panel-row mapping was confirmed on 2026-09-26 by isolated single-field changes on the physical panel (each change moved exactly one slot in the setdata frame). Writes use the same `write index == setdata index` rule as every other confirmed slot, and were **verified live from HA the same day** (16:31–16:35, right after the release): every write was read back from the pump's own setdata frame and reverted — 78 2→3→2, 77 0→1→0, 47 0→1→0, 48 0→1→0, 49 1→0→1, 50 1→0→1 (via the select; the legacy switch followed correctly), 51 100→110→100, 52 20→22→20. Exactly one slot changed per write and the final frame was identical to the baseline.

### Added
- **Switches:** Backup Source For Heating (slot 47), Backup Source For DHW (49), Reduced Setpoint (77)
- **Selects:** Backup Priority (Heating) (48), Backup Priority (DHW) (50) — options "Niższe / Wyższe dla grzałki wewnętrznej AH" (0 / 1)
- **Numbers:** Reduced Setpoint Drop/Rise (78, 2–10 °C; the panel rejects values below 2), Backup Source Start Dependency (51, 0–600), Backup Source Start Delay (52, 1–120 min)
- **Services:** `set_backup_heating`, `set_backup_priority_heating`, `set_backup_dhw`, `set_backup_priority_dhw`, `set_backup_accum`, `set_backup_start_delay`, `set_reduced_setpoint`, `set_reduced_drop`
- README: complete rewrite from the code — every entity (with default-enabled state), every service, the backup-heat-source explanation and the register-mapping method
- Tests: `TestBackupAndReducedWrites` (index and value of every new builder, CRC-valid frames, legacy slot-50 inversion)

### Changed
- **Slot 50 is a priority, not an on/off switch.** The panel shows it as "Priorytet dla dodatkowego źródła ciepła w podgrzewaczu c.w.u.": 0 = lower than the internal heater AH (AH first), 1 = higher. `switch.…_backup_heater_hbh` keeps its entity ID and its behaviour (ON writes 0) but is renamed **DHW Backup Priority Lower Than AH** and documented as a legacy alias of the new select. `set_hbh` and `build_set_hbh` are unchanged.
- `tests/test_protocol.py` no longer needs Home Assistant to be installed (it stubs the package so only `protocol.py` is imported), as the README always claimed.

### Removed
- Read-only duplicates superseded by the new controls (all were disabled by default): binary sensors *Backup Heating Sources For Heating*, *Backup Heater HBH Priority Higher Than AH*, *Backup Heating Source For DHW*, *Reduced Setpoint*; sensors *Backup Heater HBH Start Accumulating Value*, *Backup Heater HWTBH Temp Rise Interval*, *Reduced Setpoint Temp Drop/Rise*. Their registry entries become orphaned and can be deleted.

### Unchanged (still read-only)
- Quiet operation (79/80) and electrical utility lock (82–84): not changed on the panel, so not confirmed.

## [1.12.0] - 2026-09-23

### Added
- Circulation pump P0 control (Etap 7), mapped by a live panel-diff session on the installer menu: selects *Circulation Pump P0 Type* (86), *Mode* (88, incl. "always on"), *Speed (Heating)* (130), *Speed (DHW)* (132); numbers *Run Time* (90, 1–30 min) and *Stop Time* (89, 1–60 min)
- Generic description-driven `HeikoSelectEntity` in `select.py`

## [1.11.1] - 2026-09-17

### Changed
- Vacation Mode write (slot 44) confirmed by a real turn on/off with a diagnostics read-back (0→1→0)

## [1.11.0] - 2026-09-17

### Added
- `number.heating_setpoint` (write index 37, 15–55 °C) — only available while the heating curve is off; service `set_heating_setpoint`
- `switch.vacation_mode` (slot 44) replacing the read-only binary sensor; service `set_vacation_mode`

## [1.10.0] - 2026-09-17

### Added
- 40 newly named parameters as read-only entities (circuit 2, backup-source priorities, shifting priority, reheating, reduced setpoint / quiet operation, electrical utility lock, timers), named via the vendor portal and cross-validated against a live diagnostics dump (74 pairs, 0 mismatches). Two binary sensors are enabled by default, the rest disabled
- Generic `HeikoBinarySensorEntityDescription` pattern in `binary_sensor.py`

## [1.9.0] - 2026-09-17

### Added
- Full slot diagnostics: `extract_all_floats()`, and diagnostics dumps now include `raw_realtime_hex`, `raw_setdata_hex`, payload lengths, `frame_counts`, `all_floats_realtime`, `all_floats_setdata`
- `debug_slot_logging` option — logs every changed slot at INFO level

### Fixed
- `COP Estimated` / `Thermal Output Power` no longer produce fictitious values in DHW mode: computed only when `WorkingMode == Heating` and the water pump runs
- `-99.0` sentinel on Tv1/Tv2 (uninstalled sensors) is filtered
- `async_migrate_entry` back-fills `flow_rate_lps` / `debug_slot_logging` for older config entries

## [1.8.6] - 2026-08-26

### Fixed (test suite only — no production code changed)
- `tests/test_protocol.py` had 12 failing tests, all dating to the initial v1.0.0 commit and never updated after later empirical (MITM traffic-capture) corrections to the protocol constants they test against:
  - `EXAMPLE_FRAME_HEX` fixture was missing one `00 00` byte pair in its zero-padding block (67-byte/54-byte-payload frame documented in the comments was actually only 65/52 bytes). Restoring the missing pair makes all 8 documented float values match exactly (Tuo=47.88°C, Tui=44.37°C, Tup=47.66°C, Tw=37.03°C, Tc=25.74°C, Tv1=22.64°C, Tv2=22.61°C, Tr=28.84°C)
  - `test_build_set_power_on`/`test_build_set_power_off` asserted write index 39; the real, MITM-confirmed value is `WRITE_IDX_POWER = 0` (see v1.3.0 changelog: "Write indices confirmed by CMD 0x05 TCP traffic capture")
  - `test_build_set_setpoint_value` asserted write index 38; the real, MITM-confirmed value is `WRITE_IDX_HEATING = 37`
  - `test_build_request_realtime_structure` asserted the frame header is `AA 55`; server→unit frames (which CMD 0x06 is) correctly use `55 AA` — see `_build_frame`'s docstring: "reverse-engineered by MITM'ing the cloud's writes... every CMD 0x05 write we sent was silently discarded by the pump" prior to this being found
  - All 32 tests pass after the fix; verified none of the previously-passing tests depend on the corrected values

## [1.8.5] - 2026-08-26

### Fixed
- The 1.8.4 fix for raw options-dialog labels targeted the wrong file: `strings.json` is only read by the upstream hassfest/Lokalise translation pipeline for core integrations and is never loaded at runtime for a custom integration like this one. HA actually reads `translations/en.json`, which had no `config` section at all (only `issues`) — meaning the **initial setup form** has been showing raw field keys (`host`, `port`, `mn`, `flow_rate_lps`) since day one, not just the options/reconfigure dialog. Verified empirically via Playwright against the live UI before and after this fix. Both `config` and `options` sections are now mirrored into `translations/en.json`

## [1.8.4] - 2026-08-26

### Removed (dead code, no behavior change)
- `coordinator.py`: 7 unused imports (`asyncio`, `typing.Any`, `MODE_STANDBY`/`MODE_HEATING`/`MODE_COOLING`/`MODE_DHW`/`MODE_AUTO`), the unused `self._mn_config` field, and `async_set_setpoint()` — no entity or service ever called it (the heating setpoint is controlled via the heating curve, not a direct setpoint write)
- `sensor.py`: unused `logging` import and `_LOGGER`

### Changed (internal refactor — no behavior change)
- Finished the `HeikoBaseEntity` migration started in 1.8.0: `sensor.py` (6 classes) and `select.py` (1 class) now use the shared base class instead of hand-rolling an identical `DeviceInfo` block each. `unique_id` values are unchanged — no entity re-registration
- Removed 7 `_handle_coordinator_update` overrides (`sensor.py` ×6, `water_heater.py` ×1) that were byte-identical to `CoordinatorEntity`'s default implementation

### Fixed
- Options flow (reconfigure existing entry) now shows proper field labels instead of raw keys (`host`, `port`, `mn`, `flow_rate_lps`) — `strings.json` was missing an `options` section
- Write-command failures now raise `HomeAssistantError` instead of a bare `RuntimeError`, so the UI shows a clean error instead of a traceback
- `config_flow.py`: narrowed `except (ValueError, Exception)` to `except ValueError` in two places — the bare `Exception` catch was silently swallowing real bugs

## [1.8.3] - 2026-08-26

### Added
- **`async_remove_config_entry_device`** — the integration previously had no removal hook, so Home Assistant unconditionally refused to delete any device under this config entry (UI trash icon and the device-registry API both failed with "Config entry does not support device removal"). This blocked cleanup of stale/orphaned registry entries left over from earlier versions that keyed device identifiers by config-entry ID instead of MAC. Now returns `True` unconditionally — there is exactly one physical device per entry, so any device registered under it that Home Assistant offers for removal is safe to delete

## [1.8.2] - 2026-05-15

### Fixed / Performance
- **Realtime change detection** — `_handle_realtime` now compares the new parameter dict to the previous one before calling `async_set_updated_data`; entities are not notified when the pump sends identical readings (common in standby). Cuts per-frame entity callbacks by up to 3–5× in stable operating conditions
- **Skip redundant poll** — `_async_update_data` skips the CMD 0x06 active poll if the pump pushed data within the last 60 s (same as `POLL_INTERVAL`); halves wire traffic under normal conditions
- **`FrameBuffer` O(n²) → O(n)** — replaced `bytearray.pop(0)` loop (O(n²) on garbage input) with `bytearray.find()` + `del buf[:idx]` (O(n)); added 8 KiB cap on buffer growth when no valid header is found, preventing unbounded memory use on a misbehaving bridge
- **Stale HBH write-index comment** — `build_set_hbh` docstring and `async_set_hbh` docstring both said "Write index 48" but `WRITE_IDX_HBH = 50` has always been correct; comments updated

## [1.8.1] - 2026-05-15

### Changed (internal refactor — no behavior change)
- **`_SETDATA_MAP` table** in `coordinator.py` — replaces 18 hand-coded `_read_float` + store blocks (~115 lines) with a 24-entry declarative table and a single loop; also detects which keys actually changed before calling `async_set_updated_data`, so entities are not notified when the pump sends the same setdata twice
- **`_SETDATA_KEYS` frozenset** derived automatically from the map — replaces the hand-maintained 24-key preserved-keys tuple in `_handle_realtime`; adding a new setdata field now requires only one table entry
- **Collapsed 10 per-point coordinator methods** — `async_set_curve_amb_{1..5}` and `async_set_curve_water_{1..5}` replaced by `async_set_curve_amb(point, value)` and `async_set_curve_water(point, value)`; `number.py` lambdas and `__init__.py` service handlers updated to call the new signatures directly (no more `getattr`)
- **Repair issue transition gating** — `async_create_issue` is now called only on the fresh→stale transition (not every poll) and `async_delete_issue` only on stale→fresh; eliminates issue-registry churn visible in logs
- **Stale-issue ordering** — connectivity is checked before stale-age, so a disconnected pump does not raise the stale-data repair issue
- **Debug-log guard** on `_LOGGER.debug("Received realtime data: %s", params)` — avoids building the dict string every 30 s when debug logging is off
- **`import struct` moved to module level** from inside `_handle_setdata` hot path
- **`__init__.py` platforms docstring** corrected (previously listed non-existent "climate" platform)

## [1.8.0] - 2026-05-15

### Changed (internal refactor — no behavior change)
- **New `entity.py` base class** — `HeikoBaseEntity` centralises `unique_id` and `DeviceInfo` setup; eliminates 8 identical `DeviceInfo(identifiers=…)` blocks spread across entity platforms
- **Description-based number entities** — `HeikoNumberEntityDescription` frozen dataclass replaces the 12-argument `HeikoNumberEntity` constructor; write callables stored directly instead of method-name strings dispatched via `getattr`
- **Description-based switch entities** — `HeikoSwitchEntityDescription` frozen dataclass replaces `_SWITCH_DEFS` positional tuples and `getattr` write dispatch in `switch.py`
- **`select.py` mode compare** — `if option == "Standby":` replaced with `if mode_val == MODE_STANDBY:` to decouple behaviour from the UI label string
- **`except Exception` → `_LOGGER.exception`** — `select.py` (and `number.py`, `switch.py`) now log full stack traces on write errors instead of swallowing them with `.error(…, exc)`

## [1.7.4] - 2026-04-27

### Fixed
- **Number card shows integer values** — `native_value` now returns `int` when `step=1`, so HA stores e.g. `-13` instead of `-13.0` in the state machine; the device card no longer renders `-13,0 °C`

## [1.7.2] - 2026-04-23

### Changed
- All editable number entities now use step 1 — values display as integers (e.g. `6 °C` instead of `6.0 °C`). Affected: DHW Setpoint, Heating/Cooling Stops ΔT, Heating/Cooling Restarts ΔT, DHW Restart ΔT, HC Amb 1–5, HC Water 1–5

## [1.7.3] - 2026-04-26

### Fixed
- **Spurious CRC mismatch warning** — CMD 0x02 setdata frames logged a `CRC mismatch` warning on every poll because the code applied the CMD 0x01 XOR offset (0x0903) to all unit→server frames. CMD 0x02 uses a different offset (0x0DB0). `parse_frame()` now selects the correct offset by command byte; both frame types verify cleanly

## [1.7.1] - 2026-04-23

### Changed
- Heating curve number entities renamed for readability in the device card (names were truncated before the point number was visible):
  - `Heating Curve Parallel Shift` → `HC Parallel`
  - `Curve Ambient Temp 1–5` → `HC Amb 1–5`
  - `Curve Water Temp 1–5` → `HC Water 1–5`

## [1.7.0] - 2026-04-23

### Added

- **Anti-Legionella switch** — `switch.anti_legionella_program` — enables/disables the legionella protection programme (write index 40; confirmed by CMD 0x05 MITM capture)
- **3 Anti-Legionella number entities** — all values read live from CMD 0x02 setdata; show `unavailable` until first setdata frame (~3 min):

  | Entity | Write index | Range | Description |
  |--------|-------------|-------|-------------|
  | Anti-Legionella Setpoint | 41 | 40–70 °C | Temperature the water must reach during the cycle |
  | Anti-Legionella Duration | 42 | 1–120 min | How long the pump holds the setpoint |
  | Anti-Legionella Finish Time | 43 | 1–240 min | Cycle finish/timeout time |

- **Anti-Legionella Running binary sensor** — `binary_sensor.anti_legionella_running` — `ON` when the programme is enabled (Anti_Leg_Program = 1) and the pump is in DHW mode (WorkingMode = 1), which is the observable state change when the legionella cycle fires
- **4 new HA services**:

  | Service | Parameters | Description |
  |---------|-----------|-------------|
  | `heiko_heatpump.set_anti_leg_program` | `enabled` (true/false) | Enable/disable the programme |
  | `heiko_heatpump.set_anti_leg_setpoint` | `temperature` (40–70 °C) | Set legionella kill temperature |
  | `heiko_heatpump.set_anti_leg_duration` | `minutes` (1–120) | Set hold duration |
  | `heiko_heatpump.set_anti_leg_finish` | `minutes` (1–240) | Set cycle finish time |

### Notes

- Write indices 40–43 confirmed by CMD 0x05 MITM capture of cloud→pump traffic; setdata baseline confirmed live values (setpoint 70°C, duration 20 min, finish time 120 min)
- The **day/hour schedule** for the legionella cycle is stored in the WinCE panel's firmware only and is not accessible via the RS-485 protocol. It cannot be read or written by this integration
- The Running sensor cannot distinguish between a legionella cycle and a user-initiated DHW session; both produce WorkingMode = 1

## [1.6.0] - 2026-04-23

### Added
- **14 number entities** — all values read live from the pump (CMD 0x02 setdata frames, never hardcoded):
  - **Heating Curve Parallel Shift** (write index 120, −9…+9 °C) — shifts the entire weather-compensated curve up or down
  - **Heating/Cooling Stops ΔT** (write index 19, 1–15 °C) — water ΔT above setpoint at which heating/cooling stops
  - **Heating/Cooling Restarts ΔT** (write index 20, 1–15 °C) — water ΔT below setpoint at which heating/cooling restarts
  - **DHW Restart ΔT** (write index 55, 1–15 °C) — DHW temperature drop that triggers reheating
  - **Curve Ambient Temp 1–5** (write indices 24–28, −25…+20 °C) — heating curve ambient temperature breakpoints
  - **Curve Water Temp 1–5** (write indices 29–33, 15–60 °C) — heating curve target water temperature breakpoints
- **6 new HA services**:
  - `heiko_heatpump.set_curve_parallel` — parallel-shift the heating curve (`shift` −9…+9)
  - `heiko_heatpump.set_heating_stops_delta` — set heating/cooling stop ΔT (`delta` 1–15 °C)
  - `heiko_heatpump.set_heating_restarts_delta` — set heating/cooling restart ΔT (`delta` 1–15 °C)
  - `heiko_heatpump.set_dhw_restart_delta` — set DHW restart ΔT (`delta` 1–15 °C)
  - `heiko_heatpump.set_curve_ambient_temp` — set one ambient breakpoint (`point` 1–5, `temperature` −25…+20 °C)
  - `heiko_heatpump.set_curve_water_temp` — set one water-temp breakpoint (`point` 1–5, `temperature` 15–60 °C)

All write indices confirmed by MITM capture of live cloud→pump traffic.

## [1.5.2] - 2026-04-22

### Changed
- Connection binary sensor moved to **diagnostic entity category** — no longer appears in the main entity list; accessible via Settings → Entities

## [1.5.1] - 2026-04-21

### Fixed
- **Binary sensor showed as "Unnamed device"** — was using the config entry ID as device identifier instead of the pump's MN; now correctly joins the main Heiko Heat Pump device
- **COP estimate produced absurd values (~36×) in DHW mode** — Tw and Tc are from different hydraulic circuits during DHW operation (ΔT can reach 30–40 °C); COP is now only computed when `0.5 < Tw − Tc ≤ 15 °C`

## [1.5.0] - 2026-04-20

### Added
- **HA Repairs alert** — raises a repair issue in Settings → Repairs if the pump stops sending data for 5+ minutes, showing elapsed time and last-seen timestamp; clears automatically when data resumes

## [1.4.0] - 2026-04-20

### Removed
- **Climate entity** — removed and fully replaced by the water heater entity (introduced in v1.3.0)

## [1.3.0] - 2026-04-20

### Added
- **Water Heater entity** — shows current DHW temperature, target setpoint (40–60 °C), and operation mode; controls DHW setpoint directly
- **Diagnostics download** — download all current sensor values as redacted JSON from the device page (host and MN replaced with placeholders)
- **Working-time duration sensors** — AH, HBH, and HWTBH accumulated run-time counters in minutes
- Technical sensors (EEV, PWM, fan speeds, refrigerant temperatures) now **disabled by default** — enable individually in Settings → Entities if needed

## [1.2.0] - 2026-04-20

### Added
- **Last Seen sensor** (diagnostic) — timestamp of the last frame received from the pump
- **Reconnect Count sensor** (diagnostic) — TCP reconnection counter since HA started
- **6 HA services** callable from automations or Developer Tools → Services:
  - `heiko_heatpump.set_dhw_setpoint` — set DHW target temperature (40–60 °C)
  - `heiko_heatpump.set_mode` — set working mode (standby / heating / cooling / dhw / auto)
  - `heiko_heatpump.set_power` — turn pump on or off
  - `heiko_heatpump.set_heating_curve` — enable/disable weather-compensated curve
  - `heiko_heatpump.set_hbh` — enable/disable backup heater
  - `heiko_heatpump.set_dhw_storage` — enable/disable DHW storage mode
- **Options flow** — edit host, port, MN, and flow rate after setup via Settings → Devices & Services → Configure without re-adding the integration

## [1.1.0] - 2026-04-20

### Added
- **Connection binary sensor** — `binary_sensor.heiko_heat_pump_connection` (device class: connectivity, diagnostic category) — shows live TCP socket status; goes `OFF` within seconds of losing the bridge

## [1.0.0] - 2026-04-20

### Added
- Initial release
- Local push integration via USR-W600 TCP bridge — no cloud dependency
- Climate entity with DHW setpoint control and working-mode presets
- 4 switches: Power, Heating Curve, Backup Heater (HBH), DHW Storage
- 30+ sensor entities: temperatures, pressures, compressor frequency, electrical, COP estimates
- All write commands verified by MITM capture of live cloud→pump traffic
