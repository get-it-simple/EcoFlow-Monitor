from dataclasses import dataclass
import pytest

from ecoflow_monitor.device_profiles import CORE, FieldMapping, baseline_profile
from ecoflow_monitor.i18n import t
from ecoflow_monitor.ui.station_setup import StationMappingDialog


@dataclass(frozen=True)
class Sample:
    path: tuple
    value: object

    @property
    def path_label(self):
        return ".".join(str(part) for part in self.path)

    @property
    def value_label(self):
        return str(self.value)


def test_mapping_form_starts_empty_and_keeps_optional_group_collapsed(qapp):
    dialog = StationMappingDialog((Sample(("watts",), 120),))
    assert not dialog.optional.header.isChecked()
    assert dialog.mappings() == {}
    assert all(dialog.fields[sensor]["preview"].text() == t("station_no_selection") for sensor in CORE)
    assert all(dialog.fields[sensor]["button"].text() == t("station_pick_field") for sensor in CORE)


def test_saved_missing_path_is_retained_and_cancel_discards_dialog_draft(qapp):
    saved = {"input_power": FieldMapping((('old', 'watts'),), (), scale=0.1)}
    dialog = StationMappingDialog((Sample(("watts",), 120),), saved)
    assert "old.watts" in dialog.fields["input_power"]["preview"].text().replace("\u200b", "")
    assert dialog.mappings()["input_power"] == saved["input_power"]
    dialog.reject()
    assert not dialog.result()


def test_picker_contains_a_no_selection_choice_and_filters_by_path_text(qapp):
    from PySide6.QtWidgets import QListWidget

    items = QListWidget()
    items.addItem("No selection")
    items.addItem("params.soc · 42")
    items.addItem("params.input · 120")
    StationMappingDialog._filter_items(items, "soc")
    assert not items.item(0).isHidden()
    assert not items.item(1).isHidden()
    assert items.item(2).isHidden()


def test_picker_accepts_selected_path_with_keyboard(qapp, monkeypatch):
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QListWidget

    dialog = StationMappingDialog((Sample(("inputPower",), 220),))

    def choose():
        picker = QApplication.activeModalWidget()
        if picker is None:
            QTimer.singleShot(0, choose)
            return
        items = picker.findChild(QListWidget)
        items.setCurrentRow(1)
        QTest.keyClick(items, Qt.Key.Key_Return)

    QTimer.singleShot(0, choose)
    dialog._pick("input_power")
    assert dialog.fields["input_power"]["key"] == ("inputPower",)


def test_valid_choice_enables_done_and_unit_selection_is_saved(qapp):
    dialog = StationMappingDialog((Sample(("inputPower",), 220),))
    assert not dialog.done_button.isEnabled()
    dialog.fields["input_power"]["key"] = ("inputPower",)
    dialog.fields["input_power"]["scale"].setCurrentIndex(dialog.fields["input_power"]["scale"].findData(0.1))
    dialog._refresh_preview()
    assert dialog.done_button.isEnabled()
    assert dialog.mappings()["input_power"].scale == 0.1


def test_boolean_output_sample_uses_boolean_mapping(qapp):
    dialog = StationMappingDialog((Sample(("acState",), True),))
    field = dialog.fields["ac_enabled"]
    field["key"] = ("acState",)
    field["boolean"].setChecked(True)
    assert dialog.mappings()["ac_enabled"].boolean


def test_numeric_output_requires_explicit_observed_enum(qapp):
    dialog = StationMappingDialog((Sample(("acState",), 1),))
    field = dialog.fields["ac_enabled"]
    field["key"] = ("acState",)
    assert "ac_enabled" not in dialog.mappings()
    field["enum_code"].addItem("1", 1)
    field["enum_code"].setCurrentIndex(field["enum_code"].count() - 1)
    field["enum_meaning"].setCurrentIndex(field["enum_meaning"].findData(True))
    assert dict(dialog.mappings()["ac_enabled"].enum) == {"1": True}


def test_invalid_selected_row_disables_done_and_no_selection_clears_error(qapp):
    dialog = StationMappingDialog((Sample(("acState",), 1), Sample(("input",), 120)))
    dialog.fields["input_power"]["key"] = ("input",)
    dialog.fields["ac_enabled"]["key"] = ("acState",)
    dialog._refresh_preview()
    assert not dialog.fields["ac_enabled"]["error_label"].isHidden()
    assert not dialog.done_button.isEnabled()
    dialog.fields["ac_enabled"]["key"] = None
    dialog._refresh_preview()
    assert dialog.fields["ac_enabled"]["error_label"].isHidden()
    assert dialog.done_button.isEnabled()


def test_saved_enum_codes_and_fallback_survive_reedit(qapp):
    saved = {"ac_enabled": FieldMapping((("acState",),), (), enum=(("0", False), ("1", True)), otherwise=False)}
    dialog = StationMappingDialog((Sample(("acState",), 2),), saved)
    mapping = dialog.mappings()["ac_enabled"]
    assert dict(mapping.enum) == {"0": False, "1": True}
    assert mapping.otherwise is False


def test_confirmed_model_hints_are_opt_in(qapp):
    profile = baseline_profile()
    sample = Sample(dict(profile.fields)["battery_level"].sources[0], 70)
    dialog = StationMappingDialog((sample,), verified_profile=baseline_profile())
    assert dialog.fields["battery_level"]["key"] is None
    assert dialog.hint_button is not None and dialog.hint_button.isEnabled()
    dialog._use_confirmed_hints()
    assert dialog.fields["battery_level"]["key"] == sample.path


@pytest.mark.design
def test_station_mapping_layout_wraps_long_paths_in_both_languages_and_scales(qapp, tmp_path):
    from ecoflow_monitor import i18n
    from ecoflow_monitor.ui.common import scaled_font

    old = i18n.get_current_language()
    try:
        path = ("telemetry", "veryLongStationReadingName" * 9)
        for language in ("en", "uk"):
            i18n.setup(language)
            dialog = StationMappingDialog((Sample(path, 123),))
            button = dialog.fields["input_power"]["button"]
            preview = dialog.fields["input_power"]["preview"]
            dialog.fields["input_power"]["key"] = path
            dialog._update_button("input_power")
            dialog._refresh_preview()
            assert dialog.done_button.isEnabled()
            for scale in (0.5, 1, 2, 3):
                scaled_font(dialog, scale)
                dialog.resize(520, 540)
                dialog.ensurePolished()
                assert button.text() == i18n.t("station_pick_field")
                assert path[1] in preview.text().replace("\u200b", "")
                assert preview.hasHeightForWidth()
                assert preview.heightForWidth(120) >= preview.heightForWidth(220)
                if scale == 1:
                    dialog.show()
                    qapp.processEvents()
                    wrapped_height = preview.heightForWidth(preview.width())
                    assert wrapped_height > preview.fontMetrics().lineSpacing()
                    assert preview.height() >= wrapped_height
                    assert dialog.content_scroll.horizontalScrollBar().maximum() == 0
                    assert dialog.width() <= dialog.screen().availableGeometry().width()
                    assert dialog.grab().save(str(tmp_path / f"station-setup-{language}.png"))
                    dialog.hide()
            dialog.close()
    finally:
        i18n.setup(old or "en")


@pytest.mark.design
def test_station_mapping_dialog_resizes_and_keeps_footer_reachable(qapp, monkeypatch):
    from PySide6.QtCore import QRect, QSize
    from PySide6.QtGui import QScreen
    from PySide6.QtWidgets import QWidget
    from ecoflow_monitor.ui.common import scaled_font

    paths = tuple(Sample(("telemetry", "battery", f"level{index}"), 72) for index in range(30))
    for scale, available in ((1, QSize(1440, 1000)), (2, QSize(800, 600))):
        monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen, size=available: QRect(0, 0, size.width(), size.height()))
        parent = QWidget()
        scaled_font(parent, scale)
        dialog = StationMappingDialog(paths, parent=parent)
        try:
            dialog.show()
            qapp.processEvents()
            assert dialog.size() == QSize(min(620 * scale, available.width()), min(620 * scale, available.height()))
            assert dialog.findChild(QWidget, "resize_edge").isVisible()
            assert dialog.content_scroll.horizontalScrollBar().maximum() == 0
            assert dialog.footer.isVisible()
            assert dialog.done_button.isVisible()
            dialog.optional.set_expanded(True)
            qapp.processEvents()
            assert dialog.optional.header.isChecked()
            assert dialog.content_scroll.verticalScrollBar().maximum() > 0
            initial = dialog.size()
            dialog.resize(initial.width() - 100, initial.height() - 100)
            qapp.processEvents()
            assert dialog.size() == QSize(initial.width() - 100, initial.height() - 100)
            dialog.resize(initial.width(), initial.height())
            qapp.processEvents()
            assert dialog.size() == initial
            assert dialog.optional.header.isChecked()
            assert dialog.footer.isVisible()
            assert dialog.content_scroll.horizontalScrollBar().maximum() == 0
        finally:
            dialog.close()
            parent.close()


@pytest.mark.design
def test_station_picker_resizes_long_paths_and_keeps_search_and_actions_visible(qapp, monkeypatch):
    from PySide6.QtCore import QRect, QSize
    from PySide6.QtGui import QScreen
    from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QWidget
    from ecoflow_monitor import i18n
    from ecoflow_monitor.ui.common import scaled_font

    long_value = "sampleValue" * 12
    paths = tuple(Sample(("telemetry", f"stationReading{index}" + "VeryLongPath" * 7), long_value if index == 27 else index) for index in range(28))
    old_language = i18n.get_current_language()
    try:
        for language in ("en", "uk"):
            i18n.setup(language)
            for scale, available in ((1, QSize(1440, 1000)), (2, QSize(1600, 1000))):
                monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen, size=available: QRect(0, 0, size.width(), size.height()))
                parent = QWidget()
                scaled_font(parent, scale)
                dialog = StationMappingDialog(paths, parent=parent)
                observed = {}

                def inspect_picker(picker):
                    try:
                        picker.show()
                        qapp.processEvents()
                        items = picker.findChild(QListWidget)
                        search = picker.findChild(QLineEdit)
                        observed["initial"] = picker.size()
                        assert picker.findChild(QWidget, "resize_edge").isVisible()
                        widths = (390, 700) if scale == 1 else (740, 1400)
                        for width in widths:
                            picker.resize(min(width, available.width()), min(500 * scale, available.height()))
                            qapp.processEvents()
                            observed.setdefault("row_heights", []).append(items.visualItemRect(items.item(1)).height())
                            assert items.verticalScrollBar().maximum() > 0
                            assert picker.width() == min(width, available.width())
                            assert items.horizontalScrollBar().maximum() == 0
                            assert search.isVisible()
                            assert picker.footer.isVisible()
                        items.setCurrentRow(28)
                        search.setText("stationreading27")
                        qapp.processEvents()
                        assert items.currentRow() == 28
                        assert not items.item(28).isHidden()
                        assert items.item(2).isHidden()
                        assert long_value in items.item(28).text().replace("\u200b", "")
                        assert picker.size().width() == min(widths[-1], available.width())
                        return QDialog.DialogCode.Rejected
                    finally:
                        picker.close()

                monkeypatch.setattr(QDialog, "exec", inspect_picker)
                try:
                    dialog.show()
                    qapp.processEvents()
                    dialog._pick("input_power")
                    expected = QSize(min(520 * scale, available.width()), min(620 * scale, available.height()))
                    assert observed["initial"] == expected
                    assert observed["row_heights"][0] > observed["row_heights"][1]
                finally:
                    dialog.close()
                    parent.close()
    finally:
        i18n.setup(old_language or "en")
