from dataclasses import dataclass
import logging
from pathlib import Path
import subprocess
import threading
from typing import Callable

import psutil

from ecoflow_monitor.adapters.executables import local_executable
from ecoflow_monitor.domain import normalized_executable
from ecoflow_monitor.integrations import ApplicationValueUnavailable, IntegrationDefinition, IntegrationProfile, template_value_keys
from ecoflow_monitor.integration_state import ProcessIdentity
from ecoflow_monitor.system_activity import ActivityCancelled


logger = logging.getLogger(__name__)
WINDOWS_COMMAND_ERRORS = {5: "integration_permission_denied", 740: "integration_elevation_required"}


@dataclass(frozen=True)
class IntegrationObservation:
    availability: str
    running: frozenset[str] = frozenset()
    executable: str = ""
    detail: str = ""
    process: ProcessIdentity | None = None

    @property
    def ready(self) -> bool:
        return self.availability == "integration_ready" and not self.detail


@dataclass(frozen=True)
class TransitionResult:
    success: bool
    completed: int = 0
    phase: str = ""
    step: int = 0
    error: str = ""
    exit_code: int | None = None
    winerror: int | None = None
    process: ProcessIdentity | None = None
    used_helper: bool = False
    helper_transport_failed: bool = False

    @property
    def permission_denied_before_launch(self) -> bool:
        return (not self.success and self.winerror in WINDOWS_COMMAND_ERRORS and self.exit_code is None
                and self.error == WINDOWS_COMMAND_ERRORS[self.winerror])


@dataclass(frozen=True)
class ProcessEntry:
    pid: int
    name: str
    executable: str
    created: float | None

    @property
    def identity(self) -> ProcessIdentity | None:
        if self.created is None:
            return None
        identity = ProcessIdentity(self.executable, self.pid, self.created)
        return identity if identity.valid() else None


@dataclass(frozen=True)
class ProcessSnapshot:
    running: frozenset[str] = frozenset()
    inaccessible_names: frozenset[str] = frozenset()
    identities: tuple[ProcessIdentity, ...] = ()
    uncertain_paths: frozenset[str] = frozenset()
    entries: tuple[ProcessEntry, ...] = ()

    @classmethod
    def from_entries(cls, entries):
        entries = tuple(entries)
        return cls(
            frozenset(item.executable for item in entries if item.executable),
            frozenset(item.name for item in entries if item.name and not item.executable),
            tuple(identity for item in entries if (identity := item.identity) is not None),
            frozenset(item.executable for item in entries if item.executable and item.identity is None),
            entries,
        )


def _process_entry(process, info) -> ProcessEntry:
    name = info.get("name") or ""
    path = normalized_executable(info.get("exe") or "")
    created = None
    if path:
        try:
            created = process.create_time()
        except (psutil.Error, OSError, AttributeError):
            pass
    return ProcessEntry(getattr(process, "pid", 0), name.casefold() or Path(path).name.casefold(), path, created)


def running_processes() -> ProcessSnapshot:
    iterator = psutil.process_iter
    if hasattr(iterator, "cache_clear"):
        iterator.cache_clear()
    return ProcessSnapshot.from_entries(_process_entry(process, process.info) for process in iterator(["name", "exe"]))


def process_entry(pid: int) -> ProcessEntry | None:
    try:
        process = psutil.Process(pid)
        return _process_entry(process, process.as_dict(attrs=["name", "exe"]))
    except (psutil.Error, OSError, ValueError):
        return None


def integration_process_names(modules) -> frozenset[str]:
    names = set()
    targets = {module.executable for module in modules if module.executable}
    names.update(Path(rule.executable).name.casefold() for module in modules for rule in module.application_rules)
    for path in targets:
        names.add(Path(path).name.casefold())
        try:
            names.add(Path(local_executable(path)).name.casefold())
        except (ValueError, OSError):
            pass
    names.discard("")
    return frozenset(names)


class IntegrationAdapter:
    def __init__(self):
        self.sessions = {}
        self._sessions_lock = threading.RLock()

    def start_elevated(self, module, current=None, *, executable=None):
        from ecoflow_monitor.adapters.elevation import ElevatedSession
        if current is not None and not current():
            raise ActivityCancelled()
        observation = self.inspect(module)
        if current is not None and not current():
            raise ActivityCancelled()
        if not observation.ready:
            raise ValueError(observation.availability)
        if executable is not None and observation.executable != executable:
            raise ActivityCancelled()
        session = ElevatedSession(module, observation.executable)
        try:
            session.start(current)
            confirmed = self.inspect(module)
            with self._sessions_lock:
                if current is not None and not current():
                    raise ActivityCancelled()
                if not confirmed.ready or confirmed.executable != observation.executable:
                    raise ActivityCancelled()
                if not session.ready:
                    raise OSError("Elevated helper is disconnected")
                previous = self.sessions.get(module.id)
                self.sessions[module.id] = session
        except Exception:
            session.close()
            raise
        if previous is not None:
            previous.close()
        return session

    def helper_ready(self, module: IntegrationDefinition, executable=None) -> bool:
        return self._ready_session(module, executable) is not None

    def helper_handle(self, module: IntegrationDefinition, executable=None):
        session = self._ready_session(module, executable)
        return session.handle if session is not None else None

    def _ready_session(self, module, executable):
        with self._sessions_lock:
            session = self.sessions.get(module.id)
            if session is None or not module.enabled or not session.matches(module):
                return None
            if session.ready:
                return session if executable is None or session.executable == executable else None
        self._evict_session(module.id, session)
        return None

    def _evict_session(self, identity, session):
        with self._sessions_lock:
            if self.sessions.get(identity) is session:
                del self.sessions[identity]
        session.close()

    def retain_sessions(self, modules):
        definitions = {module.id: module for module in modules if module.enabled}
        with self._sessions_lock:
            retired = [self.sessions.pop(identity) for identity, session in tuple(self.sessions.items())
                       if identity not in definitions or not session.matches(definitions[identity])]
        for session in retired:
            session.close()

    def close(self):
        self.retain_sessions(())

    def inspect(self, module: IntegrationDefinition, snapshot: ProcessSnapshot | None = None) -> IntegrationObservation:
        if not module.enabled:
            return IntegrationObservation("integration_disabled")
        if snapshot is None:
            snapshot = running_processes()
        running = snapshot.running
        try:
            path = local_executable(module.executable)
        except PermissionError:
            return IntegrationObservation("integration_access_denied", running)
        except (OSError, ValueError):
            return IntegrationObservation("integration_invalid_path", running)
        normalized_path = normalized_executable(path)
        if normalized_path in running or module.allow_launch:
            matches = tuple(item for item in snapshot.identities if item.executable == normalized_path)
            process = matches[0] if len(matches) == 1 and normalized_path not in snapshot.uncertain_paths else None
            return IntegrationObservation("integration_ready", running, path, process=process)
        state = "integration_access_denied" if Path(path).name.casefold() in snapshot.inaccessible_names else "integration_not_running"
        return IntegrationObservation(state, running, path)

    def transition(self, module: IntegrationDefinition, previous: IntegrationProfile | None,
                   target: IntegrationProfile, current: Callable[[], bool], *, values=None, report=None,
                   require_helper=False) -> TransitionResult:
        commands = []
        for phase, profile in (("deactivation", previous), ("activation", target)):
            if profile is None or not (reaction := getattr(profile, phase)).enabled:
                continue
            for index, template in enumerate(reaction.commands, 1):
                try:
                    arguments = module.expand(template, "", values=values)[1:]
                except ApplicationValueUnavailable:
                    return TransitionResult(False, 0, phase, index, "integration_values_unavailable")
                except ValueError:
                    return TransitionResult(False, 0, phase, index, "integration_command_failed")
                commands.append((phase, profile.id, index, template, arguments))
        completed = 0
        process = None
        last_process = None
        executable = None
        session = None
        for phase, profile_id, index, template, arguments in commands:
            if not current():
                return TransitionResult(False, completed, phase, index, "integration_cancelled")
            try:
                observation = self.inspect(module)
                if not observation.ready:
                    return TransitionResult(False, completed, phase, index, observation.detail or observation.availability)
                if executable is not None and (executable != observation.executable
                                               or last_process is not None and last_process != observation.process):
                    return TransitionResult(False, completed, phase, index, "integration_cancelled")
                if executable is None:
                    executable = observation.executable
                    process = observation.process
                    session = self._ready_session(module, executable)
                    if require_helper and session is None:
                        return TransitionResult(False, completed, phase, index, "integration_helper_failed")
                elif process != observation.process:
                    process = None
                last_process = observation.process
                if not current():
                    return TransitionResult(False, completed, phase, index, "integration_cancelled")
                if report is not None:
                    report(profile_id, phase, index, None)
                if session is None:
                    result = self._run_command((executable, *arguments), phase, index, completed)
                else:
                    result = self._run_elevated(module.id, session, (executable, *arguments), template, values,
                                                phase, index, completed)
                if report is not None:
                    report(profile_id, phase, index, result)
                if not result.success:
                    return result
            except OSError as error:
                code = getattr(error, "winerror", None)
                return TransitionResult(False, completed, phase, index, "integration_command_failed", winerror=code)
            except Exception as error:
                logger.error("Integration %s step %s failed (%s)", phase, index, type(error).__name__)
                return TransitionResult(False, completed, phase, index, "integration_command_failed")
            completed += 1
        return TransitionResult(True, completed, exit_code=0 if completed else None, process=process,
                                used_helper=session is not None)

    def _run_elevated(self, identity, session, args, template, values, phase, index, completed):
        try:
            keys = template_value_keys(template)
            response = session.run(args, template=template, values={key: values[key] for key in keys}) if keys else session.run(args)
        except (OSError, EOFError, ValueError) as error:
            self._evict_session(identity, session)
            logger.warning("Integration helper %s step %s failed (%s)", phase, index, type(error).__name__)
            return TransitionResult(False, completed, phase, index, "integration_helper_failed",
                                    winerror=getattr(error, "winerror", None), used_helper=True, helper_transport_failed=True)
        return TransitionResult(not response["error"], completed, phase, index, response["error"],
                                exit_code=response["exit_code"], winerror=response["winerror"], used_helper=True)

    def _run_command(self, args, phase, index, completed):
        try:
            result = subprocess.run(args, shell=False, timeout=5,
                                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.NORMAL_PRIORITY_CLASS,
                                    cwd=str(Path(args[0]).parent), check=False,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return TransitionResult(result.returncode == 0, completed, phase, index,
                                    "" if result.returncode == 0 else "integration_command_failed", exit_code=result.returncode)
        except subprocess.TimeoutExpired:
            return TransitionResult(False, completed, phase, index, "integration_timeout")
        except OSError as error:
            code = getattr(error, "winerror", None)
            reason = WINDOWS_COMMAND_ERRORS.get(code, "integration_command_failed")
            return TransitionResult(False, completed, phase, index, reason, winerror=code)
        except Exception as error:
            logger.error("Integration %s step %s failed (%s)", phase, index, type(error).__name__)
            return TransitionResult(False, completed, phase, index, "integration_command_failed")
