from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from ecoflow_monitor.adapters.hotkeys import HotkeyError, HotkeyIssue, HotkeyManager, effective_assignments, validate_bindings
from ecoflow_monitor.adapters.accent import AccentWatcher
from ecoflow_monitor.adapters.motion import MotionPreference
from ecoflow_monitor.adapters.process_events import ProcessExitNotifications, duplicate_wait_handle
from ecoflow_monitor.adapters.system_activity import SystemActivityWatcher
from ecoflow_monitor.adapters.windows import activate_window
from ecoflow_monitor.controller import Controller
from ecoflow_monitor.i18n import t
from ecoflow_monitor.integrations import hotkey_actions
from ecoflow_monitor.settings import AppSettings, SettingsStore
from ecoflow_monitor.system_activity import ActivityCancelled
from ecoflow_monitor.ui.common import app_icon, elevation_prompt, font_family
from ecoflow_monitor.ui.adaptive_widget import AdaptiveWidget
from ecoflow_monitor.ui.motion import motion_driver
from ecoflow_monitor.ui.dashboard import Dashboard
from ecoflow_monitor.ui.polling import SensorDemand
from ecoflow_monitor.ui.components import DialogChrome
from ecoflow_monitor.ui.theme import menu_style
from ecoflow_monitor.ui.hotkey_editor import hotkey_error_text
from ecoflow_monitor.ui.confirmations import ConfirmationCoordinator, ConfirmationRequest


class Application(QObject):
    def __init__(self, settings_path: Path, native: bool = True, controller: Controller | None = None, diagnostics=None, *, debug: bool = False):
        super().__init__()
        self.native = native
        self._startup_pending = False
        self.controller = controller if controller is not None else Controller(
            SettingsStore(settings_path), diagnostics=diagnostics, native_process_events=native)
        self.app = QApplication.instance()
        font = QFont(font_family())
        font.setPixelSize(14)
        self.app.setFont(font)
        if not hasattr(self.app, "ecoflow_dialog_chrome"):
            self.app.ecoflow_dialog_chrome = DialogChrome(self.app)
            self.app.installEventFilter(self.app.ecoflow_dialog_chrome)
        self.accent = AccentWatcher(self, native=native)
        self.app.ecoflow_accent = self.accent
        self.app.setQuitOnLastWindowClosed(False)
        self.app.setWindowIcon(app_icon())
        self.motion = MotionPreference(self, native)
        self.motion.changed.connect(self.controller.changed)
        self.motion_driver = motion_driver(self.controller, self)
        self.widget = AdaptiveWidget(self.controller, self.open_dashboard)
        self.widget.overlay.request = self.set_overlay
        self.main = self.mini = self.widget
        self.dashboard = Dashboard(self.controller, lambda: self.controller.update_widget(enabled=True), debug=debug)
        self.window = self.dashboard
        self.motion_driver.control_surfaces((self.dashboard, self.widget))
        self.confirmations = ConfirmationCoordinator(self.dashboard, self)
        self.controller.interactions = self.confirmations
        self.controller.task_finished.connect(self.confirmations.finish)
        self._automatic_helpers_allowed = True
        self.controller.unsupported_device.connect(self._notify_unsupported)
        self.dashboard.diagnostics_requested.connect(self._offer_diagnostics)
        self.sensor_demand = SensorDemand(self.controller, self.dashboard, self.widget)
        self.dashboard.setWindowIcon(app_icon())
        self.dashboard.preflight = self.preflight_settings
        self.dashboard.preview_changed.connect(self.preview)
        self.hotkeys = HotkeyManager(self)
        self.hotkeys.triggered.connect(self.hotkey)
        self._dialog = self.dashboard
        self._stopped = False
        self._exit_requested = False
        self._started = False
        self._hotkey_notice = ""
        self._hotkey_signature = None
        self._elevation_checked = {}
        self._elevation_prompted = {}
        self._activity_paused = False
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.menu = QMenu()
        self.menu.setStyleSheet(menu_style())
        self._helper_actions = {}
        self._helper_exits = ProcessExitNotifications(self) if native else None
        if self._helper_exits is not None:
            self._helper_exits.exited.connect(self._sync_menu)
        self.menu.aboutToShow.connect(self._sync_menu)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(self.activate_existing_window)
        self.dashboard.startup_requested.connect(self.prepare_connections)
        self.controller.credentials_expired.connect(self._notify_credentials_expired)
        self.controller.preferences_changed.connect(self.preferences)
        self.controller.changed.connect(self._check_elevation)
        self.controller.task_finished.connect(self._helper_task_finished)
        self.window.visibility_changed.connect(self._sync_menu)
        self.controller.elevation_needed.connect(self._queue_elevation)
        self.app.aboutToQuit.connect(self.stop)
        self.activity_watcher = SystemActivityWatcher(self, native=native)
        self.activity_watcher.changed.connect(self.controller.set_system_activity)
        self.activity_watcher.clock_changed.connect(self.controller.wake)
        self.controller.system_activity_changed.connect(self._system_activity_changed)
        self.preferences()

    def _system_activity_changed(self, activity):
        if activity.paused == self._activity_paused:
            return
        self._activity_paused = activity.paused
        self.confirmations.set_paused(activity.paused)
        self.dashboard.onepassword.set_paused(activity.paused)
        if activity.paused:
            if self._helper_exits is not None:
                self._helper_exits.clear()
        else:
            self._elevation_checked.clear()
            self._sync_menu()
            self.dashboard.refresh_visible_log_status()

    def _notify_credentials_expired(self):
        if self.native and self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
            self.tray.showMessage(t("onepassword_cache_expired_title"), t("onepassword_cache_expired"),
                                  QSystemTrayIcon.MessageIcon.Warning, 10000)

    def _notify_unsupported(self):
        self.controller.notice = "device_unsupported_help"
        if self.native and self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
            self.tray.showMessage(t("unsupported_device"), t("device_unsupported_help"),
                                  QSystemTrayIcon.MessageIcon.Warning, 10000)

    def _offer_diagnostics(self):
        serial = self.controller.settings.serial
        def accepted(done):
            done()
            self.controller.collect_diagnostics()
        self.confirmations.enqueue(ConfirmationRequest(
            ("diagnostics", serial), lambda owner: self._permission_prompt(owner, "device_diagnostics_title", t("device_diagnostics_prompt")),
            accepted, lambda: not self._stopped and self.controller.settings.serial == serial))

    @staticmethod
    def _permission_prompt(owner, title, text):
        prompt = QMessageBox(owner)
        prompt.setWindowTitle(t(title))
        prompt.setText(text)
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        prompt.setIcon(QMessageBox.Icon.Question)
        prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        prompt.button(QMessageBox.StandardButton.Yes).setText(t("confirmation_allow"))
        prompt.button(QMessageBox.StandardButton.No).setText(t("cancel"))
        prompt.setDefaultButton(QMessageBox.StandardButton.No)
        return prompt

    def activate_existing_window(self):
        if self._stopped or self.controller.system_activity.paused:
            return
        self.open_dashboard()
        target = self.confirmations.dialog or QApplication.activeModalWidget() or self.dashboard
        if target is not None:
            target.setWindowState(target.windowState() & ~Qt.WindowState.WindowMinimized)
            target.show()
        activate_window(target)

    def preferences(self):
        if self._stopped:
            return
        self.confirmations.invalidate()
        self._elevation_checked.clear()
        enabled = {module.id: replace(module, auto_enabled=False)
                   for module in self.controller.settings.integrations if module.enabled}
        self._elevation_prompted = {identity: target for identity, target in self._elevation_prompted.items()
                                   if enabled.get(identity) == target[0]}
        self.menu.clear()
        self.monitor_action = self.menu.addAction(t("open_dashboard"))
        self.monitor_action.setCheckable(True)
        self.monitor_action.triggered.connect(self.window.request_visibility)
        self.main_action = self.menu.addAction(t("adaptive_widget"))
        self.main_action.setCheckable(True)
        self.main_action.triggered.connect(lambda checked: self.controller.update_widget(enabled=checked))
        self.mini_action = self.main_action
        self.animations_action = self.menu.addAction(t("animations"))
        self.animations_action.setCheckable(True)
        self.animations_action.triggered.connect(
            lambda checked: self.controller.update_preferences(animations=checked))
        self.menu.addAction(t("settings"), self.open_settings)
        self.menu.addAction(t("recover_widgets"), self.recover_widgets)
        for overlay in (self.widget.overlay,):
            submenu = self.menu.addMenu(t("widget_controls"))
            for key, label in (("pinned", "pin_widget"), ("position_locked", "position_lock"), ("click_through", "click_through")):
                control = submenu.addAction(t(label))
                control.setCheckable(True)
                control.setChecked(getattr(overlay.preferences, key))
                control.triggered.connect(lambda checked, target=overlay, name=key: target.change(**{name: checked}))
        self._helper_actions = {}
        if self.native:
            for module in self.controller.settings.integrations:
                if module.enabled:
                    action = self.menu.addAction(t("integration_helper_start").format(name=module.label),
                                                 lambda checked=False, identity=module.id: self._offer_elevation(identity))
                    action.setCheckable(True)
                    self._helper_actions[module.id] = action
        self.menu.addSeparator()
        self.menu.addAction(t("exit"), self.request_exit)
        self.tray.setToolTip(t("app_title"))
        settings = self.controller.settings
        enabled_actions = self._enabled_hotkey_actions(settings)
        signature = effective_assignments(settings.hotkeys, enabled_actions)
        if self.native:
            if signature != self._hotkey_signature:
                self._hotkey_signature = signature
                failures = self.hotkeys.configure(settings.hotkeys, enabled_actions)
                self._hotkey_notice = self._registration_error(failures, settings) if failures else ""
            elif self.hotkeys.issues:
                self._hotkey_notice = hotkey_error_text(HotkeyError(self.hotkeys.issues), settings.integrations)
        recovery = next((binding for binding in self.controller.settings.hotkeys if binding.action == "recover_widgets"), None)
        ready = self.native and self.tray.isVisible() and recovery is not None and recovery.enabled and bool(recovery.combo) and "recover_widgets" in self.hotkeys._bindings.values()
        if self._started and not ready and self.controller.settings.widget.overlay.click_through:
            self.recover_widgets()
            self._hotkey_notice = t("click_through_unavailable")
        for overlay in (self.widget.overlay,):
            overlay.recovery_ready = ready
            overlay.apply()
        self.dashboard.monitoring.hotkey_notice = self._hotkey_notice
        self.dashboard.apply_appearance()
        self.widget.refresh()
        if self.dashboard is not None:
            self.dashboard.sync_runtime_overlays()
        self._sync_menu()

    def _sync_menu(self, *args):
        if self._stopped or not hasattr(self, "monitor_action"):
            return
        self.monitor_action.setChecked(self.window.isVisible())
        self.main_action.setChecked(self.controller.ui_settings.widget.enabled)
        self.animations_action.setChecked(self.controller.settings.animations)
        if self._activity_paused:
            return
        handles = set()
        adapter = self.controller.integration_adapter
        for module in self.controller.settings.integrations:
            action = self._helper_actions.get(module.id)
            if action is not None:
                observation = self.controller.integration_states[module.id].observation
                ready = observation.ready and adapter.helper_ready(module, observation.executable)
                action.setChecked(ready)
                action.setEnabled(observation.ready and not ready and "elevate:" + module.id not in self.controller._active)
                if ready and self._helper_exits is not None and hasattr(adapter, "helper_handle") and (handle := adapter.helper_handle(module, observation.executable)):
                    handles.add(handle)
        if self._helper_exits is not None:
            self._helper_exits.reconcile(handles, duplicate_wait_handle)

    def _helper_task_finished(self, kind):
        if kind.startswith("elevate:"):
            self._sync_menu()

    def _check_elevation(self):
        if not self.native or self._stopped or self.controller.system_activity.paused or not self._automatic_helpers_allowed:
            return
        from ecoflow_monitor.adapters.elevation_windows import requires_administrator
        for module in self.controller.settings.integrations:
            observation = self.controller.integration_states[module.id].observation
            if not module.enabled or not observation.ready:
                self._elevation_checked.pop(module.id, None)
                self._elevation_prompted.pop(module.id, None)
                continue
            module = replace(module, auto_enabled=False)
            target = (module, observation.executable)
            if self._elevation_checked.get(module.id) == target or "elevation_check:" + module.id in self.controller._active:
                continue
            self._elevation_checked[module.id] = target
            def check(path=observation.executable):
                return path if requires_administrator(path, Path(path).stat().st_mtime_ns) else None
            self.controller._submit("elevation_check:" + module.id, check)

    def _queue_elevation(self, identity):
        if self.native and self._automatic_helpers_allowed and not self.controller.system_activity.paused:
            QTimer.singleShot(0, lambda: self._offer_elevation(identity, automatic=True))

    def _offer_elevation(self, identity, automatic=False):
        if self._stopped or self.controller.system_activity.paused:
            return
        module = next((item for item in self.controller.settings.integrations if item.id == identity and item.enabled), None)
        if module is None:
            return
        observation = self.controller.integration_states[identity].observation
        executable = observation.executable
        if not observation.ready or self.controller.integration_adapter.helper_ready(module, executable):
            return
        module = replace(module, auto_enabled=False)
        target = (module, executable)
        if automatic and self._elevation_prompted.get(identity) == target:
            return
        if "elevate:" + identity in self.controller._active:
            return
        self._elevation_prompted[identity] = target
        def valid():
            current = next((item for item in self.controller.settings.integrations if item.id == identity and item.enabled), None)
            state = self.controller.integration_states.get(identity)
            return (not self._stopped and current is not None and replace(current, auto_enabled=False) == module
                    and state is not None and state.observation.ready and state.observation.executable == executable
                    and not self.controller.integration_adapter.helper_ready(current, executable))
        def accepted(done):
            if not valid() or self.controller.system_activity.paused:
                done()
                return
            epoch = self.controller._activity_epoch
            generation = self.controller._generation
            def current():
                return (valid() and not self.controller.system_activity.paused and epoch == self.controller._activity_epoch
                        and generation == self.controller._generation)
            def start():
                if not current():
                    raise ActivityCancelled()
                return self.controller.integration_adapter.start_elevated(module, current, executable=executable)
            self.controller._submit("elevate:" + identity, start)
            self._sync_menu()
        self.confirmations.enqueue(ConfirmationRequest("elevate:" + identity,
                                                      lambda owner: elevation_prompt(owner, module.label), accepted, valid))

    def _startup_consent(self):
        settings = self.controller.settings
        connection = bool(settings.serial or settings.onepassword_access_ref or self.controller.store.path.exists())
        modules = tuple(module for module in settings.integrations if module.enabled)
        if not connection and not modules:
            return
        operations = []
        if connection:
            operations.append(t("startup_onepassword" if settings.credential_source == "1password" else "startup_windows_keys"))
            operations.append(t("startup_device_list"))
        operations.extend(t("startup_helper").format(name=module.label) for module in modules)
        message = t("startup_consent_description") + "\n\n" + "\n".join("• " + item for item in operations)
        def accepted(done):
            done()
            self.controller.startup_pending = False
            self.controller.access_allowed = True
            if connection:
                self._startup_waiting_catalog = True
                self.controller._api_pending = bool(settings.serial)
                self.controller.discover(user_initiated=False)
            else:
                self._automatic_helpers_allowed = True
                self._check_elevation()
            self.controller.changed.emit()
        self._startup_waiting_catalog = False
        self.confirmations.enqueue(ConfirmationRequest("startup", lambda owner: self._permission_prompt(owner, "startup_consent_title", message),
                                                      accepted, lambda: not self._stopped))

    def _startup_catalog_finished(self, devices):
        if getattr(self, "_startup_waiting_catalog", False):
            self._startup_waiting_catalog = False
            self._automatic_helpers_allowed = True
            self._check_elevation()

    def start(self, autostart=False):
        self.activity_watcher.start()
        self.controller.set_system_activity(self.activity_watcher.state)
        if self.native and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.widget.refresh()
        self._started = True
        self.preferences()
        background = autostart and self.native and self.tray.isVisible()
        if not background:
            self.open_dashboard()
        if self.native:
            self._automatic_helpers_allowed = False
            self.controller.devices_ready.connect(self._startup_catalog_finished)
            self.controller.start(authorized=False)
            if background:
                self._startup_pending = True
                self.controller.startup_pending = True
                self.controller.changed.emit()
                if QSystemTrayIcon.supportsMessages():
                    self.tray.showMessage(t("app_title"), t("startup_action_required"), QSystemTrayIcon.MessageIcon.Information, 10000)
            else:
                self._startup_consent()

    def hotkey(self, action: str):
        if self._stopped or self.controller.system_activity.paused:
            return
        if action == "open_dashboard":
            self.open_dashboard()
        elif action == "recover_widgets":
            self.recover_widgets()
        elif action == "toggle_monitor":
            self.window.request_visibility(not self.window.isVisible())
        elif action in {"toggle_mini", "toggle_main"}:
            self.controller.update_widget(enabled=not self.controller.settings.widget.enabled)
        elif action.startswith("auto:"):
            integration_id = action.split(":", 1)[1]
            if integration_id not in self.controller.integration_states:
                return
            self.controller.set_auto(integration_id, not self.controller.module(integration_id).auto_enabled)
        elif action.startswith("profile:"):
            _, integration_id, profile_id = action.split(":")
            if integration_id not in self.controller.integration_states:
                return
            self.controller.request_profile(integration_id, profile_id)

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_dashboard()

    def open_settings(self):
        self.open_dashboard(1)

    def prepare_connections(self):
        if getattr(self.controller, "startup_pending", False):
            self._startup_pending = True
        self.activate_existing_window()

    def open_dashboard(self, page=None):
        if self._stopped:
            return
        if page is not None:
            self.dashboard.navigation.setCurrentRow(page)
        self.dashboard.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, self.controller.system_activity.paused)
        self.dashboard.show()
        self.sensor_demand.refresh()
        if self.controller.system_activity.paused:
            return
        if self.app.activeModalWidget() is None:
            self.dashboard.raise_()
            self.dashboard.activateWindow()
        if self._startup_pending:
            self._startup_pending = False
            self._startup_consent()
            self.controller.changed.emit()
        self.confirmations.raise_active()

    def preview(self, settings):
        if self._stopped or self.controller.preview == settings:
            return
        self.controller.preview = settings
        self.motion_driver.refresh()
        self.window.apply_appearance()
        self.widget.refresh()

    def preflight_settings(self, settings: AppSettings) -> Callable[[], None]:
        settings.validate()
        previous = self.controller.settings
        validate_bindings(settings.hotkeys)
        wants_passthrough = settings.widget.overlay.click_through
        if wants_passthrough and (not self.native or not self.tray.isVisible()):
            raise ValueError("click_through_unavailable")
        binding = next((item for item in settings.hotkeys if item.action == "recover_widgets"), None)
        if wants_passthrough and (binding is None or not binding.enabled or not binding.combo):
            raise ValueError("click_through_unavailable")
        needs_recovery = wants_passthrough and not previous.widget.overlay.click_through
        hotkey_rollback = self._stage_hotkeys(previous, settings, needs_recovery) if self.native else None
        startup_rollback = None

        def rollback():
            try:
                if startup_rollback is not None:
                    startup_rollback()
            finally:
                if hotkey_rollback is not None:
                    hotkey_rollback()

        try:
            if wants_passthrough and "recover_widgets" not in self.hotkeys._bindings.values():
                raise ValueError("click_through_unavailable")
            if settings.start_with_windows != previous.start_with_windows:
                from ecoflow_monitor.adapters.startup import WindowsStartup, available
                if not self.native or not available():
                    raise ValueError("startup_packaged_only")
                try:
                    startup_rollback = WindowsStartup().configure(settings.start_with_windows)
                except OSError as error:
                    raise OSError("startup_registration_failed") from error
        except (OSError, ValueError):
            try:
                rollback()
            except (OSError, ValueError) as error:
                raise OSError("settings_rollback_failed") from error
            raise
        return rollback

    def _stage_hotkeys(self, previous: AppSettings, settings: AppSettings, needs_recovery: bool) -> Callable[[], None]:
        actions = self._enabled_hotkey_actions(settings)
        previous_actions = self._enabled_hotkey_actions(previous)
        old = effective_assignments(previous.hotkeys, previous_actions)
        requested = effective_assignments(settings.hotkeys, actions)
        registered = self.hotkeys.registered_assignments()
        reconfigure = requested != old or (needs_recovery and registered.get("recover_widgets") != requested.get("recover_widgets"))
        signature, issues, notice = self._hotkey_signature, self.hotkeys.issues, self._hotkey_notice
        registered_before = tuple(binding for binding in previous.hotkeys
                                  if binding.action in registered and registered[binding.action] == old.get(binding.action))
        if reconfigure:
            to_register = tuple(binding for binding in settings.hotkeys if binding.action in requested and (
                requested[binding.action] != old.get(binding.action) or binding.action in registered
                or (needs_recovery and binding.action == "recover_widgets")))
            failures = self.hotkeys.configure(to_register, actions)
            if failures:
                error = self._hotkey_error(failures, settings)
                self.hotkeys.issues = issues
                raise error
            attempted = {binding.action for binding in to_register}
            retained_issues = tuple(issue for issue in issues if issue.action in requested
                                    and requested[issue.action] == old.get(issue.action)
                                    and issue.action not in attempted)
            self.hotkeys.issues = retained_issues
            self._hotkey_notice = hotkey_error_text(HotkeyError(retained_issues), settings.integrations) if retained_issues else ""
        self._hotkey_signature = requested

        def rollback():
            try:
                if reconfigure:
                    failures = self.hotkeys.configure(registered_before, previous_actions)
                    if failures:
                        raise self._hotkey_error(failures, previous)
            finally:
                self._hotkey_signature = signature
                self.hotkeys.issues = issues
                self._hotkey_notice = notice

        return rollback

    @staticmethod
    def _enabled_hotkey_actions(settings: AppSettings) -> set[str]:
        return set(hotkey_actions(tuple(module for module in settings.integrations if module.enabled)))

    def _hotkey_error(self, failures, settings):
        issues = self.hotkeys.issues or tuple(HotkeyIssue(action, next((binding.combo for binding in settings.hotkeys if binding.action == action), ""), "hotkey_registration_failed") for action in failures)
        return HotkeyError(issues)

    def _registration_error(self, failures, settings):
        return hotkey_error_text(self._hotkey_error(failures, settings), settings.integrations)

    def set_overlay(self, kind, preferences):
        if kind not in {"widget", "main", "mini"}:
            return False
        previous_overlay = self.controller.settings.widget.overlay
        edits = tuple(name for name in preferences.__dataclass_fields__ if getattr(previous_overlay, name) != getattr(preferences, name))
        settings = replace(self.controller.settings, widget=replace(self.controller.settings.widget, overlay=preferences))
        try:
            rollback = self.preflight_settings(settings) if preferences.click_through else lambda: None
            try:
                self.controller.update_widget(overlay=preferences, overlay_fields=edits)
            except OSError:
                rollback()
                raise
        except (ValueError, OSError) as error:
            self._hotkey_notice = hotkey_error_text(error, settings.integrations) if isinstance(error, HotkeyError) else t(str(error))
            self.dashboard.monitoring.hotkey_notice = self._hotkey_notice
            self.dashboard.refresh()
            self.widget.overlay.apply()
            return False
        return True

    def recover_widgets(self):
        self.controller.update_widget(overlay=replace(self.controller.settings.widget.overlay, click_through=False), overlay_fields=("click_through",))

    def request_exit(self):
        if self._stopped or self._exit_requested:
            return
        self._exit_requested = True
        try:
            if self.dashboard.confirm_close():
                self.stop()
                self.app.exit(0)
        finally:
            self._exit_requested = False

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        self.activity_watcher.stop()
        if self._helper_exits is not None:
            self._helper_exits.clear()
        self.confirmations.close()
        self.motion_driver.stop()
        if self.dashboard is not None:
            self.dashboard._draft_timer.stop()
            self.dashboard._geometry_timer.stop()
            self.dashboard._screen_tracker.stop()
            self.dashboard._close_credentials()
            self.dashboard.hide()
        if self._dialog is not None and self._dialog is not self.dashboard:
            self._dialog.reject()
        self.controller.preview = None
        self.accent.stop()
        self.motion.stop()
        if getattr(self.app, "ecoflow_accent", None) is self.accent:
            del self.app.ecoflow_accent
        self.hotkeys.stop()
        self.dashboard._focus_binding.stop()
        self.widget.stop()
        self.tray.hide()
        self.dashboard._save_geometry()
        self.dashboard._quitting = True
        self.window._geometry_timer.stop()
        self.controller.stop()
        self.window.close()
        self.widget.close()
