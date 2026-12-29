from contextlib import contextmanager
import mmap
import struct
import sys
from uuid import uuid4

import pytest

from ecoflow_monitor.adapters import rtss


_OSD_OFFSET = 96
_OSD_STRIDE = 299520
_SLOT_COUNT = 4
_FRAME_OFFSET = 32
_BUSY_OFFSET = 36
_OWNER_OFFSET = 256
_TEXT_OFFSET = 512
_TEXT_SIZE = 4096


def _section() -> bytearray:
    app_offset = _OSD_OFFSET + _OSD_STRIDE * _SLOT_COUNT
    data = bytearray(app_offset + 32)
    struct.pack_into(
        "<10I", data, 0, 0x52545353, 0x00020015, 16, app_offset, 2,
        _OSD_STRIDE, _OSD_OFFSET, _SLOT_COUNT, 41, 0,
    )
    data[app_offset:] = b"A" * 32
    return data


def _slot_range(index: int) -> slice:
    start = _OSD_OFFSET + index * _OSD_STRIDE
    return slice(start, start + _OSD_STRIDE)


def _seed_owner(data: bytearray, index: int, owner: bytes) -> None:
    start = _slot_range(index).start + _OWNER_OFFSET
    data[start:start + len(owner)] = owner


def _frame(data) -> int:
    return struct.unpack_from("<I", data, _FRAME_OFFSET)[0]


class _SyntheticAtomics:
    def __init__(self, data: memoryview):
        self.data = data

    def fetch_or_u32(self, offset: int, operand: int) -> int:
        previous = struct.unpack_from("<I", self.data, offset)[0]
        struct.pack_into("<I", self.data, offset, previous | operand)
        return previous

    def fetch_and_u32(self, offset: int, operand: int) -> int:
        previous = struct.unpack_from("<I", self.data, offset)[0]
        struct.pack_into("<I", self.data, offset, previous & operand)
        return previous

    def fetch_add_u32(self, offset: int, operand: int) -> int:
        previous = struct.unpack_from("<I", self.data, offset)[0]
        struct.pack_into("<I", self.data, offset, (previous + operand) & 0xFFFFFFFF)
        return previous


@pytest.fixture
def synthetic_section(monkeypatch) -> bytearray:
    data = _section()

    @contextmanager
    def open_section():
        with memoryview(data) as view:
            yield rtss._MappedView(view, _SyntheticAtomics(view))

    monkeypatch.setattr(rtss, "_open_view", open_section)
    return data


def test_rtss_uses_non_primary_slot_and_preserves_other_clients(synthetic_section):
    data = synthetic_section
    _seed_owner(data, 2, b"Other renderer")
    before = bytes(data)
    adapter = rtss.RtssAdapter()

    assert adapter.update(None) == "ready"
    assert data == before
    assert adapter.update("EcoFlow | 58%") == "publishing"
    slot = data[_slot_range(1)]
    assert slot[_OWNER_OFFSET:_TEXT_OFFSET].split(b"\x00", 1)[0] == b"EcoFlow Monitor"
    assert slot[_TEXT_OFFSET:_TEXT_OFFSET + _TEXT_SIZE].rstrip(b"\x00") == b"EcoFlow | 58%"
    assert _frame(data) == 42
    assert data[_slot_range(0)] == before[_slot_range(0)]
    assert data[_slot_range(2)] == before[_slot_range(2)]
    assert data[-32:] == before[-32:]

    assert adapter.update(None) == "ready"
    assert _frame(data) == 43
    data[_FRAME_OFFSET] = 41
    assert data == before


def test_rtss_reuses_its_slot_before_an_earlier_free_slot(synthetic_section):
    data = synthetic_section
    _seed_owner(data, 3, b"EcoFlow Monitor")
    struct.pack_into("<I", data, _FRAME_OFFSET, 0xFFFFFFFF)
    adapter = rtss.RtssAdapter()

    assert adapter.update("EcoFlow \u00b0\x00" + "x" * _TEXT_SIZE) == "publishing"
    slot = data[_slot_range(3)]
    assert slot[_TEXT_OFFSET:_TEXT_OFFSET + 10] == b"EcoFlow ??"
    assert slot[_TEXT_OFFSET + _TEXT_SIZE - 2:_TEXT_OFFSET + _TEXT_SIZE] == b"x\x00"
    assert not any(data[_slot_range(1)])
    assert _frame(data) == 0


def test_rtss_busy_leaves_owner_and_text_untouched(synthetic_section):
    data = synthetic_section
    adapter = rtss.RtssAdapter()
    assert adapter.update("Existing output") == "publishing"
    data[_BUSY_OFFSET] = 0b101
    snapshot = bytes(data)

    assert adapter.update("New output") == "busy"
    assert adapter.update(None) == "busy"
    assert data == snapshot

    data[_BUSY_OFFSET] = 0b100
    assert adapter.update(None) == "ready"
    assert data[_BUSY_OFFSET] == 0b100
    assert not any(data[_slot_range(1)])


def test_rtss_reports_exhausted_slots_without_modifying_them(synthetic_section):
    for index in range(1, _SLOT_COUNT):
        _seed_owner(synthetic_section, index, b"EcoFlow Monitor Extra")
    before = bytes(synthetic_section)

    assert rtss.RtssAdapter().update("EcoFlow") == "unavailable"
    assert rtss.RtssAdapter().update(None) == "unavailable"
    assert synthetic_section == before


@pytest.mark.parametrize(
    ("header_offset", "header_value"),
    [(0, 0), (4, 0x00030015), (4, 0x0002000D), (12, _OSD_OFFSET),
     (20, _OSD_STRIDE - 1), (24, 40), (24, 0xFFFFFFFF), (28, 0xFFFFFFFF)],
)
def test_rtss_rejects_invalid_mapping_header(synthetic_section, header_offset, header_value):
    struct.pack_into("<I", synthetic_section, header_offset, header_value)
    before = bytes(synthetic_section)

    assert rtss.RtssAdapter().update("EcoFlow") == "unavailable"
    assert synthetic_section == before


def test_rtss_rejects_osd_array_beyond_mapped_extent(synthetic_section):
    del synthetic_section[-33:]
    before = bytes(synthetic_section)

    assert rtss.RtssAdapter().update("EcoFlow") == "unavailable"
    assert synthetic_section == before


def test_rtss_reports_stopped_mapping_as_waiting(synthetic_section):
    struct.pack_into("<I", synthetic_section, 0, 0xDEAD)
    before = bytes(synthetic_section)

    assert rtss.RtssAdapter().update("EcoFlow") == "waiting"
    assert synthetic_section == before


def test_rtss_releases_lock_if_sdk_shuts_down_during_acquisition(synthetic_section, monkeypatch):
    original_fetch_or = _SyntheticAtomics.fetch_or_u32

    def fetch_or_during_shutdown(self, offset, operand):
        previous = original_fetch_or(self, offset, operand)
        struct.pack_into("<I", self.data, 0, 0xDEAD)
        return previous

    monkeypatch.setattr(_SyntheticAtomics, "fetch_or_u32", fetch_or_during_shutdown)

    assert rtss.RtssAdapter().update("EcoFlow") == "waiting"
    assert synthetic_section[_BUSY_OFFSET] == 0
    assert _frame(synthetic_section) == 41
    assert not any(synthetic_section[_slot_range(1)])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file mapping and atomic functions")
def test_rtss_opens_and_releases_only_the_requested_windows_mapping(monkeypatch):
    name = f"EcoFlowRtssTest-{uuid4()}"
    monkeypatch.setattr(rtss, "_MAPPING_NAME", name)
    data = _section()
    adapter = rtss.RtssAdapter()

    assert adapter.update("EcoFlow") == "waiting"
    with mmap.mmap(-1, 4096, tagname=name) as truncated:
        truncated.write(data[:4096])
        assert adapter.update("EcoFlow") == "unavailable"

    with mmap.mmap(-1, len(data), tagname=name) as section:
        section.write(data)
        struct.pack_into("<I", section, _BUSY_OFFSET, 0b101)
        assert adapter.update("EcoFlow") == "busy"
        assert _frame(section) == 41
        struct.pack_into("<I", section, _BUSY_OFFSET, 0b100)
        assert adapter.update("EcoFlow") == "publishing"
        assert _frame(section) == 42
        assert section[_BUSY_OFFSET] == 0b100
        assert b"EcoFlow\x00" in section[_slot_range(1)]
        assert adapter.update(None) == "ready"
        assert not any(section[_slot_range(1)])

    assert adapter.update("EcoFlow") == "waiting"
    with mmap.mmap(-1, len(data), tagname=name) as section:
        section.write(data)
        assert adapter.update("After restart") == "publishing"
        assert _frame(section) == 42
        assert b"After restart\x00" in section[_slot_range(1)]

    assert adapter.update("EcoFlow") == "waiting"
