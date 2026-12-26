"""
Async TCP client for the USR-W600 WiFi-to-RS-485 bridge.

The USR-W600 acts as a TCP server on 192.168.1.100:8899.
Any client connecting to it gets a transparent byte pipe to the RS-485 bus.
The heat pump sends CMD 0x01 frames approximately every 30 seconds unprompted;
we can also poll by sending CMD 0x06.

Reconnection uses truncated exponential backoff (1 s → 2 s → 4 s → … → 60 s).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from .protocol import FrameBuffer, HeatPumpFrame, parse_frame

_LOGGER = logging.getLogger(__name__)

# Reconnect backoff parameters
_BACKOFF_INITIAL = 1.0    # seconds
_BACKOFF_FACTOR  = 2.0
_BACKOFF_MAX     = 60.0   # cap at 1 minute

_SEND_TIMEOUT  = 10.0
_CLOSE_TIMEOUT = 5.0


class HeikoTCPClient:
    """
    Async TCP client that connects to the USR-W600 bridge, receives frames,
    and exposes a send() method for writing frames back.

    Usage:
        client = HeikoTCPClient("192.168.1.100", 8899, on_frame_callback)
        await client.start()
        ...
        await client.stop()
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_frame: Callable[[HeatPumpFrame], Coroutine[Any, Any, None]],
        on_connection_change: Callable[[bool], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self._host      = host
        self._port      = port
        self._on_frame  = on_frame
        self._on_connection_change = on_connection_change
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._stopping  = False
        self._connected = False
        self._buffer    = FrameBuffer()
        self._crc_errors = 0
        self._outage_logged = False
        self._backoff = _BACKOFF_INITIAL

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def crc_errors(self) -> int:
        """Number of frames dropped because of a wrong CRC."""
        return self._crc_errors

    async def start(self) -> None:
        """Start the background connection loop."""
        self._stopping = False
        self._task = asyncio.create_task(self._connection_loop())

    async def stop(self) -> None:
        """Gracefully stop the client."""
        self._stopping = True
        if self._writer:
            try:
                self._writer.close()
                await asyncio.wait_for(self._writer.wait_closed(), _CLOSE_TIMEOUT)
            except Exception:
                pass
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def send(self, frame_bytes: bytes) -> bool:
        """
        Send raw frame bytes to the heat pump.
        Returns True on success, False if not connected.
        """
        writer = self._writer
        if not self._connected or writer is None or writer.is_closing():
            _LOGGER.warning("Cannot send: not connected to %s:%d", self._host, self._port)
            return False
        try:
            writer.write(frame_bytes)
            await asyncio.wait_for(writer.drain(), _SEND_TIMEOUT)
            return True
        except (OSError, TimeoutError) as exc:
            self._log_outage("Send failed: %r", exc)
            # Ends the receive loop, which reports the disconnect and reconnects.
            writer.transport.abort()
            return False

    # ── Internal ──────────────────────────────────────────────────────────────

    def _log_outage(self, msg: str, *args: Any) -> None:
        """Warn once per outage; repeats go to debug until a valid frame arrives."""
        _LOGGER.log(logging.DEBUG if self._outage_logged else logging.WARNING, msg, *args)
        self._outage_logged = True

    async def _connection_loop(self) -> None:
        """
        Outer loop: attempts to connect, runs receive loop, reconnects on failure.
        Uses truncated exponential backoff.
        """
        self._backoff = _BACKOFF_INITIAL

        while not self._stopping:
            try:
                _LOGGER.info("Connecting to %s:%d …", self._host, self._port)
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self._host, self._port),
                    timeout=10.0,
                )
                self._writer    = writer
                self._connected = True
                self._buffer    = FrameBuffer()  # reset buffer on new connection
                _LOGGER.info("Connected to %s:%d", self._host, self._port)
                if self._on_connection_change:
                    try:
                        await self._on_connection_change(True)
                    except Exception:
                        _LOGGER.exception("Error in connection callback")

                await self._receive_loop(reader)

            except asyncio.CancelledError:
                break
            except (OSError, asyncio.TimeoutError) as exc:
                self._log_outage(
                    "Connection to %s:%d failed: %r. Retrying in %.0f s …",
                    self._host, self._port, exc, self._backoff,
                )
            except Exception as exc:
                _LOGGER.exception("Unexpected error in connection loop: %s", exc)
            finally:
                was_connected = self._connected
                self._connected = False
                if was_connected and self._on_connection_change:
                    try:
                        await self._on_connection_change(False)
                    except Exception:
                        _LOGGER.exception("Error in connection callback")
                if self._writer:
                    try:
                        self._writer.close()
                    except Exception:
                        pass
                    self._writer = None

            if not self._stopping:
                await asyncio.sleep(self._backoff)
                self._backoff = min(self._backoff * _BACKOFF_FACTOR, _BACKOFF_MAX)

    async def _receive_loop(self, reader: asyncio.StreamReader) -> None:
        """
        Inner loop: reads bytes from the TCP stream, extracts complete frames,
        and dispatches them to the on_frame callback.
        """
        while not self._stopping:
            try:
                # Read in 512-byte chunks; the bridge may deliver partial frames
                data = await asyncio.wait_for(reader.read(512), timeout=90.0)
            except asyncio.TimeoutError:
                # No data for 90 s — heat pump sends every 30 s so this is abnormal
                self._log_outage("No data received for 90 s, reconnecting …")
                return  # triggers reconnect in outer loop
            except Exception as exc:
                self._log_outage("Read error: %r", exc)
                return

            if not data:
                self._log_outage("TCP connection closed by remote end, reconnecting …")
                return

            # Feed bytes into the framing buffer and get complete frames
            raw_frames = self._buffer.feed(data)

            for raw in raw_frames:
                frame = parse_frame(raw)
                if frame is not None and not frame.crc_ok:
                    self._crc_errors += 1
                    self._log_outage("Dropped a frame with a wrong CRC (cmd=0x%02X)", frame.command)
                elif frame is not None:
                    self._outage_logged = False
                    # Not on connect: the bridge may accept and close at once.
                    self._backoff = _BACKOFF_INITIAL
                    try:
                        await self._on_frame(frame)
                    except Exception as exc:
                        _LOGGER.exception("Error in frame callback: %s", exc)
                else:
                    _LOGGER.debug("Discarded malformed frame (%d bytes)", len(raw))
