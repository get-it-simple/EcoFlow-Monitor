from PySide6.QtWidgets import QHBoxLayout, QLayout, QSizePolicy, QWidget

from ecoflow_monitor.settings import DASHBOARD_SUMMARY_METRICS
from ecoflow_monitor.ui.readings import MetricReading
from ecoflow_monitor.ui.tokens import SPACE, TOKENS


class DashboardSummary(QWidget):
    def __init__(self, controller, parent):
        super().__init__(parent)
        self.controller = controller
        self.setObjectName("dashboard_summary")
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.readings = {key: MetricReading(controller, key, self) for key in DASHBOARD_SUMMARY_METRICS}
        for reading in self.readings.values():
            reading.setProperty("focus_target", True)
            reading.box.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.order = ()
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

    def refresh(self, scale, order, clear):
        if self.order != order:
            self.order = order
            while self.row.count():
                self.row.takeAt(0)
            for key in order:
                self.row.addWidget(self.readings[key])
            items = [self.readings[key] for key in order]
            for first, second in zip(items, items[1:]):
                self.setTabOrder(first, second)
        self.row.setSpacing(round(SPACE[1] * scale))
        for reading in self.readings.values():
            reading.material = "Clear" if clear else "Panel"
            reading.configure(scale, TOKENS["widget"]["minimalValueSize"], clear, labels=False,
                              padding=TOKENS["widget"]["minimalPadding"], fixed_slot=True, center_value=True)
            reading.setFixedWidth(reading.baseline_size().width())
        self.setFixedWidth(self.reading_width())

    def reading_width(self):
        minimums = sum(reading.minimumWidth() for reading in self.readings.values())
        return minimums + self.row.spacing() * max(0, len(self.order) - 1)
