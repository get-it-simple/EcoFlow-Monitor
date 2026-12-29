from dataclasses import replace
from types import SimpleNamespace

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog, QMessageBox
import pytest

from integration_fixtures import demo_integration
from qt_helpers import close_runtime, wait_until

from ecoflow_monitor import i18n
from ecoflow_monitor.adapters.integrations import IntegrationObservation, TransitionResult
from ecoflow_monitor.application import Application


@pytest.fixture
def runtime(tmp_path, qapp):
    instance = Application(tmp_path / "settings.json", native=False)
    try:
        yield instance
    finally:
        close_runtime(instance, qapp)


def tray_exit(runtime):
    return next(action for action in runtime.menu.actions() if action.text() == i18n.t("exit"))


def exit_deadline(qapp):
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: qapp.exit(81))
    timer.start(5000)
    return timer


@pytest.mark.parametrize("with_prompt", [False, True])
def test_one_tray_exit_after_activation_failure(runtime, qapp, monkeypatch, with_prompt):
    controller = runtime.controller
    module = replace(demo_integration(), enabled=True)
    controller.apply_settings(replace(controller.settings, integrations=(module,),
                                      widget=replace(controller.settings.widget, enabled=True)))
    runtime.open_dashboard()
    runtime.widget.reveal_button.setChecked(True)
    assert runtime.widget.isVisible() and runtime.widget.details.isVisible()

    observation = IntegrationObservation("integration_ready", executable="synthetic.exe")
    monkeypatch.setattr(controller.integration_adapter, "inspect", lambda *args: observation)
    failure = TransitionResult(False, phase="activation", step=1, error="integration_elevation_required", winerror=740)
    monkeypatch.setattr(controller.integration_adapter, "transition", lambda *args, **kwargs: failure)
    state = controller.integration_states[module.id]
    state.observation = observation
    controller.request_profile(module.id, module.profiles[0].id)
    wait_until(qapp, lambda: state.result is not None)
    assert state.result == failure
    if with_prompt:
        runtime._offer_elevation(module.id)
        wait_until(qapp, lambda: runtime.confirmations.dialog is not None)

    deadline = exit_deadline(qapp)
    QTimer.singleShot(0, tray_exit(runtime).trigger)
    try:
        assert qapp.exec() == 0
    finally:
        deadline.stop()
    assert runtime._stopped and controller._stopped
    assert runtime.confirmations.dialog is None
    assert not runtime.widget.isVisible() and not runtime.dashboard.isVisible()
    assert controller.store.load().widget.enabled


@pytest.mark.parametrize("choice,capacity", [("cancel", 2048), ("discard", 2048), ("save", 3000)])
def test_tray_exit_resolves_dirty_draft_once(runtime, qapp, monkeypatch, choice, capacity):
    runtime.open_dashboard(1)
    runtime.dashboard.capacity.setValue(3000)
    action = tray_exit(runtime)
    answered = []

    def choose(prompt):
        answered.append(prompt)
        action.trigger()
        next(button for button in prompt.buttons() if button.text() == i18n.t(choice)).click()
        return 0

    monkeypatch.setattr(QMessageBox, QDialog.exec.__name__, choose)
    action.trigger()
    assert len(answered) == 1
    assert runtime.controller.store.load().capacity_wh == capacity
    if choice == "cancel":
        assert runtime.dashboard.isVisible() and runtime.dashboard.capacity.value() == 3000
        assert not runtime._stopped
    else:
        assert runtime._stopped and not runtime.dashboard.isVisible()


def test_installer_signal_uses_application_exit(runtime, qapp, monkeypatch):
    from importlib import import_module

    class Guard(QObject):
        activation_requested = Signal()
        shutdown_requested = Signal()

    entry = import_module("ecoflow_monitor.__main__")
    guard = Guard()
    monkeypatch.setitem(vars(entry), "Application", lambda *args, **kwargs: runtime)
    monkeypatch.setitem(vars(entry), "enable_efficiency_mode", lambda: None)
    runtime.controller.update_widget(enabled=True)
    deadline = exit_deadline(qapp)
    QTimer.singleShot(0, guard.shutdown_requested.emit)
    try:
        assert entry._run_application(qapp, SimpleNamespace(smoke_test=False, debug=False),
                                      runtime.controller.store.path, guard, None) == 0
    finally:
        deadline.stop()
    assert runtime._stopped and runtime.controller.store.load().widget.enabled
