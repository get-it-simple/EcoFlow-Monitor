from typing import cast

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import QAbstractItemView, QAbstractSpinBox, QBoxLayout, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QListWidget, QMenu, QMessageBox, QPlainTextEdit, QScrollArea, QSizeGrip, QSizePolicy, QStyledItemDelegate, QStyle, QTableWidget, QTabWidget, QToolButton, QVBoxLayout, QWidget, QWidgetAction

from ecoflow_monitor.i18n import t
from ecoflow_monitor.ui.common import ActionButton, status_color, status_text, status_tooltip
from ecoflow_monitor.ui.reference_style import icon_path
from ecoflow_monitor.ui.tokens import COLORS, GEOMETRY, RADIUS, TOKENS
from ecoflow_monitor.ui.motion import motion_driver, paint_status_mark, status_motion_active
from ecoflow_monitor.ui.typography import ValueLabel, draw_outlined


class LinkButton(ActionButton):
    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setProperty("link", True)
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.enable_wrapping()
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def minimumSizeHint(self):
        return QSize(0, super().sizeHint().height())

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self.wrapped_height(width)


class Switch(QCheckBox):
    def __init__(self, text="", parent=None):
        super().__init__("", parent)
        self.setProperty("switch", True)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)


class NumberField(QDoubleSpinBox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)

    def sizeHint(self):
        size = super().sizeHint()
        size.setHeight(max(size.height(), round(GEOMETRY["field"] * max(0.5, self.font().pixelSize() / 14))))
        return size

    def minimumSizeHint(self):
        return self.sizeHint()

    def _layout_text(self):
        padding = round(12 * max(0.5, self.font().pixelSize() / 14))
        self.lineEdit().setGeometry(self.rect().adjusted(padding, 1, -padding, -1))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_text()

    def showEvent(self, event):
        super().showEvent(event)
        self._layout_text()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._layout_text()


class TextArea(QPlainTextEdit):
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setProperty("wide_field", "long")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return QSize(320, round(88 * max(0.5, self.font().pixelSize() / 14)))

    def minimumSizeHint(self):
        return QSize(0, self.sizeHint().height())


class SelectField(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(1)

    def showPopup(self):
        menu = QMenu(self)
        menu.setMinimumWidth(self.width())
        menu.setStyleSheet("QMenu { menu-scrollable: 1; }")
        search = None
        if self.count() > 12:
            search = QLineEdit(menu)
            search.setPlaceholderText(t("search_options"))
            search.setAccessibleName(t("search_options"))
            field = QWidgetAction(menu)
            field.setDefaultWidget(search)
            menu.addAction(field)
        actions = []
        for index in range(self.count()):
            action = menu.addAction(self.itemText(index))
            action.setCheckable(True)
            action.setChecked(index == self.currentIndex())
            action.setEnabled(bool(self.model().flags(self.model().index(index, self.modelColumn(), self.rootModelIndex())) & Qt.ItemFlag.ItemIsEnabled))
            action.setToolTip(self.itemData(index, Qt.ItemDataRole.ToolTipRole) or "")
            action.triggered.connect(lambda checked=False, selected=index: self.setCurrentIndex(selected))
            actions.append(action)
        if search is not None:
            search.textChanged.connect(lambda query: [action.setVisible(query.casefold() in action.text().casefold()) for action in actions])
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        menu.deleteLater()
        self.hidePopup()
        self.setFocus()


class ActionLayout(QBoxLayout):
    def __init__(self, parent=None):
        super().__init__(QBoxLayout.Direction.LeftToRight, parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(8)

    def _widgets(self):
        return [self.itemAt(index).widget() for index in range(self.count()) if self.itemAt(index).widget() is not None]

    def _preferred_width(self):
        return sum(widget.sizeHint().width() for widget in self._widgets()) + self.spacing() * max(0, len(self._widgets()) - 1)

    def minimumSize(self):
        return QSize(0, max((widget.minimumSizeHint().height() for widget in self._widgets()), default=0))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        widgets = self._widgets()
        if width >= self._preferred_width():
            return max((widget.sizeHint().height() for widget in widgets), default=0)
        return sum(widget.sizeHint().height() for widget in widgets) + self.spacing() * max(0, len(widgets) - 1)

    def setGeometry(self, rect):
        direction = QBoxLayout.Direction.LeftToRight if rect.width() >= self._preferred_width() else QBoxLayout.Direction.TopToBottom
        if self.direction() != direction:
            self.setDirection(direction)
        super().setGeometry(rect)


class ContentTabs(QTabWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(self.updateGeometry)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self):
        if self.currentWidget() is None:
            return super().sizeHint()
        size = self.currentWidget().sizeHint()
        size.setHeight(size.height() + self.tabBar().sizeHint().height())
        return size

    def minimumSizeHint(self):
        if self.currentWidget() is None:
            return super().minimumSizeHint()
        size = self.currentWidget().minimumSizeHint()
        size.setHeight(size.height() + self.tabBar().sizeHint().height())
        size.setWidth(0)
        return size


class TableDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if not isinstance(foreground, QBrush):
            foreground = option.palette.brush(QPalette.ColorRole.Text)
        option.palette.setBrush(QPalette.ColorRole.HighlightedText, foreground)


class DataTable(QTableWidget):
    def __init__(self, weights, parent=None):
        super().__init__(0, len(weights), parent)
        self.weights = weights
        self.setItemDelegate(TableDelegate(self))
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.horizontalHeader().setHighlightSections(False)
        self.verticalHeader().setHighlightSections(False)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)

    def fit_columns(self):
        scale = max(0.5, self.font().pixelSize() / 14)
        self.verticalHeader().setDefaultSectionSize(round(48 * scale))
        visible = [index for index in range(self.columnCount()) if not self.isColumnHidden(index)]
        total = sum(self.weights[index] for index in visible)
        width = self.viewport().width()
        used = 0
        for index in visible:
            column_width = int(width * self.weights[index] / total) if index != visible[-1] else width - used
            column_width = max(round(44 * scale), self.horizontalHeader().sectionSizeHint(index), column_width)
            self.setColumnWidth(index, column_width)
            used += column_width
        row_limit = self.property("row_limit")
        if row_limit:
            height = self.horizontalHeader().height() + self.frameWidth() * 2 + round(48 * scale) * max(1, min(self.rowCount(), row_limit))
            self.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_columns()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_columns()


class SettingRow(QWidget):
    def __init__(self, label, control, parent=None):
        super().__init__(parent)
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(label, self) if isinstance(label, str) else label
        if isinstance(self.label, QLabel):
            self.label.setWordWrap(True)
        self.row.addWidget(self.label, 1)
        if isinstance(control, QLayout):
            self.control = QWidget(self)
            self.control.setLayout(control)
        else:
            self.control = control
        self.control.setMaximumWidth(GEOMETRY["field_width"])
        self.row.addWidget(self.control)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        if isinstance(self.label, QLabel):
            self.label.setBuddy(self.control)

    def minimumSizeHint(self):
        return QSize(0, self.heightForWidth(max(1, self.width())))

    def sizeHint(self):
        return QSize(600, self.heightForWidth(max(300, self.width())))

    def heightForWidth(self, width):
        scale = max(0.5, self.font().pixelSize() / 14)
        control_height = max(self.control.minimumHeight(), self.control.sizeHint().height(), self.control.minimumSizeHint().height())
        if self.stacked(width, scale):
            return max(self.label.minimumSizeHint().height(), self.label.sizeHint().height(), self.label.heightForWidth(max(1, width))) + round(8 * scale) + control_height
        field_width = self.control_width()
        return max(control_height, self.label.heightForWidth(max(1, round(width - (field_width + 24) * scale))))

    def control_width(self):
        width = self.control.property("wide_field")
        return GEOMETRY["long_field_width"] if width == "long" else GEOMETRY["range_width"] if width else GEOMETRY["field_width"]

    def stacked(self, width, scale):
        return width < max(GEOMETRY["form_breakpoint"], self.control_width() + 184) * scale

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self):
        scale = self.font().pixelSize() / 14 if self.font().pixelSize() > 0 else 1
        vertical = self.stacked(self.width(), scale)
        signature = (self.width(), self.height(), scale, vertical, self.control_width())
        if getattr(self, "_arrangement", None) == signature:
            return
        self._arrangement = signature
        self.row.setDirection(QBoxLayout.Direction.TopToBottom if vertical else QBoxLayout.Direction.LeftToRight)
        self.row.setAlignment(Qt.AlignmentFlag.AlignTop if vertical else Qt.AlignmentFlag.AlignVCenter)
        self.row.setSpacing(round((8 if vertical else 24) * scale))
        width = self.control_width()
        self.control.setMaximumWidth(16777215 if vertical else round(width * scale))
        self.control.setMinimumWidth(0 if vertical else round(width * scale))
        if isinstance(self.control, Switch):
            self.control.setMinimumWidth(0)
            self.row.setAlignment(self.control, Qt.AlignmentFlag.AlignLeft if vertical else Qt.AlignmentFlag.AlignRight)
        self.row.invalidate()
        self.row.setGeometry(self.rect())
        self.updateGeometry()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "control"):
            self.arrange()


class FormLayout(QFormLayout):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.labels = {}
        self.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        self.setContentsMargins(0, 0, 0, 0)
        self.setVerticalSpacing(16)

    def addRow(self, *args):
        if len(args) == 2 and isinstance(args[0], (str, QCheckBox)):
            row = SettingRow(*args)
            self.labels[args[1]] = row.label
            super().addRow(row)
        else:
            super().addRow(*args)

    def labelForField(self, field):
        return self.labels.get(field) or super().labelForField(field)


class ActionFooter(QScrollArea):
    def __init__(self, actions, parent=None, leading_action=True):
        super().__init__(parent)
        self.setObjectName("settings_footer")
        self.body = QWidget(self)
        self.buttons = []
        self.leading_action = leading_action
        while actions.count():
            item = actions.takeAt(0)
            button = item.widget()
            if isinstance(button, ActionButton):
                button.setParent(self.body)
                button.enable_wrapping()
                self.buttons.append(button)
        actions.deleteLater()
        self.scale = 1
        self._arranging = False
        self.setWidget(self.body)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport().installEventFilter(self)

    def configure(self, scale):
        self.scale = scale
        self._arrange()

    def _arrange(self):
        if not hasattr(self, "_arranging") or self._arranging or not self.buttons:
            return
        self._arranging = True
        try:
            scale = self.scale
            gap = round(8 * scale)
            margin = round(32 * scale)
            width = self.viewport().width()
            preferred = [button.sizeHint() for button in self.buttons]
            vertical = width < sum(size.width() for size in preferred) + gap * (len(preferred) - 1) + margin * 2
            if vertical:
                margin = round(4 * scale)
            y = round(20 * scale)
            if vertical:
                for button in self.buttons:
                    height = button.wrapped_height(max(1, width - margin * 2))
                    button.setGeometry(margin, y, max(1, width - margin * 2), height)
                    y += height + gap
                height = y - gap + round(24 * scale)
            else:
                height = max(size.height() for size in preferred)
                start = int(self.leading_action)
                if self.leading_action:
                    self.buttons[0].setGeometry(margin, y, preferred[0].width(), height)
                x = width - margin - sum(size.width() for size in preferred[start:]) - gap * max(0, len(preferred) - start - 1)
                for button, size in zip(self.buttons[start:], preferred[start:]):
                    button.setGeometry(x, y, size.width(), height)
                    x += size.width() + gap
                height += y + round(24 * scale)
            self.body.setMinimumHeight(height)
            limit = max(round(40 * scale), self.window().screen().availableGeometry().height() // 3)
            self.setFixedHeight(min(height + self.frameWidth() * 2, limit))
        finally:
            self._arranging = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self._arrange()
        return super().eventFilter(watched, event)


class StatusBadge(QToolButton):
    def __init__(self, controller, parent=None, *, retry_credentials=False):
        super().__init__(parent)
        self.controller = controller
        self.retry_credentials = retry_credentials
        self.clicked.connect(self._retry_credentials)
        self.motion = motion_driver(controller)
        self.outlined = False
        self.compact = False
        self.indicator_only = False
        self.center_content = False
        self.source = ""
        self.source_detail = ""
        self.setObjectName("status_badge")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.motion.add(self)
        self.refresh()

    def full_size_hint(self):
        scale = max(0.5, self.font().pixelSize() / 12)
        side, padding, gap = self._mark_geometry()
        width = self.fontMetrics().horizontalAdvance(self.display_text()) + side + 2 * padding + gap
        return QSize(width + (4 if self.outlined else 0),
                     max(round(28 * scale), self.fontMetrics().height() + round(12 * scale)))

    def _mark_geometry(self):
        scale = max(0.5, self.font().pixelSize() / 12)
        side = round(16 * scale)
        return side, round(10 * scale), round(4 * side / 16)

    def sizeHint(self):
        return self.minimumSizeHint() if self.indicator_only else self.full_size_hint()

    def minimumSizeHint(self):
        return QSize(round(40 * max(0.5, self.font().pixelSize() / 12)), self.full_size_hint().height())

    def display_text(self):
        text = status_text(self.controller)
        return f"{text} · {self.source}" if self.source else text

    def set_indicator_only(self, enabled):
        if self.indicator_only != enabled:
            self.indicator_only = enabled
            self.refresh()

    def refresh(self):
        self.motion.refresh()
        self.setText("" if self.indicator_only else "*  " + self.display_text())
        retry = self.retry_credentials and self.controller.can_retry_credentials
        tooltip = "\n".join(part for part in (
            status_tooltip(self.controller), self.source_detail, t("onepassword_status_retry") if retry else "",
        ) if part)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if retry or self.indicator_only else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if retry else Qt.CursorShape.ArrowCursor)
        self.setStyleSheet(f"color: {status_color(self.controller)}; background: transparent; border: none;")
        self.updateGeometry()

    def _retry_credentials(self):
        if self.retry_credentials and self.controller.can_retry_credentials:
            self.controller.renew_credentials()

    def keyPressEvent(self, event):
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            self._retry_credentials()
            event.accept()
        else:
            super().keyPressEvent(event)

    def motion_active(self):
        return status_motion_active(self.motion)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["raised"]))
        if not self.compact:
            painter.drawRoundedRect(self.rect(), self.height() / 2, self.height() / 2)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(COLORS["focus"]), 2))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), self.height() / 2, self.height() / 2)
        painter.setPen(QColor(status_color(self.controller)))
        painter.setFont(self.font())
        side, padding, gap = self._mark_geometry()
        text = ""
        text_width = 0
        if not self.indicator_only:
            text_width = max(1, self.width() - padding * 2 - side - gap)
            text = self.fontMetrics().elidedText(self.display_text(), Qt.TextElideMode.ElideRight, text_width)
            if self.center_content:
                text_width = min(text_width, self.fontMetrics().horizontalAdvance(text))
        if self.indicator_only:
            left = (self.width() - side) / 2
        elif self.center_content:
            group_width = side + gap + text_width
            left = max(padding, (self.width() - group_width) // 2)
        else:
            left = padding
        mark = QRectF(left, max(0, (self.height() - side) / 2), side, side)
        paint_status_mark(painter, mark, self.motion, self.outlined)
        if self.indicator_only:
            return
        if self.center_content:
            rect = QRectF(left + side + gap, 0, text_width, self.height())
        else:
            rect = self.rect().adjusted(padding + side + gap, 0, -padding, 0)
        if self.outlined:
            draw_outlined(painter, text, self.font(), rect, QColor(status_color(self.controller)), False,
                          center=self.center_content)
        else:
            painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


class NavigationDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = option.font.pixelSize() / 14
        rect = option.rect.adjusted(0, 0, 0, -round(12 * scale))
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["successSurface"]))
            painter.drawRoundedRect(rect, 10 * scale, 10 * scale)
            painter.setBrush(QColor(COLORS["accent"]))
            painter.drawRoundedRect(rect.left(), round(rect.center().y() - 10 * scale), max(3, round(3 * scale)), round(20 * scale), 2, 2)
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["accent"] if selected else COLORS["muted"]))
        painter.drawText(rect.adjusted(round(16 * scale), 0, -8, 0), Qt.AlignmentFlag.AlignVCenter, index.data())
        if focused and self.parent().property("keyboard_focus"):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(COLORS["focus"]), 2))
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 10, 10)
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(round(184 * option.font.pixelSize() / 14), round(52 * option.font.pixelSize() / 14))


class Navigation(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("navigation")
        self.setItemDelegate(NavigationDelegate(self))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName(t("navigation"))

    def focusInEvent(self, event):
        self.setProperty("keyboard_focus", event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason))
        super().focusInEvent(event)


class TitleBar(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("title_bar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(24, 12, 16, 12)
        self.title = ValueLabel(t("app_title"), self)
        self.title.setObjectName("brand")
        row.addWidget(self.title, 1)
        self.close_button = QToolButton(self)
        self.close_button.setIcon(QIcon(icon_path("close")))
        self.close_button.setProperty("icon_button", True)
        self.close_button.setAccessibleName(t("close"))
        self.close_button.setToolTip(t("close"))
        self.close_button.clicked.connect(parent.close)
        row.addWidget(self.close_button)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda point: self.system_menu(self.mapToGlobal(point)))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_maximized()
            event.accept()

    def toggle_maximized(self):
        if self.window().isMaximized():
            self.window().showNormal()
        else:
            self.window().showMaximized()

    def system_menu(self, position=None):
        menu = QMenu(self)
        menu.addAction(t("window_restore"), self.window().showNormal).setEnabled(self.window().isMaximized())
        menu.addAction(t("window_minimize"), self.window().showMinimized)
        menu.addAction(t("window_maximize"), self.window().showMaximized).setEnabled(not self.window().isMaximized())
        menu.addSeparator()
        menu.addAction(t("close"), self.window().close)
        menu.exec(position or self.mapToGlobal(QPoint(0, self.height())))
        menu.deleteLater()


class DesignDialog(QDialog):
    def __init__(self, parent=None, *, initial_size=None, scroll_content=True):
        super().__init__(parent)
        self._initial_size = initial_size
        self._scroll_content = scroll_content
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._framed = False
        self.footer = None

    def set_footer(self, actions):
        self.footer = ActionFooter(actions, self, leading_action=False)

    def setVisible(self, visible: bool) -> None:
        if visible and not self._framed:
            self._prepare_frame()
        super().setVisible(visible)

    def _prepare_frame(self) -> None:
        from ecoflow_monitor.ui.focus import FocusBinding
        from ecoflow_monitor.ui.scrollbar import install_scrollbars
        from ecoflow_monitor.ui.theme import settings_style

        focused = self.focusWidget()
        body = QWidget(self)
        body.setLayout(cast(QLayout, self.layout()))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QFrame(self)
        frame.setObjectName("dialog_shell")
        outer.addWidget(frame)
        content = QVBoxLayout(frame)
        content.setContentsMargins(1, 1, 1, 1)
        content.setSpacing(0)
        self.titlebar = TitleBar(self)
        self.titlebar.title.setText(self.windowTitle())
        self.titlebar.title.setObjectName("page_title")
        content.addWidget(self.titlebar)
        if self._scroll_content:
            scroll = QScrollArea(frame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(body)
            self.content_scroll = scroll
            content.addWidget(scroll, 1)
        else:
            content.addWidget(body, 1)
        if self.footer is not None:
            content.addWidget(self.footer)
        parent = self.parentWidget()
        scale = max(0.5, parent.font().pixelSize() / 14) if parent is not None else 1
        if self._initial_size is not None and parent is not None and parent.font().pixelSize() <= 0:
            scale = 1
        self.setStyleSheet(settings_style(scale=scale) + f"QDialog#settings_dialog {{ background: transparent; }} QFrame#dialog_shell {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']}; border-radius: 20px; }}")
        screen = parent.screen() if parent is not None else self.screen()
        available = screen.availableGeometry()
        if self._initial_size is None:
            self.resize((self.size() * scale).boundedTo(available.size()))
        else:
            size = self._initial_size * scale
            bounded = size.boundedTo(available.size())
            minimum = QSize(
                min(round(360 * scale), bounded.width(), round(available.width() * 0.8)),
                min(round(280 * scale), bounded.height(), round(available.height() * 0.8)),
            )
            self.setMinimumSize(minimum)
            self.resize(bounded)
            if parent is not None:
                parent_center = parent.window().frameGeometry().center()
                self.move(
                    max(available.left(), min(parent_center.x() - self.width() // 2, available.right() - self.width() + 1)),
                    max(available.top(), min(parent_center.y() - self.height() // 2, available.bottom() - self.height() + 1)),
                )
        if self.footer is not None:
            self.footer.configure(scale)
        self._focus_binding = FocusBinding(self)
        if self._initial_size is not None:
            from ecoflow_monitor.ui.resize import WindowResize
            self.resize_controls = WindowResize(self)
            self.resize_controls.scale = scale
            self.resize_controls.layout()
        install_scrollbars(self)
        if focused is not None:
            focused.setFocus()
        self._framed = True


class DialogChrome(QObject):
    @staticmethod
    def _fit_message(dialog):
        if not dialog.isVisible():
            return
        label = dialog.findChild(QLabel, "qt_msgbox_label")
        if label is None:
            return
        scale = dialog.property("dialog_scale") or 1
        area = dialog.screen().availableGeometry()
        center = dialog.frameGeometry().center()
        available = area.size() - (dialog.frameGeometry().size() - dialog.size())
        scroll = dialog.findChild(QScrollArea, "dialog_message_scroll")
        label.setWordWrap(True)
        layout = dialog.layout()
        layout.invalidate()
        dialog.setMinimumSize(layout.totalMinimumSize().boundedTo(available))
        dialog.setMaximumSize(available)
        width = min(round(TOKENS["dialog"]["referenceWidth"] * scale), available.width())
        dialog.resize(max(width, dialog.minimumWidth()), dialog.height())
        layout.activate()
        if scroll is not None:
            text_width = max(1, scroll.viewport().width() - scroll.verticalScrollBar().sizeHint().width())
            height = dialog.height() - scroll.height() + label.heightForWidth(text_width)
            dialog.resize(dialog.width(), min(height, available.height()))
            layout.activate()
        frame = dialog.frameGeometry()
        dialog.move(
            max(area.left(), min(center.x() - frame.width() // 2, area.right() - frame.width() + 1)),
            max(area.top(), min(center.y() - frame.height() // 2, area.bottom() - frame.height() + 1)),
        )
        grip = dialog.findChild(QSizeGrip)
        if grip is not None:
            icon = icon_path("expand").replace("\\", "/")
            grip.setStyleSheet(f"QSizeGrip {{ image: url({icon}); width: {round(16 * scale)}px; height: {round(16 * scale)}px; padding: {round(4 * scale)}px; }}")
            grip.adjustSize()
            grip.move(dialog.width() - grip.width(), dialog.height() - grip.height())
            grip.show()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.LayoutRequest and isinstance(watched, QMessageBox) and watched.property("design_chrome"):
            QDialog.event(watched, event)
            return True
        if event.type() == QEvent.Type.Show and isinstance(watched, QMessageBox) and watched.property("design_chrome"):
            watched._message_fit_timer.start(0)
        if event.type() == QEvent.Type.Paint and isinstance(watched, QMessageBox) and watched.property("design_chrome"):
            painter = QPainter(watched)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["surface"]))
            radius = RADIUS["window"] * (watched.property("dialog_scale") or 1)
            painter.drawRoundedRect(watched.rect(), radius, radius)
            painter.end()
        if event.type() == QEvent.Type.Polish and isinstance(watched, QMessageBox) and not watched.property("design_chrome"):
            from ecoflow_monitor.ui.theme import settings_style
            parent = watched.parentWidget()
            scale = ((parent.property("dialog_scale") or getattr(parent, "_scale", getattr(parent, "_settings_scale", 1)))
                     if parent is not None else 1)
            watched.setProperty("dialog_scale", scale)
            watched.setProperty("design_chrome", True)
            watched._message_fit_timer = QTimer(watched)
            watched._message_fit_timer.setSingleShot(True)
            watched._message_fit_timer.timeout.connect(lambda: self._fit_message(watched))
            watched.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            watched.setWindowFlag(Qt.WindowType.FramelessWindowHint)
            watched.setWindowFlag(Qt.WindowType.MSWindowsFixedSizeDialogHint, False)
            watched.setSizeGripEnabled(True)
            watched.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            watched.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            watched.setStyleSheet(settings_style(scale=scale) + f"QMessageBox {{ border-radius: {round(RADIUS['window'] * scale)}px; background: {COLORS['surface']}; }}")
            label = watched.findChild(QLabel, "qt_msgbox_label")
            if label is not None:
                label.setWordWrap(True)
            layout = cast(QGridLayout, watched.layout())
            items = []
            while layout.count():
                position = layout.getItemPosition(0)
                items.append((layout.takeAt(0), position))
            for item, (row, column, rows, columns) in items:
                layout.addItem(item, row + 1, column, rows, columns)
            title = TitleBar(watched)
            title.title.setText(watched.windowTitle())
            title.title.setWordWrap(True)
            title.layout().setContentsMargins(round(24 * scale), round(12 * scale), round(16 * scale), round(12 * scale))
            layout.addWidget(title, 0, 0, 1, max(1, layout.columnCount()))
            layout.setContentsMargins(round(24 * scale), round(16 * scale), round(24 * scale), round(24 * scale))
            layout.setSpacing(round(16 * scale))
            if label is not None:
                position = layout.getItemPosition(layout.indexOf(label))
                layout.removeWidget(label)
                scroll = QScrollArea(watched)
                scroll.setObjectName("dialog_message_scroll")
                scroll.setFrameShape(QFrame.Shape.NoFrame)
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                scroll.setWidgetResizable(True)
                scroll.setMinimumSize(0, 0)
                label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                scroll.setWidget(label)
                layout.addWidget(scroll, *position)
                layout.setRowStretch(position[0], 1)
                from ecoflow_monitor.ui.scrollbar import install_scrollbars
                install_scrollbars(watched)
        return False
