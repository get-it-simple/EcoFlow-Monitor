from PySide6.QtCore import Qt, Signal, QSize, QRect
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QCheckBox, QDialog, QFormLayout, QLabel, QListView, QListWidget, QListWidgetItem, QLineEdit, QVBoxLayout, QHBoxLayout, QWidget, QStyledItemDelegate

from ecoflow_monitor.device_profiles import CORE, SENSORS, FieldMapping, ProfileError, number
from ecoflow_monitor.i18n import t
from ecoflow_monitor.ui.common import action, hint
from ecoflow_monitor.ui.components import DesignDialog, SelectField
from ecoflow_monitor.ui.sections import CollapsibleSection
from ecoflow_monitor.station_setup import format_path
from ecoflow_monitor.ui.tokens import TOKENS


def sensor_label(sensor):
    return t("metric_" + sensor) if t("metric_" + sensor) != "metric_" + sensor else t("station_sensor_" + sensor)


def _wrap_breaks(text):
    return "\u200b".join(text[index:index + 16] for index in range(0, len(text), 16))


class _PathItemDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        scale = max(0.5, option.font.pixelSize() / 14) if option.font.pixelSize() > 0 else 1
        width = max(round(80 * scale), option.widget.viewport().width() - round(24 * scale))
        bounds = QFontMetrics(option.font).boundingRect(QRect(0, 0, width, 10000), Qt.TextFlag.TextWordWrap, index.data())
        padding = round(24 * scale)
        return QSize(width, max(option.fontMetrics.height() + padding, bounds.height() + padding))


class StationMappingDialog(DesignDialog):
    mapping_changed = Signal()

    def __init__(self, samples, saved=None, parent=None, *, verified_profile=None):
        super().__init__(parent, initial_size=QSize(TOKENS["dialog"]["referenceWidth"], 620))
        self.setWindowTitle(t("station_setup_title"))
        self.samples = tuple(samples or ())
        self.saved = dict(saved or {})
        self.verified_profile = verified_profile
        self.fields = {}
        self._sample_by_key = {}
        outer = QVBoxLayout(self)
        outer.addWidget(hint(t("station_setup_hint")))
        self.hint_button = None
        if verified_profile is not None and verified_profile.source == "builtin" and verified_profile.evidence == "working":
            self.hint_button = action(t("station_use_confirmed_hints"), self._use_confirmed_hints)
            outer.addWidget(self.hint_button)
        self.rows = QFormLayout()
        self.rows.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        outer.addLayout(self.rows)
        self.optional = CollapsibleSection(t("station_optional_title"), self)
        self.optional.set_expanded(False)
        outer.addWidget(self.optional)
        self.optional_rows = QFormLayout()
        self.optional_rows.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.optional.content.addLayout(self.optional_rows)
        for sensor in ("battery_level", "input_power", "output_power"):
            self._add_sensor(sensor, self.rows)
        for sensor in SENSORS:
            if sensor in CORE:
                continue
            self._add_sensor(sensor, self.optional_rows)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addWidget(action(t("cancel"), self.reject))
        self.done_button = action(t("station_setup_done"), self._accept_if_valid)
        self.done_button.setObjectName("primary")
        buttons.addWidget(self.done_button)
        self.set_footer(buttons)
        self._refresh_preview()

    def _add_sensor(self, sensor, layout):
        button = action(t("station_pick_field"), lambda: self._pick(sensor), self)
        button.setAccessibleName(sensor_label(sensor))
        preview = QLabel("", self)
        preview.setWordWrap(True)
        preview.setTextFormat(Qt.TextFormat.PlainText)
        options = QWidget(self)
        option_layout = QVBoxLayout(options)
        option_layout.setContentsMargins(0, 0, 0, 0)
        scale = SelectField(options)
        for label, factor in self._scale_options(sensor):
            scale.addItem(t(label), factor)
        enum_code = SelectField(options)
        enum_code.addItem(t("station_enum_code"), None)
        enum_meaning = SelectField(options)
        meaning_options = (("station_state_idle", 0), ("station_state_discharging", 1), ("station_state_charging", 2)) if sensor == "charging_state" else (("station_state_off", False), ("station_state_on", True))
        enum_meaning.addItem(t("station_enum_choose_meaning"), None)
        for label, meaning in meaning_options:
            enum_meaning.addItem(t(label), meaning)
        boolean = QCheckBox(t("station_boolean_true"), options)
        scale.setAccessibleName(t("station_unit_label").format(sensor=sensor_label(sensor)))
        enum_code.setAccessibleName(t("station_enum_code"))
        enum_meaning.setAccessibleName(t("station_enum_label").format(sensor=sensor_label(sensor)))
        boolean.setVisible(sensor in {"ac_enabled", "dc_enabled"})
        enum_code.setVisible(sensor in {"ac_enabled", "dc_enabled", "charging_state"})
        enum_meaning.setVisible(sensor in {"ac_enabled", "dc_enabled", "charging_state"})
        state_layout = QHBoxLayout()
        state_layout.addWidget(enum_code)
        state_layout.addWidget(enum_meaning, 1)
        option_layout.addWidget(scale)
        option_layout.addLayout(state_layout)
        option_layout.addWidget(boolean)
        field = {"button": button, "preview": preview, "key": None, "scale": scale, "enum_code": enum_code, "enum_meaning": enum_meaning, "boolean": boolean, "options": options, "error": "", "saved_enum": dict(self.saved[sensor].enum) if sensor in self.saved else {}}
        error_label = QLabel("", self)
        error_label.setProperty("error", True)
        error_label.setWordWrap(True)
        field["error_label"] = error_label
        old = self.saved.get(sensor)
        selected = None
        for index, sample in enumerate(self.samples):
            key = tuple(sample.path)
            self._sample_by_key[key] = sample
            if old is not None and tuple(old.sources[0]) == tuple(sample.path):
                selected = key
        if old is not None and selected is None:
            selected = tuple(old.sources[0])
        if old is not None:
            field["scale"].setCurrentIndex(max(0, field["scale"].findData(old.scale)))
            if old.enum:
                code, meaning = old.enum[0]
                field["enum_code"].addItem(str(code), int(code))
                field["enum_code"].setCurrentIndex(field["enum_code"].count() - 1)
                field["enum_meaning"].setCurrentIndex(max(0, field["enum_meaning"].findData(meaning)))
            field["boolean"].setChecked(old.boolean)
        field["key"] = selected
        self.fields[sensor] = field
        scale.currentIndexChanged.connect(self._refresh_preview)
        enum_code.currentIndexChanged.connect(self._refresh_preview)
        enum_meaning.currentIndexChanged.connect(self._refresh_preview)
        boolean.toggled.connect(self._refresh_preview)
        row = QWidget(self)
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.addWidget(button)
        row_layout.addWidget(preview)
        layout.addRow(sensor_label(sensor), row)
        layout.addRow("", options)
        layout.addRow("", error_label)
        error_label.hide()
        self._update_button(sensor)

    def _update_button(self, sensor):
        field = self.fields.get(sensor)
        if field is None:
            return
        key = field["key"]
        sample = self._sample_by_key.get(key)
        if sample is not None:
            label = f"{_wrap_breaks(sample.path_label)} · {_wrap_breaks(sample.value_label)}"
        elif key is not None:
            label = t("station_saved_path_missing").format(path=_wrap_breaks(format_path(key)))
        else:
            label = t("station_no_selection")
        field["preview"].setText(label)
        field["button"].setAccessibleName(sensor_label(sensor) + ". " + label)
        field["options"].setVisible(key is not None)
    def _pick(self, sensor):
        picker = DesignDialog(self, initial_size=QSize(520, 620), scroll_content=False)
        picker.setWindowTitle(sensor_label(sensor))
        layout = QVBoxLayout(picker)
        search = QLineEdit(picker)
        search.setPlaceholderText(t("station_search_fields"))
        search.setAccessibleName(t("station_search_fields"))
        layout.addWidget(search)
        items = QListWidget(picker)
        items.setAccessibleName(t("station_search_fields"))
        items.setWordWrap(True)
        items.setTextElideMode(Qt.TextElideMode.ElideNone)
        items.setResizeMode(QListView.ResizeMode.Adjust)
        items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        items.setItemDelegate(_PathItemDelegate(items))
        items.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        none_item = QListWidgetItem(t("station_no_selection"), items)
        none_item.setData(Qt.ItemDataRole.UserRole, None)
        items.setCurrentItem(none_item)
        current_item = None
        for path, sample in self._sample_by_key.items():
            item = QListWidgetItem(f"{_wrap_breaks(sample.path_label)} · {_wrap_breaks(sample.value_label)}", items)
            item.setData(Qt.ItemDataRole.UserRole, path)
            if path == self.fields[sensor]["key"]:
                current_item = item
        if current_item is not None:
            items.setCurrentItem(current_item)
        search.textChanged.connect(lambda text: self._filter_items(items, text))
        search.textChanged.connect(items.doItemsLayout)
        items.itemActivated.connect(lambda item: picker.accept())
        layout.addWidget(items)
        buttons = QHBoxLayout()
        buttons.addWidget(action(t("cancel"), picker.reject))
        choose = action(t("station_picker_choose"), picker.accept)
        choose.setObjectName("primary")
        buttons.addWidget(choose)
        picker.set_footer(buttons)
        if picker.exec() == QDialog.DialogCode.Accepted and items.currentItem() is not None:
            self.fields[sensor]["key"] = items.currentItem().data(Qt.ItemDataRole.UserRole)
            sample = self._sample_by_key.get(self.fields[sensor]["key"])
            if sample is not None and sensor in {"ac_enabled", "dc_enabled"}:
                self.fields[sensor]["boolean"].setChecked(type(sample.value) is bool)
                if type(sample.value) is bool:
                    self.fields[sensor]["enum_code"].setCurrentIndex(0)
                elif number(sample.value) is not None and number(sample.value).is_integer():
                    code = int(number(sample.value))
                    self.fields[sensor]["enum_code"].addItem(str(sample.value), code)
                    self.fields[sensor]["enum_code"].setCurrentIndex(self.fields[sensor]["enum_code"].count() - 1)
            if sample is not None and sensor == "charging_state" and number(sample.value) is not None and number(sample.value).is_integer():
                self.fields[sensor]["enum_code"].addItem(str(sample.value), int(number(sample.value)))
                self.fields[sensor]["enum_code"].setCurrentIndex(self.fields[sensor]["enum_code"].count() - 1)
            self._update_button(sensor)
            self._refresh_preview()

    @staticmethod
    def _filter_items(items, text):
        query = text.casefold()
        for index in range(items.count()):
            item = items.item(index)
            item.setHidden(index != 0 and query not in item.text().replace("\u200b", "").casefold())
        current = items.currentItem()
        if current is None or current.isHidden():
            items.setCurrentRow(next((index for index in range(items.count()) if not items.item(index).isHidden()), -1))

    def mappings(self):
        result = {}
        for sensor, field in self.fields.items():
            key = field["key"]
            if key is None:
                field["error"] = ""
                field["error_label"].clear()
                field["error_label"].hide()
                continue
            old = self.saved.get(sensor)
            if old is not None and tuple(old.sources[0]) != key:
                old = None
            if key not in self._sample_by_key:
                if old is not None:
                    result[sensor] = old
                continue
            sample = self._sample_by_key[key]
            if isinstance(sample.value, tuple) != (sensor == "anderson"):
                field["error"] = t("station_mapping_invalid")
                field["error_label"].setText(field["error"])
                field["error_label"].setVisible(True)
                continue
            mapping = {"sources": [list(sample.path)]}
            mapping["scale"] = field["scale"].currentData()
            enum_code = field["enum_code"].currentData()
            enum_meaning = field["enum_meaning"].currentData()
            saved_enum = field["saved_enum"] if old is not None else {}
            if enum_code is not None and enum_meaning is not None:
                saved_enum[str(enum_code)] = enum_meaning
            if saved_enum:
                mapping["enum"] = saved_enum
            if old is not None and old.otherwise is not None:
                mapping["otherwise"] = old.otherwise
            elif field["boolean"].isChecked():
                mapping["boolean"] = True
            if old is not None:
                mapping.update({"minimum": old.minimum, "maximum": old.maximum})
            try:
                parsed = FieldMapping.from_dict(mapping, sensor, require_quotas=False)
                if parsed.decode_sample(sample.value, sensor)[0] != "valid":
                    raise ProfileError("device_profile_invalid")
                result[sensor] = parsed
                field["error"] = ""
            except ProfileError:
                field["error"] = t("station_mapping_invalid")
            field["error_label"].setText(field["error"])
            field["error_label"].setVisible(bool(field["error"]))
        return result

    def _refresh_preview(self, *args):
        valid = self.mappings()
        self.status.setText(t("station_setup_selected").format(count=len(valid)))
        self.done_button.setEnabled(bool(valid) and not any(field["error"] for field in self.fields.values()))

    @staticmethod
    def _scale_options(sensor):
        if sensor in {"ac_enabled", "dc_enabled", "charging_state"}:
            return (("station_unit_none", 1),)
        if sensor in {"input_power", "output_power", "ac_input", "pv_input", "ac_output", "dc_output", "usb_c1", "usb_c2", "usb_c3", "usb_a1", "usb_a2", "anderson"}:
            return (("station_unit_w", 1), ("station_unit_kw", 1000), ("station_unit_tenth_w", 0.1))
        if sensor in {"device_charge_minutes", "device_discharge_minutes"}:
            return (("station_unit_minute", 1), ("station_unit_second", 1 / 60), ("station_unit_hour", 60))
        return (("station_unit_percent", 1), ("station_unit_tenth_percent", 0.1))

    def _accept_if_valid(self):
        if self.mappings() and not any(field["error"] for field in self.fields.values()):
            self.accept()

    def _use_confirmed_hints(self):
        if self.verified_profile is None:
            return
        for sensor, mapping in self.verified_profile.fields:
            sample = self._sample_by_key.get(mapping.sources[0])
            compatible = sample is not None and (isinstance(sample.value, tuple) == (sensor == "anderson"))
            if sensor in self.fields and compatible and mapping.decode_sample(sample.value, sensor)[0] == "valid":
                self.fields[sensor]["key"] = mapping.sources[0]
                self.fields[sensor]["scale"].setCurrentIndex(self.fields[sensor]["scale"].findData(mapping.scale))
                self.fields[sensor]["boolean"].setChecked(mapping.boolean)
                if mapping.enum:
                    code, meaning = mapping.enum[0]
                    self.fields[sensor]["enum_code"].addItem(str(code), int(code))
                    self.fields[sensor]["enum_code"].setCurrentIndex(self.fields[sensor]["enum_code"].count() - 1)
                    self.fields[sensor]["enum_meaning"].setCurrentIndex(max(0, self.fields[sensor]["enum_meaning"].findData(meaning)))
                self._update_button(sensor)
        self._refresh_preview()
