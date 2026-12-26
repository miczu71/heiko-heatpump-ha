"""Entities, coordinator, config flow and services in a real Home Assistant core.

Needs tests/requirements.txt; skipped by conftest.py when it is not installed.
"""

from datetime import timedelta
import struct
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
import voluptuous as vol

from custom_components.heiko_heatpump.const import DOMAIN
from custom_components.heiko_heatpump.protocol import CMD_WRITE, HeatPumpFrame

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]

MN = "A1B2C3D4E5F6"
CLIENT = "custom_components.heiko_heatpump.coordinator.HeikoTCPClient"

POWER, MODE, DHW_RESTART, HC_PARALLEL, DHW_SETPOINT = 0, 3, 53, 120, 54
SETDATA = {POWER: 1, MODE: 4, DHW_SETPOINT: 49}


class FakeClient:
    """Stands in for HeikoTCPClient; the test decides what arrives."""

    def __init__(self, host, port, on_frame, on_connection_change):
        self._on_frame = on_frame
        self._on_connection_change = on_connection_change
        self.connected = True
        self.crc_errors = 0
        self.start = AsyncMock()
        self.stop = AsyncMock()
        self.send_ok = True
        self.sent = []
        self.setdata = dict(SETDATA)

    async def send(self, frame):
        if not (self.connected and self.send_ok):
            return False
        self.sent.append(frame)
        return True

    @property
    def writes(self):
        return [struct.unpack_from("<Hf", f, 13) for f in self.sent if f[12] == CMD_WRITE]

    async def set_connected(self, connected):
        self.connected = connected
        await self._on_connection_change(connected)

    async def _frame(self, command, values, count):
        floats = [float(values.get(i, 0)) for i in range(count)]
        payload = b"\x00\x00" + struct.pack(f"<{count}f", *floats)
        await self._on_frame(HeatPumpFrame(1, bytes.fromhex(MN), 1, command, payload, True))

    async def push_setdata(self, **_):
        await self._frame(0x02, self.setdata, 138)

    async def push_realtime(self, **values):
        await self._frame(0x01, {int(k[1:]): v for k, v in values.items()}, 45)


@pytest.fixture
async def entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MN,
        data={"host": "192.0.2.1", "port": 8899, "mn": MN, "flow_rate_lps": 0.29},
    )
    entry.add_to_hass(hass)
    with patch(CLIENT, FakeClient):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry
        if entry.state.recoverable:
            await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def pump(hass, entry):
    client = hass.data[DOMAIN][entry.entry_id]._client
    await client.push_realtime()
    await client.push_setdata()
    await hass.async_block_till_done()
    return client


def eid(hass, platform, key):
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{MN}_{key}")
    assert entity_id, key
    return entity_id


def state(hass, platform, key):
    return hass.states.get(eid(hass, platform, key))


async def advance(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def call(hass, platform, service, key, **data):
    await hass.services.async_call(
        platform, service, {"entity_id": eid(hass, platform, key), **data}, blocking=True)
    await hass.async_block_till_done()


WRITES = [
    ("number", "set_value", {"value": 2}, "curve_parallel", "2", "0"),
    ("select", "select_option", {"option": "DHW"}, "mode_select", "DHW", "Auto"),
    ("switch", "turn_off", {}, "power_switch", "off", "on"),
]


# ── Writes ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("platform", "service", "data", "key", "new", "old"), WRITES)
async def test_failed_send_raises_and_reverts(hass, pump, platform, service, data, key, new, old):
    pump.send_ok = False
    with pytest.raises(HomeAssistantError):
        await call(hass, platform, service, key, **data)
    assert state(hass, platform, key).state == old


@pytest.mark.parametrize(("service", "data"), [
    ("set_temperature", {"temperature": 50}),
    ("set_operation_mode", {"operation_mode": "DHW"}),
])
async def test_water_heater_failed_send_raises(hass, pump, service, data):
    pump.send_ok = False
    entity_id = hass.states.async_entity_ids("water_heater")[0]
    with pytest.raises(HomeAssistantError, match="(?i)send|write|pump"):
        await hass.services.async_call(
            "water_heater", service, {"entity_id": entity_id, **data}, blocking=True)


@pytest.mark.parametrize(("platform", "service", "data", "key", "new", "old"), WRITES)
async def test_written_value_survives_frames_with_the_old_one(
    hass, pump, platform, service, data, key, new, old
):
    await call(hass, platform, service, key, **data)
    assert state(hass, platform, key).state == new
    await pump.push_realtime(_5=30)  # Tuo
    await pump.push_setdata()
    await hass.async_block_till_done()
    assert state(hass, platform, key).state == new


@pytest.mark.parametrize(("platform", "service", "data", "key", "new", "old"), WRITES)
async def test_unconfirmed_write_returns_to_the_pump_value(
    hass, pump, freezer, caplog, platform, service, data, key, new, old
):
    await call(hass, platform, service, key, **data)
    await advance(hass, freezer, 80)
    assert state(hass, platform, key).state == new
    await advance(hass, freezer, 11)
    assert state(hass, platform, key).state == old
    assert caplog.text.count("did not confirm") == 1


async def test_confirmed_write_does_not_time_out(hass, pump, freezer, caplog):
    await call(hass, "number", "set_value", "curve_parallel", value=2)
    pump.setdata[HC_PARALLEL] = 2
    await pump.push_setdata()
    pump.setdata[HC_PARALLEL] = 1  # changed on the panel afterwards
    await pump.push_setdata()
    await hass.async_block_till_done()
    assert state(hass, "number", "curve_parallel").state == "1"
    await advance(hass, freezer, 100)
    assert "did not confirm" not in caplog.text


async def test_writing_the_current_value_does_not_warn(hass, pump, freezer, caplog):
    await call(hass, "number", "set_value", "curve_parallel", value=0)
    await advance(hass, freezer, 91)
    assert "did not confirm" not in caplog.text
    assert state(hass, "number", "curve_parallel").state == "0"


async def test_reversed_write_is_not_confirmed_by_an_older_reading(hass, pump):
    await call(hass, "number", "set_value", "curve_parallel", value=2)
    await call(hass, "number", "set_value", "curve_parallel", value=0)
    await pump.push_realtime(_5=30)
    pump.setdata[HC_PARALLEL] = 2  # answer to the first write
    await pump.push_setdata()
    await hass.async_block_till_done()
    assert state(hass, "number", "curve_parallel").state == "0"


async def test_second_write_restarts_the_timeout(hass, pump, freezer):
    await call(hass, "number", "set_value", "curve_parallel", value=2)
    await advance(hass, freezer, 60)
    await call(hass, "number", "set_value", "curve_parallel", value=3)
    await advance(hass, freezer, 60)
    assert state(hass, "number", "curve_parallel").state == "3"


async def test_unload_with_a_pending_write(hass, entry, pump):
    """The timer must be cancelled; the hass fixture fails on a leftover one."""
    await call(hass, "number", "set_value", "curve_parallel", value=2)
    assert await hass.config_entries.async_unload(entry.entry_id)


# ── Mode ──────────────────────────────────────────────────────────────────────

async def test_powered_off_is_standby(hass, pump):
    pump.setdata[POWER] = 0
    await pump.push_setdata()
    await hass.async_block_till_done()
    assert state(hass, "select", "mode_select").state == "Standby"
    assert state(hass, "water_heater", "dhw_water_heater").state == "Standby"


@pytest.mark.parametrize(("platform", "service", "key", "field"), [
    ("select", "select_option", "mode_select", "option"),
    ("water_heater", "set_operation_mode", "dhw_water_heater", "operation_mode"),
])
async def test_mode_writes(hass, pump, platform, service, key, field):
    await call(hass, platform, service, key, **{field: "Standby"})
    assert pump.writes == [(POWER, 0.0)]
    pump.sent.clear()
    await call(hass, platform, service, key, **{field: "Heating"})
    assert pump.writes == [(POWER, 1.0), (MODE, 1.0)]


async def test_heating_setpoint_needs_setdata(hass, entry):
    client = hass.data[DOMAIN][entry.entry_id]._client
    await client.push_realtime()
    await hass.async_block_till_done()
    assert state(hass, "number", "heating_setpoint").state == "unavailable"
    await client.push_setdata()
    await hass.async_block_till_done()
    assert state(hass, "number", "heating_setpoint").state != "unavailable"


# ── Availability ──────────────────────────────────────────────────────────────

def issue(hass):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"pump_not_responding_{MN.lower()}")


async def test_short_disconnect_keeps_values(hass, pump, freezer):
    await pump.set_connected(False)
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor", "connection").state == "off"
    await advance(hass, freezer, 61)
    await advance(hass, freezer, 61)
    assert state(hass, "number", "dhw_setpoint").state == "49"
    assert issue(hass) is None


@pytest.mark.parametrize("connected", [True, False])
async def test_long_silence_makes_entities_unavailable(hass, pump, freezer, connected):
    await pump.set_connected(connected)
    for _ in range(6):
        await advance(hass, freezer, 61)
    assert state(hass, "number", "dhw_setpoint").state == "unavailable"
    assert state(hass, "binary_sensor", "connection").state == ("on" if connected else "off")
    assert state(hass, "sensor", "last_seen").state != "unavailable"
    assert issue(hass) is not None

    # A bare reconnect brings no data
    await pump.set_connected(True)
    await hass.async_block_till_done()
    assert state(hass, "number", "dhw_setpoint").state == "unavailable"

    # Settings alone do not either: the measurements would still be old
    pump.setdata[HC_PARALLEL] = 1
    await pump.push_setdata()
    await hass.async_block_till_done()
    assert state(hass, "number", "dhw_setpoint").state == "unavailable"
    assert issue(hass) is not None

    # An identical realtime frame does
    await pump.push_realtime()
    await hass.async_block_till_done()
    assert state(hass, "number", "dhw_setpoint").state == "49"
    assert issue(hass) is None


async def test_first_frame_clears_an_issue_left_over_from_a_previous_run(hass, entry, pump):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator._create_not_responding_issue(timedelta(minutes=6))
    coordinator._issue_active = coordinator._issue_checked = False  # as after a restart
    await pump.push_realtime()
    assert issue(hass) is None


async def test_issue_without_any_frame(hass, entry, freezer):
    for _ in range(6):
        await advance(hass, freezer, 61)
    assert issue(hass) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert issue(hass) is None


async def test_service_fails_when_the_pump_is_silent(hass, pump, freezer):
    for _ in range(6):
        await advance(hass, freezer, 61)
    with pytest.raises(HomeAssistantError, match="not responding"):
        await hass.services.async_call(DOMAIN, "set_mode", {"mode": "dhw"}, blocking=True)
    assert pump.writes == []


async def test_silent_pump_is_still_polled(hass, pump, freezer):
    pump.sent.clear()
    for _ in range(7):
        await advance(hass, freezer, 61)
    assert len(pump.sent) >= 6


# ── Anti-legionella ───────────────────────────────────────────────────────────

@pytest.mark.parametrize(("program", "mode", "target", "expected"), [
    (1, 1, 49, "off"), (1, 1, 65, "on"), (0, 1, 65, "off"), (1, 2, 65, "off")])
async def test_anti_legionella_running(hass, pump, program, mode, target, expected):
    data = hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))]
    data.async_set_updated_data({
        "Anti_Leg_Program": program, "WorkingMode": mode, "DHW_Setpoint": 49.0, "Setpoint": target})
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor", "anti_leg_running").state == expected


# ── Services and config flow ──────────────────────────────────────────────────

@pytest.mark.parametrize(("service", "data"), [
    ("set_curve_parallel", {"shift": -4}),
    ("set_curve_water_temp", {"point": 1, "temperature": 19}),
    ("set_anti_leg_setpoint", {"temperature": 50}),
])
async def test_service_rejects_out_of_range(hass, pump, service, data):
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
    assert pump.writes == []


@pytest.mark.parametrize("mn", ["a1-b2-c3-d4-e5-f6", "A1:B2:C3:D4:E5:F6", "a1 b2 c3 d4 e5 f6",
                                "A1B2C3\tD4E5F6", MN])
async def test_flow_normalises_mn(hass, mn):
    base = "custom_components.heiko_heatpump"
    with (patch(f"{base}.config_flow._test_connection", return_value=True),
          patch(f"{base}.async_setup_entry", return_value=True)):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER},
            data={"host": "192.0.2.1", "port": 8899, "mn": mn, "flow_rate_lps": 0.29})
        await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert result["data"]["mn"] == MN


async def test_flow_rejects_bad_mn(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER},
        data={"host": "192.0.2.1", "port": 8899, "mn": "A1-B2", "flow_rate_lps": 0.29})
    assert result["errors"] == {"mn": "invalid_mn"}


async def test_options_flow_opens_and_saves(hass, entry, pump):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "host": "192.0.2.1", "port": 8899, "mn": "a1-b2-c3-d4-e5-f6",
        "flow_rate_lps": 0.3, "debug_slot_logging": False})
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.data["mn"] == MN


async def test_options_flow_keeps_the_stored_mn_spelling(hass):
    """Entries stored with spaces worked before; their unique IDs must not change."""
    entry = MockConfigEntry(domain=DOMAIN, data={
        "host": "192.0.2.1", "port": 8899, "mn": "A1 B2 C3 D4 E5 F6"})
    entry.add_to_hass(hass)
    with patch(CLIENT, FakeClient):
        assert await hass.config_entries.async_setup(entry.entry_id)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(result["flow_id"], {
            "host": "192.0.2.1", "port": 8899, "mn": MN,
            "flow_rate_lps": 0.3, "debug_slot_logging": False})
        await hass.async_block_till_done()
        assert entry.data["mn"] == "A1 B2 C3 D4 E5 F6"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_old_entry_with_dashes_starts(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={
        "host": "192.0.2.1", "port": 8899, "mn": "A1-B2-C3-D4-E5-F6"})
    entry.add_to_hass(hass)
    with patch(CLIENT, FakeClient):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(entry.entry_id)
