import ctypes
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from functools import cache
import struct
import sys
from typing import Protocol


_MAPPING_NAME = "RTSSSharedMemoryV2"
_FILE_MAP_WRITE = 0x0002
_ERROR_FILE_NOT_FOUND = 2
_MEM_COMMIT = 0x1000
_MEM_MAPPED = 0x40000
_PAGE_READWRITE = 0x04

_SIGNATURE = 0x52545353
_SHUTTING_DOWN_SIGNATURE = 0xDEAD
_HEADER = struct.Struct("<8I")
_DWORD = struct.Struct("<I")
_FRAME_OFFSET = 32
_BUSY_OFFSET = 36
_BUSY_BIT = 1
_DWORD_MASK = 0xFFFFFFFF
_HEADER_SIZES = ((19, 96), (18, 80), (16, 72), (15, 64), (14, 40))

_OWNER_OFFSET = 256
_OWNER_SIZE = 256
_OWNER = b"EcoFlow Monitor"
_EXTENDED_TEXT_OFFSET = 512
_EXTENDED_TEXT_SIZE = 4096
_OSD_DATA_SIZE = 262144
_SECOND_EXTENDED_TEXT_SIZE = 32768
_MAX_SLOT_COUNT = 256


class _MemoryRegion(ctypes.Structure):
    _fields_ = [
        ("base_address", ctypes.c_void_p),
        ("allocation_base", ctypes.c_void_p),
        ("allocation_protect", wintypes.DWORD),
        ("region_size", ctypes.c_size_t),
        ("state", wintypes.DWORD),
        ("protect", wintypes.DWORD),
        ("type", wintypes.DWORD),
    ]


class _AtomicOperations(Protocol):
    def fetch_or_u32(self, offset: int, operand: int) -> int: ...
    def fetch_and_u32(self, offset: int, operand: int) -> int: ...
    def fetch_add_u32(self, offset: int, operand: int) -> int: ...


@dataclass(frozen=True)
class _MappedView:
    data: memoryview
    atomic: _AtomicOperations


@dataclass(frozen=True)
class _OsdLayout:
    offset: int
    count: int
    stride: int
    known_entry_size: int


@cache
def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenFileMappingW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenFileMappingW.restype = wintypes.HANDLE
    kernel.MapViewOfFile.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t,
    )
    kernel.MapViewOfFile.restype = ctypes.c_void_p
    kernel.VirtualQuery.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(_MemoryRegion), ctypes.c_size_t,
    )
    kernel.VirtualQuery.restype = ctypes.c_size_t
    kernel.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
    kernel.UnmapViewOfFile.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


@contextmanager
def _open_view() -> Iterator[_MappedView | None]:
    if sys.platform != "win32":
        raise OSError("RTSS mapping requires Windows")

    kernel = _kernel32()
    handle = kernel.OpenFileMappingW(_FILE_MAP_WRITE, False, _MAPPING_NAME)
    if not handle:
        error = ctypes.get_last_error()
        if error == _ERROR_FILE_NOT_FOUND:
            yield None
            return
        raise ctypes.WinError(error)

    try:
        address = kernel.MapViewOfFile(handle, _FILE_MAP_WRITE, 0, 0, 0)
        if not address:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            region = _MemoryRegion()
            if not kernel.VirtualQuery(address, ctypes.byref(region), ctypes.sizeof(region)):
                raise ctypes.WinError(ctypes.get_last_error())
            if (
                region.base_address != address
                or region.allocation_base != address
                or region.state != _MEM_COMMIT
                or region.type != _MEM_MAPPED
                or region.protect != _PAGE_READWRITE
                or region.region_size < _BUSY_OFFSET + _DWORD.size
            ):
                raise OSError("Invalid RTSS mapping region")

            from atomicshm import AtomicView

            buffer = (ctypes.c_ubyte * region.region_size).from_address(address)
            with memoryview(buffer).cast("B") as data, AtomicView(data) as atomic:
                yield _MappedView(data, atomic)
        finally:
            kernel.UnmapViewOfFile(address)
    finally:
        kernel.CloseHandle(handle)


def _layout(data: memoryview) -> _OsdLayout | None:
    if len(data) < _BUSY_OFFSET + _DWORD.size:
        return None
    signature, version, app_stride, app_offset, app_count, stride, offset, count = (
        _HEADER.unpack_from(data)
    )
    minor_version = version & 0xFFFF
    if signature != _SIGNATURE or version >> 16 != 2 or minor_version < 14:
        return None

    header_size = next(size for minor, size in _HEADER_SIZES if minor_version >= minor)
    entry_size = _EXTENDED_TEXT_OFFSET + _EXTENDED_TEXT_SIZE + _OSD_DATA_SIZE
    if minor_version >= 20:
        entry_size += _SECOND_EXTENDED_TEXT_SIZE
    end = offset + stride * count
    if not (2 <= count <= _MAX_SLOT_COUNT and offset >= header_size and stride >= entry_size):
        return None
    if end > len(data):
        return None
    if app_count:
        app_end = app_offset + app_stride * app_count
        if app_stride == 0 or app_offset < header_size or app_end > len(data):
            return None
        if offset < app_end and app_offset < end:
            return None
    return _OsdLayout(offset, count, stride, entry_size)


def _update_slot(view: _MappedView, layout: _OsdLayout, payload: bytes | None) -> str:
    data = view.data
    free_entry = None
    owned_entry = None
    for index in range(1, layout.count):
        entry = layout.offset + index * layout.stride
        owner_offset = entry + _OWNER_OFFSET
        owner = bytes(data[owner_offset:owner_offset + _OWNER_SIZE]).split(b"\x00", 1)[0]
        if owner == _OWNER:
            owned_entry = entry
            break
        if not owner and free_entry is None:
            free_entry = entry

    entry = owned_entry if owned_entry is not None else free_entry
    if entry is None:
        return "unavailable"
    if payload is None and owned_entry is None:
        return "ready"

    if payload is None or owned_entry is None:
        data[entry:entry + layout.known_entry_size] = bytes(layout.known_entry_size)
    if payload is not None:
        text_offset = entry + _EXTENDED_TEXT_OFFSET
        data[text_offset:text_offset + _EXTENDED_TEXT_SIZE] = payload
        if owned_entry is None:
            owner_offset = entry + _OWNER_OFFSET
            data[owner_offset:owner_offset + len(_OWNER)] = _OWNER

    view.atomic.fetch_add_u32(_FRAME_OFFSET, 1)
    return "ready" if payload is None else "publishing"


class RtssAdapter:
    def update(self, text: str | None) -> str:
        payload = None
        if text:
            raw_text = text[:_EXTENDED_TEXT_SIZE - 1].replace("\x00", "?")
            payload = raw_text.encode("ascii", errors="replace").ljust(_EXTENDED_TEXT_SIZE, b"\x00")

        try:
            with _open_view() as view:
                if view is None:
                    return "waiting"
                data = view.data
                if len(data) < _DWORD.size:
                    return "unavailable"
                if _DWORD.unpack_from(data)[0] == _SHUTTING_DOWN_SIGNATURE:
                    return "waiting"
                if _layout(data) is None:
                    return "unavailable"
                if view.atomic.fetch_or_u32(_BUSY_OFFSET, _BUSY_BIT) & _BUSY_BIT:
                    return "busy"
                try:
                    if _DWORD.unpack_from(data)[0] == _SHUTTING_DOWN_SIGNATURE:
                        return "waiting"
                    layout = _layout(data)
                    if layout is None:
                        return "unavailable"
                    return _update_slot(view, layout, payload)
                finally:
                    view.atomic.fetch_and_u32(_BUSY_OFFSET, _DWORD_MASK ^ _BUSY_BIT)
        except (OSError, ImportError):
            return "unavailable"
