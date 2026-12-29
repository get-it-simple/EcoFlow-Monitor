import ctypes
from contextlib import nullcontext
import struct
import sys
from uuid import UUID
from weakref import ref

import pytest

from ecoflow_monitor.adapters import performance_counters


_COUNTERSET_ID = UUID("6be3e328-d724-48d6-afc1-dc9ffc35703b")
_PROVIDER_ID = UUID("332c2f71-b46a-4d6d-9e0f-e7db50cb3b8e")


class _NativeCounters:
    def __init__(self) -> None:
        self.registered = True
        self.provider: int | None = None
        self.counter_ids: tuple[int, ...] = ()
        self.starts = 0
        self.instance: int | None = None
        self.references: dict[int, ref[ctypes.c_uint64]] = {}
        self.fail_operations: set[str] = set()

    @property
    def values(self) -> dict[int, int]:
        values = {}
        for counter_id, reference in self.references.items():
            counter = reference()
            assert counter is not None
            values[counter_id] = counter.value
        return values

    def is_registered(self) -> bool:
        if "registration" in self.fail_operations:
            raise OSError(5, "registration query")
        return self.registered

    def start(self) -> int:
        assert self.provider is None
        self.starts += 1
        self.provider = self.starts
        return self.provider

    def configure(self, provider: int, counter_ids: tuple[int, ...]) -> None:
        assert self.provider == provider
        if "configure" in self.fail_operations:
            raise OSError(5, "configure provider")
        assert counter_ids
        self.counter_ids = counter_ids

    def create(self, provider: int) -> int:
        assert self.provider == provider and self.counter_ids
        assert self.instance is None
        if "create" in self.fail_operations:
            raise OSError(5, "create instance")
        self.instance = self.starts + 100
        return self.instance

    def set_reference(self, provider: int, instance: int, counter_id: int, value: ctypes.c_uint64) -> None:
        assert self.provider == provider and self.instance == instance
        assert counter_id in self.counter_ids
        if "set_reference" in self.fail_operations and counter_id == 2:
            raise OSError(5, "publish counter")
        self.references[counter_id] = ref(value)

    def delete(self, provider: int, instance: int) -> None:
        assert self.provider == provider and self.instance == instance
        if "delete" in self.fail_operations:
            raise OSError(5, "delete instance")
        self.instance = None
        self.references.clear()

    def stop(self, provider: int) -> None:
        assert self.provider == provider
        if "stop" in self.fail_operations:
            raise OSError(5, "stop provider")
        self.provider = None
        self.counter_ids = ()
        self.instance = None
        self.references.clear()


def test_publishes_only_the_fresh_counter_ids_and_keeps_steady_instance():
    native = _NativeCounters()
    adapter = performance_counters.PerformanceCounterAdapter(native)

    assert adapter.update({
        "battery_level": 76, "input_power": 0, "output_power": 35, "remaining_time_seconds": 12345,
    }) == "published"
    instance = native.instance
    assert instance is not None
    assert native.counter_ids == (1, 2, 3, 4)
    assert native.values == {1: 76, 2: 0, 3: 35, 4: 12345}

    assert adapter.update({
        "remaining_time_seconds": 71, "output_power": 202, "input_power": 10, "battery_level": 77,
    }) == "published"
    assert native.instance == instance
    assert native.starts == 1
    assert native.values == {1: 77, 2: 10, 3: 202, 4: 71}

    assert adapter.update({"output_power": 51, "battery_level": 75}) == "published"
    assert native.starts == 2
    assert native.counter_ids == (1, 3)
    assert native.values == {1: 75, 3: 51}

    assert adapter.update({"remaining_time_seconds": 0, "input_power": 134}) == "published"
    assert native.starts == 3
    assert native.counter_ids == (2, 4)
    assert native.values == {2: 134, 4: 0}

    assert adapter.update({}) == "waiting_data"
    assert native.provider is None
    assert native.instance is None
    assert not native.values
    assert adapter.update({"battery_level": 1}) == "published"
    assert native.starts == 4
    assert native.counter_ids == (1,)
    assert native.values == {1: 1}

    assert adapter.close()
    assert adapter.close()
    assert native.provider is None
    assert native.instance is None


def test_reports_registration_status_even_before_receiving_data():
    native = _NativeCounters()
    adapter = performance_counters.PerformanceCounterAdapter(native)
    native.registered = False

    assert adapter.update({}) == "registration_required"
    assert adapter.update({"battery_level": 56}) == "registration_required"
    assert native.provider is None
    assert native.starts == 0

    native.registered = True
    assert adapter.update({}) == "waiting_data"
    assert native.starts == 0
    assert adapter.update({"battery_level": 55}) == "published"

    native.registered = False
    assert adapter.update({"battery_level": 54}) == "registration_required"
    assert native.provider is None
    assert native.instance is None

    native.fail_operations = {"registration"}
    assert adapter.update({}) == "unavailable"


@pytest.mark.parametrize("operation", ["configure", "create", "set_reference"])
def test_cleans_up_and_recovers_from_native_publication_failures(operation):
    native = _NativeCounters()
    adapter = performance_counters.PerformanceCounterAdapter(native)
    values = {"battery_level": 31, "input_power": 134}
    native.fail_operations = {operation}

    assert adapter.update(values) == "unavailable"
    assert native.provider is None
    assert native.instance is None
    assert not native.values

    native.fail_operations.clear()
    assert adapter.update(values) == "published"
    assert native.values == {1: 31, 2: 134}


@pytest.mark.parametrize("delete_fails", [False, True])
def test_retries_incomplete_shutdown_before_reopening_provider(delete_fails):
    native = _NativeCounters()
    adapter = performance_counters.PerformanceCounterAdapter(native)
    assert adapter.update({"battery_level": 44}) == "published"

    native.fail_operations = {"delete", "stop"} if delete_fails else {"stop"}
    assert not adapter.close()
    assert native.provider == 1
    assert native.values == ({1: 44} if delete_fails else {})
    assert adapter.update({"battery_level": 62}) == "unavailable"
    assert native.starts == 1
    assert native.values == ({1: 44} if delete_fails else {})

    native.fail_operations.clear()
    assert adapter.update({"battery_level": 63}) == "published"
    assert native.starts == 2
    assert native.values == {1: 63}


def test_filters_values_outside_the_allowed_metrics_and_unsigned_type():
    native = _NativeCounters()
    adapter = performance_counters.PerformanceCounterAdapter(native)
    assert adapter.update({
        "battery_level": -1, "input_power": 1 << 64, "output_power": True,
        "remaining_time_seconds": 0, "station_serial": 123,
    }) == "published"
    assert native.values == {4: 0}


@pytest.mark.parametrize("counter_ids", [(1, 2, 3, 4), (2, 4)])
def test_uses_sdk_template_layout(monkeypatch, counter_ids):
    header = struct.pack("<16s16sII", _COUNTERSET_ID.bytes_le, _PROVIDER_ID.bytes_le, len(counter_ids), 0)
    payload = header + b"".join(
        struct.pack("<IIQIIiI", counter_id, 0x10100, 1, 8, 100, 0, 0) for counter_id in counter_ids
    )

    class NativeLibrary:
        def PerfSetCounterSetInfo(self, handle, template, size):
            assert handle == 123
            assert size == 40 + 32 * len(counter_ids)
            assert ctypes.string_at(template, size) == payload
            return 0

    monkeypatch.setattr(performance_counters, "_advapi32", NativeLibrary)
    performance_counters._WindowsCounters().configure(123, counter_ids)


def test_uses_sdk_single_instance_and_reference_pointer_contract(monkeypatch):
    addresses = {}

    class NativeLibrary:
        def PerfCreateInstance(self, handle, guid, name, instance_id):
            assert handle == 123
            assert ctypes.string_at(guid, 16) == _COUNTERSET_ID.bytes_le
            assert (name, instance_id) == ("", 0)
            return 456

        def PerfSetCounterRefValue(self, handle, instance, counter_id, address):
            assert (handle, instance) == (123, 456)
            addresses[counter_id] = ctypes.cast(address, ctypes.c_void_p).value
            return 0

    monkeypatch.setattr(performance_counters, "_advapi32", NativeLibrary)
    native = performance_counters._WindowsCounters()
    instance = native.create(123)
    zero = ctypes.c_uint64(0)
    large = ctypes.c_uint64((1 << 64) - 1)
    native.set_reference(123, instance, 1, zero)
    native.set_reference(123, instance, 2, large)
    assert addresses == {1: ctypes.addressof(zero), 2: ctypes.addressof(large)}
    assert ctypes.c_uint64.from_address(addresses[1]).value == 0
    assert ctypes.c_uint64.from_address(addresses[2]).value == (1 << 64) - 1


@pytest.mark.parametrize(("provider_id", "installed", "expected"), [
    (_PROVIDER_ID, True, True),
    (_PROVIDER_ID, False, False),
    (UUID("42fe7f84-c3d7-458d-b278-04d50ccba79a"), True, False),
    (None, False, False),
])
def test_checks_provider_guid_against_current_registration(monkeypatch, provider_id, installed, expected):
    class NativeLibrary:
        def PerfQueryCounterSetRegistrationInfo(self, machine, counterset, request, language, provider, capacity, size):
            assert machine is None
            assert ctypes.string_at(counterset, 16) == _COUNTERSET_ID.bytes_le
            assert (request, language, capacity) == (8, 0, 16)
            if provider_id is None:
                return 4200
            ctypes.memmove(provider, provider_id.bytes_le, 16)
            size._obj.value = 16
            return 0

    monkeypatch.setattr(performance_counters, "_advapi32", NativeLibrary)
    monkeypatch.setattr(performance_counters, "_has_installed_counterset", lambda: installed)
    assert performance_counters._WindowsCounters().is_registered() is expected


def test_stale_native_metadata_can_see_newly_installed_counterset(monkeypatch, tmp_path):
    program_files = tmp_path / "Program Files"
    resource = program_files / "EcoFlowMonitor-PerfLib-v2" / "EcoFlowMonitorCounters.dll"
    provider_key = (
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Perflib\_V2Providers"
        f"\\{{{_PROVIDER_ID}}}"
    )
    counterset_key = f"{{{_COUNTERSET_ID}}}"
    program_files_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion"

    class NativeLibrary:
        def PerfQueryCounterSetRegistrationInfo(self, *args):
            return 4200

    class Registry:
        HKEY_LOCAL_MACHINE = 0x80000002
        KEY_READ = 0x20019
        KEY_WOW64_64KEY = 0x0100
        REG_SZ = 1
        REG_EXPAND_SZ = 2

        def __init__(self):
            self.registrations = set()
            self.identity = resource

        def OpenKey(self, key, child, *, access):
            assert access == self.KEY_READ | self.KEY_WOW64_64KEY
            if (key, child) not in self.registrations:
                raise FileNotFoundError(child)
            return nullcontext(child)

        def QueryValueEx(self, key, name):
            if (key, name) == (provider_key, "ApplicationIdentity"):
                return str(self.identity), self.REG_EXPAND_SZ
            assert (key, name) == (program_files_key, "ProgramFilesDir")
            return str(program_files), self.REG_SZ

    registry = Registry()
    monkeypatch.setattr(performance_counters, "_advapi32", NativeLibrary)
    monkeypatch.setitem(sys.modules, "winreg", registry)
    native = performance_counters._WindowsCounters()
    assert not native.is_registered()

    registry.registrations.update({
        (registry.HKEY_LOCAL_MACHINE, provider_key), (registry.HKEY_LOCAL_MACHINE, program_files_key),
    })
    resource.parent.mkdir(parents=True)
    resource.touch()
    assert not native.is_registered()

    registry.registrations.add((provider_key, counterset_key))
    registry.identity = tmp_path / resource.name
    registry.identity.touch()
    assert not native.is_registered()

    registry.identity = resource
    assert native.is_registered()
    resource.unlink()
    assert not native.is_registered()


def test_detects_owned_current_and_legacy_registrations_without_a_publisher(monkeypatch, tmp_path):
    providers = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Perflib\_V2Providers"
    current = rf"{providers}\{{{_PROVIDER_ID}}}"
    legacy = rf"{providers}\{{6cbcf307-edef-41aa-9bbb-dfc2cb84ec63}}"
    machine = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
    registrations = {}

    class Registry:
        HKEY_LOCAL_MACHINE = 0x80000002
        KEY_READ = 0x20019
        KEY_WOW64_64KEY = 0x0100
        REG_SZ = 1
        REG_EXPAND_SZ = 2

        def OpenKey(self, root, key, *, access):
            assert root == self.HKEY_LOCAL_MACHINE
            assert access == self.KEY_READ | self.KEY_WOW64_64KEY
            if key != machine and key not in registrations:
                raise FileNotFoundError(key)
            return nullcontext(key)

        def QueryValueEx(self, key, name):
            if key == machine:
                assert name == "ProgramFilesDir"
                return str(tmp_path), self.REG_SZ
            assert name == "ApplicationIdentity"
            return str(registrations[key]), self.REG_SZ

    monkeypatch.setitem(sys.modules, "winreg", Registry())
    monkeypatch.setattr(sys, "platform", "win32")
    detect = performance_counters.external_sensor_registration

    assert detect() == "absent"
    registrations[legacy] = tmp_path / "EcoFlowMonitor-PerfLib-v1" / "EcoFlowMonitorCounters.dll"
    assert detect() == "legacy"
    registrations[current] = tmp_path / "EcoFlowMonitor-PerfLib-v2" / "EcoFlowMonitorCounters.dll"
    assert detect() == "current"
    registrations[legacy] = tmp_path / "OtherApp" / "OtherCounters.dll"
    assert detect() == "unknown"
    del registrations[legacy]
    del registrations[current]
    assert detect() == "absent"
