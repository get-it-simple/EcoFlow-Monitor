from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QMessageBox, QPlainTextEdit, QVBoxLayout, QWidget

from ecoflow_monitor.device_profiles import BASELINE, GUIDED, builtin_catalog, write_example
from ecoflow_monitor.i18n import t
from ecoflow_monitor.ui.common import action, hint
from ecoflow_monitor.ui.components import SelectField, SettingRow, Switch
from ecoflow_monitor.ui.confirmations import ConfirmationRequest
from ecoflow_monitor.ui.sections import CollapsibleSection
from ecoflow_monitor.ui.station_setup import StationMappingDialog


def profile_evidence(profile):
    return t("device_profile_working") if profile.source == "builtin" and profile.evidence == "working" else t("device_profile_documentation") if profile.evidence == "documentation" else t("device_profile_custom")


class DeviceProfilesPanel(QWidget):
    changed = Signal()

    def __init__(self, controller, preview_credentials, parent=None, *, debug: bool = False):
        super().__init__(parent)
        self.controller = controller
        self.catalog = builtin_catalog()
        self._preview_credentials = preview_credentials
        self._debug = debug
        self._assignments = {}
        self._guided = {}
        self._serial = ""
        self._devices = ()
        self._loading = False
        self._closed = False
        self._catalog_dirty = False
        self._scan_manual = False
        self._busy = False
        self._confirmation = None
        self._station_token = None
        self._station_prompt = None
        self._station_dialog = None
        self._station_loading = False
        self._station_error = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.profile = SelectField()
        self.profile.setAccessibleName(t("device_profile_selection"))
        layout.addWidget(SettingRow(t("device_profile_selection"), self.profile))
        self.detail = hint("")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setProperty("untranslated", True)
        layout.addWidget(self.detail)
        station_actions = QHBoxLayout()
        self.station_setup = action(t("station_setup_action"), self._request_station_sample)
        self.station_setup.setObjectName("station_setup_action")
        self.station_setup.enable_wrapping()
        self.station_cancel = action(t("cancel"), self.cancel_station_setup)
        station_actions.addWidget(self.station_setup)
        station_actions.addWidget(self.station_cancel)
        station_actions.addStretch()
        layout.addLayout(station_actions)
        self.station_status = hint("")
        self.station_status.setTextFormat(Qt.TextFormat.PlainText)
        self.station_status.setProperty("untranslated", True)
        layout.addWidget(self.station_status)
        self.support = CollapsibleSection(t("device_support_title"), self)
        layout.addWidget(self.support)
        self.support.content.addWidget(hint(t("device_profiles_description")))
        self.listing = QPlainTextEdit()
        self.listing.setReadOnly(True)
        self.listing.setAccessibleName(t("device_support_title"))
        self.support.content.addWidget(self.listing)
        self.enabled = Switch(t("device_profiles_enable"))
        self.support.content.addWidget(SettingRow(t("device_profiles_enable"), self.enabled))
        self.support.content.addWidget(hint(t("device_profiles_directory_hint")))
        row = QHBoxLayout()
        self.open_button = action(t("device_profiles_open"), self.open_directory)
        self.reload_button = action(t("device_profiles_reload"), lambda: self.scan(manual=True))
        row.addWidget(self.open_button)
        row.addWidget(self.reload_button)
        self.support.content.addLayout(row)
        self.examples = SelectField()
        self.examples.setAccessibleName(t("device_profile_example"))
        for example in self.catalog.examples:
            self.examples.addItem(example["name"], example["id"])
        self.support.content.addWidget(SettingRow(t("device_profile_example"), self.examples))
        self.example_detail = hint("")
        self.example_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.example_detail.setProperty("untranslated", True)
        self.support.content.addWidget(self.example_detail)
        self.add_button = action(t("device_profiles_add_example"), self.add_example)
        self.support.content.addWidget(self.add_button)
        self.support.content.addWidget(hint(t("device_profiles_example_hint")))
        self.status = hint("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setProperty("untranslated", True)
        self.support.content.addWidget(self.status)
        self.enabled.toggled.connect(self._enabled_changed)
        self.profile.currentIndexChanged.connect(self._profile_changed)
        self.examples.currentIndexChanged.connect(self._example_changed)
        controller.profiles_ready.connect(self._scanned)
        controller.profile_example_ready.connect(self._example_written)
        controller.station_preview_ready.connect(self._station_sample_ready)
        controller.changed.connect(self._station_controls)
        controller.system_activity_changed.connect(self._station_activity_changed)
        self._scan_timer = QTimer(self)
        self._scan_timer.setSingleShot(True)
        self._scan_timer.timeout.connect(self.scan)
        self._example_changed()
        self._station_controls()

    @property
    def busy(self):
        return (self._busy or self._confirmation is not None or self._scan_timer.isActive()
                or self._station_token is not None or self._station_dialog is not None)

    @property
    def catalog_changed(self):
        return self._catalog_dirty and self.catalog != self.controller.profile_catalog

    def load(self, settings):
        self.cancel_station_setup()
        self._loading = True
        self._assignments = dict(settings.device_profile_assignments)
        self._guided = dict(settings.guided_device_mappings)
        self._serial = ""
        self.enabled.setChecked(settings.custom_device_profiles)
        active = self.controller.profile_catalog
        self.catalog = active if active is not None and active.custom_enabled == settings.custom_device_profiles else replace(builtin_catalog(), custom_enabled=settings.custom_device_profiles)
        self._catalog_dirty = False
        self._loading = False
        self.support.set_expanded(False)
        self._populate()
        if settings.custom_device_profiles and active is None:
            self._scan_timer.start(0)

    def set_serial(self, serial):
        if serial == self._serial:
            return
        self.cancel_station_setup()
        self._serial = serial
        self._populate()

    def set_devices(self, devices):
        self.cancel_station_setup()
        self._devices = tuple(devices)
        self._refresh_detail()

    def settings_fields(self):
        return dict(custom_device_profiles=self.enabled.isChecked(), device_profile_assignments=tuple(sorted(self._assignments.items())),
                    guided_device_mappings=tuple(sorted(self._guided.items())))

    def _populate(self):
        reference = self._assignments.get(self._serial, "")
        with QSignalBlocker(self.profile):
            self.profile.clear()
            self.profile.addItem(t("device_profile_automatic"), "")
            for profile in self.catalog.profiles:
                if not profile.usable:
                    continue
                origin = t("device_profile_builtin") if profile.source == "builtin" else t("device_profile_user")
                self.profile.addItem(profile.name + " · " + origin, profile.reference)
                self.profile.setItemData(self.profile.count() - 1, profile_evidence(profile), Qt.ItemDataRole.ToolTipRole)
            if self._serial in self._guided:
                self.profile.addItem(t("station_setup_profile"), GUIDED)
            if reference and self.profile.findData(reference) < 0:
                self.profile.addItem(t("device_profile_unavailable") + " · " + reference, reference)
            self.profile.setCurrentIndex(max(0, self.profile.findData(reference)))
        self.profile.setEnabled(bool(self._serial) and not self._busy)
        self.listing.setPlainText("\n\n".join(profile.name + "\n" + profile_evidence(profile)
                                             + ("\n" + t("device_profile_incomplete") if not profile.usable else "") for profile in self.catalog.profiles))
        self._refresh_detail()
        self._controls()

    def _refresh_detail(self):
        reference = self.profile.currentData()
        device = self._selected_device()
        profile = self.catalog.resolve(reference, device.model_id if device else "", device.name if device else "")
        if reference == GUIDED and self._serial in self._guided:
            text = t("station_setup_selected").format(count=len(self._guided[self._serial]))
        else:
            text = (profile.name + " · " + profile_evidence(profile)) if profile else t("device_profile_unavailable") if reference else t("device_profile_automatic_hint")
        self.detail.setText(text)
        self._station_controls()

    def _profile_changed(self):
        if self._loading:
            return
        self.cancel_station_setup()
        reference = self.profile.currentData()
        if self._serial:
            if reference:
                self._assignments[self._serial] = reference
            else:
                self._assignments.pop(self._serial, None)
        self._refresh_detail()
        self.changed.emit()

    def _selected_device(self):
        return next((item for item in self._devices if item.serial == self._serial), None)

    def _station_controls(self):
        reference = self._assignments.get(self._serial, "")
        device = self._selected_device()
        profile = self.catalog.resolve(reference, device.model_id, device.name) if device else None
        can_set_up = device is not None and (profile is None or self._debug)
        visible = not self._closed and (reference == GUIDED or can_set_up)
        source = self._preview_credentials() if visible else None
        can_read = device is not None and source is not None and self.controller.can_preview_station(self._serial, *source)
        key = "station_preview_retry" if self._station_error else "station_setup_edit" if reference == GUIDED else "station_setup_action"
        self.station_setup.setText(t(key))
        self.station_setup.setVisible(visible)
        self.station_setup.setEnabled(can_read and not self.busy)
        self.station_cancel.setVisible(visible and self._station_loading)
        status = ("station_preview_loading" if self._station_loading else self._station_error
                  or ("station_preview_discover" if not can_read and not self.controller.system_activity.paused else ""))
        self.station_status.setText(t(status) if visible and status else "")
        self.station_status.setVisible(bool(self.station_status.text()))

    def _station_activity_changed(self, activity):
        if activity.paused:
            self.cancel_station_setup()
        else:
            self._station_controls()

    def _request_station_sample(self):
        source = self._preview_credentials()
        serial = self._serial
        device = self._selected_device()
        if self.busy or device is None or source is None or not self.controller.can_preview_station(serial, *source):
            return
        token = object()
        self._station_token = token
        self._station_error = ""
        self._station_controls()
        self.changed.emit()

        def eligible_source():
            current = self._preview_credentials()
            if (self._station_token is token and self._serial == serial and not self._closed and current is not None
                    and self.controller.can_preview_station(serial, *current)):
                return current
            return None

        def prompt(parent):
            dialog = QMessageBox(parent)
            dialog.setWindowTitle(t("station_preview_confirm_title"))
            dialog.setText(t("station_preview_confirm").format(station=device.name))
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setIcon(QMessageBox.Icon.Question)
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.button(QMessageBox.StandardButton.Yes).setText(t("station_preview_read"))
            dialog.button(QMessageBox.StandardButton.No).setText(t("cancel"))
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            return dialog

        def accepted(done):
            self._station_prompt = None
            current = eligible_source()
            if current is not None:
                self._station_loading = True
                if not self.controller.preview_station(token, serial, *current):
                    self._station_sample_ready(token, None, "device_preview_failed")
                self._station_controls()
            else:
                rejected()
            done()

        def rejected():
            if token is self._station_token:
                self._station_prompt = None
                self.cancel_station_setup()

        coordinator = self.controller.interactions
        if coordinator is not None:
            coordinator.enqueue(ConfirmationRequest(token, prompt, accepted, lambda: eligible_source() is not None, rejected))
        else:
            dialog = prompt(self)
            self._station_prompt = dialog
            dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dialog.finished.connect(lambda answer: accepted(lambda: None) if answer == QMessageBox.StandardButton.Yes else rejected())
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.show()

    def _station_sample_ready(self, token, samples, error):
        if token is not self._station_token or self._closed:
            return
        self._station_token = None
        self._station_loading = False
        if error or not samples:
            self._station_error = error or "station_preview_empty"
        else:
            serial = self._serial
            device = self._selected_device()
            verified = self.catalog.resolve("", device.model_id, device.name) if device else None
            if verified is None or verified.reference != BASELINE or verified.evidence != "working":
                verified = None
            dialog = StationMappingDialog(samples, dict(self._guided.get(serial, ())), self, verified_profile=verified)
            self._station_dialog = dialog
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.finished.connect(lambda answer: self._station_mapping_finished(dialog, answer, serial))
            dialog.open()
        self._station_controls()
        self.changed.emit()

    def _station_mapping_finished(self, dialog, answer, serial):
        if dialog is not self._station_dialog:
            return
        self._station_dialog = None
        if answer == QDialog.DialogCode.Accepted and serial == self._serial:
            mappings = dialog.mappings()
            if mappings:
                self._guided[serial] = tuple(mappings.items())
                self._assignments[serial] = GUIDED
                self._populate()
        self._station_controls()
        self.changed.emit()

    def cancel_station_setup(self):
        token, prompt, dialog = self._station_token, self._station_prompt, self._station_dialog
        loading = self._station_loading
        self._station_token = self._station_prompt = self._station_dialog = None
        self._station_loading = False
        self._station_error = ""
        if loading:
            self.controller.cancel_station_preview()
        if prompt is not None:
            prompt.reject()
        if dialog is not None:
            dialog.reject()
        if token is not None and self.controller.interactions is not None:
            self.controller.interactions.invalidate()
        self._station_controls()
        self.changed.emit()

    def _example_changed(self):
        example = next((item for item in self.catalog.examples if item["id"] == self.examples.currentData()), None)
        if example is not None:
            complete = {"input_power", "output_power", "battery_level"} <= example["fields"].keys()
            self.example_detail.setText(t("device_profile_documentation") + ("\n" + t("device_profile_incomplete") if not complete else ""))

    def _controls(self):
        self.enabled.setEnabled(not self._busy and self._confirmation is None)
        self.reload_button.setEnabled(self.enabled.isChecked() and not self._busy)
        self.add_button.setEnabled(self.enabled.isChecked() and not self._busy)
        self.examples.setEnabled(self.enabled.isChecked() and not self._busy)
        self._station_controls()

    def _enabled_changed(self, checked):
        if self._loading:
            return
        if not checked:
            self.catalog = builtin_catalog()
            self._catalog_dirty = True
            self._populate()
            self.changed.emit()
            return
        with QSignalBlocker(self.enabled):
            self.enabled.setChecked(False)
        key = ("device-profiles", id(self))
        self._confirmation = key
        self._controls()
        self.changed.emit()

        def prompt(parent):
            dialog = QMessageBox(parent)
            dialog.setWindowTitle(t("device_profiles_warning_title"))
            dialog.setText(t("device_profiles_warning"))
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setIcon(QMessageBox.Icon.Warning)
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.button(QMessageBox.StandardButton.Yes).setText(t("device_profiles_confirm"))
            dialog.button(QMessageBox.StandardButton.No).setText(t("cancel"))
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            return dialog

        def accepted(done):
            self._confirmation = None
            with QSignalBlocker(self.enabled):
                self.enabled.setChecked(True)
            self.scan()
            self.changed.emit()
            done()

        def rejected():
            self._confirmation = None
            self._controls()
            self.changed.emit()

        coordinator = self.controller.interactions
        if coordinator is not None:
            coordinator.enqueue(ConfirmationRequest(key, prompt, accepted, lambda: not self._closed, rejected))
        else:
            dialog = prompt(self)
            self._confirmation = dialog
            dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
            dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dialog.finished.connect(lambda answer: accepted(lambda: None) if answer == QMessageBox.StandardButton.Yes else rejected())
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.show()

    def scan(self, manual=False):
        if self._closed:
            return
        self._scan_manual = manual
        self._busy = True
        self.status.setText(t("device_profiles_loading"))
        self._controls()
        self.profile.setEnabled(False)
        started = self.controller.scan_profiles(self.enabled.isChecked())
        if not started and "profiles" not in self.controller._active:
            self._busy = False
            self.status.setText(t("device_profile_read_error"))
            self._controls()
        self.changed.emit()

    def _scanned(self, catalog):
        if self._closed or not self._busy:
            return
        if catalog is not None and catalog.custom_enabled != self.enabled.isChecked():
            self._scan_timer.start(0)
            return
        self._busy = False
        if catalog is None:
            self.status.setText(t("device_profile_read_error"))
        else:
            self.catalog = catalog
            self._catalog_dirty = self._catalog_dirty or self._scan_manual
            self.status.setText("\n".join((filename + ": " if filename else "") + t(error) for filename, error in catalog.errors))
        self._populate()
        self.changed.emit()

    def open_directory(self):
        try:
            self.controller.profile_directory.mkdir(parents=True, exist_ok=True)
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.controller.profile_directory)))
        except OSError:
            opened = False
        if not opened:
            self.status.setText(t("device_profile_read_error"))

    def add_example(self):
        if self._busy or not self.enabled.isChecked() or self.controller.system_activity.paused or self.controller._stopped:
            return
        self._busy = True
        identifier = self.examples.currentData()
        self.controller._submit("profile_example", lambda: write_example(self.controller.profile_directory, identifier))
        self._controls()
        self.changed.emit()

    def _example_written(self, result, error):
        if self._closed:
            return
        self._busy = False
        if error is not None:
            self.status.setText(t("device_profile_write_error"))
            self._controls()
            self.changed.emit()
        else:
            self.scan(manual=True)

    def close_operations(self):
        self._closed = True
        self.cancel_station_setup()
        self._scan_timer.stop()
        if isinstance(self._confirmation, QMessageBox):
            self._confirmation.reject()
        if self.controller.interactions is not None:
            self.controller.interactions.invalidate()

    def hideEvent(self, event):
        self.cancel_station_setup()
        super().hideEvent(event)
