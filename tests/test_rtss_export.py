from dataclasses import replace
import socket
import threading
import time

from PySide6.QtCore import QObject
import pytest

from qt_helpers import NoCredentials, wait_until

from ecoflow_monitor import controller as controller_module, rtss_export
from ecoflow_monitor.controller import Controller
from ecoflow_monitor.polling import TelemetryPatch
from ecoflow_monitor.settings import AppSettings, SettingsStore
from ecoflow_monitor.system_activity import SystemActivity


class OsdReceiver:
    def __init__(self):
        self.available = False
        self.text = None
        self.calls = []
        self.clear_contention = 0

    def update(self, text):
        self.calls.append(text)
        if not self.available:
            self.text = None
            return "waiting"
        if text is None and self.clear_contention:
            self.clear_contention -= 1
            return "busy"
        self.text = text
        return "ready" if text is None else "publishing"


class CounterReceiver:
    def __init__(self, osd=None):
        self.osd = osd
        self.calls = []
        self.values = {}
        self.available = True
        self.closed = 0
        self.allow_close = True

    def update(self, values):
        self.calls.append(values)
        if self.osd is not None and values and self.osd.text is not None:
            return "unavailable"
        self.values = values if self.available else {}
        if not self.available:
            return "registration_required"
        return "published" if values else "waiting_data"

    def close(self):
        if not self.allow_close:
            return False
        self.closed += 1
        self.values = {}
        return True


@pytest.mark.parametrize(("previous", "mode"), [
    ({"enabled": True}, "rtss"), ({"enabled": False}, "off"),
    (True, "rtss"), (False, "off"),
    ({"enabled": False, "mode": "external"}, "external"),
    ({"enabled": True, "mode": "off"}, "off"),
])
def test_overlay_modes_migrate_and_write_a_compatible_disk_group(previous, mode):
    data = AppSettings().to_dict()
    data["rtss_export"] = previous
    restored = AppSettings.from_dict(data)
    assert restored.telemetry_export.rtss_mode == mode
    assert restored.to_dict()["telemetry_export"] == data["telemetry_export"]
    assert restored.to_dict()["rtss_export"] == {"mode": mode, "enabled": mode == "rtss"}
    assert AppSettings.from_dict(restored.to_dict()) == restored


def test_legacy_nested_rtss_switch_is_migrated_without_relaxing_http_validation():
    data = {"telemetry_export": {"enabled": True, "rtss_enabled": True}}
    assert AppSettings.from_dict(data).telemetry_export.rtss_mode == "rtss"
    assert AppSettings.from_dict(data).telemetry_export.enabled
    with pytest.raises(ValueError, match="export_invalid"):
        AppSettings.from_dict({"telemetry_export": {"rtss_mode": "external"}})
    with pytest.raises(ValueError, match="export_invalid"):
        AppSettings.from_dict({"rtss_export": {"mode": "both"}})


def test_osd_formats_only_individually_fresh_readings():
    readings = (
        ("battery_level", 66, 5), ("input_power", 0, 10), ("output_power", 72, 10),
        ("remaining_time_seconds", 4800, 10), ("serial_number", 123, 100),
    )
    assert rtss_export.format_osd(readings, 4) == "EcoFlow | 66% | IN 0 W | OUT 72 W | 1h 20m"
    assert rtss_export.format_osd(readings, 5) == "EcoFlow | IN 0 W | OUT 72 W | 1h 20m"
    assert rtss_export.format_osd(readings, 10) is None


def test_publisher_reattaches_expires_and_retries_slot_cleanup(qapp, monkeypatch):
    monkeypatch.setattr(rtss_export, "PROBE_SECONDS", 0.02)
    receiver = OsdReceiver()
    parent = QObject()
    now = 15.0
    publisher = rtss_export.RtssPublisher(parent, lambda: now, receiver)
    readings = (("battery_level", 50, 20), ("output_power", 18, 30))
    try:
        publisher.update("off")
        assert receiver.calls == []
        publisher.update("rtss", readings)
        wait_until(qapp, lambda: bool(receiver.calls))
        assert publisher.status == "waiting"
        receiver.available = True
        wait_until(qapp, lambda: publisher.status == "publishing" and receiver.text == "EcoFlow | 50% | OUT 18 W")
        receiver.available = False
        wait_until(qapp, lambda: publisher.status == "waiting" and receiver.text is None)
        receiver.available = True
        now = 20.0
        wait_until(qapp, lambda: publisher.status == "publishing" and receiver.text == "EcoFlow | OUT 18 W")
        now = 30.0
        wait_until(qapp, lambda: publisher.status == "waiting_data" and receiver.text is None)

        publisher.update("rtss", (("battery_level", 51, 50),))
        wait_until(qapp, lambda: receiver.text == "EcoFlow | 51%")
        receiver.clear_contention = 2
        publisher.update("off")
        wait_until(qapp, lambda: receiver.text is None)
        assert receiver.clear_contention == 0
    finally:
        publisher.close()


def test_publisher_clears_the_previous_transport_before_handoff_and_expires_counters(qapp, monkeypatch):
    monkeypatch.setattr(rtss_export, "PROBE_SECONDS", 0.02)
    osd = OsdReceiver()
    osd.available = True
    counters = CounterReceiver(osd)
    now = 15.0
    parent = QObject()
    publisher = rtss_export.RtssPublisher(parent, lambda: now, osd, counters)
    readings = (("battery_level", 40.6, 20), ("input_power", 0, 30), ("remaining_time_seconds", 78.4, 40))
    try:
        publisher.update("rtss", readings)
        wait_until(qapp, lambda: osd.text is not None)
        osd.clear_contention = 2
        publisher.update("external", readings)
        wait_until(qapp, lambda: counters.values == {"battery_level": 41, "input_power": 0, "remaining_time_seconds": 78})
        assert osd.text is None and osd.clear_contention == 0
        now = 20.0
        wait_until(qapp, lambda: counters.values == {"input_power": 0, "remaining_time_seconds": 78})
        now = 40.0
        wait_until(qapp, lambda: publisher.status == "waiting_data" and counters.values == {})
        publisher.update("external", (("battery_level", 42, 50),))
        wait_until(qapp, lambda: counters.values == {"battery_level": 42})
        counters.allow_close = False
        publisher.update("rtss", (("battery_level", 43, 50),))
        wait_until(qapp, lambda: publisher.status == "unavailable")
        assert osd.text is None and counters.values == {"battery_level": 42}
        counters.allow_close = True
        wait_until(qapp, lambda: osd.text == "EcoFlow | 43%")
        assert counters.closed == 1 and counters.values == {}
    finally:
        counters.allow_close = True
        publisher.close()
    assert osd.text is None


def test_controller_rtss_opt_in_pause_resume_and_exit_without_http(tmp_path, qapp, session_cache):
    receiver = OsdReceiver()
    receiver.available = True
    store = SettingsStore(tmp_path / "settings.json")
    controller = Controller(store, NoCredentials(), credential_cache=session_cache, clock=time.monotonic,
                            rtss_adapter=receiver)

    def sample(percent):
        patch = TelemetryPatch(("battery_level",), (("battery_level", percent),))
        controller._completed("api", controller._generation, ("telemetry", patch), None)

    def set_rtss(mode):
        controller.apply_settings(replace(controller.settings, telemetry_export=replace(
            controller.settings.telemetry_export, rtss_mode=mode,
        )))

    try:
        controller.start()
        sample(40)
        assert controller.rtss_status == "off" and receiver.calls == []
        set_rtss("rtss")
        wait_until(qapp, lambda: controller.rtss_status == "publishing" and receiver.text == "EcoFlow | 40%")
        assert not controller.telemetry_export.running
        controller.set_system_activity(SystemActivity(locked=True))
        wait_until(qapp, lambda: controller.rtss_status == "waiting_data" and receiver.text is None)
        controller.set_system_activity(SystemActivity())
        wait_until(qapp, lambda: controller.rtss_status == "waiting_data" and not controller._work_cancelled.is_set())
        assert receiver.text is None
        sample(41)
        wait_until(qapp, lambda: controller.rtss_status == "publishing" and receiver.text == "EcoFlow | 41%")
        set_rtss("off")
        wait_until(qapp, lambda: controller.rtss_status == "off" and receiver.text is None)
        set_rtss("rtss")
        wait_until(qapp, lambda: receiver.text == "EcoFlow | 41%")
    finally:
        controller.stop()
    assert receiver.text is None


def test_controller_registers_only_by_explicit_action_and_reports_staged_cancellation(tmp_path, qapp, session_cache, monkeypatch):
    launch = threading.Event()
    release = threading.Event()
    threads = []
    main_thread = threading.get_ident()

    def register():
        threads.append(threading.get_ident())
        launch.set()
        release.wait(2)
        return "cancelled"

    monkeypatch.setitem(vars(controller_module), "register_performance_counters", register)
    monkeypatch.setitem(vars(controller_module), "external_sensor_registration", lambda: "absent")
    counters = CounterReceiver()
    counters.available = False
    controller = Controller(SettingsStore(tmp_path / "settings.json"), NoCredentials(), credential_cache=session_cache,
                            counter_adapter=counters)
    try:
        controller.start()
        controller.register_external_sensors()
        assert controller.external_registration_status == "registering"
        assert controller.rtss_status == "off"
        wait_until(qapp, launch.is_set)
        controller.register_external_sensors()
        release.set()
        wait_until(qapp, lambda: controller.external_registration_status == "registration_cancelled")
        assert len(threads) == 1 and threads[0] != main_thread
        assert counters.calls == []
        controller.apply_settings(replace(controller.settings, telemetry_export=replace(
            controller.settings.telemetry_export, rtss_mode="external",
        )))
        wait_until(qapp, lambda: controller.rtss_status == "registration_required")
        assert controller.external_registration_status == "registration_cancelled"
        assert len(threads) == 1
        assert controller.store.load().telemetry_export.rtss_mode == "external"
    finally:
        release.set()
        controller.stop()


def test_external_counters_apply_successful_setup_and_clear_on_pause_revocation_and_exit(tmp_path, qapp, session_cache, monkeypatch):
    counters = CounterReceiver()
    counters.available = False

    def register():
        counters.available = True
        return "registered"

    monkeypatch.setitem(vars(controller_module), "register_performance_counters", register)
    monkeypatch.setitem(vars(controller_module), "external_sensor_registration", lambda: "current" if counters.available else "absent")
    store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings()
    store.save(replace(settings, telemetry_export=replace(settings.telemetry_export, rtss_mode="external")))
    controller = Controller(store, NoCredentials(), credential_cache=session_cache, counter_adapter=counters)

    def sample(percent):
        patch = TelemetryPatch(("battery_level",), (("battery_level", percent),))
        controller._completed("api", controller._generation, ("telemetry", patch), None)

    try:
        controller.start()
        sample(40)
        wait_until(qapp, lambda: controller.rtss_status == "registration_required")
        controller.register_external_sensors()
        wait_until(qapp, lambda: controller.rtss_status == "publishing" and counters.values == {"battery_level": 40})
        assert controller.external_registration_status == "registered"
        controller.set_system_activity(SystemActivity(locked=True))
        wait_until(qapp, lambda: controller.rtss_status == "waiting_data" and counters.values == {})
        assert controller.external_registration_status == "registered"
        controller.set_system_activity(SystemActivity())
        wait_until(qapp, lambda: not controller._work_cancelled.is_set())
        assert counters.values == {}
        sample(41)
        wait_until(qapp, lambda: counters.values == {"battery_level": 41})
        controller.access_allowed = False
        controller.changed.emit()
        wait_until(qapp, lambda: controller.rtss_status == "waiting_data" and counters.values == {})
        assert controller.external_registration_status == "registered"
        controller.access_allowed = True
        sample(42)
        wait_until(qapp, lambda: controller.rtss_status == "publishing" and counters.values == {"battery_level": 42})
    finally:
        controller.stop()
    assert counters.values == {}


def test_external_removal_waits_for_cleanup_and_preserves_http_and_saved_mode(tmp_path, qapp, session_cache, monkeypatch):
    counters = CounterReceiver()
    close_started = threading.Event()
    release_close = threading.Event()
    helper_started = threading.Event()
    release_helper = threading.Event()
    closed = counters.close
    helper_observations = []

    def close():
        close_started.set()
        return release_close.wait(3) and closed()

    def unregister():
        helper_observations.append((counters.values, threading.get_ident()))
        helper_started.set()
        release_helper.wait(3)
        counters.available = False
        return "unregistered"

    def register():
        counters.available = True
        return "registered"

    monkeypatch.setattr(counters, "close", close)
    monkeypatch.setitem(vars(controller_module), "external_sensor_registration", lambda: "current" if counters.available else "absent")
    monkeypatch.setitem(vars(controller_module), "unregister_performance_counters", unregister)
    monkeypatch.setitem(vars(controller_module), "register_performance_counters", register)
    monkeypatch.setattr(rtss_export, "PROBE_SECONDS", 0.02)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings()
    store.save(replace(settings, telemetry_export=replace(settings.telemetry_export, enabled=True, port=port, rtss_mode="external")))
    saved_settings = store.path.read_bytes()
    controller = Controller(store, NoCredentials(), credential_cache=session_cache, counter_adapter=counters)

    def sample(percent):
        patch = TelemetryPatch(("battery_level",), (("battery_level", percent),))
        controller._completed("api", controller._generation, ("telemetry", patch), None)

    try:
        controller.start()
        controller.refresh_external_sensor_registration()
        sample(40)
        wait_until(qapp, lambda: controller.external_registration_availability == "current" and counters.values == {"battery_level": 40})
        controller.unregister_external_sensors()
        assert controller.external_registration_status == "unregistering"
        wait_until(qapp, close_started.is_set)
        assert not helper_started.is_set()
        assert counters.values == {"battery_level": 40}
        release_close.set()
        wait_until(qapp, helper_started.is_set)
        assert len(helper_observations) == 1
        assert helper_observations[0][0] == {}
        assert helper_observations[0][1] != threading.get_ident()
        calls = len(counters.calls)
        controller.unregister_external_sensors()
        controller.register_external_sensors()
        sample(41)
        assert controller.telemetry_export.snapshot()["values"]["battery_level"] == 41
        assert controller.external_registration_status == "unregistering"
        assert controller.rtss_status == "waiting"
        assert len(counters.calls) == calls
        release_helper.set()
        wait_until(qapp, lambda: controller.external_registration_status == "unregistered")
        assert controller.external_registration_availability == "absent"
        assert controller.rtss_status == "registration_required"
        assert counters.values == {}
        assert len(helper_observations) == 1
        assert store.path.read_bytes() == saved_settings
        controller.register_external_sensors()
        wait_until(qapp, lambda: controller.external_registration_availability == "current" and counters.values == {"battery_level": 41})
        assert controller.external_registration_status == "registered"
        assert store.path.read_bytes() == saved_settings
    finally:
        release_close.set()
        release_helper.set()
        controller.stop()


@pytest.mark.parametrize(("result", "availability", "status"), [
    ("cancelled", "current", "unregistration_cancelled"),
    ("unavailable", "current", "unregistration_failed"),
    ("setup_missing", "current", "unregistration_setup_missing"),
    ("unregistered", "legacy", "unregistration_failed"),
    ("unregistered", "unknown", "unregistration_failed"),
])
def test_external_removal_reports_outcome_and_resumes_only_a_current_provider(tmp_path, qapp, session_cache, monkeypatch, result, availability, status):
    counters = CounterReceiver()
    update = counters.update

    def unregister():
        counters.available = availability == "current"
        return result

    def update_counters(values):
        if not counters.available and availability == "unknown":
            return "unavailable"
        return update(values)

    monkeypatch.setattr(counters, "update", update_counters)
    monkeypatch.setitem(vars(controller_module), "unregister_performance_counters", unregister)
    monkeypatch.setitem(vars(controller_module), "external_sensor_registration", lambda: availability)
    store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings()
    store.save(replace(settings, telemetry_export=replace(settings.telemetry_export, rtss_mode="external")))
    controller = Controller(store, NoCredentials(), credential_cache=session_cache, counter_adapter=counters)
    try:
        controller.start()
        patch = TelemetryPatch(("battery_level",), (("battery_level", 40),))
        controller._completed("api", controller._generation, ("telemetry", patch), None)
        wait_until(qapp, lambda: counters.values == {"battery_level": 40})
        controller.unregister_external_sensors()
        wait_until(qapp, lambda: controller.external_registration_status == status)
        assert controller.external_registration_availability == availability
        assert counters.closed == 1
        if availability == "current":
            wait_until(qapp, lambda: controller.rtss_status == "publishing" and counters.values == {"battery_level": 40})
        else:
            assert controller.rtss_status == ("registration_required" if availability == "legacy" else "unavailable")
            assert counters.values == {}
        assert controller.external_registration_status == status
    finally:
        controller.stop()


def test_external_removal_cleanup_timeout_skips_elevation_and_can_retry(tmp_path, qapp, session_cache, monkeypatch):
    counters = CounterReceiver()
    removals = []

    def unregister():
        removals.append(counters.values)
        counters.available = False
        return "unregistered"

    monkeypatch.setitem(vars(controller_module), "unregister_performance_counters", unregister)
    monkeypatch.setitem(vars(controller_module), "external_sensor_registration", lambda: "current" if counters.available else "absent")
    monkeypatch.setattr(rtss_export, "EXTERNAL_RELEASE_TIMEOUT_SECONDS", 0.15)
    store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings()
    store.save(replace(settings, telemetry_export=replace(settings.telemetry_export, rtss_mode="external")))
    controller = Controller(store, NoCredentials(), credential_cache=session_cache, counter_adapter=counters)
    try:
        controller.start()
        patch = TelemetryPatch(("battery_level",), (("battery_level", 40),))
        controller._completed("api", controller._generation, ("telemetry", patch), None)
        wait_until(qapp, lambda: controller.rtss_status == "publishing")
        counters.allow_close = False
        controller.unregister_external_sensors()
        wait_until(qapp, lambda: controller.external_registration_status == "unregistration_failed")
        assert removals == []
        assert controller.external_registration_availability == "current"
        wait_until(qapp, lambda: controller.rtss_status == "publishing")
        counters.allow_close = True
        controller.unregister_external_sensors()
        wait_until(qapp, lambda: controller.external_registration_status == "unregistered")
        assert removals == [{}]
        assert controller.rtss_status == "registration_required"
    finally:
        counters.allow_close = True
        controller.stop()


def test_external_registration_probe_is_deduplicated_and_cannot_override_removal(tmp_path, qapp, session_cache, monkeypatch):
    probe_started = threading.Event()
    release_probe = threading.Event()
    threads = []
    osd = OsdReceiver()
    osd.available = True

    def detect():
        threads.append(threading.get_ident())
        if len(threads) == 1:
            probe_started.set()
            release_probe.wait(3)
            return "legacy"
        return "absent"

    monkeypatch.setitem(vars(controller_module), "external_sensor_registration", detect)
    monkeypatch.setitem(vars(controller_module), "unregister_performance_counters", lambda: "unregistered")
    store = SettingsStore(tmp_path / "settings.json")
    settings = AppSettings()
    store.save(replace(settings, telemetry_export=replace(settings.telemetry_export, rtss_mode="rtss")))
    controller = Controller(store, NoCredentials(), credential_cache=session_cache, rtss_adapter=osd)
    try:
        controller.start()
        patch = TelemetryPatch(("battery_level",), (("battery_level", 40),))
        controller._completed("api", controller._generation, ("telemetry", patch), None)
        wait_until(qapp, lambda: controller.rtss_status == "publishing" and osd.text == "EcoFlow | 40%")
        osd_calls_before_removal = len(osd.calls)
        assert controller.external_registration_availability is None
        controller.refresh_external_sensor_registration()
        wait_until(qapp, probe_started.is_set)
        controller.refresh_external_sensor_registration()
        assert len(threads) == 1
        assert threads[0] != threading.get_ident()
        controller.unregister_external_sensors()
        wait_until(qapp, lambda: controller.external_registration_status == "unregistered")
        assert controller.external_registration_availability == "absent"
        assert controller.rtss_status == "publishing" and osd.text == "EcoFlow | 40%"
        assert None not in osd.calls[osd_calls_before_removal:]
        release_probe.set()
        wait_until(qapp, lambda: len(threads) == 3 and not controller._external_registration_probe_pending)
        assert controller.external_registration_availability == "absent"
        assert controller.external_registration_status == "unregistered"
    finally:
        release_probe.set()
        controller.stop()
