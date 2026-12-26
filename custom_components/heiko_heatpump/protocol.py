"""
Heiko / Neoheat / ECOtouch heat pump RS-485 binary protocol implementation.

Frame structure (all multi-byte integers little-endian unless noted):
  ┌──────────┬────────┬────────────────┬──────────┬───────────────────┬─────────┬────────────────────────┬───────────────┬──────┐
  │ 0xAA 0x55│ Target │ MN (6 bytes)   │ DevID    │ Content len (2 B) │ Command │ Payload (n bytes)      │  CRC-16 (2 B) │ 0x3A │
  │  2 bytes │ 1 byte │ unit unique ID │  1 byte  │  = n+1, LE        │  1 byte │  parameter floats etc  │   Modbus LE   │ end  │
  └──────────┴────────┴────────────────┴──────────┴───────────────────┴─────────┴────────────────────────┴───────────────┴──────┘

Total header before payload = 13 bytes.

Payload layout for CMD 0x01 (realtime data):
  - Bytes 0-1:  2-byte sub-header / unknown prefix (always observed as 00 00 in example)
  - Bytes 2+:   IEEE 754 little-endian float array, indexed by parameter index.
                Parameter at index i lives at payload offset = 2 + i * 4.

CRC algorithm: CRC-16/Modbus (poly 0x8005, init 0xFFFF, reflect in/out, no final XOR) over the
  frame bytes after the 2-byte AA 55 / 55 AA header up to the end of the payload, in both
  directions, without any offset (confirmed from the service tool's own CRC routine).
"""

from __future__ import annotations

import struct
import logging
from dataclasses import dataclass
from typing import Optional

_LOGGER = logging.getLogger(__name__)

# ── Frame constants ────────────────────────────────────────────────────────────
# Two header directions are used on the wire:
#   unit → server: 0xAA 0x55
#   server → unit: 0x55 0xAA
# The CRC rule is the same in both directions — see _build_frame / parse_frame.
FRAME_HEADER_UNIT_TO_SERVER = bytes([0xAA, 0x55])
FRAME_HEADER_SERVER_TO_UNIT = bytes([0x55, 0xAA])
FRAME_HEADER   = FRAME_HEADER_UNIT_TO_SERVER   # backwards-compat alias
FRAME_END      = 0x3A
# Longest content_len accepted by FrameBuffer. The longest known frame (setdata)
# declares 555; a larger value means a corrupted length field.
MAX_CONTENT_LEN = 1024
CMD_REALTIME   = 0x01   # unit → server: realtime sensor data (every ~30 s)
CMD_SETPARAMS  = 0x02   # unit → server: set-parameter snapshot (every ~3 min)
CMD_ACK_RT     = 0x03   # server → unit: acknowledge realtime data
CMD_ACK_SET    = 0x04   # server → unit: acknowledge set-parameter data
CMD_WRITE      = 0x05   # server → unit: write a parameter value
CMD_REQ_RT     = 0x06   # server → unit: request realtime data
CMD_REQ_SET    = 0x07   # server → unit: request set parameters

# Header length before payload: AA(2)+Target(1)+MN(6)+DevID(1)+Len(2)+Cmd(1) = 13
HEADER_LEN = 13

# Payload layout for CMD 0x01: 2-byte sub-prefix then float array
# payload_offset(index) = PAYLOAD_FLOAT_PREFIX + index * 4
PAYLOAD_FLOAT_PREFIX = 2

# ── Parameter index map ────────────────────────────────────────────────────────
# Maps internal key → (payload_index, unit, description)
#
# Payload offset formula:
#   payload_offset = 2 + index * 4
#   (2-byte sub-header prefix before the float array, empirically confirmed)
#
# IMPORTANT — two index zones:
#   Indices  5–13 : community table index used directly
#   Indices 14+   : community table index MINUS ONE (the table is 1-based
#                   for this group; all entities in this range were off by
#                   one slot and have been corrected)
#
# Every index below has been verified against the live cloud API JSON:
#   par20=0→90Hz running, par21=200(EEV), par22=11.3bar, par23=11.2bar,
#   par24=14.3°C(Ta), par30=0.1→6.2A running, par31=240V,
#   par33=1(WaterPump), par36=22°C(Setpoint), par18=0(standby)/2(heating)
PARAM_MAP: dict[str, tuple[int, str, str]] = {

    # ── Outdoor unit temperatures  (indices 5–7, cloud par4–6) ────────────────
    "Tuo":         ( 5,  "°C",    "Outdoor unit outlet temperature"),
    "Tui":         ( 6,  "°C",    "Outdoor unit inlet temperature"),
    "Tup":         ( 7,  "°C",    "Outdoor unit pipe temperature"),

    # ── Water / refrigerant circuit  (indices 8–12, cloud par7–11) ───────────
    # Tw (par7): DHW temperature in standby/DHW mode; heating water in heat mode
    "Tw":          ( 8,  "°C",    "Hot water / DHW temperature (heat pump outlet or tank)"),
    "Tc":          ( 9,  "°C",    "Heating circuit return temperature (floor/radiator return)"),
    "Tv1":         (10,  "°C",    "EEV temperature sensor 1 (−99 = not fitted)"),
    "Tv2":         (11,  "°C",    "EEV temperature sensor 2 (−99 = not fitted)"),
    "Tr":          (12,  "°C",    "Room temperature"),

    # ── Index 13 / cloud par12 ────────────────────────────────────────────────
    "PWM":         (13,  "%",     "PWM duty cycle (community table index 13)"),

    # ══════════════════════════════════════════════════════════════════════════
    # ALL INDICES BELOW ARE TABLE-INDEX MINUS ONE
    # Community table says e.g. "index 22 = Frequency" but the actual payload
    # slot is 21.  Every entry from here uses the corrected (table − 1) value.
    # ══════════════════════════════════════════════════════════════════════════

    # ── Working mode  (index 2, cloud par1) ────────────────────────────────────
    # par1 is "Unit Current Working Mode" in the cloud API.
    # Confirmed: idx 2 = 1.0 in the original example frame (pump was in DHW mode).
    # par1=0 in standby, 1=DHW, 2=Heating (confirmed live by user).
    # Values: 0=Standby, 1=DHW, 2=Heating, 3=Cooling, 4=DHW+Heating, 5=DHW+Cooling
    "WorkingMode": ( 2,  "",      "Working mode: 0=Standby 1=DHW 2=Heating 3=Cooling 4=DHW+Heating 5=DHW+Cooling (cloud par1)"),

    # ── Compressor & fans  (corrected indices 21–30, cloud par20–29) ──────────
    # par20=0Hz standby / 90Hz heating (confirmed live)
    # par21=200 EEV steps (confirmed)
    # par28/29=fan speeds (0 in standby)
    "Frequency":   (21,  "Hz",    "Compressor frequency"),
    "EEV":         (22,  "steps", "Expansion valve opening in steps"),
    "Fan1":        (29,  "rpm",   "Fan 1 speed"),
    "Fan2":        (30,  "rpm",   "Fan 2 speed"),

    # ── Pressures  (corrected indices 23–24, cloud par22–23) ─────────────────
    "Pd":          (23,  "bar",   "High-side pressure (discharge)"),
    "Ps":          (24,  "bar",   "Low-side pressure (suction)"),

    # ── Temperatures  (corrected indices 25–28, cloud par24–27) ──────────────
    # Ta=14.3°C confirmed ambient (cloud par24, corrected idx 25)
    # Td/Ts/Tp: confirmed names from user
    "Ta":          (25,  "°C",    "Ambient air temperature"),
    "Td":          (26,  "°C",    "Discharge temperature Td"),
    "Ts":          (27,  "°C",    "Suction temperature Ts"),
    "Tp":          (28,  "°C",    "Liquid line temperature Tp"),

    # ── Electrical  (corrected indices 31–32, cloud par30–31) ────────────────
    # par30=0.1A standby / 6.2A heating (confirmed live)
    # par31=240V (confirmed)
    "Current":     (31,  "A",     "Compressor current"),
    "Voltage":     (32,  "V",     "Supply voltage"),

    # ── Water pump  (corrected index 34, cloud par33) ─────────────────────────
    # par33=1.0 = pump running (confirmed via HTML diagram)
    "WaterPump":   (34,  "",      "Water pump state: 1.0 = running, 0.0 = stopped"),

    # ── Heating setpoint  (corrected index 37, cloud par36) ───────────────────
    # par36 = current water target: curve result in heating (22–24 °C seen),
    # 48/58 °C while heating DHW / anti-legionella (history 2026-10-08..11).
    # The fixed no-curve setpoint is setdata idx 37 (par38), a different slot.
    "Setpoint":    (37,  "°C",    "Current water target"),

    # ── Working-time counters  (corrected indices 42–44, cloud par41–43) ──────
    # par43=314 min HWTBH confirmed
    "Time_AH":     (42,  "min",   "AH auxiliary heater working time"),
    "Time_HBH":    (43,  "min",   "HBH backup heater working time"),
    "Time_HWTBH":  (44,  "min",   "HWTBH hot-water backup heater working time"),

    # ── Water pump status bits (Etap 4, named via portal 17.09.2026) ──────────
    # Portal par34/par35 (realtime idx = parN+1), "Pump statue-P1"/"P2".
    # WaterPump above (idx 34, par33/"Pump statue-P0") already existed.
    "WaterPump_P1": (35,  "",      "Water pump status P1 (par34, cloud label 'Pump statue-P1')"),
    "WaterPump_P2": (36,  "",      "Water pump status P2 (par35, cloud label 'Pump statue-P2')"),
}


# ── CRC-16/Modbus ─────────────────────────────────────────────────────────────
def crc16_modbus(data: bytes) -> int:
    """
    CRC-16/Modbus: poly=0x8005, init=0xFFFF, reflect input and output, no final XOR.
    This is the CRC used by the pump protocol (frame bytes after the 2-byte header).
    """
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001  # reflected poly of 0x8005
            else:
                crc >>= 1
    return crc & 0xFFFF


def crc16_ccitt(data: bytes) -> int:
    """Alternative: CRC-16/CCITT (poly=0x1021, init=0xFFFF). Try if Modbus fails."""
    crc = 0xFFFF
    for byte in data:
        crc ^= (byte << 8)
        for _ in range(8):
            if crc & 0x8000:
                crc = (crc << 1) ^ 0x1021
            else:
                crc <<= 1
        crc &= 0xFFFF
    return crc


# Active CRC function
_compute_crc = crc16_modbus


# ── Frame parsing ──────────────────────────────────────────────────────────────
def parse_mn(mn_str: str) -> bytes:
    """
    Parse an MN such as "A1B2C3D4E5F6", "a1:b2:…" or "A1-B2-…" to 6 bytes.
    Raises ValueError on invalid input.
    """
    mn_clean = mn_str.replace(":", "").replace("-", "").replace(" ", "")
    if len(mn_clean) != 12:
        raise ValueError(f"MN must be 12 hex characters (6 bytes), got {len(mn_clean)}")
    return bytes.fromhex(mn_clean)


@dataclass
class HeatPumpFrame:
    target: int
    mn: bytes           # 6-byte unit unique ID
    device_id: int
    command: int
    payload: bytes
    crc_ok: bool        # True if received CRC matched computed CRC


def parse_frame(raw: bytes) -> Optional[HeatPumpFrame]:
    """
    Parse a complete raw frame from the TCP bridge into a HeatPumpFrame.

    Returns None if the frame is malformed (wrong header, too short, etc.).
    Logs a warning if the CRC does not match and returns the frame with
    crc_ok=False; HeikoTCPClient drops such frames.
    """
    # Minimum frame: header(2)+target(1)+MN(6)+devID(1)+len(2)+cmd(1)+crc(2)+end(1) = 16
    if len(raw) < 16:
        _LOGGER.debug("Frame too short: %d bytes", len(raw))
        return None

    # Validate header — accept both directions:
    #   unit → server: AA 55
    #   server → unit: 55 AA (used by cloud when pushing writes / acks / polls)
    if raw[0] == 0xAA and raw[1] == 0x55:
        is_server_to_unit = False
    elif raw[0] == 0x55 and raw[1] == 0xAA:
        is_server_to_unit = True
    else:
        _LOGGER.debug("Bad header: %02X %02X", raw[0], raw[1])
        return None

    # Validate end byte
    if raw[-1] != FRAME_END:
        _LOGGER.debug("Bad end byte: %02X", raw[-1])
        return None

    target    = raw[2]
    mn        = raw[3:9]                         # 6-byte unit ID
    device_id = raw[9]
    # Content length field (LE uint16): = payload_len + 1 (includes command byte)
    content_len = struct.unpack_from('<H', raw, 10)[0]
    command   = raw[12]

    payload_len = content_len - 1  # subtract command byte
    payload_end = 13 + payload_len

    # Validate total frame length: header(13) + payload + crc(2) + end(1)
    expected_total = 13 + payload_len + 2 + 1
    if len(raw) < expected_total:
        _LOGGER.debug(
            "Frame too short for declared payload: got %d, need %d",
            len(raw), expected_total
        )
        return None

    payload    = raw[13:payload_end]
    recv_crc   = struct.unpack_from('<H', raw, payload_end)[0]  # CRC is LE uint16

    # CRC verification, same rule in both directions: CRC-16/Modbus of the bytes
    # after the 2-byte header up to the end of the payload, no XOR offset.
    # (The 0x0903 / 0x04B3 offsets earlier versions applied were an artefact of
    # including the AA 55 header in the CRC range; they depend only on frame length.)
    computed_crc = _compute_crc(raw[2:payload_end]) & 0xFFFF
    crc_ok = (recv_crc == computed_crc)

    if not crc_ok:
        _LOGGER.warning(
            "CRC mismatch: received 0x%04X, computed 0x%04X (xor 0x%04X; "
            "cmd=0x%02X, %s, payload=%d B).",
            recv_crc, computed_crc, recv_crc ^ computed_crc, command,
            "server->unit" if is_server_to_unit else "unit->server",
            len(payload),
        )

    return HeatPumpFrame(
        target=target,
        mn=mn,
        device_id=device_id,
        command=command,
        payload=payload,
        crc_ok=crc_ok,
    )


def extract_float(payload: bytes, param_index: int) -> Optional[float]:
    """
    Extract a single IEEE 754 little-endian float from the payload.

    payload_offset = PAYLOAD_FLOAT_PREFIX + param_index * 4
                   = 2 + param_index * 4

    Empirically confirmed against example frame:
      index 5 (Tuo) → payload[22:26] = 47.88 °C  ✓
      index 6 (Tui) → payload[26:30] = 44.37 °C  ✓
      index 8 (Tw)  → payload[34:38] = 37.03 °C  ✓
    """
    offset = PAYLOAD_FLOAT_PREFIX + param_index * 4
    if offset + 4 > len(payload):
        return None
    value = struct.unpack_from('<f', payload, offset)[0]
    # Sanity-filter NaN / Inf that could appear from corrupt data
    if not (-1e6 < value < 1e6):
        return None
    return float(value)


# Sensors not fitted on every unit report a fixed sentinel instead of a real
# reading (confirmed: -99 °C on Tv1/Tv2 when the EEV temperature sensor for
# that circuit is absent). Filtered out here rather than left as a bogus
# temperature value.
_UNFITTED_SENTINEL_KEYS = {"Tv1", "Tv2"}
_UNFITTED_SENTINEL_VALUE = -99.0


def extract_all_params(payload: bytes) -> dict[str, float]:
    """Extract all known named parameters from a CMD 0x01 payload."""
    result: dict[str, float] = {}
    for name, (index, unit, desc) in PARAM_MAP.items():
        value = extract_float(payload, index)
        if value is None:
            continue
        if name in _UNFITTED_SENTINEL_KEYS and value == _UNFITTED_SENTINEL_VALUE:
            continue
        result[name] = value
    return result


def extract_all_floats(payload: bytes) -> dict[int, float]:
    """
    Extract every float slot present in the payload, indexed by slot number —
    nothing filtered by PARAM_MAP.

    Diagnostic/discovery helper: CMD 0x02 (setdata) frames carry far more slots
    than the ~24 currently named in PARAM_MAP (community table suggests ≥121).
    This walks the payload until a full 4-byte float no longer fits, returning
    every slot regardless of whether it is currently mapped to a named entity.
    Used by diagnostics.py and the coordinator's slot-watcher (Etap 1).
    """
    result: dict[int, float] = {}
    index = 0
    while True:
        offset = PAYLOAD_FLOAT_PREFIX + index * 4
        if offset + 4 > len(payload):
            break
        value = struct.unpack_from('<f', payload, offset)[0]
        if -1e6 < value < 1e6:
            result[index] = float(value)
        index += 1
    return result


# ── Frame building ─────────────────────────────────────────────────────────────

# ── Pump error codes (BLEDY.md §4, §6) ────────────────────────────────────────
# Err1 = word bits 0–31 (slot 0), Err2 = word bits 32–59 (slot 1).
# Index i in this tuple == word bit i. Bits ≥ 60 have no code and are ignored.
ERROR_CODES: tuple[tuple[str, str], ...] = (
    ("P01", "Main line current protection"),
    ("P02", "Compressor phase current protection"),
    ("P03", "IPM module protection"),
    ("P04", "Compressor oil return protection"),
    ("P05", "Compressor shut down due to abnormal high/low pressure"),
    ("P06", "Compressor speed down due to abnormal high pressure"),
    ("P07", "Compressor preheating"),
    ("P08", "Compressor discharge temp. too high protection"),
    ("P09", "Outdoor evaporator coil temp. protection"),
    ("P10", "AC over high/low voltage protection"),
    ("P11", "Compressor shut down due to too high/low outdoor temperature"),
    ("P12", "Compressor speed limit by outdoor Temp."),
    ("P13", "Water flow too small protection (Monoblock)"),
    ("E01", "Master and slave communication failure"),
    ("E02", "Outdoor main control PCB and module communication failure"),
    ("E03", "Compressor phase current failure (open/short circuit)"),
    ("E04", "Compressor phase current overload (over-current)"),
    ("E05", "Compressor driver failure"),
    ("E06", "Module VDC over high/low voltage failure"),
    ("E07", "AC current failure"),
    ("E08", "Outdoor EEPROM failure"),
    ("F01", "Outdoor outdoor temp. sensor failure - Ta"),
    ("F02", "Outdoor evaporator coil temp. sensor failure - Tp"),
    ("F03", "Outdoor gas discharge temp. sensor failure Td"),
    ("F04", "Outdoor gas return temp. sensor failure - Ts"),
    ("F05", "Evaporator pressure sensor failure - Ps"),
    ("F06", "Condenser pressure sensor failure - Pd"),
    ("F07", "Pressure switch failure"),
    ("F08", "Water flow switch failure (Monoblock)"),
    ("F09", "DC fan A failure"),
    ("F10", "DC fan B failure"),
    ("F11", "Evaporating pressure failure"),
    ("F12", "Condensing pressure failure"),
    ("F13", "Room temperature sensor failure - TR"),
    ("F14", "Sanitary hot water temperature sensor failure - TW"),
    ("F15", "Cooling/heating water temperature sensor failure - TC"),
    ("F16", "Water outlet temperature sensor failure - Tuo"),
    ("F17", "Water inlet temperature sensor failure - Tui"),
    ("F18", "Indoor coil temperature sensor failure - Tup"),
    ("F21", "Mixture valve 1 temperature sensor failure - TV1"),
    ("F22", "Mixture valve 2 temperature sensor failure - TV2"),
    ("F25", "Communication failure to indoor controller"),
    ("F27", "Indoor PCB EEPROM failure"),
    ("F28", "Water pump PWM signal feedback failure"),
    ("F29", "Mixing valve 1 failure"),
    ("F30", "Mixing valve 2 failure"),
    ("S01", "Condensor coil temp. too low (in cooling)"),
    ("S02", "Too small water flow rate"),
    ("S03", "Water flow switch failure"),
    ("S04", "Communication failure"),
    ("S05", "Serial port connect error"),
    ("S06", "Cooling water temp. too low (TC)"),
    ("S07", "Water outlet temp. too high (Tuo)"),
    ("S08", "Water Inlet temp. too low (Tui)"),
    ("S09", "Water outlet temp. too low (Tuo)"),
    ("S10", "Not enough water flow"),
    ("S11", "Cooling water outlet temp. too low for 3 times"),
    ("S12", "Floor curing failed"),
    ("S13", "4-way valve failure"),
    ("S14", "3-way valve failure"),
)


def decode_error_words(payload: bytes) -> Optional[tuple[int, int]]:
    """
    Return (err1, err2) as unsigned uint32 values from a CMD 0x01 payload.

    Slots 0/1 hold raw uint32 LE words (BLEDY.md §6a), NOT floats.
    Returns None when the payload is too short to contain both slots.
    """
    if len(payload) < PAYLOAD_FLOAT_PREFIX + 8:
        return None
    err1, err2 = struct.unpack_from('<II', payload, PAYLOAD_FLOAT_PREFIX)
    return err1, err2


def active_error_codes(err1: int, err2: int) -> list[str]:
    """Return active pump error codes in bit order; bits ≥ 60 are ignored."""
    word = (err2 << 32) | err1
    return [code for i, (code, _desc) in enumerate(ERROR_CODES) if word >> i & 1]


def _build_frame(
    target: int,
    mn: bytes,
    device_id: int,
    command: int,
    payload: bytes,
) -> bytes:
    """
    Assemble a server→unit frame ready to send over TCP.

    Layout:
      55 AA | target | MN(6) | devID | content_len(2,LE) | command | payload(n) | CRC(2,LE) | 3A

    Critical details reverse-engineered by MITM'ing the cloud's writes:
      - Header is 55 AA (server → unit direction), NOT the AA 55 used by
        the pump's upstream frames.
      - CRC is plain CRC-16/Modbus over the body bytes EXCLUDING the 2-byte
        header, with NO XOR offset.
      - Prior to this rule being found, every CMD 0x05 write we sent was
        silently discarded by the pump.
    """
    assert len(mn) == 6, "MN must be exactly 6 bytes"

    content_len = len(payload) + 1  # +1 for the command byte

    body_without_header = (
        bytes([target])
        + mn
        + bytes([device_id])
        + struct.pack('<H', content_len)
        + bytes([command])
        + payload
    )

    crc = _compute_crc(body_without_header) & 0xFFFF
    return (
        FRAME_HEADER_SERVER_TO_UNIT
        + body_without_header
        + struct.pack('<H', crc)
        + bytes([FRAME_END])
    )


def build_request_realtime(mn: bytes, target: int = 0x01, device_id: int = 0x01) -> bytes:
    """
    Build CMD 0x06: server requests realtime data from unit.
    The unit should reply immediately with a CMD 0x01 frame.
    Payload is empty (the command itself is the full request).
    """
    return _build_frame(
        target=target,
        mn=mn,
        device_id=device_id,
        command=CMD_REQ_RT,
        payload=b'',
    )


def build_ack_realtime(mn: bytes, target: int = 0x01, device_id: int = 0x01) -> bytes:
    """
    Build CMD 0x03: server acknowledges receipt of realtime data.
    Send this in response to each CMD 0x01 frame from the unit.
    """
    return _build_frame(
        target=target,
        mn=mn,
        device_id=device_id,
        command=CMD_ACK_RT,
        payload=b'',
    )


def build_ack_setparams(mn: bytes, target: int = 0x01, device_id: int = 0x01) -> bytes:
    """
    Build CMD 0x04: server acknowledges receipt of set-parameter data.
    Send this in response to each CMD 0x02 frame from the unit.
    The cloud server always sends this; omitting it may cause the pump to
    distrust the client and ignore subsequent CMD 0x05 write commands.
    """
    return _build_frame(
        target=target,
        mn=mn,
        device_id=device_id,
        command=CMD_ACK_SET,
        payload=b'',
    )


def build_write_param(
    mn: bytes,
    param_index: int,
    value: float,
    target: int = 0x01,
    device_id: int = 0x01,
) -> bytes:
    """
    Build CMD 0x05: server writes a parameter value to the unit.

    Payload format of CMD 0x05:
      - 2-byte parameter index (LE uint16)
      - 4-byte IEEE 754 float value (LE)

    param_index is one of the WRITE_IDX_* constants below. The unit does not
    report a rejected value; it answers an accepted one with a setdata frame.
    """
    payload = struct.pack('<H', param_index) + struct.pack('<f', value)
    return _build_frame(
        target=target,
        mn=mn,
        device_id=device_id,
        command=CMD_WRITE,
        payload=payload,
    )


# ── Verified write indices (confirmed by CMD 0x05 traffic capture) ───────────
# Formula: write_index = cloud_setdata_parN - 1  (consistent with realdata)
#   Power    → index 0  (setdata par1:  1=on, 0=off)
#   Mode     → index 3  (setdata par4:  1=Heating, 2=Cooling, 3=DHW, 4=Auto, 0=Standby)
#   Heating  → index 37 (setdata par38: °C, confirmed ✓)
#   DHW      → index 54 (setdata par55: °C)

WRITE_IDX_POWER              = 0    # 0.0=off, 1.0=on  (confirmed MITM)
WRITE_IDX_MODE               = 3    # 0=standby,1=heating,2=cooling,3=DHW,4=auto
WRITE_IDX_HEATING_STOPS_DT   = 19   # °C ΔT at which heating/cooling stops  (confirmed MITM)
WRITE_IDX_HEATING_RESTARTS_DT= 20   # °C ΔT at which heating/cooling restarts (confirmed MITM)
# Heating curve breakpoints — ambient temps (confirmed MITM)
WRITE_IDX_CURVE_AMB          = [24, 25, 26, 27, 28]   # points 1-5
# Heating curve breakpoints — target water temps (confirmed MITM)
WRITE_IDX_CURVE_WATER        = [29, 30, 31, 32, 33]   # points A-E (1-5)
WRITE_IDX_HEATING            = 37   # °C  (confirmed MITM)
WRITE_IDX_HEATING_CURVE      = 23   # 0.0=off, 1.0=on  (confirmed MITM)
WRITE_IDX_HBH                = 50   # legacy name: really the DHW backup-heater priority vs AH (0=lower, 1=higher; panel 26.09)
WRITE_IDX_DHW                = 54   # °C  (confirmed MITM)
WRITE_IDX_DHW_RESTART_DT     = 55   # °C ΔT at which DHW reheating restarts  (confirmed MITM)
WRITE_IDX_DHW_STORAGE        = 62   # DHW storage: 0.0=off, 1.0=on  (confirmed MITM)
WRITE_IDX_CURVE_PARALLEL     = 120  # Heating curve parallel shift °C  (confirmed MITM)

# Anti-Legionella programme — confirmed by CMD 0x05 MITM capture (setdata idx == write idx)
WRITE_IDX_ANTI_LEG_PROGRAM   = 40   # 0.0=disabled, 1.0=enabled  (confirmed MITM)
WRITE_IDX_ANTI_LEG_SETPOINT  = 41   # °C target temperature (typical 70°C, confirmed MITM)
WRITE_IDX_ANTI_LEG_DURATION  = 42   # minutes to hold setpoint (typical 20 min, confirmed MITM)
WRITE_IDX_ANTI_LEG_FINISH    = 43   # minutes finish-time / cycle timeout (typical 120 min, confirmed MITM)

# Vacation Mode — idx 44, named via portal 2026-09-17 (par45), confirmed by
# read-back cross-validation (74 pairs, 0 mismatches — docs/heiko_register_map.md
# in homeassistant-config). Write CONFIRMED 2026-09-17: real turn_on/turn_off
# via switch.vacation_mode, each followed by a diagnostics dump read-back
# showing Vacation_Mode flip 0→1→0 exactly as written.
WRITE_IDX_VACATION_MODE      = 44   # 0.0=off, 1.0=on  (confirmed by write+read-back test)

# Working mode values (confirmed from traffic capture)
MODE_STANDBY  = 0   # likely — power-off state
MODE_HEATING  = 1   # confirmed ✓
MODE_COOLING  = 2   # logical extension (unconfirmed)
MODE_DHW      = 3   # confirmed ✓
MODE_AUTO     = 4   # confirmed ✓


def build_set_power(mn: bytes, on: bool, **kwargs) -> bytes:
    """
    Turn heat pump on (True) or off (False).
    Write index 0, value 1.0 (on) or 0.0 (off). Confirmed by traffic capture.
    """
    return build_write_param(mn, WRITE_IDX_POWER, 1.0 if on else 0.0, **kwargs)


def build_set_mode(mn: bytes, mode: int, **kwargs) -> bytes:
    """
    Set working mode. Write index 3. Confirmed values:
      0=Standby (likely), 1=Heating, 2=Cooling (likely), 3=DHW, 4=Auto
    Use the MODE_* constants above.
    """
    return build_write_param(mn, WRITE_IDX_MODE, float(mode), **kwargs)


def build_set_setpoint(mn: bytes, setpoint_celsius: float, **kwargs) -> bytes:
    """
    Set heating water circuit setpoint. Write index 37. Confirmed by traffic capture.
    """
    return build_write_param(mn, WRITE_IDX_HEATING, setpoint_celsius, **kwargs)


def build_set_heating_curve(mn: bytes, on: bool, **kwargs) -> bytes:
    """Enable/disable weather-compensated heating curve. Write index 23. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_HEATING_CURVE, 1.0 if on else 0.0, **kwargs)


def build_set_hbh(mn: bytes, on: bool, **kwargs) -> bytes:
    """Legacy alias for slot 50 (write index 50). Confirmed MITM.

    Despite the historical name this is NOT an on/off switch for the backup
    heater: the panel (26.09.2026) labels slot 50 "Priorytet dla dodatkowego
    źródła ciepła w podgrzewaczu c.w.u. przy wspomaganiu c.w.u." — the priority
    of the DHW backup heater (HWTBH) relative to the internal heater AH.
    0.0 = "Niższe dla grzałki wewnętrznej AH" (AH first), 1.0 = "Wyższe" (HWTBH
    first). ``on=True`` writes 0.0 (AH first); kept unchanged so existing
    automations keep working. New code: build_set_backup_priority_dhw()."""
    return build_write_param(mn, WRITE_IDX_HBH, 0.0 if on else 1.0, **kwargs)


def build_set_dhw_storage(mn: bytes, on: bool, **kwargs) -> bytes:
    """Enable/disable DHW storage mode. Write index 62. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_DHW_STORAGE, 1.0 if on else 0.0, **kwargs)


def build_set_dhw_setpoint(mn: bytes, setpoint_celsius: float, **kwargs) -> bytes:
    """
    Set DHW (sanitary hot water) target temperature. Write index 54.
    Confirmed by traffic capture. Typical range 40–60°C.
    """
    return build_write_param(mn, WRITE_IDX_DHW, setpoint_celsius, **kwargs)


def build_set_vacation_mode(mn: bytes, on: bool, **kwargs) -> bytes:
    """
    Enable/disable Vacation Mode. Write index 44 (par45 on the portal).
    Confirmed 2026-09-17 by a real write + diagnostics read-back (0→1→0).
    """
    return build_write_param(mn, WRITE_IDX_VACATION_MODE, 1.0 if on else 0.0, **kwargs)


def build_set_curve_parallel(mn: bytes, shift: float, **kwargs) -> bytes:
    """Heating curve parallel shift. Write index 120. The pump rejects values outside −3 to +3. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_CURVE_PARALLEL, float(shift), **kwargs)


def build_set_heating_stops_dt(mn: bytes, delta: float, **kwargs) -> bytes:
    """Heating/cooling stop ΔT. Write index 19. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_HEATING_STOPS_DT, float(delta), **kwargs)


def build_set_heating_restarts_dt(mn: bytes, delta: float, **kwargs) -> bytes:
    """Heating/cooling restart ΔT. Write index 20. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_HEATING_RESTARTS_DT, float(delta), **kwargs)


def build_set_dhw_restart_dt(mn: bytes, delta: float, **kwargs) -> bytes:
    """DHW restart ΔT. Write index 55. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_DHW_RESTART_DT, float(delta), **kwargs)


def build_set_curve_amb_point(mn: bytes, point: int, value: float, **kwargs) -> bytes:
    """Heating curve ambient temperature breakpoint. point=1..5 → index 24..28. Confirmed MITM."""
    if not 1 <= point <= 5:
        raise ValueError(f"Curve point must be 1–5, got {point}")
    return build_write_param(mn, WRITE_IDX_CURVE_AMB[point - 1], float(value), **kwargs)


def build_set_curve_water_point(mn: bytes, point: int, value: float, **kwargs) -> bytes:
    """Heating curve water temperature breakpoint. point=1..5 → index 29..33. Confirmed MITM."""
    if not 1 <= point <= 5:
        raise ValueError(f"Curve point must be 1–5, got {point}")
    return build_write_param(mn, WRITE_IDX_CURVE_WATER[point - 1], float(value), **kwargs)


def build_set_anti_leg_program(mn: bytes, on: bool, **kwargs) -> bytes:
    """Enable/disable Anti-Legionella programme. Write index 40. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_ANTI_LEG_PROGRAM, 1.0 if on else 0.0, **kwargs)


def build_set_anti_leg_setpoint(mn: bytes, setpoint: float, **kwargs) -> bytes:
    """Set Anti-Legionella target temperature. Write index 41. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_ANTI_LEG_SETPOINT, float(setpoint), **kwargs)


def build_set_anti_leg_duration(mn: bytes, minutes: float, **kwargs) -> bytes:
    """Set Anti-Legionella hold duration in minutes. Write index 42. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_ANTI_LEG_DURATION, float(minutes), **kwargs)


def build_set_anti_leg_finish(mn: bytes, minutes: float, **kwargs) -> bytes:
    """Set Anti-Legionella finish time in minutes. Write index 43. Confirmed MITM."""
    return build_write_param(mn, WRITE_IDX_ANTI_LEG_FINISH, float(minutes), **kwargs)


# Circulation pump P0 (obiegowa) — confirmed 2026-09-23 by a live panel diff
# session (isolated single-field changes on the physical panel, watched on
# the wire via tools/sniff_heatpump.py in the homeassistant-config repo).
# These fields live on an installer-level panel menu not covered by any
# portal export or the official user manual — see
# docs/heiko_register_map.md there for the full session log and method.
WRITE_IDX_CIRC_PUMP_TYPE          = 86   # confirmed panel 0→1→0
WRITE_IDX_CIRC_PUMP_MODE          = 88   # confirmed panel, full cycle 0→2→1→0
WRITE_IDX_CIRC_PUMP_STOP_TIME     = 89   # minutes, confirmed panel 6→7→6
WRITE_IDX_CIRC_PUMP_RUN_TIME      = 90   # minutes, confirmed panel 1→2→1
WRITE_IDX_CIRC_PUMP_SPEED_HEATING = 130  # confirmed panel 1→0→1
WRITE_IDX_CIRC_PUMP_SPEED_DHW     = 132  # confirmed panel 0→1→0

# Max compressor run time at minimum speed ("Max czas pracy sprężarki przy
# minimalnej prędkości obrotowej", panel Settings → 9 Operating modes, page 1/2).
# Slot confirmed 2026-12-09 by a panel change 5→6→5 seen in SETDATA; manufacturer
# range 5–60 min (params.csv ID 12).
WRITE_IDX_LOW_FREQ_RUN_DURATION   = 12   # minutes

CIRC_PUMP_TYPE_VARIABLE   = 0   # Pompa sterowana płynnie
CIRC_PUMP_TYPE_CONSTANT   = 1   # Stałe obroty pompy

# Panel label for value 0 literally repeats the field's own title — a
# firmware localisation bug, not a display/parsing issue on our side.
CIRC_PUMP_MODE_DEFAULT    = 0   # domyślny / tryb przerywany
CIRC_PUMP_MODE_ALWAYS_ON  = 1   # Pompa włączona na stałe — the original goal of this feature
CIRC_PUMP_MODE_COMPRESSOR = 2   # Praca pompy ze sprężarką

CIRC_PUMP_SPEED_HIGH   = 0   # Wysokie obroty
CIRC_PUMP_SPEED_MEDIUM = 1   # Średnie obroty
CIRC_PUMP_SPEED_LOW    = 2   # Niskie obroty — pattern from on-screen order, not individually confirmed


def build_set_circ_pump_type(mn: bytes, value: int, **kwargs) -> bytes:
    """Set circulation pump P0 type. Write index 86. Confirmed panel 2026-09-23.
    Use CIRC_PUMP_TYPE_* constants: 0=variable (PWM-controlled), 1=constant speed."""
    return build_write_param(mn, WRITE_IDX_CIRC_PUMP_TYPE, float(value), **kwargs)


def build_set_circ_pump_mode(mn: bytes, value: int, **kwargs) -> bytes:
    """Set circulation pump P0 operating mode. Write index 88. Confirmed panel
    2026-09-23, full cycle through all 3 values. Use CIRC_PUMP_MODE_* constants:
    0=default/interval, 1=always on, 2=compressor-linked."""
    return build_write_param(mn, WRITE_IDX_CIRC_PUMP_MODE, float(value), **kwargs)


def build_set_circ_pump_stop_time(mn: bytes, minutes: float, **kwargs) -> bytes:
    """Circulation pump P0 interval-mode stop time, minutes. Write index 89.
    Confirmed panel 2026-09-23."""
    return build_write_param(mn, WRITE_IDX_CIRC_PUMP_STOP_TIME, float(minutes), **kwargs)


def build_set_low_freq_run_duration(mn: bytes, minutes: float, **kwargs) -> bytes:
    """Max compressor run time at minimum speed, minutes. Write index 12.
    Slot confirmed on the panel 2026-12-09 (5→6→5)."""
    return build_write_param(mn, WRITE_IDX_LOW_FREQ_RUN_DURATION, float(minutes), **kwargs)


def build_set_circ_pump_run_time(mn: bytes, minutes: float, **kwargs) -> bytes:
    """Circulation pump P0 interval-mode run time, minutes. Write index 90.
    Confirmed panel 2026-09-23."""
    return build_write_param(mn, WRITE_IDX_CIRC_PUMP_RUN_TIME, float(minutes), **kwargs)


def build_set_circ_pump_speed_heating(mn: bytes, value: int, **kwargs) -> bytes:
    """Circulation pump P0 speed in heating mode. Write index 130. Confirmed
    panel 2026-09-23. Use CIRC_PUMP_SPEED_* constants."""
    return build_write_param(mn, WRITE_IDX_CIRC_PUMP_SPEED_HEATING, float(value), **kwargs)


def build_set_circ_pump_speed_dhw(mn: bytes, value: int, **kwargs) -> bytes:
    """Circulation pump P0 speed in DHW mode. Write index 132. Confirmed panel
    2026-09-23. Use CIRC_PUMP_SPEED_* constants."""
    return build_write_param(mn, WRITE_IDX_CIRC_PUMP_SPEED_DHW, float(value), **kwargs)


# Backup heat sources ("Dodatkowe źródła ciepła", panel menu pages 1/2 and 2/2)
# and the reduced setpoint ("Ograniczona nastawa", menu group 5).
# Slot → panel row confirmed 2026-09-26 by isolated single-field changes on
# the physical panel (each produced exactly one changed slot in the setdata
# frame): 47/48/49/51/52 in the afternoon, 77/78 in the morning. Write index ==
# setdata index (same rule as vacation 44, DHW 54, P0 86–90). WRITES CONFIRMED
# 2026-09-26 (16:31–16:35) by real writes from HA on v1.13.0, each read back
# from the pump's own setdata frame and reverted: 78 2→3→2, 77 0→1→0, 47 0→1→0,
# 48 0→1→0, 49 1→0→1, 50 1→0→1 (via the select), 51 100→110→100, 52 20→22→20;
# exactly one slot changed per write, final frame identical to the baseline.
WRITE_IDX_BACKUP_HEATING          = 47   # ☐ additional source when heating (HBH present): 0/1
WRITE_IDX_BACKUP_PRIORITY_HEATING = 48   # priority of HBH vs AH when heating: 0=lower, 1=higher
WRITE_IDX_BACKUP_DHW              = 49   # ☐ additional source when heating DHW (HWTBH present): 0/1
# idx 50 = priority of HWTBH vs AH for DHW → WRITE_IDX_HBH above (legacy name)
WRITE_IDX_BACKUP_ACCUM            = 51   # temperature↔time dependency, panel range 0–600 (portal: 100)
WRITE_IDX_BACKUP_START_DELAY      = 52   # page 2/2 "time to start the additional source", minutes
WRITE_IDX_REDUCED_SETPOINT        = 77   # ☐ "Wartość zadana" (reduced setpoint on): 0/1
WRITE_IDX_REDUCED_DROP            = 78   # °C drop/rise of the target; panel minimum 2 (1 is rejected)

BACKUP_PRIORITY_LOWER  = 0   # "Niższe dla grzałki wewnętrznej AH" (AH first)
BACKUP_PRIORITY_HIGHER = 1   # "Wyższe dla grzałki wewnętrznej AH" (additional source first)


def build_set_backup_heating(mn: bytes, on: bool, **kwargs) -> bytes:
    """Additional heat source present when heating (HBH). Write index 47."""
    return build_write_param(mn, WRITE_IDX_BACKUP_HEATING, 1.0 if on else 0.0, **kwargs)


def build_set_backup_priority_heating(mn: bytes, value: int, **kwargs) -> bytes:
    """Priority of the additional source vs AH when heating. Write index 48.
    Use BACKUP_PRIORITY_* constants."""
    return build_write_param(mn, WRITE_IDX_BACKUP_PRIORITY_HEATING, float(value), **kwargs)


def build_set_backup_dhw(mn: bytes, on: bool, **kwargs) -> bytes:
    """Additional heat source present when heating DHW (HWTBH). Write index 49."""
    return build_write_param(mn, WRITE_IDX_BACKUP_DHW, 1.0 if on else 0.0, **kwargs)


def build_set_backup_priority_dhw(mn: bytes, value: int, **kwargs) -> bytes:
    """Priority of the DHW additional source vs AH. Write index 50 (same slot as
    the legacy build_set_hbh, but with the value written directly).
    Use BACKUP_PRIORITY_* constants."""
    return build_write_param(mn, WRITE_IDX_HBH, float(value), **kwargs)


def build_set_backup_accum(mn: bytes, value: float, **kwargs) -> bytes:
    """Dependency between target temperature and additional-source start time
    (menu 9.5). Write index 51, panel range 0–600."""
    return build_write_param(mn, WRITE_IDX_BACKUP_ACCUM, float(value), **kwargs)


def build_set_backup_start_delay(mn: bytes, minutes: float, **kwargs) -> bytes:
    """Time until the additional source (heater, boiler) is started, minutes.
    Write index 52 (panel page 2/2, first row)."""
    return build_write_param(mn, WRITE_IDX_BACKUP_START_DELAY, float(minutes), **kwargs)


def build_set_reduced_setpoint(mn: bytes, on: bool, **kwargs) -> bytes:
    """Reduced setpoint on/off (menu 5.1, checkbox "Wartość zadana"). Write index 77."""
    return build_write_param(mn, WRITE_IDX_REDUCED_SETPOINT, 1.0 if on else 0.0, **kwargs)


def build_set_reduced_drop(mn: bytes, celsius: float, **kwargs) -> bytes:
    """Reduced setpoint temperature drop/rise, °C (menu 5.2). Write index 78.
    The panel rejects values below 2."""
    return build_write_param(mn, WRITE_IDX_REDUCED_DROP, float(celsius), **kwargs)


# ── Frame stream parser ────────────────────────────────────────────────────────
class FrameBuffer:
    """
    Accumulates raw TCP bytes and yields complete frames.

    The USR-W600 transparent bridge may split or merge TCP segments arbitrarily,
    so we must buffer bytes and search for complete frames by header + length.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        """
        Feed new bytes into the buffer.
        Returns a list of complete raw frame bytes (may be empty).
        """
        self._buf.extend(data)
        return self._extract_frames()

    def _extract_frames(self) -> list[bytes]:
        frames: list[bytes] = []
        while (frame := self._try_extract_one()) is not None:
            frames.append(frame)
        return frames

    def _try_extract_one(self) -> Optional[bytes]:
        buf = self._buf

        while True:
            # Scan for earliest valid header (AA 55 = unit→server, 55 AA = server→unit).
            candidates = [i for i in (buf.find(b'\xAA\x55'), buf.find(b'\x55\xAA')) if i >= 0]
            if not candidates:
                # No header found; cap buffer to 8 KiB to bound growth on garbage input
                if len(buf) > 8192:
                    del buf[:-1]
                return None
            del buf[:min(candidates)]  # discard garbage before the header

            # Need at least 13 bytes to read content_len
            if len(buf) < 13:
                return None

            # content_len (LE uint16) counts the command byte plus the payload
            content_len = struct.unpack_from('<H', buf, 10)[0]
            if 1 <= content_len <= MAX_CONTENT_LEN:
                # header(2)+target(1)+MN(6)+devID(1)+len(2) + content + crc(2)+end(1)
                total = 12 + content_len + 3
                if len(buf) < total:
                    return None  # not enough data yet
                if buf[total - 1] == FRAME_END:
                    candidate = bytes(buf[:total])
                    del buf[:total]
                    return candidate

            # Not a valid frame at this position; skip one byte and look further
            del buf[0]
