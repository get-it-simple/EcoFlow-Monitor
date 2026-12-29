import hashlib

import pytest

from ecoflow_monitor.adapters import performance_counter_setup as setup


@pytest.mark.parametrize(("expected", "error_code"), [("registered", None), ("cancelled", 1223), ("unavailable", 5)])
def test_valid_counter_setup_maps_result_and_closes_handle(monkeypatch, tmp_path, expected, error_code):
    helper = tmp_path / "EcoFlowMonitorCounterSetup.exe"
    package = b"synthetic counter setup package"
    helper.write_bytes(package)
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setattr(setup, "_setup_package", lambda: (helper, hashlib.sha256(package).hexdigest()))
    monkeypatch.setattr(setup, "_open_readonly", lambda _: 25)
    closed = []
    monkeypatch.setitem(vars(setup), "close_handle", closed.append)

    def run(executable):
        assert executable == helper
        if error_code is not None:
            error = OSError("synthetic Windows setup error")
            error.winerror = error_code
            raise error
        return 0

    monkeypatch.setattr(setup, "_run_setup", run)

    assert setup.register_performance_counters() == expected
    assert closed == [25]


def test_altered_counter_setup_cannot_be_launched(monkeypatch, tmp_path):
    helper = tmp_path / "EcoFlowMonitorCounterSetup.exe"
    helper.write_bytes(b"unexpected package content")
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setattr(setup, "_setup_package", lambda: (helper, hashlib.sha256(b"approved bytes").hexdigest()))
    monkeypatch.setattr(setup, "_open_readonly", lambda _: 25)
    closed = []
    monkeypatch.setitem(vars(setup), "close_handle", closed.append)
    monkeypatch.setattr(setup, "_run_setup", lambda _: pytest.fail("an altered helper cannot be launched"))

    assert setup.register_performance_counters() == "unavailable"
    assert closed == [25]


def test_counter_setup_without_build_resources_reports_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setitem(vars(setup.sys), "frozen", True)
    monkeypatch.setitem(vars(setup.sys), "_MEIPASS", str(tmp_path))
    monkeypatch.delitem(vars(setup.sys), "_ecoflow_counter_setup_sha256", raising=False)
    monkeypatch.setattr(setup, "_run_setup", lambda _: pytest.fail("missing setup resources cannot be launched"))

    assert setup.register_performance_counters() == "setup_missing"


@pytest.mark.parametrize(("result", "expected"), [(0, "unregistered"), (14, "unavailable")])
def test_unregister_counter_setup_maps_result_and_closes_handle(monkeypatch, tmp_path, result, expected):
    helper = tmp_path / "EcoFlowMonitorCounterSetup.exe"
    package = b"synthetic counter setup package"
    helper.write_bytes(package)
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setattr(setup, "_setup_package", lambda: (helper, hashlib.sha256(package).hexdigest()))
    monkeypatch.setattr(setup, "_open_readonly", lambda _: 25)
    closed = []
    monkeypatch.setitem(vars(setup), "close_handle", closed.append)
    launched = []

    def run(executable, unregister=False):
        launched.append((executable, unregister))
        return result

    monkeypatch.setattr(setup, "_run_setup", run)

    assert setup.unregister_performance_counters() == expected
    assert launched == [(helper, True)]
    assert closed == [25]


def test_unregister_counter_setup_maps_uac_cancellation(monkeypatch, tmp_path):
    helper = tmp_path / "EcoFlowMonitorCounterSetup.exe"
    package = b"synthetic counter setup package"
    helper.write_bytes(package)
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setattr(setup, "_setup_package", lambda: (helper, hashlib.sha256(package).hexdigest()))
    monkeypatch.setattr(setup, "_open_readonly", lambda _: 25)
    closed = []
    monkeypatch.setitem(vars(setup), "close_handle", closed.append)

    def run(executable, unregister=False):
        assert (executable, unregister) == (helper, True)
        error = OSError("synthetic Windows setup error")
        error.winerror = 1223
        raise error

    monkeypatch.setattr(setup, "_run_setup", run)

    assert setup.unregister_performance_counters() == "cancelled"
    assert closed == [25]


def test_unregister_counter_setup_without_build_resources_reports_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.sys, "platform", "win32")
    monkeypatch.setitem(vars(setup.sys), "frozen", True)
    monkeypatch.setitem(vars(setup.sys), "_MEIPASS", str(tmp_path))
    monkeypatch.delitem(vars(setup.sys), "_ecoflow_counter_setup_sha256", raising=False)
    monkeypatch.setattr(setup, "_run_setup", lambda *_args, **_kwargs: pytest.fail("missing setup resources cannot be launched"))

    assert setup.unregister_performance_counters() == "setup_missing"
