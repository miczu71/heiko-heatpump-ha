"""HeikoTCPClient against a local TCP server."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.heiko_heatpump import tcp_client
from custom_components.heiko_heatpump.protocol import build_request_realtime
from custom_components.heiko_heatpump.tcp_client import HeikoTCPClient

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("socket_enabled")]

GOOD = build_request_realtime(bytes.fromhex("A1B2C3D4E5F6"))
BAD = GOOD[:-3] + bytes([GOOD[-3] ^ 0xFF]) + GOOD[-2:]


async def wait_for(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
async def bridge():
    writers = []
    server = await asyncio.start_server(lambda r, w: writers.append(w), "127.0.0.1", 0)
    frames, changes = [], []

    async def on_frame(frame):
        frames.append(frame)

    async def on_change(connected):
        changes.append(connected)

    client = HeikoTCPClient("127.0.0.1", server.sockets[0].getsockname()[1], on_frame, on_change)
    client.server, client.writers, client.frames, client.changes = server, writers, frames, changes
    with patch.object(tcp_client, "_BACKOFF_INITIAL", 0.01), patch.object(tcp_client, "_BACKOFF_MAX", 0.05):
        await client.start()
        await wait_for(lambda: writers)
        yield client
        await client.stop()
    for writer in writers:
        writer.close()
    server.close()


async def test_bad_crc_is_dropped_and_counted(bridge):
    bridge.writers[0].write(BAD + GOOD)
    await wait_for(lambda: bridge.frames)
    assert len(bridge.frames) == 1 and bridge.frames[0].crc_ok
    assert bridge.crc_errors == 1


@pytest.mark.parametrize("error", [OSError("boom"), TimeoutError()])
async def test_send_error_reports_disconnect_and_reconnects(bridge, error):
    with patch.object(bridge._writer, "drain", AsyncMock(side_effect=error)):
        assert await bridge.send(GOOD) is False
    await wait_for(lambda: len(bridge.writers) == 2 and bridge.connected)
    assert bridge.changes == [True, False, True]


async def test_send_does_not_wait_forever(bridge):
    with (patch.object(bridge._writer, "drain", lambda: asyncio.sleep(60)),
          patch.object(tcp_client, "_SEND_TIMEOUT", 0.01)):
        assert await asyncio.wait_for(bridge.send(GOOD), 1) is False


async def test_one_warning_per_outage(bridge, caplog):
    with patch.object(tcp_client.asyncio, "open_connection", side_effect=OSError("down")) as connect:
        bridge.writers[0].close()
        await wait_for(lambda: connect.call_count >= 4)
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1

    # A valid frame ends the outage, so the next one is reported again
    await wait_for(lambda: len(bridge.writers) == 2)
    bridge.writers[1].write(GOOD)
    await wait_for(lambda: bridge.frames)
    with patch.object(tcp_client.asyncio, "open_connection", side_effect=OSError("down")) as connect:
        bridge.writers[1].close()
        await wait_for(lambda: connect.call_count >= 2)
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 2


async def test_bridge_that_closes_at_once_is_retried_with_backoff(bridge, caplog):
    with patch.object(tcp_client.asyncio, "open_connection", side_effect=OSError("down")):
        bridge.writers[0].close()
        await wait_for(lambda: bridge._backoff == 0.05)
    await wait_for(lambda: len(bridge.writers) == 2)
    assert bridge._backoff == 0.05
    bridge.writers[1].write(GOOD)
    await wait_for(lambda: bridge.frames)
    assert bridge._backoff == 0.01


async def test_persistent_crc_errors_warn_once(bridge, caplog):
    bridge.writers[0].write(BAD * 3)
    await wait_for(lambda: bridge.crc_errors == 3)
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


async def test_stop_does_not_hang_on_wait_closed():
    client = HeikoTCPClient("127.0.0.1", 1, AsyncMock())
    client._writer = MagicMock(wait_closed=lambda: asyncio.sleep(60))
    with patch.object(tcp_client, "_CLOSE_TIMEOUT", 0.01):
        await asyncio.wait_for(client.stop(), 1)
