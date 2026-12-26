"""Constants for the Heiko Heat Pump integration."""

DOMAIN = "heiko_heatpump"

# Config entry keys
CONF_HOST      = "host"
CONF_PORT      = "port"
CONF_MN        = "mn"   # stored as hex string, e.g. "A1B2C3D4E5F6"
CONF_FLOW_RATE = "flow_rate_lps"  # water flow rate in L/s (for COP calculation)
CONF_DEBUG_SLOT_LOGGING = "debug_slot_logging"  # log every changed setdata/realtime slot at INFO
CONF_POWER_ENTITY = "power_entity"  # optional external power meter (W) for COP; "" = use V × I

# Default connection parameters
DEFAULT_PORT      = 8899
DEFAULT_HOST      = ""

# Default flow rate: Neoheat Eko II 6 nominal = 0.29 L/s (from manual)
# Eko II 6=0.29, Eko II 9=0.43, Eko II 12=0.57, Eko II 15=0.714, Eko II 19=0.92
DEFAULT_FLOW_RATE = 0.29  # Eko II 6 nominal; change to 0.43 for 9kW, 0.57 for 12kW  # L/s

DEFAULT_DEBUG_SLOT_LOGGING = False

# Device info
MANUFACTURER   = "Heiko / Neoheat / ECOtouch"
MODEL          = "Heat Pump (USR-W600 bridge)"

# Writable ranges (min, max), shared by the entities and the services;
# services.yaml repeats them (tests/test_number_ranges.py keeps it in step).
# The pump silently ignores a value outside its own limits, so these must never
# be wider than the limits it enforces.
LIMITS: dict[str, tuple[float, float]] = {
    "heating_setpoint": (15, 55),
    "dhw_setpoint": (16, 60),
    "curve_parallel": (-3, 3),  # -4 was rejected by the pump
    "heating_stops_dt": (1, 15),
    "heating_restarts_dt": (1, 15),
    "dhw_restart_dt": (2, 15),
    "curve_amb": (-25, 20),
    "curve_water": (20, 55),  # the parameter list says 25, but pumps run with points at 23-24
    "anti_leg_setpoint": (60, 70),
    "anti_leg_duration": (5, 60),
    "anti_leg_finish": (10, 240),
    "circ_pump_run_time": (1, 10),
    "circ_pump_stop_time": (5, 60),
    "low_freq_run_duration": (5, 60),
    "reduced_setpoint_drop": (2, 10),
    "backup_accum_value": (0, 600),
    "backup_start_delay": (5, 120),
}
