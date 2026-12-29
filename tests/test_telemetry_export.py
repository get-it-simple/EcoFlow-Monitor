from contextlib import contextmanager
from dataclasses import replace
from http.client import HTTPConnection
import json
import math
import socket
import subprocess
import sys
import threading

import httpx
import pytest
from qt_helpers import wait_until

from ecoflow_monitor.adapters.ecoflow import Credentials, EcoFlowClient
from ecoflow_monitor.adapters.ecoflow_mqtt import decode_report
from ecoflow_monitor.adapters.integrations import IntegrationAdapter, IntegrationObservation
from ecoflow_monitor.controller import Controller
from ecoflow_monitor.domain import ConnectionState
from ecoflow_monitor.integrations import IntegrationDefinition, IntegrationProfile, Reaction
from ecoflow_monitor.polling import TelemetryPatch
from ecoflow_monitor.settings import AppSettings, ExportPreferences, SettingsStore
from ecoflow_monitor.system_activity import SystemActivity
from ecoflow_monitor.telemetry_export import TelemetryExport, sanitize_export
from ecoflow_monitor.ui.settings_window import SettingsWindow
from scripts.prometheus_bridge import Bridge


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def request(port, path, **headers):
    with http_connection(port) as connection:
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            yield response


@contextmanager
def http_connection(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        yield connection
    finally:
        connection.close()


def snapshot(port):
    with request(port, "/v1/telemetry") as response:
        assert response.status == 200
        return json.load(response)


def next_event(response):
    line = response.readline()
    assert line.startswith(b"data: ")
    assert response.readline() == b"\n"
    return json.loads(line[6:])


def test_export_settings_default_and_round_trip():
    data = AppSettings().to_dict()
    data.pop("telemetry_export")
    data.pop("rtss_export")
    assert AppSettings.from_dict(data).telemetry_export == ExportPreferences()
    data["telemetry_export"] = {
        "enabled": True, "port": 12345, "mode": "interval", "interval_seconds": 12,
        "raw": True, "commands": True, "show_private": True,
    }
    settings = AppSettings.from_dict(data)
    assert AppSettings.from_dict(settings.to_dict()) == settings
    for changes in ({"port": True}, {"port": 0}, {"interval_seconds": 3601}, {"mode": "invalid"}, {"commands": 1}):
        with pytest.raises(ValueError, match="export_invalid"):
            AppSettings.from_dict({**data, "telemetry_export": changes})


def test_rtss_export_preference_defaults_off_and_round_trips_in_schema_four():
    settings = AppSettings()
    assert settings.telemetry_export.rtss_mode == "off"

    data = settings.to_dict()
    assert data["version"] == 4
    assert "rtss_mode" not in data["telemetry_export"]
    data["rtss_export"] = {"enabled": True}
    restored = AppSettings.from_dict(data)
    assert restored.telemetry_export.rtss_mode == "rtss"
    assert AppSettings.from_dict(restored.to_dict()) == restored

    legacy_data = {**data, "version": 3, "telemetry_export": {"enabled": True}}
    legacy_data.pop("rtss_export")
    migrated = AppSettings.from_dict(legacy_data)
    assert migrated.telemetry_export.enabled is True
    assert migrated.telemetry_export.rtss_mode == "off"

    external = replace(settings, telemetry_export=ExportPreferences(rtss_mode="external"))
    assert external.to_dict()["rtss_export"] == {"mode": "external", "enabled": False}
    assert AppSettings.from_dict(external.to_dict()) == external

    with pytest.raises(ValueError, match="export_invalid"):
        ExportPreferences.from_dict({"rtss_enabled": 1})


@pytest.mark.parametrize("show_private", [False, True])
@pytest.mark.parametrize("show_serial", [False, True])
def test_privacy_options_are_independent_and_keep_unknown_fields(show_private, show_serial):
    prefs = ExportPreferences(show_private=show_private, show_serial=show_serial)
    data = {
        "pd.sn": "SYNTHETIC-SERIAL", "sn_copy": "copy SYNTHETIC-SERIAL", "person.email": "example@example.test",
        "vendor": {"unrecognized": [0, "example@example.test", "synthetic-password", "synthetic-key", "synthetic-broker"]},
        "certificateAccount": "synthetic-broker", "clientSecret": "synthetic-password",
        "deviceName": "Custom name", "unrecognized_name": "Custom name",
    }
    result = sanitize_export(data, prefs, serial="SYNTHETIC-SERIAL", secrets=("synthetic-key",))
    assert result["pd.sn"] == ("SYNTHETIC-SERIAL" if show_serial else "[REDACTED]")
    assert result["sn_copy"] == ("copy SYNTHETIC-SERIAL" if show_serial else "copy [REDACTED]")
    assert result["person.email"] == ("example@example.test" if show_private else "[REDACTED]")
    assert result["unrecognized_name"] == ("Custom name" if show_private else "[REDACTED]")
    assert result["vendor"]["unrecognized"] == [
        0, "example@example.test" if show_private else "[REDACTED]", "[REDACTED]", "[REDACTED]", "[REDACTED]",
    ]
    assert result["clientSecret"] == result["certificateAccount"] == "[REDACTED]"


def test_live_feeds_have_no_replay_and_reconfigure_privacy():
    port = free_port()
    prefs = ExportPreferences(enabled=True, port=port, raw=True, commands=True, show_serial=True)
    service = TelemetryExport(prefs)
    service.configure(prefs, active=True, serial="SYNTHETIC-SERIAL", device_name="Synthetic")
    try:
        with request(port, "/v1/telemetry/stream") as response:
            assert response.status == 200
            service.publish("connected", "mqtt", {"input_power": 0}, {"input_power": math.inf}, "Synthetic")
            assert next_event(response)["values"] == {"input_power": 0}
        service.emit("commands", {"event": "past"})
        with request(port, "/v1/commands") as response:
            assert response.status == 200
            service.emit("commands", {"event": "started", "integration_id": "synthetic"})
            assert next_event(response)["event"] == "started"
        with request(port, "/v1/telemetry/raw") as response:
            assert response.status == 200
            decode_report(b'{"unknown":42}', lambda payload: service.emit("raw", {"source": "mqtt", "payload": payload}))
            event = next_event(response)
            assert event["payload"] == {"unknown": 42} and event["serial_number"] == "SYNTHETIC-SERIAL"
            service.configure(replace(prefs, show_serial=False), active=True, serial="SYNTHETIC-SERIAL", device_name="Synthetic")
            assert response.readline() == b""
        with request(port, "/v1/telemetry/raw", Host="example.test") as response:
            assert response.status == 403
        with request(port, "/v1/telemetry/raw", Origin="https://example.test") as response:
            assert response.status == 403
        with request(port, "/v1/telemetry/raw") as response:
            service.emit("raw", {"source": "mqtt", "payload": {"sn": "SYNTHETIC-SERIAL"}})
            event = next_event(response)
            assert event["payload"]["sn"] == "[REDACTED]" and "serial_number" not in event
    finally:
        service.stop()


def test_occupied_port_and_bridge_scrape_drop_expired_values():
    clock = [100.0]
    prefs = ExportPreferences(enabled=True, port=free_port())
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", prefs.port))
        occupied.listen()
        service = TelemetryExport(prefs, lambda: clock[0])
        service.configure(prefs, active=True, serial="", device_name="")
        assert service.error and not service.running
    service.configure(prefs, active=True, serial="", device_name="")
    assert service.running and not service.error
    try:
        service.publish("connected", "https", {"input_power": 0, "usb_c1": -5}, {"input_power": 110, "usb_c1": 105}, "")
        with Bridge(0, prefs.port) as bridge:
            runner = threading.Thread(target=bridge.serve_forever, daemon=True, kwargs={"poll_interval": 0.01})
            runner.start()
            try:
                with request(bridge.server_port, "/metrics") as response:
                    assert response.status == 200
                    assert response.headers["Content-Type"].startswith("text/plain; version=0.0.4")
                    body = response.read().decode()
                assert "ecoflow_monitor_input_power_watts 0\n" in body
                assert 'ecoflow_monitor_port_watts{port="usb_c1"} -5\n' in body
                clock[0] = 106
                with request(bridge.server_port, "/metrics") as response:
                    assert b"usb_c1" not in response.read()
                service.stop()
                with request(bridge.server_port, "/metrics") as response:
                    assert b"ecoflow_monitor_up 0\n" in response.read()
            finally:
                bridge.shutdown()
                runner.join()
    finally:
        service.stop()


class MemoryCredentials:
    def read(self, reference):
        return Credentials("synthetic-access", "synthetic-secret")


def test_https_raw_and_normalized_export_with_closed_windows(tmp_path, qapp, session_cache):
    prefs = ExportPreferences(enabled=True, port=free_port(), raw=True)
    store = SettingsStore(tmp_path / "settings.json")
    store.save(replace(AppSettings(), serial="SYNTHETIC", telemetry_transport="https_only", telemetry_export=prefs,
                       device_profile_assignments=(("SYNTHETIC", "builtin:delta3max"),)))
    quota_requests = []
    release_quota = threading.Event()

    def handle(request):
        if request.url.path.endswith("list"):
            return httpx.Response(200, json={"code": "0", "data": [{"sn": "SYNTHETIC", "deviceName": "DELTA 3 MAX", "online": 1}]})
        quota_requests.append(json.loads(request.content)["params"]["quotas"])
        assert release_quota.wait(4)
        return httpx.Response(200, json={"code": "0", "data": {
            "powInSumW": 0, "powOutSumW": 20, "cmsBattSoc": 66, "unknown": "synthetic-secret",
        }})

    controller = Controller(store, MemoryCredentials(), client_factory=lambda cred: EcoFlowClient(cred, httpx.MockTransport(handle)),
                            credential_cache=session_cache)
    try:
        controller.set_sensor_demand("dashboard", ())
        controller.start()
        assert {"battery_level", "usb_c1", "minimum_discharge_level"} <= controller.polling.required
        with request(prefs.port, "/v1/telemetry/raw") as response:
            release_quota.set()
            event = next_event(response)
            assert event["payload"]["data"]["unknown"] == "[REDACTED]"
            assert event["payload"]["data"]["cmsBattSoc"] == 66
        wait_until(qapp, lambda: controller.connection == ConnectionState.LIVE)
        readings = snapshot(prefs.port)["values"]
        assert readings["battery_level"] == 66 and readings["input_power"] == 0
        assert "cmsBattSoc" not in readings and len(quota_requests) == 1
        controller.set_system_activity(SystemActivity(locked=True))
        assert not controller.telemetry_export.running
        controller.set_system_activity(SystemActivity())
        wait_until(qapp, lambda: controller.telemetry_export.running and len(quota_requests) > 1)
        wait_until(qapp, lambda: "battery_level" in snapshot(prefs.port)["values"])
    finally:
        release_quota.set()
        controller.stop()


def test_periodic_export_keeps_cadence_and_drops_invalid_readings(tmp_path, qapp, session_cache):
    prefs = ExportPreferences(enabled=True, port=free_port(), mode="interval", interval_seconds=15)
    store = SettingsStore(tmp_path / "settings.json")
    store.save(replace(AppSettings(), telemetry_export=prefs))
    clock = [100.0]
    controller = Controller(store, MemoryCredentials(), credential_cache=session_cache, clock=lambda: clock[0])
    try:
        controller.start()
        controller._next_api = math.inf

        def sample(battery):
            values = (("battery_level", battery),) if battery is not None else ()
            controller._completed("api", controller._generation, ("telemetry", TelemetryPatch(("battery_level",), values)), None)

        sample(40)
        assert "battery_level" not in snapshot(prefs.port)["values"]
        clock[0] = 115
        controller.tick()
        assert snapshot(prefs.port)["values"]["battery_level"] == 40
        sample(50)
        assert snapshot(prefs.port)["values"]["battery_level"] == 40
        sample(None)
        assert "battery_level" not in snapshot(prefs.port)["values"]
        clock[0] = 130
        sample(60)
        controller.tick()
        assert snapshot(prefs.port)["values"]["battery_level"] == 60
    finally:
        controller.stop()


def test_changing_sensor_output_keeps_an_http_stream_open(tmp_path, qapp, session_cache, monkeypatch):
    from ecoflow_monitor.adapters.performance_counters import PerformanceCounterAdapter
    from ecoflow_monitor.adapters.rtss import RtssAdapter

    monkeypatch.setattr(RtssAdapter, "update", lambda self, text: "waiting")
    monkeypatch.setattr(PerformanceCounterAdapter, "update", lambda self, values: "registration_required")
    store = SettingsStore(tmp_path / "settings.json")
    prefs = ExportPreferences(enabled=True, port=free_port())
    store.save(replace(AppSettings(), telemetry_export=prefs))
    controller = Controller(store, MemoryCredentials(), credential_cache=session_cache)
    try:
        controller.start()
        with request(prefs.port, "/v1/telemetry/stream") as response:
            assert next_event(response)["values"] == {}
            for mode, charge in (("rtss", 64), ("external", 65), ("off", 66)):
                controller.apply_settings(replace(controller.settings, telemetry_export=replace(prefs, rtss_mode=mode)))
                patch = TelemetryPatch(("battery_level",), (("battery_level", charge),))
                controller._completed("api", controller._generation, ("telemetry", patch), None)
                assert next_event(response)["values"]["battery_level"] == charge
    finally:
        controller.stop()


def test_export_settings_stage_options_until_save_and_reset(tmp_path, qapp, session_cache):
    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    window = SettingsWindow(controller)
    try:
        assert not window.export_controls.isEnabled()
        window.export_enabled.setChecked(True)
        window.export_port.setValue(12345)
        window.export_mode.setCurrentIndex(window.export_mode.findData("interval"))
        assert window.export_interval.isEnabled()
        window.export_switches["show_private"].setChecked(True)
        assert window.gather(False).telemetry_export == ExportPreferences(enabled=True, port=12345, mode="interval", show_private=True)
        assert not controller.settings.telemetry_export.enabled
        window.save()
        assert controller.store.load().telemetry_export.port == 12345
        assert controller.settings.telemetry_export.show_private
        assert not controller.settings.telemetry_export.show_serial
        window.export_switches["show_serial"].setChecked(True)
        window.load_draft()
        assert not window.export_switches["show_serial"].isChecked()
    finally:
        window.close()
        controller.stop()


def test_sensor_output_is_independent_staged_and_reset_with_export_settings(tmp_path, qapp, session_cache, monkeypatch):
    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    registration = []
    monkeypatch.setattr(controller, "register_external_sensors", lambda: registration.append(True))
    window = SettingsWindow(controller)
    try:
        assert not window.sensor_output_section.header.isChecked()
        assert window.sensor_output_section.body.isHidden()
        assert not window.http_export_section.header.isChecked()
        assert window.http_export_section.body.isHidden()
        assert not window.export_controls.isEnabled()
        assert window.rtss_mode.isEnabled()
        assert window.rtss_mode.accessibleName()
        assert [window.rtss_mode.itemData(index) for index in range(window.rtss_mode.count())] == ["off", "rtss", "external"]
        assert window.register_sensors.isHidden()

        window.sensor_output_section.set_expanded(True)
        assert not window.sensor_output_section.body.isHidden()
        assert window.http_export_section.body.isHidden()
        window.rtss_mode.setCurrentIndex(window.rtss_mode.findData("external"))
        window.http_export_section.set_expanded(True)
        assert not window.http_export_section.body.isHidden()
        assert not window.sensor_output_section.body.isHidden()
        window.sensor_output_section.set_expanded(False)
        assert window.sensor_output_section.body.isHidden()
        assert not window.http_export_section.body.isHidden()
        window.sensor_output_section.set_expanded(True)
        window.export_enabled.setChecked(True)
        assert window.gather(False).telemetry_export.enabled
        assert window.gather(False).telemetry_export.rtss_mode == "external"
        assert controller.settings.telemetry_export.rtss_mode == "off"
        assert not registration
        assert not window.register_sensors.isHidden()
        window.register_sensors.click()
        assert registration == [True]
        assert controller.settings.telemetry_export.rtss_mode == "off"

        window.save()
        assert controller.store.load().telemetry_export.rtss_mode == "external"
        assert controller.settings.telemetry_export.rtss_mode == "external"
        assert registration == [True]

        window.rtss_mode.setCurrentIndex(window.rtss_mode.findData("off"))
        window.export_enabled.setChecked(False)
        assert window.register_sensors.isHidden()
        assert window.gather(False).telemetry_export.rtss_mode == "off"
        assert not window.gather(False).telemetry_export.enabled
        window.load_draft()
        assert window.rtss_mode.currentData() == "external"
        assert window.export_enabled.isChecked()
    finally:
        window.close()
        controller.stop()


@pytest.mark.parametrize("availability", ["current", "legacy", "unknown"])
@pytest.mark.parametrize("mode", ["off", "rtss", "external"])
def test_external_sensor_removal_is_available_for_detected_registration_in_any_mode(
    tmp_path, qapp, session_cache, availability, mode
):
    from ecoflow_monitor.i18n import t

    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    window = SettingsWindow(controller)
    try:
        controller.external_registration_availability = availability
        window.rtss_mode.setCurrentIndex(window.rtss_mode.findData(mode))
        window._refresh_rtss_status()
        assert not window.unregister_sensors.isHidden()
        assert window.unregister_sensors.text() == t("export_external_unregister")
        assert window.unregister_sensors.accessibleName()

        controller.external_registration_status = "unregistering"
        window._refresh_rtss_status()
        assert not window.external_setup_status.isHidden()
        assert window.external_setup_status.text() == t("export_external_status_unregistering")
        assert not window.register_sensors.isEnabled()
        assert not window.unregister_sensors.isEnabled()
    finally:
        window.close()
        controller.stop()


def test_external_sensor_removal_button_hides_when_registration_is_absent(tmp_path, qapp, session_cache):
    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    window = SettingsWindow(controller)
    try:
        controller.external_registration_availability = "absent"
        window.rtss_mode.setCurrentIndex(window.rtss_mode.findData("off"))
        window._refresh_rtss_status()
        assert window.unregister_sensors.isHidden()
    finally:
        window.close()
        controller.stop()


def test_external_sensor_registration_refreshes_when_settings_shows_or_service_tab_opens(
    tmp_path, qapp, session_cache, monkeypatch
):
    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    refreshes = []
    monkeypatch.setattr(controller, "refresh_external_sensor_registration", lambda: refreshes.append(True))
    window = SettingsWindow(controller)
    try:
        window.show()
        qapp.processEvents()
        assert refreshes == [True]
        window.connection_tabs.setCurrentIndex(window.service_tab_index)
        assert refreshes == [True, True]
    finally:
        window.close()
        controller.stop()


@pytest.mark.parametrize("status", [
    "unregistered", "unregistration_cancelled", "unregistration_failed", "unregistration_setup_missing",
])
def test_external_sensor_removal_feedback_remains_visible_after_mode_change(tmp_path, qapp, session_cache, status):
    from ecoflow_monitor.i18n import t

    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    window = SettingsWindow(controller)
    try:
        controller.external_registration_availability = "absent"
        controller.external_registration_status = status
        window.rtss_mode.setCurrentIndex(window.rtss_mode.findData("off"))
        window._refresh_rtss_status()
        assert window.unregister_sensors.isHidden()
        assert not window.external_setup_status.isHidden()
        assert window.external_setup_status.text() == t(f"export_external_status_{status}")
    finally:
        window.close()
        controller.stop()


@pytest.mark.parametrize("approve", [False, True])
def test_external_sensor_removal_confirmation_defaults_to_cancel_and_preserves_draft(
    tmp_path, qapp, session_cache, monkeypatch, approve
):
    from ecoflow_monitor.i18n import t

    controller = Controller(SettingsStore(tmp_path / "settings.json"), MemoryCredentials(), credential_cache=session_cache)
    called = []
    monkeypatch.setattr(controller, "unregister_external_sensors", lambda: called.append(True))
    controller.external_registration_availability = "current"
    window = SettingsWindow(controller)
    prompts = []
    monkeypatch.setattr(
        "ecoflow_monitor.ui.settings_window.confirm",
        lambda parent, message, title_key, action_label_key: prompts.append((parent, message, title_key, action_label_key)) or approve,
    )
    try:
        window.export_port.setValue(12345)
        window.rtss_mode.setCurrentIndex(window.rtss_mode.findData("rtss"))
        window._confirm_unregister_external_sensors()
        assert prompts == [(
            window, t("export_external_unregister_confirmation"),
            "export_external_unregister_title", "export_external_unregister",
        )]
        assert called == ([True] if approve else [])
        assert window.gather(False).telemetry_export.port == 12345
        assert window.gather(False).telemetry_export.rtss_mode == "rtss"
        assert window.export_port.value() == 12345
    finally:
        window.close()
        controller.stop()


def test_external_sensor_removal_confirmation_uses_destructive_action_and_cancel_default(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from ecoflow_monitor.ui import dialogs

    original_message_box = QMessageBox
    prompt_data = {}

    class Confirmation:
        ButtonRole = original_message_box.ButtonRole

        def __init__(self, parent):
            self.buttons = prompt_data["buttons"] = []

        def setWindowTitle(self, title):
            prompt_data["title"] = title

        def setText(self, message):
            prompt_data["message"] = message

        def setStyleSheet(self, stylesheet):
            prompt_data["styled"] = bool(stylesheet)

        def addButton(self, label, role):
            button = object()
            self.buttons.append((button, label, role))
            return button

        def setDefaultButton(self, button):
            prompt_data["default"] = button

        def exec(self):
            prompt_data["executed"] = True

        def clickedButton(self):
            return None

        def deleteLater(self):
            prompt_data["deleted"] = True

    monkeypatch.setitem(vars(dialogs), QMessageBox.__name__, Confirmation)
    assert not dialogs.confirm(
        None, "Remove only EcoFlow Monitor counters.",
        title_key="export_external_unregister_title", action_label_key="export_external_unregister",
    )
    remove_button, remove_label, remove_role = prompt_data["buttons"][0]
    cancel_button, cancel_label, cancel_role = prompt_data["buttons"][1]
    from ecoflow_monitor.i18n import t

    assert remove_label == t("export_external_unregister")
    assert remove_role == original_message_box.ButtonRole.DestructiveRole
    assert cancel_label == t("cancel")
    assert cancel_role == original_message_box.ButtonRole.RejectRole
    assert prompt_data["default"] is cancel_button
    assert prompt_data["styled"] and prompt_data["executed"] and prompt_data["deleted"]


@pytest.mark.parametrize(
    ("mode", "status", "translation_key"),
    (("off", "off", "export_rtss_status_off"), ("rtss", "waiting", "export_rtss_status_waiting"),
     ("rtss", "waiting_data", "export_rtss_status_waiting_data"), ("rtss", "publishing", "export_rtss_status_publishing"),
     ("rtss", "unavailable", "export_rtss_status_unavailable"),
     ("external", "registration_required", "export_external_status_registration_required")),
)
def test_rtss_export_status_uses_localized_controller_state(tmp_path, qapp, session_cache, mode, status, translation_key):
    from ecoflow_monitor.i18n import t

    store = SettingsStore(tmp_path / "settings.json")
    store.save(replace(AppSettings(), telemetry_export=ExportPreferences(rtss_mode=mode)))
    controller = Controller(store, MemoryCredentials(), credential_cache=session_cache)
    window = SettingsWindow(controller)
    try:
        controller.rtss_export.status = status
        window._refresh_rtss_status()
        assert window.rtss_status.text() == t(translation_key)
    finally:
        window.close()
        controller.stop()


def test_command_stream_reports_actual_manual_transition_without_arguments(tmp_path, qapp, session_cache, monkeypatch):
    prefs = ExportPreferences(enabled=True, port=free_port(), commands=True)
    profile = IntegrationProfile("active", "Active", Reaction(True, ("{app} --private-argument --watts={value:output_power}",)))
    module = IntegrationDefinition("synthetic", "Synthetic", enabled=True, executable=sys.executable,
                                   allow_launch=True, profiles=(profile,))
    store = SettingsStore(tmp_path / "settings.json")
    store.save(replace(AppSettings(), integrations=(module,), telemetry_export=prefs))
    adapter = IntegrationAdapter()
    ready = IntegrationObservation("integration_ready", executable=sys.executable)
    monkeypatch.setattr(adapter, "inspect", lambda *args: ready)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", run)
    controller = Controller(store, MemoryCredentials(), integration_adapter=adapter, credential_cache=session_cache)
    try:
        controller.start()
        with request(prefs.port, "/v1/commands") as response:
            controller.integration_states[module.id].observation = ready
            controller.request_profile(module.id, profile.id)
            assert controller.notice == "integration_values_unavailable" and not calls
            patch = TelemetryPatch(("output_power",), (("output_power", 12.25),))
            controller._completed("api", controller._generation, ("telemetry", patch), None)
            controller.request_profile(module.id, profile.id)
            start, finish = next_event(response), next_event(response)
            assert calls == [(sys.executable, "--private-argument", "--watts=12.25")]
            assert start["event"] == "started" and finish["event"] == "finished" and finish["success"]
            assert start["dispatch_id"] == finish["dispatch_id"]
            assert start["integration_id"] == "synthetic" and start["profile_id"] == "active" and start["trigger"] == "manual"
            assert start.keys() == {"version", "timestamp", "dispatch_id", "integration_id", "profile_id", "phase", "step", "trigger", "event"}
            assert finish.keys() == start.keys() | {"success", "error", "exit_code", "winerror"}
    finally:
        controller.stop()


@pytest.mark.design
@pytest.mark.parametrize("language", ["en", "uk"])
def test_export_controls_fit_in_scrollable_service_at_high_scale(tmp_path, qapp, session_cache, language):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from ecoflow_monitor.i18n import t

    store = SettingsStore(tmp_path / "settings.json")
    store.save(replace(AppSettings(), language=language, scale=1.5))
    controller = Controller(store, MemoryCredentials(), credential_cache=session_cache)
    window = SettingsWindow(controller)
    try:
        window.resize(880, 600)
        window.show()
        window.tabs.setCurrentIndex(0)
        window.connection_tabs.setCurrentIndex(window.service_tab_index)
        window.activateWindow()
        qapp.processEvents()
        window.sensor_output_section.header.setFocus()
        assert window.sensor_output_section.header.hasFocus()
        QTest.keyClick(window.sensor_output_section.header, Qt.Key.Key_Tab)
        assert window.http_export_section.header.hasFocus()
        QTest.keyClick(window.http_export_section.header, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
        assert window.sensor_output_section.header.hasFocus()
        QTest.keyClick(window.sensor_output_section.header, Qt.Key.Key_Space)
        assert window.sensor_output_section.body.isVisible()
        assert not window.http_export_section.body.isVisible()
        window.http_export_section.header.setFocus()
        assert window.http_export_section.header.hasFocus()
        QTest.keyClick(window.http_export_section.header, Qt.Key.Key_Space)
        assert window.http_export_section.body.isVisible()
        assert window.sensor_output_section.body.isVisible()
        window.export_enabled.setChecked(True)
        controller.external_registration_availability = "unknown"
        window.rtss_mode.setFocus()
        QTest.keyClick(window.rtss_mode, Qt.Key.Key_End)
        assert window.rtss_mode.currentData() == "external"
        qapp.processEvents()
        page = window.tabs.currentWidget()
        page.ensureWidgetVisible(window.rtss_mode, 0, 0)
        qapp.processEvents()
        assert window.rtss_mode.isVisible() and window.rtss_mode.accessibleName() == t("export_rtss_mode")
        assert page.viewport().rect().contains(window.rtss_mode.mapTo(page.viewport(), QPoint()))
        page.ensureWidgetVisible(window.register_sensors, 0, 0)
        qapp.processEvents()
        assert window.register_sensors.isVisible() and window.register_sensors.text() == t("export_external_register")
        assert page.viewport().rect().contains(window.register_sensors.mapTo(page.viewport(), QPoint()))
        page.ensureWidgetVisible(window.unregister_sensors, 0, 0)
        qapp.processEvents()
        assert window.unregister_sensors.isVisible() and window.unregister_sensors.text() == t("export_external_unregister")
        assert page.viewport().rect().contains(window.unregister_sensors.mapTo(page.viewport(), QPoint()))
        page.ensureWidgetVisible(window.export_switches["show_private"], 0, 0)
        qapp.processEvents()
        toggle = window.export_switches["show_private"]
        assert toggle.isVisible() and toggle.accessibleName() == t("export_show_private")
        assert page.horizontalScrollBar().maximum() == 0
        assert page.viewport().rect().contains(toggle.mapTo(page.viewport(), QPoint()))
    finally:
        window.close()
        controller.stop()
