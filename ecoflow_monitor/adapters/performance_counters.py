import ctypes
from ctypes import wintypes
from functools import cache
import logging
from pathlib import Path
import sys
from typing import Literal, Protocol
from uuid import UUID


PerformanceCounterStatus = Literal["published", "waiting_data", "registration_required", "unavailable"]
ExternalSensorRegistration = Literal["current", "legacy", "absent", "unknown"]

_PROVIDER_ID = UUID("332c2f71-b46a-4d6d-9e0f-e7db50cb3b8e")
_COUNTERSET_ID = UUID("6be3e328-d724-48d6-afc1-dc9ffc35703b")
_PROVIDERS_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Perflib\_V2Providers"
_PROVIDER_KEY = rf"{_PROVIDERS_KEY}\{{{_PROVIDER_ID}}}"
_LEGACY_PROVIDER_KEY = rf"{_PROVIDERS_KEY}\{{6cbcf307-edef-41aa-9bbb-dfc2cb84ec63}}"
_PROGRAM_FILES_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
_RESOURCE_DIRECTORY = "EcoFlowMonitor-PerfLib-v2"
_LEGACY_RESOURCE_DIRECTORY = "EcoFlowMonitor-PerfLib-v1"
_COUNTER_IDS = {
    "battery_level": 1,
    "input_power": 2,
    "output_power": 3,
    "remaining_time_seconds": 4,
}

_ERROR_WMI_GUID_NOT_FOUND = 4200
_PERF_REG_PROVIDER_GUID = 8
_PERF_COUNTERSET_SINGLE_INSTANCE = 0
_PERF_COUNTER_LARGE_RAWCOUNT = 0x00010100
_PERF_ATTRIB_BY_REFERENCE = 1
_PERF_DETAIL_NOVICE = 100
_MAX_COUNTER_VALUE = (1 << 64) - 1

logger = logging.getLogger(__name__)


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_uint8 * 8),
    ]


class _CountersetInfo(ctypes.Structure):
    _fields_ = [
        ("counterset_guid", _Guid),
        ("provider_guid", _Guid),
        ("num_counters", ctypes.c_uint32),
        ("instance_type", ctypes.c_uint32),
    ]


class _CounterInfo(ctypes.Structure):
    _fields_ = [
        ("counter_id", ctypes.c_uint32),
        ("type", ctypes.c_uint32),
        ("attributes", ctypes.c_uint64),
        ("size", ctypes.c_uint32),
        ("detail_level", ctypes.c_uint32),
        ("scale", ctypes.c_int32),
        ("offset", ctypes.c_uint32),
    ]


class _CountersetTemplate(ctypes.Structure):
    _fields_ = [("counterset", _CountersetInfo), ("counters", _CounterInfo * len(_COUNTER_IDS))]


class _NativeCounters(Protocol):
    def is_registered(self) -> bool: ...
    def start(self) -> int: ...
    def configure(self, provider: int, counter_ids: tuple[int, ...]) -> None: ...
    def create(self, provider: int) -> int: ...
    def set_reference(self, provider: int, instance: int, counter_id: int, value: ctypes.c_uint64) -> None: ...
    def delete(self, provider: int, instance: int) -> None: ...
    def stop(self, provider: int) -> None: ...


@cache
def _advapi32():
    if sys.platform != "win32":
        raise OSError("Windows performance counters require Windows")

    library = ctypes.WinDLL("advapi32", use_last_error=True)
    guid_pointer = ctypes.POINTER(_Guid)
    handle = wintypes.HANDLE
    status = wintypes.ULONG
    instance_pointer = ctypes.c_void_p
    library.PerfQueryCounterSetRegistrationInfo.argtypes = (
        wintypes.LPCWSTR, guid_pointer, ctypes.c_int, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.LPDWORD,
    )
    library.PerfQueryCounterSetRegistrationInfo.restype = status
    library.PerfStartProvider.argtypes = (guid_pointer, ctypes.c_void_p, ctypes.POINTER(handle))
    library.PerfStartProvider.restype = status
    library.PerfSetCounterSetInfo.argtypes = (handle, ctypes.POINTER(_CountersetInfo), wintypes.ULONG)
    library.PerfSetCounterSetInfo.restype = status
    library.PerfCreateInstance.argtypes = (handle, guid_pointer, wintypes.LPCWSTR, wintypes.ULONG)
    library.PerfCreateInstance.restype = instance_pointer
    library.PerfSetCounterRefValue.argtypes = (handle, instance_pointer, wintypes.ULONG, ctypes.c_void_p)
    library.PerfSetCounterRefValue.restype = status
    library.PerfDeleteInstance.argtypes = (handle, instance_pointer)
    library.PerfDeleteInstance.restype = status
    library.PerfStopProvider.argtypes = (handle,)
    library.PerfStopProvider.restype = status
    return library


def _check_status(status: int, operation: str) -> None:
    if status:
        raise OSError(status, operation)


def _owned_counter_library(provider, directory: str, access: int) -> Path:
    import winreg

    identity, identity_type = winreg.QueryValueEx(provider, "ApplicationIdentity")
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _PROGRAM_FILES_KEY, access=access) as machine:
        program_files, path_type = winreg.QueryValueEx(machine, "ProgramFilesDir")
    if identity_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or path_type != winreg.REG_SZ:
        raise ValueError("Unexpected performance counter registration value type")
    resource = Path(program_files) / directory / "EcoFlowMonitorCounters.dll"
    if not resource.is_absolute() or Path(identity) != resource:
        raise ValueError("Unexpected performance counter library location")
    return resource


def _provider_present(provider_key: str, directory: str) -> bool:
    import winreg

    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    try:
        provider = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, provider_key, access=access)
    except FileNotFoundError:
        return False
    with provider as key:
        _owned_counter_library(key, directory, access)
    return True


def external_sensor_registration() -> ExternalSensorRegistration:
    if sys.platform != "win32":
        return "absent"
    try:
        current = _provider_present(_PROVIDER_KEY, _RESOURCE_DIRECTORY)
        legacy = _provider_present(_LEGACY_PROVIDER_KEY, _LEGACY_RESOURCE_DIRECTORY)
    except (OSError, ValueError) as error:
        logger.debug("Windows performance counter registration check failed (%s)", error)
        return "unknown"
    if current:
        return "current"
    return "legacy" if legacy else "absent"


def _has_installed_counterset() -> bool:
    import winreg

    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _PROVIDER_KEY, access=access) as provider:
            with winreg.OpenKey(provider, f"{{{_COUNTERSET_ID}}}", access=access):
                return _owned_counter_library(provider, _RESOURCE_DIRECTORY, access).is_file()
    except (FileNotFoundError, ValueError):
        return False


class _WindowsCounters:
    def is_registered(self) -> bool:
        counterset = _Guid.from_buffer_copy(_COUNTERSET_ID.bytes_le)
        provider = _Guid()
        size = wintypes.DWORD()
        status = _advapi32().PerfQueryCounterSetRegistrationInfo(
            None, ctypes.byref(counterset), _PERF_REG_PROVIDER_GUID, 0,
            ctypes.byref(provider), ctypes.sizeof(provider), ctypes.byref(size),
        )
        if status == _ERROR_WMI_GUID_NOT_FOUND:
            return _has_installed_counterset()
        _check_status(status, "PerfQueryCounterSetRegistrationInfo")
        return (size.value == ctypes.sizeof(provider) and bytes(provider) == _PROVIDER_ID.bytes_le
                and _has_installed_counterset())

    def start(self) -> int:
        provider = wintypes.HANDLE()
        guid = _Guid.from_buffer_copy(_PROVIDER_ID.bytes_le)
        status = _advapi32().PerfStartProvider(ctypes.byref(guid), None, ctypes.byref(provider))
        _check_status(status, "PerfStartProvider")
        if provider.value is None:
            raise OSError("PerfStartProvider returned no handle")
        return provider.value

    def configure(self, provider: int, counter_ids: tuple[int, ...]) -> None:
        template = _CountersetTemplate(
            _CountersetInfo(
                _Guid.from_buffer_copy(_COUNTERSET_ID.bytes_le),
                _Guid.from_buffer_copy(_PROVIDER_ID.bytes_le),
                len(counter_ids),
                _PERF_COUNTERSET_SINGLE_INSTANCE,
            ),
        )
        for index, counter_id in enumerate(counter_ids):
            template.counters[index] = _CounterInfo(
                counter_id, _PERF_COUNTER_LARGE_RAWCOUNT, _PERF_ATTRIB_BY_REFERENCE,
                ctypes.sizeof(ctypes.c_uint64), _PERF_DETAIL_NOVICE, 0, 0,
            )
        size = _CountersetTemplate.counters.offset + len(counter_ids) * ctypes.sizeof(_CounterInfo)
        status = _advapi32().PerfSetCounterSetInfo(provider, ctypes.byref(template.counterset), size)
        _check_status(status, "PerfSetCounterSetInfo")

    def create(self, provider: int) -> int:
        guid = _Guid.from_buffer_copy(_COUNTERSET_ID.bytes_le)
        instance = _advapi32().PerfCreateInstance(provider, ctypes.byref(guid), "", 0)
        if instance is None:
            raise OSError(ctypes.get_last_error(), "PerfCreateInstance")
        return instance

    def set_reference(self, provider: int, instance: int, counter_id: int, value: ctypes.c_uint64) -> None:
        status = _advapi32().PerfSetCounterRefValue(provider, instance, counter_id, ctypes.byref(value))
        _check_status(status, "PerfSetCounterRefValue")

    def delete(self, provider: int, instance: int) -> None:
        _check_status(_advapi32().PerfDeleteInstance(provider, instance), "PerfDeleteInstance")

    def stop(self, provider: int) -> None:
        _check_status(_advapi32().PerfStopProvider(provider), "PerfStopProvider")


class PerformanceCounterAdapter:
    def __init__(self, native: _NativeCounters | None = None) -> None:
        self._native = native if native is not None else _WindowsCounters()
        self._provider: int | None = None
        self._instance: int | None = None
        self._active_counter_ids: tuple[int, ...] = ()
        self._counter_values = {counter_id: ctypes.c_uint64() for counter_id in _COUNTER_IDS.values()}
        self._cleanup_pending = False

    def update(self, values: dict[str, int]) -> PerformanceCounterStatus:
        current = {
            counter_id: value for metric, counter_id in _COUNTER_IDS.items()
            if type(value := values.get(metric)) is int and 0 <= value <= _MAX_COUNTER_VALUE
        }
        try:
            if self._cleanup_pending or not current:
                self._stop()
            if not self._native.is_registered():
                self._stop()
                return "registration_required"
            if not current:
                return "waiting_data"

            self._publish(current)
            return "published"
        except (OSError, AttributeError) as error:
            logger.debug("Windows performance counter update failed (%s)", error)
            self.close()
            return "unavailable"

    def _publish(self, values: dict[int, int]) -> None:
        counter_ids = tuple(values)
        if counter_ids != self._active_counter_ids:
            self._stop()

        provider = self._provider
        if provider is None:
            provider = self._native.start()
            self._provider = provider
            self._native.configure(provider, counter_ids)
            self._active_counter_ids = counter_ids

        instance = self._instance
        if instance is None:
            instance = self._native.create(provider)
            self._instance = instance

        for counter_id, value in values.items():
            reference = self._counter_values[counter_id]
            reference.value = value
            self._native.set_reference(provider, instance, counter_id, reference)

    def _stop(self) -> None:
        provider = self._provider
        if provider is None:
            return

        self._cleanup_pending = True
        if self._instance is not None:
            try:
                self._native.delete(provider, self._instance)
            except OSError as error:
                logger.debug("Windows performance counter instance cleanup failed (%s)", error)
            else:
                self._instance = None
        self._native.stop(provider)
        self._instance = None
        self._provider = None
        self._active_counter_ids = ()
        self._cleanup_pending = False

    def close(self) -> bool:
        try:
            self._stop()
        except (OSError, AttributeError) as error:
            logger.debug("Windows performance counter provider cleanup failed (%s)", error)
            return False
        return True
