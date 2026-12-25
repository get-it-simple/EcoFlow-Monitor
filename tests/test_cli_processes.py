from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from integration_fixtures import demo_integration

from ecoflow_monitor.adapters.integrations import IntegrationAdapter, IntegrationObservation, running_processes
from ecoflow_monitor.domain import normalized_executable
from ecoflow_monitor.integrations import IntegrationDefinition
from ecoflow_monitor.integration_state import ProcessIdentity
from ecoflow_monitor.ui.integrations import IntegrationsEditor


@pytest.fixture
def module(tmp_path, monkeypatch):
    executable = tmp_path / "Demo.exe"
    executable.write_bytes(b"synthetic")
    process = SimpleNamespace(info={"name": executable.name, "exe": str(executable)})
    def process_iter(attrs):
        assert attrs == ["name", "exe"]
        return (process,)
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", process_iter)
    return replace(demo_integration(), enabled=True, executable=str(executable), gpu_id="obsolete GPU identity")


def test_cli_dispatch_uses_only_approved_command_arguments(module, monkeypatch):
    calls = []
    def forbidden(*args, **kwargs):
        pytest.fail("CLI integration must not inspect unrelated files or process memory")
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(Path, "glob", forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr("ctypes.WinDLL", forbidden)
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", run)
    adapter = IntegrationAdapter()
    assert adapter.inspect(module).ready
    for slot in (5, 1, 2):
        result = adapter.transition(module, None, module.profiles[slot - 1], lambda: True)
        assert result.success and result.completed == 1 and result.exit_code == 0
    assert [args for args, kwargs in calls] == [(module.executable, "--profile", "5"), (module.executable, "--profile", "1"), (module.executable, "--profile", "2")]
    assert all(kwargs["shell"] is False and kwargs["timeout"] == 5 and kwargs["cwd"] == str(Path(module.executable).parent) for args, kwargs in calls)


def test_stopped_target_never_launches_without_launch_permission(module, monkeypatch):
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", lambda *args: ())
    def unexpected(*args, **kwargs):
        pytest.fail("Stopped target must not be launched")
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", unexpected)
    result = IntegrationAdapter().transition(module, None, module.profiles[4], lambda: True)
    assert not result.success and result.error == "integration_not_running" and result.completed == 0


def test_target_exit_between_observation_and_dispatch_is_rechecked(module, monkeypatch):
    adapter = IntegrationAdapter()
    assert adapter.inspect(module).ready
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", lambda *args: ())
    def unexpected(*args, **kwargs):
        pytest.fail("Old process observation must not permit launching a stopped instance")
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", unexpected)
    assert not adapter.transition(module, None, module.profiles[4], lambda: True).success


def test_blank_path_requires_an_explicit_executable(module):
    observation = IntegrationAdapter().inspect(replace(module, executable=""))
    assert not observation.ready and observation.availability == "integration_invalid_path"


def test_configured_path_does_not_target_another_same_named_process(module, tmp_path):
    other = tmp_path / "other" / "Demo.exe"
    other.parent.mkdir()
    other.write_bytes(b"synthetic")
    assert IntegrationAdapter().inspect(replace(module, executable=str(other))).availability == "integration_not_running"


def test_inaccessible_process_path_is_distinct_from_stopped(module, monkeypatch):
    process = SimpleNamespace(info={"name": "Demo.exe", "exe": None})
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", lambda *args: (process,))
    observation = IntegrationAdapter().inspect(module)
    assert not observation.ready and observation.availability == "integration_access_denied"
    assert "demo.exe" in running_processes().inaccessible_names


def test_disabled_integration_does_not_scan_processes(module, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Disabled module must not scan processes")
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", unexpected)
    assert IntegrationAdapter().inspect(replace(module, enabled=False)).availability == "integration_disabled"


@pytest.mark.parametrize("count", [1, 2])
def test_process_identity_requires_one_known_instance(module, monkeypatch, count):
    processes = tuple(SimpleNamespace(info={"name": "Demo.exe", "exe": module.executable},
                                      pid=1234 + index, create_time=lambda: 1000.0) for index in range(count))
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", lambda *args: processes)
    observation = IntegrationAdapter().inspect(module)
    expected = ProcessIdentity(normalized_executable(module.executable), 1234, 1000.0)
    assert observation.ready
    assert observation.process == (expected if count == 1 else None)


def test_unknown_duplicate_prevents_persistent_process_identity(module, monkeypatch):
    known = SimpleNamespace(info={"name": "Demo.exe", "exe": module.executable}, pid=1234, create_time=lambda: 1000.0)
    unknown = SimpleNamespace(info=known.info)
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.psutil.process_iter", lambda *args: (known, unknown))
    assert IntegrationAdapter().inspect(module).process is None


def test_process_restart_between_reaction_steps_stops_transition(module, monkeypatch):
    adapter = IntegrationAdapter()
    process = ProcessIdentity(normalized_executable(module.executable), 1234, 1000.0)
    current_process = [process]
    monkeypatch.setattr(adapter, "inspect", lambda module: IntegrationObservation(
        "integration_ready", executable=module.executable, process=current_process[0]))
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        current_process[0] = replace(process, created=2000.0)
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", run)
    target = replace(module.profiles[0], activation=replace(module.profiles[0].activation,
                                                              commands=("{app} {cli:profile_1}", "{app} {cli:profile_1}")))
    result = adapter.transition(module, None, target, lambda: True)
    assert not result.success and result.completed == 1 and result.error == "integration_cancelled"
    assert len(calls) == 1


def test_cli_launch_can_establish_identity_between_steps(module, monkeypatch):
    module = replace(module, allow_launch=True)
    adapter = IntegrationAdapter()
    process = ProcessIdentity(normalized_executable(module.executable), 1234, 1000.0)
    current_process = [None]
    monkeypatch.setattr(adapter, "inspect", lambda selected: IntegrationObservation(
        "integration_ready", executable=module.executable, process=current_process[0]))
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        current_process[0] = process
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", run)
    target = replace(module.profiles[0], activation=replace(module.profiles[0].activation,
                                                          commands=("{app} {cli:profile_1}", "{app} {cli:profile_1}")))
    result = adapter.transition(module, None, target, lambda: True)
    assert result.success and result.completed == 2 and result.process is None
    assert len(calls) == 2


@pytest.mark.parametrize("failure,reason", [(5, "integration_permission_denied"), (740, "integration_elevation_required"),
                                          (2, "integration_command_failed"), ("timeout", "integration_timeout"),
                                          ("exit", "integration_command_failed")])
def test_cli_errors_preserve_windows_and_exit_codes(module, monkeypatch, failure, reason):
    def run(args, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 5)
        if failure == "exit":
            return subprocess.CompletedProcess(args, 7)
        error = OSError("synthetic Windows command failure")
        error.winerror = failure
        raise error
    monkeypatch.setattr("ecoflow_monitor.adapters.integrations.subprocess.run", run)
    result = IntegrationAdapter().transition(module, None, module.profiles[4], lambda: True)
    assert not result.success and result.error == reason
    assert (result.phase, result.step, result.completed) == ("activation", 1, 0)
    assert result.winerror == (failure if isinstance(failure, int) else None)
    assert result.exit_code == (7 if failure == "exit" else None)


def test_legacy_gpu_identity_survives_roundtrip_and_settings_editor(module, qapp):
    restored = IntegrationDefinition.from_dict(module.to_dict())
    assert restored == module
    editor = IntegrationsEditor()
    try:
        editor.load((restored,))
        assert not hasattr(editor, "gpu")
        assert editor.modules()[0] == restored
    finally:
        editor.deleteLater()
