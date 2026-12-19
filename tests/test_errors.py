"""Tests for pump error-word decoding (Err1/Err2 in CMD 0x01 realtime frames).

Source of truth: BLEDY.md §4 (bit → code), §6 (decoding), §6a (slots 0/1, uint32 LE).
"""

import os
import struct
import sys
import types

_ROOT = os.path.join(os.path.dirname(__file__), "..")
_TESTS = os.path.dirname(__file__)
sys.path.insert(0, _TESTS)

for _name, _path in (
    ("custom_components", os.path.join(_ROOT, "custom_components")),
    ("custom_components.heiko_heatpump", os.path.join(_ROOT, "custom_components", "heiko_heatpump")),
):
    if _name not in sys.modules:
        _pkg = types.ModuleType(_name)
        _pkg.__path__ = [_path]
        sys.modules[_name] = _pkg

from custom_components.heiko_heatpump.protocol import (  # noqa: E402
    ERROR_CODES,
    active_error_codes,
    decode_error_words,
)
from test_protocol import EXAMPLE_PAYLOAD  # noqa: E402

EXPECTED_ORDER = (
    [f"P{n:02d}" for n in range(1, 14)]
    + [f"E{n:02d}" for n in range(1, 9)]
    + [f"F{n:02d}" for n in range(1, 13)]
    + [f"F{n:02d}" for n in range(13, 19)]
    + ["F21", "F22", "F25", "F27", "F28", "F29", "F30"]
    + [f"S{n:02d}" for n in range(1, 15)]
)


def _payload(err1: int, err2: int) -> bytes:
    """Build a CMD 0x01-like payload: 2-byte prefix, Err1 slot 0, Err2 slot 1, padding."""
    return b"\x00\x00" + struct.pack("<II", err1, err2) + b"\x00" * 8


def test_error_codes_has_60_unique_entries():
    codes = [code for code, _ in ERROR_CODES]
    assert len(ERROR_CODES) == 60
    assert len(set(codes)) == 60


def test_error_codes_order_matches_bit_index():
    assert [code for code, _ in ERROR_CODES] == EXPECTED_ORDER


def test_error_codes_have_english_descriptions():
    for code, desc in ERROR_CODES:
        assert isinstance(desc, str) and desc.strip(), code
    descs = dict(ERROR_CODES)
    assert descs["P01"] == "Main line current protection"
    assert descs["S05"] == "Serial port connect error"
    assert descs["S14"] == "3-way valve failure"


def test_decode_example_payload_has_no_errors():
    assert decode_error_words(EXAMPLE_PAYLOAD) == (0, 0)
    assert active_error_codes(*decode_error_words(EXAMPLE_PAYLOAD)) == []


def test_decode_short_payload_returns_none():
    assert decode_error_words(b"\x00" * 9) is None
    assert decode_error_words(b"") is None


def test_decode_reads_uint32_little_endian_slots():
    assert decode_error_words(_payload(0x00000001, 0x00000000)) == (1, 0)
    assert decode_error_words(_payload(0x80000000, 0x08000000)) == (0x80000000, 0x08000000)


def test_single_error_p01_from_err1():
    assert active_error_codes(0x00000001, 0) == ["P01"]


def test_single_error_f12_from_err2_bit0():
    assert active_error_codes(0, 0x00000001) == ["F12"]


def test_single_error_s05_from_err2_bit18():
    assert active_error_codes(0, 1 << 18) == ["S05"]


def test_multiple_errors_p01_and_f16_in_bit_order():
    # P01 = Err1 bit 0; F16 = Err2 bit 4 (element 36)
    assert active_error_codes(0x00000001, 1 << 4) == ["P01", "F16"]


def test_error_codes_end_to_end_from_payload():
    err1, err2 = decode_error_words(_payload(0x00000001, 1 << 4))
    assert active_error_codes(err1, err2) == ["P01", "F16"]


def test_bits_at_or_above_60_are_ignored():
    # Err2 bits 28..31 correspond to word bits 60..63 — no code exists there.
    assert active_error_codes(0, 0xF0000000) == []
    assert active_error_codes(0, 0xFFFFFFFF) == [code for code, _ in ERROR_CODES][32:]
