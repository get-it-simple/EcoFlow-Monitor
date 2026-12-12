from datetime import datetime

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout

from ecoflow_monitor.i18n import get_current_language, t
from ecoflow_monitor.integrations import IntegrationDefinition
from ecoflow_monitor.ui.common import clamp_window, effective_scale, scaled_font
from ecoflow_monitor.ui.components import DesignDialog
from ecoflow_monitor.ui.resize import WindowResize
from ecoflow_monitor.ui.theme import settings_style
from ecoflow_monitor.ui.tokens import COLORS, RADIUS, SPACE, TOKENS


class IntegrationHistoryWindow(DesignDialog):
    def __init__(self, controller, trigger):
        super().__init__(trigger.window())
        self.controller = controller
        self.trigger = trigger
        self.integration_id = ""
        self._presentation = None
        self._scale = None
        self._status_labels: list[QLabel] = []
        self.setObjectName("settings_dialog")
        self.setModal(False)
        self.finished.connect(self.restore_trigger_focus)
        self.resize(TOKENS["dialog"]["referenceWidth"], 480)
        self.content = QVBoxLayout(self)
        self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.module_label = self.add_text(self.content, "", "section_title")
        self.empty_label = self.add_text(self.content, "", "secondary")
        self.rows = QVBoxLayout()
        self.content.addLayout(self.rows)
        self.resize_controls = WindowResize(self)

    def present(self, module: IntegrationDefinition, *, history_changed: bool = False) -> None:
        scale = effective_scale(self, self.controller.ui_settings.scale)
        presentation = (module.id, module.label, get_current_language(), scale)
        changed = presentation != self._presentation
        if not changed and not history_changed:
            return
        entries = self.controller.integration_history(module.id)
        different_module = module.id != self.integration_id
        self.integration_id = module.id
        self._presentation = presentation
        if changed:
            self.setWindowTitle(t("integration_history_title"))
            if self._framed:
                self.titlebar.title.setText(self.windowTitle())
                self.titlebar.close_button.setAccessibleName(t("close"))
                self.titlebar.close_button.setToolTip(t("close"))
            if scale != self._scale:
                self.configure_scale(scale)
            self.module_label.setText(module.label)
            self.empty_label.setText(t("integration_history_empty"))
        self.empty_label.setVisible(not entries)
        if changed or len(entries) < len(self._status_labels):
            self.clear_rows()
        for index, entry in enumerate(reversed(entries)):
            status = t(entry.status)
            if index < len(self._status_labels):
                label = self._status_labels[index]
                if label.text() != status:
                    label.setText(status)
                continue
            card = QFrame(self)
            card.setObjectName("card")
            row = QVBoxLayout(card)
            row.setContentsMargins(*(round(SPACE[3] * scale),) * 4)
            row.setSpacing(round(SPACE[1] * scale))
            timestamp = datetime.fromtimestamp(entry.started_at).strftime("%Y-%m-%d %H:%M:%S")
            source = t("automatic_mode" if entry.automatic else "source_manual")
            self.add_text(row, f"{timestamp} · {source}", "secondary")
            self.add_text(row, entry.profile_label, "row_title")
            self._status_labels.append(self.add_text(row, status))
            self.rows.insertWidget(0, card)
        if different_module and self._framed:
            self.content_scroll.verticalScrollBar().setValue(0)

    def configure_scale(self, scale: float) -> None:
        self._scale = scale
        scaled_font(self, scale)
        self.resize_controls.scale = scale
        self.setMinimumSize(QSize(round(320 * scale), round(240 * scale)).boundedTo(self.screen().availableGeometry().size()))
        if self._framed:
            self.setStyleSheet(settings_style(scale=scale) + f"QDialog#settings_dialog {{ background: transparent; }} QFrame#dialog_shell {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']}; border-radius: {RADIUS['window']}px; }}")
        self.content.setContentsMargins(*(round(TOKENS["dialog"]["padding"] * scale),) * 4)
        self.content.setSpacing(round(SPACE[3] * scale))
        self.rows.setSpacing(round(SPACE[2] * scale))
        self.resize_controls.layout()

    @staticmethod
    def add_text(layout: QVBoxLayout, text: str, role: str = "") -> QLabel:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.setObjectName(role)
        label.setText(text)
        layout.addWidget(label)
        return label

    def clear_rows(self) -> None:
        self._status_labels.clear()
        while self.rows.count():
            widget = self.rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

    def showEvent(self, event):
        super().showEvent(event)
        clamp_window(self)
        self.titlebar.close_button.setFocus()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._presentation = None
        self.clear_rows()
        self.content_scroll.verticalScrollBar().setValue(0)

    def restore_trigger_focus(self) -> None:
        window = self.trigger.window()
        if self.trigger.isVisible() and not window.isMinimized():
            window.activateWindow()
            self.trigger.setFocus(Qt.FocusReason.PopupFocusReason)
