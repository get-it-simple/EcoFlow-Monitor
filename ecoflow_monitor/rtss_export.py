import logging
import math
import threading
import time

from PySide6.QtCore import QObject, Qt, Signal

from ecoflow_monitor.adapters.performance_counters import PerformanceCounterAdapter
from ecoflow_monitor.adapters.rtss import RtssAdapter


logger = logging.getLogger(__name__)
RTSS_METRICS = ("battery_level", "input_power", "output_power", "remaining_time_seconds")
PROBE_SECONDS = 5
BUSY_RETRY_SECONDS = 0.05
CLEAR_TIMEOUT_SECONDS = 0.5
EXTERNAL_RELEASE_TIMEOUT_SECONDS = 1.0
RtssReadings = tuple[tuple[str, float, float], ...]


def _format_duration(seconds: float) -> str:
    hours, minutes = divmod(round(seconds / 60), 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def format_osd(readings: RtssReadings, now: float) -> str | None:
    values = {key: value for key, value, expires in readings if expires > now}
    parts = []
    if "battery_level" in values:
        parts.append(f"{values['battery_level']:.0f}%")
    if "input_power" in values:
        parts.append(f"IN {values['input_power']:.0f} W")
    if "output_power" in values:
        parts.append(f"OUT {values['output_power']:.0f} W")
    if "remaining_time_seconds" in values:
        parts.append(_format_duration(values["remaining_time_seconds"]))
    return " | ".join(("EcoFlow", *parts)) if parts else None


def counter_values(readings: RtssReadings, now: float) -> dict[str, int]:
    return {
        key: round(value) for key, value, expires in readings
        if key in RTSS_METRICS and expires > now and math.isfinite(value) and value >= 0
    }


class RtssPublisher(QObject):
    status_changed = Signal()
    _reported = Signal(int, str)

    def __init__(self, parent: QObject, clock, adapter=None, counter_adapter=None):
        super().__init__(parent)
        self.status = "waiting"
        self._clock = clock
        self._adapter = adapter if adapter is not None else RtssAdapter()
        self._counter_adapter = counter_adapter if counter_adapter is not None else PerformanceCounterAdapter()
        self._condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._mode = "off"
        self._readings: RtssReadings = ()
        self._revision = 0
        self._clear_requested = False
        self._closing = False
        self._external_suspension: threading.Event | None = None
        self._reported.connect(self._apply_status, Qt.ConnectionType.QueuedConnection)

    def update(self, mode: str, readings: RtssReadings = ()) -> None:
        with self._condition:
            if self._closing or (mode, readings) == (self._mode, self._readings):
                return
            if mode != self._mode:
                self.status = "waiting"
                self._clear_requested |= self._mode != "off"
            self._mode, self._readings = mode, readings
            self._revision += 1
            if mode != "off":
                self._start_worker()
            self._condition.notify()

    def _start_worker(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="ecoflow-rtss", daemon=True)
            self._thread.start()

    def suspend_external(self) -> bool:
        with self._condition:
            if self._closing:
                return False
            released = threading.Event()
            self._external_suspension = released
            self._revision += 1
            self._start_worker()
            self._condition.notify()
        return released.wait(EXTERNAL_RELEASE_TIMEOUT_SECONDS)

    def refresh_external(self, status: str = "waiting") -> None:
        with self._condition:
            if self._closing:
                return
            suspended = self._external_suspension is not None
            self._external_suspension = None
            if self._mode == "external":
                self.status = status
            if suspended or self._mode == "external":
                self._revision += 1
                self._condition.notify()

    def close(self) -> None:
        with self._condition:
            if self._closing:
                return
            self._closing = True
            self._revision += 1
            self._condition.notify()
        if self._thread is not None:
            self._thread.join(timeout=1)
            if self._thread.is_alive():
                logger.warning("Overlay telemetry cleanup has not finished")

    def _apply_status(self, revision: int, status: str) -> None:
        if self._closing or self._mode == "off" or revision != self._revision or status == self.status:
            return
        self.status = status
        self.status_changed.emit()

    def _update_rtss(self, text: str | None) -> str:
        try:
            return self._adapter.update(text)
        except Exception:
            logger.exception("RTSS OSD update failed")
            return "unavailable"

    def _publish(self, mode: str, readings: RtssReadings, now: float) -> str:
        if mode == "rtss":
            result = self._update_rtss(format_osd(readings, now))
            return {"ready": "waiting_data", "busy": "unavailable"}.get(result, result)
        try:
            result = self._counter_adapter.update(counter_values(readings, now))
        except Exception:
            logger.exception("External sensor update failed")
            return "unavailable"
        return "publishing" if result == "published" else result

    def _clear(self, mode: str) -> bool:
        if mode == "external":
            try:
                return self._counter_adapter.close() is not False
            except Exception:
                logger.exception("External sensor cleanup failed")
                return False
        return mode != "rtss" or self._update_rtss(None) != "busy"

    def _run(self) -> None:
        handled_revision = 0
        next_update = math.inf
        owner = "off"
        while True:
            with self._condition:
                while handled_revision == self._revision and (delay := next_update - time.monotonic()) > 0:
                    self._condition.wait(None if math.isinf(delay) else delay)
                handled_revision = self._revision
                closing, mode, readings = self._closing, self._mode, self._readings
                suspension = self._external_suspension
                if mode == "external" and suspension is not None:
                    mode = "off"
                clear = self._clear_requested or closing
                self._clear_requested = False
            next_update = math.inf
            if closing:
                deadline = time.monotonic() + CLEAR_TIMEOUT_SECONDS
                while not self._clear(owner):
                    if time.monotonic() >= deadline:
                        logger.warning("Overlay telemetry cleanup could not finish")
                        break
                    time.sleep(BUSY_RETRY_SECONDS)
                return
            if suspension is not None and owner != "external":
                suspension.set()
            if clear or owner != mode:
                if self._clear(owner):
                    if suspension is not None and owner == "external":
                        suspension.set()
                    owner = "off"
                else:
                    with self._condition:
                        self._clear_requested |= clear
                    self._reported.emit(handled_revision, "unavailable")
                    next_update = time.monotonic() + BUSY_RETRY_SECONDS
                    continue
            if mode == "off":
                continue
            with self._condition:
                if handled_revision != self._revision:
                    continue
            now = self._clock()
            owner = mode
            status = self._publish(mode, readings, now)
            self._reported.emit(handled_revision, status)
            expires = min((expiry for _, _, expiry in readings if expiry > now), default=math.inf)
            next_update = time.monotonic() + min(PROBE_SECONDS, max(0, expires - self._clock()))
