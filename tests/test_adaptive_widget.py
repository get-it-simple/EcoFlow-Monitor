from dataclasses import replace
import sys
import time

import pytest
from qt_helpers import close_runtime, wait_until
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QPushButton, QWidget

from ecoflow_monitor import i18n
from ecoflow_monitor.application import Application
from ecoflow_monitor.controller import Controller
from ecoflow_monitor.domain import ConnectionState, Telemetry
from ecoflow_monitor.settings import AppSettings, METRICS, WidgetPreferences
from ecoflow_monitor.ui.adaptive_widget import WIDGET
from ecoflow_monitor.ui.common import metric_text
from ecoflow_monitor.widget_layout import Rectangle, details_placement, widget_layout


@pytest.fixture
def runtime(tmp_path, qapp, monkeypatch):
    failures = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, error, traceback: failures.append(error))
    instance = Application(tmp_path / "settings.json", native=False)
    yield instance
    close_runtime(instance, qapp)
    i18n.setup("en")
    assert not failures, failures


@pytest.mark.parametrize("size,mode", [((240, 56), "minimal"), ((320, 88), "small"), ((360, 320), "large"), ((900, 88), "large"), ((639, 100), "small")])
def test_layout_selects_responsive_modes(size, mode):
    assert widget_layout(WidgetPreferences(), *size, 6, 6, WIDGET).mode == mode


def test_layout_respects_hierarchy_expanded_only_and_overflow():
    preferences = WidgetPreferences(small_metrics=("battery_level",), large_metrics=("battery_level", "input_power"), expanded_metrics=("output_power",))
    small = widget_layout(preferences, 320, 88, 1, 1, WIDGET)
    assert small.visible == ("battery_level",)
    assert small.details == ("output_power",)
    large = widget_layout(preferences, 900, 88, 1, 1, WIDGET)
    assert large.visible == ("battery_level",)
    assert large.details == ("input_power", "output_power")
    expanded = widget_layout(preferences, 900, 88, 6, 1, WIDGET)
    assert expanded.visible == ("battery_level", "input_power")
    assert expanded.details == ("output_power",)


def test_minimal_honors_small_selection_and_keeps_other_metrics_in_details():
    preferences = replace(WidgetPreferences(), small_metrics=("input_power", "estimated_runtime"))
    result = widget_layout(preferences, 240, 56, 1, 1, WIDGET)
    assert result.visible == ("input_power",)
    assert result.details == ("estimated_runtime",)
    result = widget_layout(preferences, 240, 56, 3, 1, WIDGET)
    assert result.visible == ("input_power", "estimated_runtime")
    assert result.details == ()


@pytest.mark.design
def test_minimal_reflows_all_selected_metrics_between_one_row_and_multiple_rows(runtime, qapp):
    selected = METRICS[::-1]
    runtime.controller.update_widget(enabled=True, small_metrics=METRICS, metric_order=selected)
    widget = runtime.widget
    for size, expected in (((520, 56), selected), ((240, 56), selected[:3]), ((240, 150), selected)):
        widget.resize(*size)
        wait_until(qapp, lambda: widget.composition.mode == "minimal" and widget.composition.visible == expected)
        assert widget.composition.details == tuple(key for key in selected if key not in expected)
        visible = [widget.readings[key].geometry() for key in expected]
        assert all(widget.rect().contains(rect) for rect in visible)
        assert all(not rect.intersects(other) for index, rect in enumerate(visible) for other in visible[index + 1:])
        assert len({rect.y() for rect in visible}) == (2 if size[1] == 150 else 1)


@pytest.mark.parametrize("dock,core,direction", [
    ("bottom", Rectangle(500, 744, 240, 56), "top"),
    ("top", Rectangle(500, 0, 240, 56), "bottom"),
    ("left", Rectangle(0, 300, 240, 56), "right"),
    ("right", Rectangle(960, 300, 240, 56), "left"),
    ("", Rectangle(500, 740, 240, 56), "top"),
])
def test_details_open_inward_without_moving_the_core(dock, core, direction):
    original = core
    actual, panel = details_placement(core, Rectangle(0, 0, 1200, 800), (320, 320), dock)
    assert actual == direction
    assert core == original
    assert 0 <= panel.x and panel.right <= 1200 and 0 <= panel.y and panel.bottom <= 800
    assert panel.right <= core.x or panel.x >= core.right or panel.bottom <= core.y or panel.y >= core.bottom


def test_migration_always_uses_main_and_retains_legacy_data():
    old = replace(AppSettings(), main_scale=1.25, background_opacity=0.37, monitor_geometry=(30, 40, 500, 350), mini_enabled=True, mini_scale=2, mini_position=(700, 800), mini_hidden_metrics=("estimated_runtime",)).to_dict()
    old["version"] = 3
    old.pop("widget")
    migrated = AppSettings.from_dict(old)
    assert migrated.widget.enabled
    assert migrated.widget.geometry == (30, 40, 500, 350)
    assert migrated.widget.scale == 1.25 and migrated.widget.opacity == 0.37
    assert migrated.widget.small_metrics == migrated.widget.large_metrics == METRICS[:3]
    assert migrated.widget.expanded_metrics == ("estimated_runtime",)
    assert migrated.mini_position == (700, 800) and migrated.mini_scale == 2
    assert AppSettings.from_dict(migrated.to_dict()) == migrated
    assert migrated.to_dict()["version"] == 4


@pytest.mark.parametrize("changes", [
    {"small_metrics": ("input_power",), "large_metrics": ()},
    {"expanded_metrics": ("battery_level",)},
    {"large_metrics": (), "small_metrics": ()},
    {"metric_order": METRICS[:-1]}, {"opacity": True}, {"dock": "invalid"},
])
def test_invalid_widget_settings_rejected(changes):
    with pytest.raises(ValueError):
        replace(WidgetPreferences(), **changes).validate()


def test_application_owns_one_overlay_and_hotkeys_are_aliases(runtime):
    assert runtime.widget is runtime.main is runtime.mini
    assert not runtime.widget.isVisible()
    runtime.hotkey("toggle_mini")
    assert runtime.widget.isVisible()
    runtime.hotkey("toggle_main")
    assert not runtime.widget.isVisible()
    assert runtime.main_action is runtime.mini_action


def test_protective_background_is_absent_from_widget_and_tray_menus(runtime):
    widget_menu = runtime.widget.overlay.menu
    widget_menu.aboutToShow.emit()
    tray_menu = runtime.tray.contextMenu()
    tray_menu.aboutToShow.emit()
    label = i18n.t("restore_overlay")
    for menu in (widget_menu, tray_menu, *tray_menu.findChildren(QMenu)):
        assert label not in {action.text() for action in menu.actions()}


def test_protective_background_settings_button_previews_until_saved(runtime, qapp):
    controller = runtime.controller
    controller.update_widget(opacity=0)
    dashboard = runtime.dashboard
    widget_settings = dashboard.appearance_tabs.widget(1)
    restore = next(button for button in widget_settings.findChildren(QPushButton)
                   if button.text() == i18n.t("restore_overlay"))

    restore.click()
    wait_until(qapp, lambda: controller.ui_settings.widget.opacity == pytest.approx(0.82))
    assert controller.store.load().widget.opacity == 0

    dashboard.reject()
    assert controller.ui_settings.widget.opacity == 0

    restore.click()
    wait_until(qapp, lambda: dashboard.save_button.isEnabled())
    dashboard.save_button.click()
    assert controller.store.load().widget.opacity == pytest.approx(0.82)


def test_visibility_flags_are_cumulative_and_details_only_is_exclusive(runtime):
    editor = runtime.dashboard.metrics
    row = editor.rows["estimated_runtime"]
    row.controls["small"].setChecked(True)
    assert row.controls["large"].isChecked() and not row.controls["large"].isEnabled()
    draft = runtime.dashboard.gather(False).widget
    assert "estimated_runtime" in draft.small_metrics and "estimated_runtime" in draft.large_metrics
    row.controls["expanded"].setChecked(True)
    draft = runtime.dashboard.gather(False).widget
    assert "estimated_runtime" in draft.expanded_metrics
    assert "estimated_runtime" not in draft.large_metrics and "estimated_runtime" not in draft.small_metrics


def test_runtime_changes_preserve_other_staged_widget_fields(runtime):
    dashboard = runtime.dashboard
    dashboard.main_enabled.setChecked(True)
    dashboard.main_alpha.setValue(40)
    dashboard.overlay_fields["main"]["position_locked"].setChecked(True)
    dashboard._draft_changed()
    assert runtime.widget.isVisible()
    assert runtime.widget.overlay.change(pinned=False)
    assert runtime.controller.ui_settings.widget.opacity == 0.4
    assert runtime.controller.ui_settings.widget.overlay.position_locked
    runtime.widget.close_button.click()
    dashboard.save()
    saved = runtime.controller.store.load().widget
    assert not saved.enabled and not saved.overlay.pinned
    assert saved.overlay.position_locked and saved.opacity == 0.4


def test_click_through_requires_recovery_and_explicit_recovery_updates_draft(runtime):
    assert not runtime.widget.overlay.change(click_through=True)
    assert not runtime.controller.settings.widget.overlay.click_through
    runtime.dashboard.overlay_fields["main"]["click_through"].setChecked(True)
    runtime.dashboard._draft_changed()
    runtime.recover_widgets()
    assert not runtime.controller.ui_settings.widget.overlay.click_through
    assert not runtime.dashboard.gather(False).widget.overlay.click_through


def test_details_toggle_does_not_change_base_geometry_or_button_positions(runtime, qapp):
    runtime.controller.update_widget(enabled=True, small_metrics=("battery_level",), large_metrics=("battery_level",), expanded_metrics=("input_power",))
    widget = runtime.widget
    geometry = widget.geometry()
    controls = [button.geometry() for button in (widget.overlay.pin, widget.reveal_button, widget.overlay.menu_button, widget.close_button)]
    widget.reveal_button.setChecked(True)
    qapp.processEvents()
    assert widget.details.isVisible()
    assert widget.geometry() == geometry
    assert controls == [button.geometry() for button in (widget.overlay.pin, widget.reveal_button, widget.overlay.menu_button, widget.close_button)]
    widget.controller.changed.emit()
    assert widget.details.isVisible()
    QTest.keyClick(widget.details, Qt.Key.Key_Escape)
    assert not widget.details.isVisible()


def test_controls_follow_pointer_and_keyboard_without_reserving_space(runtime, qapp, monkeypatch):
    runtime.controller.update_widget(enabled=True)
    widget = runtime.widget
    monkeypatch.setattr(widget, QWidget.underMouse.__name__, lambda: False)
    monkeypatch.setattr(widget.details, QWidget.underMouse.__name__, lambda: False)
    widget.activateWindow()
    qapp.processEvents()
    widget.clearFocus()
    focus = qapp.focusWidget()
    if focus is not None and focus.window() is widget:
        focus.clearFocus()
    QCoreApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))
    qapp.processEvents()
    geometry = widget.geometry()
    readings = {key: reading.geometry() for key, reading in widget.readings.items()}
    assert not widget.toolbar.isVisible()
    point = QPointF(20, 20)
    QCoreApplication.sendEvent(widget, QEnterEvent(point, point, point))
    qapp.processEvents()
    assert widget.toolbar.isVisible()
    QCoreApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))
    qapp.processEvents()
    assert not widget.toolbar.isVisible()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    qapp.processEvents()
    assert widget.toolbar.isVisible()
    assert widget.geometry() == geometry
    assert readings == {key: reading.geometry() for key, reading in widget.readings.items()}
    QTest.keyClick(widget, Qt.Key.Key_Tab)
    assert widget.overlay.pin.hasFocus()


@pytest.mark.parametrize("state,warning", [(ConnectionState.LIVE, False), (ConnectionState.STALE, True), (ConnectionState.DEVICE_OFFLINE, True), (ConnectionState.API_ERROR, True), (ConnectionState.CONNECTING, True)])
def test_hidden_status_keeps_nonlive_warning_and_stops_energy(runtime, state, warning):
    controller = runtime.controller
    controller.clock = lambda: 1000
    controller.telemetry = Telemetry(640, 185, 72, 1700000000, 1000)
    controller.connection = state
    controller.update_widget(enabled=True)
    assert runtime.widget.status.isHidden()
    assert runtime.widget.status_indicator.isVisible() == warning
    if warning:
        assert runtime.widget.status_indicator.accessibleName() == runtime.widget.status_indicator.toolTip()
        assert runtime.motion_driver.state.mode == "unknown"


def test_detail_panel_retains_open_state_across_pin_and_refresh(runtime):
    runtime.controller.update_widget(enabled=True, large_metrics=METRICS[:3], expanded_metrics=METRICS[3:])
    widget = runtime.widget
    widget.reveal_button.setChecked(True)
    assert widget.details.isVisible()
    assert widget.overlay.change(pinned=False)
    assert widget.details.isVisible() and widget.reveal_button.isChecked()
    assert not widget.details.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    runtime.controller.changed.emit()
    assert widget.details.isVisible()
    runtime.controller.update_widget(enabled=False)
    assert not widget.details.isVisible() and not widget.reveal_button.isChecked()


def test_telemetry_refresh_does_not_hide_open_detail_readings(runtime, qapp):
    controller = runtime.controller
    controller.update_widget(enabled=True, large_metrics=METRICS[:3], expanded_metrics=("estimated_runtime",))
    widget = runtime.widget
    widget.reveal_button.setChecked(True)
    QTest.qWait(40)
    reading = widget.details.readings["estimated_runtime"]
    hidden = []
    class VisibilityObserver(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.Hide:
                hidden.append(True)
            return False
    observer = VisibilityObserver(reading)
    reading.installEventFilter(observer)
    for _ in range(5):
        controller.changed.emit()
        qapp.processEvents()
    assert widget.details.isVisible() and reading.isVisible()
    assert not hidden


@pytest.mark.design
@pytest.mark.parametrize("size", [(240, 56), (320, 88), (360, 320), (760, 88)])
@pytest.mark.parametrize("language", ["en", "uk"])
def test_visible_readings_fit_and_have_inner_padding(runtime, qapp, size, language):
    runtime.controller.apply_settings(replace(runtime.controller.settings, language=language))
    runtime.controller.update_widget(enabled=True, opacity=0)
    widget = runtime.widget
    widget.resize(*size)
    QTest.qWait(40)
    if size == (240, 56) or size == (320, 88):
        assert widget.composition.visible == METRICS[:3]
    assert widget.composition.visible
    for key in widget.composition.visible:
        reading = widget.readings[key]
        assert widget.rect().contains(reading.geometry())
        assert reading.rect().contains(reading.value.geometry())
        assert reading.box.contentsMargins().left() > 0
        assert reading.value.outlined


@pytest.mark.design
@pytest.mark.parametrize("language", ["en", "uk"])
@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5, 2.0])
def test_power_value_width_changes_fit_and_return_to_baseline(runtime, qapp, language, scale):
    controller = runtime.controller
    controller.apply_settings(replace(controller.settings, language=language))
    controller.update_widget(enabled=True, scale=scale, small_metrics=METRICS[:3],
                             large_metrics=METRICS[:3], expanded_metrics=("estimated_runtime",))
    widget = runtime.widget
    widget.resize(round(240 * scale), round(56 * scale))
    wait_until(qapp, lambda: widget.composition.mode == "minimal")
    widget.reveal_button.setChecked(True)
    wait_until(qapp, lambda: widget.details.isVisible())
    geometry = widget.geometry()
    composition = widget.composition
    assert composition.visible == METRICS[:3]
    details_geometry = widget.details.geometry()
    readings = [widget.readings[key] for key in composition.visible]
    value_alignment = Qt.AlignmentFlag.AlignHCenter
    assert all(reading.value.alignment() & value_alignment for reading in readings)

    for watts in (999, 1000, 1850, 10000, 999):
        controller.telemetry = Telemetry(watts, watts, 72, 1795780800, time.monotonic())
        controller.connection = ConnectionState.LIVE
        controller.changed.emit()
        qapp.processEvents()
        assert widget.geometry() == geometry
        assert widget.composition == composition
        assert widget.details.isVisible()
        assert widget.details.geometry() == details_geometry
        for key, reading in zip(composition.visible, readings):
            full = metric_text(controller, key)
            assert reading.value.text() in (full, full.split(i18n.t("unit_watt"))[0].strip())
            assert reading.value.toolTip() == (full if reading.value.text() != full else "")
            if watts == 999:
                assert reading.value.text() == full
            assert widget.rect().contains(reading.geometry())
            assert reading.rect().contains(reading.value.geometry())
            assert reading.value.alignment() & value_alignment

    controller.update_widget(opacity=0)
    qapp.processEvents()
    assert all(reading.value.alignment() & value_alignment for reading in readings)


@pytest.mark.design
@pytest.mark.parametrize("language", ["en", "uk"])
def test_tight_power_card_hides_unit_accessibly_and_restores_it(runtime, qapp, language):
    controller = runtime.controller
    controller.apply_settings(replace(controller.settings, language=language))
    controller.update_widget(enabled=True, scale=2.0, small_metrics=METRICS[:3],
                             large_metrics=METRICS[:3])
    widget = runtime.widget
    widget.resize(480, 112)
    wait_until(qapp, lambda: widget.composition.mode == "minimal")
    geometry = widget.geometry()
    composition = widget.composition
    assert composition.visible == METRICS[:3]
    controller.telemetry = Telemetry(9876543, 8765432, 72, 1795780800, time.monotonic())
    controller.connection = ConnectionState.LIVE
    controller.changed.emit()
    qapp.processEvents()
    hidden = []
    for key in ("input_power", "output_power"):
        reading = widget.readings[key]
        complete = metric_text(controller, key)
        digits = complete.split(i18n.t("unit_watt"))[0].strip()
        assert reading.value.text() in (complete, digits)
        if reading.value.text() != complete:
            hidden.append((key, reading, complete))
            assert i18n.t("unit_watt") not in reading.value.text()
            assert reading.value.text() == complete.split(i18n.t("unit_watt"))[0].strip()
            assert reading.value.toolTip() == complete
            assert complete in reading.accessibleName()
    assert hidden
    assert widget.geometry() == geometry
    assert widget.composition == composition

    controller.telemetry = Telemetry(999, 999, 72, 1795780800, time.monotonic())
    controller.changed.emit()
    qapp.processEvents()
    assert widget.geometry() == geometry
    assert widget.composition == composition
    for _, reading, _ in hidden:
        assert reading.value.text() == metric_text(controller, reading.key)
        assert reading.value.toolTip() == ""
        assert i18n.t("unit_watt") in reading.value.text()

    controller.telemetry = Telemetry(9876543, 8765432, 72, 1795780800, time.monotonic())
    controller.changed.emit()
    qapp.processEvents()
    for _, reading, complete in hidden:
        assert reading.value.text() == complete.split(i18n.t("unit_watt"))[0].strip()

    widget.resize(720, 112)
    wait_until(qapp, lambda: widget.composition.mode == "minimal" and
               all(reading.value.text() == complete for _, reading, complete in hidden))
    for _, reading, _ in hidden:
        assert reading.value.text() == metric_text(controller, reading.key)
        assert reading.value.toolTip() == ""


@pytest.mark.design
@pytest.mark.parametrize("size,language,scale", [((240, 56), "uk", 1), ((520, 350), "en", 1.25)])
def test_telemetry_updates_keep_adaptive_widget_and_details_readings_stable(runtime, qapp, monkeypatch, size, language, scale):
    controller = runtime.controller
    controller.apply_settings(replace(controller.settings, language=language, manual_min=20, manual_max=90))
    controller.update_widget(enabled=True, scale=scale, small_metrics=METRICS[:3],
                             large_metrics=METRICS[:3], expanded_metrics=("estimated_runtime",))
    reading_state = Controller.reading_state
    monkeypatch.setattr(Controller, "reading_state", lambda self, key: "loading" if self.telemetry is None else reading_state(self, key))
    widget = runtime.widget
    widget.resize(*size)
    QTest.qWait(40)
    widget.reveal_button.setChecked(True)
    QTest.qWait(40)
    readings = [*(widget.readings[key] for key in widget.composition.visible),
                widget.details.readings["estimated_runtime"]]

    def slots():
        geometry = tuple((reading.geometry(), reading.value.geometry(), reading.value.font().pixelSize()) for reading in readings)
        return widget.composition, widget.details.geometry(), geometry

    assert widget.composition.visible == METRICS[:3]
    assert widget.details.isVisible()
    assert widget.readings["input_power"].loader.isVisible()
    baseline = slots()
    for watts, state, time_mode in [(0, ConnectionState.LIVE, "runtime"), (1850, ConnectionState.LIVE, "charge"),
                                    (98, ConnectionState.STALE, "waiting")]:
        controller.telemetry = Telemetry(watts, 325, 72, 1795780800, time.monotonic())
        controller.connection = state
        controller.changed.emit()
        QTest.qWait(25)
        reading = widget.readings["input_power"]
        assert reading.value.text() == metric_text(controller, reading.key)
        assert controller.remaining_presentation.mode == time_mode
        assert widget.details.isVisible()
        assert slots() == baseline
    controller.telemetry = replace(controller.telemetry, input_w=12345678901234567890)
    controller.changed.emit()
    qapp.processEvents()
    full_value = metric_text(controller, reading.key)
    assert "…" in reading.value.text()
    assert reading.value.toolTip() == full_value
    assert full_value in reading.accessibleName()
    assert slots() == baseline


@pytest.mark.design
@pytest.mark.parametrize("language,scale,size", [("en", 1, (520, 350)), ("uk", 1.25, (520, 350))],
                         ids=["en-100%-wide", "uk-125%-wide"])
def test_adaptive_runtime_contour_is_centered_in_widget_and_details(runtime, qapp, language, scale, size):
    controller = runtime.controller
    controller.apply_settings(replace(controller.settings, language=language, scale=scale))
    controller.update_widget(enabled=True, scale=scale, small_metrics=METRICS, large_metrics=METRICS,
                             expanded_metrics=())
    controller.connection = ConnectionState.LIVE
    controller.telemetry = Telemetry(700, 700, 72, time.time(), controller.clock(), 20, 80,
                                     ports=(("ac_input", 700),))
    widget = runtime.widget
    widget.resize(*size)
    widget.show()
    wait_until(qapp, lambda: "estimated_runtime" in widget.composition.visible)
    qapp.processEvents()

    def assert_centered_contour(reading):
        indicator = reading.infinity
        assert indicator.isVisible()
        assert indicator.outline.elementCount() > 0
        path_bounds = indicator.outline.boundingRect()
        half_outline = (max(2, indicator.path_height / 8) + 4) / 2
        painted_bounds = path_bounds.adjusted(-half_outline, -half_outline, half_outline, half_outline)
        value_bounds = reading.value.contentsRect()
        contour_center = indicator.mapTo(reading, painted_bounds.center().toPoint()).x()
        content_center = reading.value.mapTo(reading, value_bounds.center()).x()
        assert abs(contour_center - content_center) <= 2
        painted_rect = painted_bounds.toAlignedRect()
        assert indicator.rect().left() <= painted_rect.left()
        assert indicator.rect().right() >= painted_rect.right()

    reading = widget.readings["estimated_runtime"]
    assert reading.value.alignment() & Qt.AlignmentFlag.AlignHCenter
    assert_centered_contour(reading)

    controller.update_widget(enabled=True, scale=scale, small_metrics=METRICS[:3], large_metrics=METRICS[:3],
                             expanded_metrics=("estimated_runtime",))
    wait_until(qapp, lambda: widget.composition.details == ("estimated_runtime",))
    widget.reveal_button.setChecked(True)
    wait_until(qapp, lambda: widget.details.isVisible())
    details_reading = widget.details.readings["estimated_runtime"]
    assert details_reading.value.alignment() & Qt.AlignmentFlag.AlignLeft
    assert_centered_contour(details_reading)


@pytest.mark.design
def test_large_to_wide_releases_hero_minimum_without_clipping(runtime, qapp):
    runtime.controller.update_widget(enabled=True)
    widget = runtime.widget
    widget.resize(512, 350)
    QTest.qWait(40)
    widget.resize(760, 88)
    QTest.qWait(40)
    assert widget.composition.visible
    for key in widget.composition.visible:
        reading = widget.readings[key]
        assert widget.rect().contains(reading.geometry())
        assert reading.rect().contains(reading.value.geometry())
