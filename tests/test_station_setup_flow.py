from collections import deque
from dataclasses import replace
import threading

import httpx
import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QListWidget, QMessageBox, QPushButton

from ecoflow_monitor.adapters.ecoflow import Credentials, EcoFlowClient
from ecoflow_monitor.controller import Controller
from ecoflow_monitor.device_profiles import BASELINE, GUIDED, FieldMapping, QUOTA_ALL
from ecoflow_monitor import i18n
from ecoflow_monitor.i18n import t
from ecoflow_monitor.settings import SettingsStore
from ecoflow_monitor.station_setup import QuotaSample
from ecoflow_monitor.system_activity import SystemActivity
from ecoflow_monitor.ui.confirmations import ConfirmationCoordinator
from ecoflow_monitor.ui.settings_window import SettingsWindow
from qt_helpers import wait_until


DEVICE_LIST = "/iot-open/sign/device/list"


class SyntheticStore:
    def read(self, reference):
        return Credentials("synthetic-access", "synthetic-secret")


@pytest.fixture
def station_flow(tmp_path, qapp, session_cache, request):
    mode = getattr(request, "param", {})
    devices = [{"sn": "FIRST", "deviceName": "DELTA 3 MAX" if mode.get("supported") else "Unlisted station", "online": 1}]
    samples = deque([{"observedWatts": 321}])
    requests = []

    def handle(request):
        path = request.url.path
        requests.append((path, request.url.params.get("sn")))
        if path == DEVICE_LIST:
            return httpx.Response(200, json={"code": 0, "data": devices})
        assert path == QUOTA_ALL
        return httpx.Response(200, json={"code": 0, "data": samples.popleft()})

    store = SettingsStore(tmp_path / "settings.json")
    if mode.get("guided"):
        initial = replace(store.load(), serial="FIRST", device_profile_assignments=(("FIRST", GUIDED),),
                          guided_device_mappings=(("FIRST", (("input_power", FieldMapping((("observedWatts",),), ("observedWatts",))),)),))
        store.save(initial)
    controller = Controller(store, credential_store=SyntheticStore(), credential_cache=session_cache)
    controller.client_factory = lambda credentials: EcoFlowClient(credentials, httpx.MockTransport(handle))
    form = SettingsWindow(controller, debug=mode.get("debug", False))
    controller.interactions = ConfirmationCoordinator(form)
    form.show()
    try:
        yield form, controller, store, devices, samples, requests
    finally:
        form.reject()
        controller.interactions.close()
        controller.stop()
        form.deleteLater()
        qapp.processEvents()


def _answer_sample_prompt(form, qapp, button):
    coordinator = form.controller.interactions
    form.device_profiles.station_setup.click()
    wait_until(qapp, lambda: coordinator.dialog is not None)
    coordinator.dialog.button(button).click()


def _pick_observed_input(form, qapp):
    panel = form.device_profiles
    wait_until(qapp, lambda: panel._station_dialog is not None)
    dialog = panel._station_dialog

    def choose():
        picker = QApplication.activeModalWidget()
        fields = picker.findChild(QListWidget)
        fields.setCurrentRow(1)
        picker.findChild(QPushButton, "primary").click()

    QTimer.singleShot(0, choose)
    dialog.fields["input_power"]["button"].click()
    dialog.done_button.click()
    wait_until(qapp, lambda: panel._station_dialog is None)


@pytest.mark.parametrize("save", [False, True])
def test_guided_connection_requires_consent_and_stages_until_saved(station_flow, qapp, save):
    form, controller, store, _, _, requests = station_flow
    panel = form.device_profiles
    form.discover()
    wait_until(qapp, panel.station_setup.isEnabled)
    assert form.devices.currentData() == "FIRST"
    assert requests == [(DEVICE_LIST, None)]

    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.No)
    assert requests == [(DEVICE_LIST, None)]
    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.Yes)
    _pick_observed_input(form, qapp)
    assert requests == [(DEVICE_LIST, None), (QUOTA_ALL, "FIRST")]
    assert panel.profile.currentData() == GUIDED
    assert form.gather().guided_profile().fields[0][0] == "input_power"
    assert controller.settings.guided_device_mappings == ()
    assert not store.path.exists()

    if save:
        wait_until(qapp, form.save_button.isEnabled)
        form.save_button.click()
        persisted = store.load()
        assert persisted.serial == "FIRST"
        assert persisted.guided_profile().fields[0][1].sources == (("observedWatts",),)
    else:
        form.reject()
        assert not store.path.exists()
        assert controller.settings.guided_device_mappings == ()


def test_guided_connection_multiple_stations_and_empty_sample_require_explicit_retry(station_flow, qapp):
    form, _, _, devices, samples, requests = station_flow
    devices.append({"sn": "SECOND", "deviceName": "Second station", "online": 1})
    samples.appendleft({"private": "unsupported sample value"})
    form.discover()
    wait_until(qapp, lambda: form.discover_button.isEnabled())
    assert form.devices.currentIndex() == -1
    assert form.devices.currentText() == ""
    assert not form.device_profiles.station_setup.isEnabled()
    form.devices.setCurrentIndex(form.devices.findData("SECOND"))
    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.Yes)
    wait_until(qapp, lambda: form.device_profiles.station_status.text() == t("station_preview_empty"))
    assert requests == [(DEVICE_LIST, None), (QUOTA_ALL, "SECOND")]
    assert form.device_profiles._station_dialog is None
    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.Yes)
    wait_until(qapp, lambda: form.device_profiles._station_dialog is not None)
    assert requests == [(DEVICE_LIST, None), (QUOTA_ALL, "SECOND"), (QUOTA_ALL, "SECOND")]


def test_guided_connection_pause_invalidates_queued_confirmation(station_flow, qapp):
    form, controller, _, _, _, requests = station_flow
    form.discover()
    wait_until(qapp, form.device_profiles.station_setup.isEnabled)
    form.device_profiles.station_setup.click()
    wait_until(qapp, lambda: controller.interactions.dialog is not None)
    controller.set_system_activity(SystemActivity(locked=True))
    wait_until(qapp, lambda: controller.interactions.dialog is None)
    assert requests == [(DEVICE_LIST, None)]
    assert form.device_profiles._station_dialog is None
    assert not form.device_profiles.station_setup.isEnabled()


def test_guided_connection_credential_section_change_invalidates_consent_without_losing_draft(station_flow, qapp):
    form, controller, _, _, _, requests = station_flow
    form.access.setText("entered-access")
    form.secret.setText("entered-secret")
    form.discover()
    wait_until(qapp, form.device_profiles.station_setup.isEnabled)
    form.device_profiles.station_setup.click()
    wait_until(qapp, lambda: controller.interactions.dialog is not None)
    form.onepassword.source.setCurrentIndex(form.onepassword._onepassword_tab)
    wait_until(qapp, lambda: controller.interactions.dialog is None)
    assert requests == [(DEVICE_LIST, None)]
    assert form.access.text() == "entered-access"
    assert form.secret.text() == "entered-secret"
    assert form.onepassword.credential_source == "windows"
    assert not form.device_profiles.station_setup.isEnabled()


@pytest.mark.parametrize(("station_flow", "debug"), [({"debug": False, "supported": True}, False), ({"debug": True, "supported": True}, True)], indirect=["station_flow"])
@pytest.mark.parametrize("language", ["en", "uk"])
def test_debug_setup_is_available_for_supported_station_and_normal_setup_is_hidden(station_flow, qapp, language, debug):
    i18n.setup(language)
    form, _, _, _, _, requests = station_flow
    form.discover()
    wait_until(qapp, lambda: bool(form.controller.catalog))
    form.devices.setCurrentIndex(form.devices.findData("FIRST"))
    if debug:
        wait_until(qapp, form.device_profiles.station_setup.isVisible)
        assert form.device_profiles.station_setup.isEnabled()
        assert form.device_profiles.station_setup.text() == t("station_setup_action")
    else:
        assert not form.device_profiles.station_setup.isVisible()
    assert requests == [(DEVICE_LIST, None)]


@pytest.mark.parametrize("station_flow", [{"debug": True, "supported": True}], indirect=True)
def test_debug_setup_uses_confirmed_profile_hints_and_keeps_baseline_until_save(station_flow, qapp):
    form, controller, store, _, samples, requests = station_flow
    samples.clear()
    samples.append({"powInSumW": 321, "powOutSumW": 45, "cmsBattSoc": 60})
    form.discover()
    wait_until(qapp, lambda: bool(controller.catalog))
    form.devices.setCurrentIndex(form.devices.findData("FIRST"))
    original = controller.settings
    selected_device = form.device_profiles._selected_device()
    catalog = form.device_profiles.catalog
    assert form.gather().resolve_device_profile(catalog, selected_device).reference == BASELINE

    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.No)
    assert requests == [(DEVICE_LIST, None)]
    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.Yes)
    wait_until(qapp, lambda: form.device_profiles._station_dialog is not None)
    assert form.device_profiles._station_dialog.hint_button is not None
    form.device_profiles._station_dialog.hint_button.click()
    form.device_profiles._station_dialog.done_button.click()
    wait_until(qapp, lambda: form.device_profiles._station_dialog is None)

    assert requests == [(DEVICE_LIST, None), (QUOTA_ALL, "FIRST")]
    assert form.device_profiles.profile.currentData() == GUIDED
    assert controller.settings == original
    draft = form.gather()
    assert draft.guided_profile() is not None
    assert draft.device_profile_assignments == (("FIRST", GUIDED),)
    assert not store.path.exists()
    wait_until(qapp, form.save_button.isEnabled)
    form.save_button.click()
    persisted = store.load()
    assert persisted.guided_profile() is not None
    assert persisted.guided_profile().fields
    form.device_profiles.profile.setCurrentIndex(form.device_profiles.profile.findData(""))
    wait_until(qapp, form.save_button.isEnabled)
    form.save_button.click()
    assert controller.settings.resolve_device_profile(catalog, selected_device).reference == BASELINE
    assert store.load().resolve_device_profile(catalog, selected_device).reference == BASELINE


@pytest.mark.parametrize("station_flow", [{"debug": False, "supported": True, "guided": True}], indirect=True)
def test_normal_mode_can_edit_saved_guided_profile(station_flow, qapp):
    form, controller, store, _, samples, requests = station_flow
    samples.clear()
    samples.append({"differentWatts": 456})
    form.discover()
    wait_until(qapp, lambda: bool(controller.catalog))
    form.devices.setCurrentIndex(form.devices.findData("FIRST"))
    wait_until(qapp, form.device_profiles.station_setup.isVisible)
    assert form.device_profiles.profile.currentData() == GUIDED

    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.Yes)
    wait_until(qapp, lambda: form.device_profiles._station_dialog is not None)
    _pick_observed_input(form, qapp)
    assert requests == [(DEVICE_LIST, None), (QUOTA_ALL, "FIRST")]
    assert form.gather().guided_profile().fields[0][1].sources == (("differentWatts",),)
    assert controller.settings.guided_profile().fields[0][1].sources == (("observedWatts",),)
    wait_until(qapp, form.save_button.isEnabled)
    form.save_button.click()
    assert store.load().guided_profile().fields[0][1].sources == (("differentWatts",),)


@pytest.mark.parametrize("station_flow", [{"debug": True, "supported": True}], indirect=True)
def test_debug_selection_change_drops_pending_sample_result(station_flow, qapp):
    form, controller, _, devices, _, requests = station_flow
    devices.append({"sn": "SECOND", "deviceName": "DELTA 3 MAX", "online": 1})
    form.discover()
    wait_until(qapp, lambda: controller.catalog is not None and len(controller.catalog) == 2)
    form.devices.setCurrentIndex(form.devices.findData("FIRST"))

    entered, release = threading.Event(), threading.Event()
    class PendingClient:
        def preview_station(self, serial):
            entered.set()
            release.wait()
            return (QuotaSample(("powInSumW",), 321),)
    controller.client_factory = lambda credentials: PendingClient()
    _answer_sample_prompt(form, qapp, QMessageBox.StandardButton.Yes)
    try:
        wait_until(qapp, entered.is_set)
        form.devices.setCurrentIndex(form.devices.findData("SECOND"))
    finally:
        release.set()
    wait_until(qapp, lambda: "api" not in controller._active)
    assert form.device_profiles._station_dialog is None
    assert form.gather().guided_device_mappings == ()
    assert requests == [(DEVICE_LIST, None)]
